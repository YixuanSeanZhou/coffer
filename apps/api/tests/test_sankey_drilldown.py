"""Tests for Sankey node drill-down API (/api/v1/analytics/cash-flow/sankey-node)."""

from __future__ import annotations

import uuid
from collections.abc import Callable
from datetime import date, timedelta
from decimal import Decimal
from typing import Any

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import SESSION_COOKIE_NAME, create_session_token
from app.models.category import Category
from app.models.enums import (
    AccountType,
    CashFlowType,
    CategoryGroupType,
    InvestmentTxType,
)
from app.models.investment import InvestmentTransaction
from app.models.transaction import Transaction


def _auth(client: httpx.AsyncClient, user_id: uuid.UUID, household_id: uuid.UUID) -> None:
    token = create_session_token(user_id=user_id, household_id=household_id)
    client.cookies.set(SESSION_COOKIE_NAME, token)


@pytest.mark.asyncio
async def test_sankey_drilldown_reconciles_all_node_types_and_currencies(
    api_client: httpx.AsyncClient,
    db_session: AsyncSession,
    household_a: tuple[Any, Any],
    make_account: Callable[..., Any],
) -> None:
    """Every Sankey node (income, dividend, hub, fixed, variable, other tail, savings) reconciles to the cent."""
    user_a, hh_a = household_a
    _auth(api_client, user_a.id, hh_a.id)

    today = date.today()
    start_str = (today - timedelta(days=30)).isoformat()
    end_str = today.isoformat()

    # Load seeded system categories
    cats = list((await db_session.execute(select(Category))).scalars().all())
    by_name = {c.name: c for c in cats}

    salary_cat = by_name["Salary & Payroll"]
    div_cat = by_name["Dividends & Interest"]
    housing_cat = by_name["Housing & Rent"]
    dining_cat = by_name["Dining & Coffee"]

    # Create 10 custom VARIABLE categories to trigger the top-8 + "Other Variable" tail split
    extra_var_cats: list[Category] = []
    for i in range(10):
        c = Category(
            household_id=hh_a.id,
            name=f"Var Bucket {i + 1}",
            group_type=CategoryGroupType.VARIABLE.value,
            color="#f59e0b",
        )
        db_session.add(c)
        extra_var_cats.append(c)
    await db_session.flush()

    usd_checking = await make_account(
        hh_a.id, name="Chase Checking", currency="USD", current_balance=Decimal("10000.00")
    )
    usd_brokerage = await make_account(
        hh_a.id,
        name="Vanguard Brokerage",
        account_type=AccountType.INVESTMENT.value,
        currency="USD",
        current_balance=Decimal("50000.00"),
    )
    cad_checking = await make_account(
        hh_a.id, name="TD Chequing", currency="CAD", current_balance=Decimal("4000.00")
    )

    # USD income: Salary ($6000) + banking interest ($25) + passive investment dividend ($75)
    db_session.add_all(
        [
            Transaction(
                account_id=usd_checking.id,
                posted_date=today - timedelta(days=5),
                merchant_name="Acme Corp",
                raw_description="PAYROLL ACME CORP",
                amount=Decimal("6000.00"),
                currency="USD",
                auto_category_id=salary_cat.id,
                cash_flow_type=CashFlowType.INCOME.value,
            ),
            Transaction(
                account_id=usd_checking.id,
                posted_date=today - timedelta(days=4),
                merchant_name="Chase Savings Interest",
                raw_description="INTRST PYMNT",
                amount=Decimal("25.00"),
                currency="USD",
                auto_category_id=div_cat.id,
                cash_flow_type=CashFlowType.INCOME.value,
            ),
            # Fixed expense: Rent ($2000)
            Transaction(
                account_id=usd_checking.id,
                posted_date=today - timedelta(days=10),
                merchant_name="Avalon Apartments",
                raw_description="AVALON RENT",
                amount=Decimal("-2000.00"),
                currency="USD",
                auto_category_id=housing_cat.id,
                cash_flow_type=CashFlowType.EXPENSE.value,
            ),
            # Variable expense: Dining ($300)
            Transaction(
                account_id=usd_checking.id,
                posted_date=today - timedelta(days=3),
                merchant_name="Blue Bottle",
                raw_description="BLUE BOTTLE COFFEE",
                amount=Decimal("-300.00"),
                currency="USD",
                auto_category_id=dining_cat.id,
                cash_flow_type=CashFlowType.EXPENSE.value,
            ),
            # Excluded transfer (must never appear in Sankey drilldown)
            Transaction(
                account_id=usd_checking.id,
                posted_date=today - timedelta(days=2),
                merchant_name="Chase Card Autopay",
                raw_description="AUTOPAY",
                amount=Decimal("-999.00"),
                currency="USD",
                cash_flow_type=CashFlowType.TRANSFER.value,
            ),
            # CAD expense (must never appear in USD drilldown)
            Transaction(
                account_id=cad_checking.id,
                posted_date=today - timedelta(days=3),
                merchant_name="Tim Hortons",
                raw_description="TIM HORTONS TORONTO",
                amount=Decimal("-45.00"),
                currency="CAD",
                auto_category_id=dining_cat.id,
                cash_flow_type=CashFlowType.EXPENSE.value,
            ),
        ]
    )

    # 10 extra variable expenses (amounts 100, 90, ..., 10) -> Dining(300) + top 7 extra = 8 top leaves; bottom 3 (30+20+10=60) roll into Other Variable
    for idx, cat in enumerate(extra_var_cats):
        amt = Decimal(str((10 - idx) * 10))  # 100, 90, ..., 10
        db_session.add(
            Transaction(
                account_id=usd_checking.id,
                posted_date=today - timedelta(days=idx + 1),
                merchant_name=f"Merchant {idx + 1}",
                raw_description=f"VAR DESC {idx + 1}",
                amount=-amt,
                currency="USD",
                auto_category_id=cat.id,
                cash_flow_type=CashFlowType.EXPENSE.value,
            )
        )

    # Passive investment dividend ($75) + non-passive contribution ($5000, must be excluded)
    db_session.add_all(
        [
            InvestmentTransaction(
                account_id=usd_brokerage.id,
                external_inv_tx_id="inv-div-1",
                date=today - timedelta(days=6),
                name="VTI Quarterly Dividend",
                inv_type=InvestmentTxType.CASH.value,
                inv_subtype="dividend",
                amount=Decimal("75.00"),
                currency="USD",
            ),
            InvestmentTransaction(
                account_id=usd_brokerage.id,
                external_inv_tx_id="inv-contrib-1",
                date=today - timedelta(days=6),
                name="401k Contribution",
                inv_type=InvestmentTxType.CASH.value,
                inv_subtype="contribution",
                amount=Decimal("5000.00"),
                currency="USD",
            ),
        ]
    )
    await db_session.commit()

    # Fetch Cash Flow Sankey for USD
    cf_res = await api_client.get(
        "/api/v1/analytics/cash-flow",
        params={"start_date": start_str, "end_date": end_str, "currency": "USD"},
    )
    assert cf_res.status_code == 200
    cf = cf_res.json()
    nodes_by_id = {n["id"]: n for n in cf["sankey"]["nodes"]}

    # 1. Dividends & Interest leaf node: banking $25 + investment dividend $75 = $100
    div_node_id = f"inc_{div_cat.id}"
    assert div_node_id in nodes_by_id
    r_div = await api_client.get(
        "/api/v1/analytics/cash-flow/sankey-node",
        params={"node_id": div_node_id, "start_date": start_str, "end_date": end_str, "currency": "USD"},
    )
    assert r_div.status_code == 200
    div_data = r_div.json()
    assert div_data["total_amount"] == "100.00"
    assert div_data["tx_count"] == 2
    assert {item["source"] for item in div_data["items"]} == {"BANKING", "INVESTMENT"}

    # 2. Total Inflows hub: $6000 + $25 + $75 = $6100
    r_hub = await api_client.get(
        "/api/v1/analytics/cash-flow/sankey-node",
        params={"node_id": "hub_total_inflows", "start_date": start_str, "end_date": end_str, "currency": "USD"},
    )
    assert r_hub.status_code == 200
    assert r_hub.json()["total_amount"] == "6100.00"
    assert r_hub.json()["tx_count"] == 3

    # 3. Fixed Expenses hub & Housing leaf: $2000
    r_fixed = await api_client.get(
        "/api/v1/analytics/cash-flow/sankey-node",
        params={"node_id": "grp_fixed", "start_date": start_str, "end_date": end_str, "currency": "USD"},
    )
    assert r_fixed.status_code == 200
    assert r_fixed.json()["total_amount"] == "2000.00"
    assert r_fixed.json()["tx_count"] == 1

    # 4. Dining leaf (USD only — must NOT include CAD Tim Hortons!)
    r_dining = await api_client.get(
        "/api/v1/analytics/cash-flow/sankey-node",
        params={
            "node_id": f"exp_var_{dining_cat.id}",
            "start_date": start_str,
            "end_date": end_str,
            "currency": "USD",
        },
    )
    assert r_dining.status_code == 200
    assert r_dining.json()["total_amount"] == "300.00"
    assert r_dining.json()["tx_count"] == 1
    assert r_dining.json()["items"][0]["merchant_name"] == "Blue Bottle"

    # 5. Rolled-up "Other Variable" tail: bottom 3 categories (30 + 20 + 10 = 60.00)
    assert "exp_var_other" in nodes_by_id
    r_other = await api_client.get(
        "/api/v1/analytics/cash-flow/sankey-node",
        params={"node_id": "exp_var_other", "start_date": start_str, "end_date": end_str, "currency": "USD"},
    )
    assert r_other.status_code == 200
    other_data = r_other.json()
    assert other_data["total_amount"] == "60.00"
    assert other_data["tx_count"] == 3

    # 6. Derived Net Savings node: 6100 - (2000 + 300 + 550) = 3250.00
    r_sav = await api_client.get(
        "/api/v1/analytics/cash-flow/sankey-node",
        params={"node_id": "grp_savings", "start_date": start_str, "end_date": end_str, "currency": "USD"},
    )
    assert r_sav.status_code == 200
    sav_data = r_sav.json()
    assert sav_data["is_derived"] is True
    assert sav_data["total_amount"] == "3250.00"
    assert sav_data["derived_summary"]["total_inflows"] == "6100.00"
    assert sav_data["derived_summary"]["total_outflows"] == "2850.00"

    # 7. Unknown node_id returns 400
    r_bad = await api_client.get(
        "/api/v1/analytics/cash-flow/sankey-node",
        params={"node_id": "bogus_node", "start_date": start_str, "end_date": end_str, "currency": "USD"},
    )
    assert r_bad.status_code == 400


@pytest.mark.asyncio
async def test_cross_currency_wires_and_brokerage_investment_flows(
    api_client: httpx.AsyncClient,
    db_session: AsyncSession,
    household_a: tuple[Any, Any],
    make_account: Callable[..., Any],
) -> None:
    """Cross-currency wires show as CAD outflow / USD inflow, and brokerage contributions flow into Sankey Investments."""
    from app.domain.categorizer import categorize_household_transactions
    from app.domain.csv_importer import parse_csv_rows

    user_a, hh_a = household_a
    _auth(api_client, user_a.id, hh_a.id)

    today = date.today()
    start_str = (today - timedelta(days=30)).isoformat()
    end_str = today.isoformat()

    usd_chk = await make_account(
        hh_a.id, name="Chase Checking", currency="USD", current_balance=Decimal("10000.00")
    )
    cad_chk = await make_account(
        hh_a.id, name="TD Chequing", currency="CAD", current_balance=Decimal("15000.00")
    )

    db_session.add_all(
        [
            # CAD salary (Plaid INCOME_SALARY) + CAD wire out (-12000 CAD)
            Transaction(
                account_id=cad_chk.id,
                posted_date=today - timedelta(days=10),
                merchant_name="Acme Corp",
                raw_description="ACME CORP PAYROLL",
                amount=Decimal("5000.00"),
                currency="CAD",
                plaid_pfc_primary="INCOME",
                plaid_pfc_detailed="INCOME_SALARY",
            ),
            Transaction(
                account_id=cad_chk.id,
                posted_date=today - timedelta(days=5),
                merchant_name="Wire",
                raw_description="WIRE TO CUSTOMER",
                amount=Decimal("-12000.00"),
                currency="CAD",
                plaid_pfc_primary="TRANSFER_OUT",
                plaid_pfc_detailed="TRANSFER_OUT_WIRE",
            ),
            # USD wire in (+9000.00 USD) + USD Webull investment contribution (-5000 USD)
            Transaction(
                account_id=usd_chk.id,
                posted_date=today - timedelta(days=5),
                merchant_name="Wire In",
                raw_description="REAL TIME TRANSFER RECD",
                amount=Decimal("9000.00"),
                currency="USD",
                plaid_pfc_primary="TRANSFER_IN",
                plaid_pfc_detailed="TRANSFER_IN_ACCOUNT_TRANSFER",
            ),
            Transaction(
                account_id=usd_chk.id,
                posted_date=today - timedelta(days=4),
                merchant_name="Webull",
                raw_description="Webull Financial PAYMENT",
                amount=Decimal("-5000.00"),
                currency="USD",
                plaid_pfc_primary="TRANSFER_OUT",
                plaid_pfc_detailed="TRANSFER_OUT_INVESTMENT_AND_RETIREMENT_FUNDS",
            ),
        ]
    )
    await db_session.commit()

    updated = await categorize_household_transactions(db_session, hh_a.id)
    await db_session.commit()
    assert updated == 4

    # USD Cash Flow: +9000.00 inflow -> 5000.00 Investments -> 4000.00 Net Savings
    cf_usd = (
        await api_client.get(
            "/api/v1/analytics/cash-flow",
            params={"start_date": start_str, "end_date": end_str, "currency": "USD"},
        )
    ).json()
    assert cf_usd["total_inflows"] == "9000.00"
    assert cf_usd["investment_outflows"] == "5000.00"
    usd_node_ids = {n["id"] for n in cf_usd["sankey"]["nodes"]}
    assert "grp_investments" in usd_node_ids

    # Drill down into Investments node
    inv_node = (
        await api_client.get(
            "/api/v1/analytics/cash-flow/sankey-node",
            params={"node_id": "grp_investments", "start_date": start_str, "end_date": end_str, "currency": "USD"},
        )
    ).json()
    assert inv_node["total_amount"] == "5000.00"
    assert inv_node["tx_count"] == 1
    assert inv_node["items"][0]["merchant_name"] == "Webull"

    # CAD Cash Flow: +5000.00 Salary & Payroll inflow + 12000.00 Transfers & Wires Out outflow
    cf_cad = (
        await api_client.get(
            "/api/v1/analytics/cash-flow",
            params={"start_date": start_str, "end_date": end_str, "currency": "CAD"},
        )
    ).json()
    assert cf_cad["total_inflows"] == "5000.00"
    assert cf_cad["total_outflows"] == "12000.00"
    cad_node_names = {n["name"] for n in cf_cad["sankey"]["nodes"]}
    assert "Salary & Payroll" in cad_node_names
    assert "Transfers & Wires Out" in cad_node_names

    # Headerless TD EasyWeb CSV parses cleanly
    td_csv = "11/04/2026,WIRE TO CUSTOMER,12000.00,,8000.00\n10/30/2026,ACME CORP PAYROLL,,5000.00,20000.00\n"
    parsed = parse_csv_rows(td_csv)
    assert parsed.detected_preset == "td_canada"
    assert len(parsed.rows) == 2
    assert parsed.total_outflows == Decimal("12000.00")
    assert parsed.total_inflows == Decimal("5000.00")
