"""Dynamic Multi-Currency Support test suite (USD, CAD, EUR, Plaid US+CA, CSV, Investments, Muse)."""

from __future__ import annotations

import json
import uuid
from collections.abc import Callable
from datetime import date, timedelta
from decimal import Decimal
from typing import Any

import httpx
import pytest
import respx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.security import SESSION_COOKIE_NAME, create_session_token
from app.domain.currency import get_household_currencies, normalize_currency, resolve_active_currency
from app.domain.transfer_pairing import pair_internal_transfers
from app.models.account import Account, AccountBalanceSnapshot
from app.models.enums import (
    AccountType,
    CashFlowType,
    InvestmentTxType,
    SecurityAssetClass,
)
from app.models.investment import Holding, InvestmentTransaction, Security
from app.models.transaction import Transaction
from app.schemas.assistant import PageContext
from app.services.companion_service import (
    _build_system_instruction,
    tool_detect_recurring_charges,
    tool_get_accounts_and_net_worth,
    tool_get_cash_flow_summary,
    tool_get_investment_portfolio,
    tool_search_transactions,
)
from app.services.plaid_client import PlaidHttpClient, get_plaid_client


def _authenticate_client(
    client: httpx.AsyncClient,
    user_id: uuid.UUID,
    household_id: uuid.UUID,
) -> None:
    token = create_session_token(user_id=user_id, household_id=household_id)
    client.cookies.set(SESSION_COOKIE_NAME, token)


@pytest.mark.asyncio
async def test_currency_discovery_helper_sorting_and_defaults(
    db_session: AsyncSession,
    household_a: tuple[Any, Any],
    make_account: Callable[..., Any],
) -> None:
    """Verify normalize_currency, get_household_currencies ordering, and resolve_active_currency."""
    _, hh_a = household_a

    assert normalize_currency(" cad ") == "CAD"
    assert normalize_currency("eur") == "EUR"
    assert normalize_currency("") is None
    assert normalize_currency(None) is None
    assert normalize_currency("INVALID") is None

    # 0 accounts -> falls back to household base_currency ("USD")
    assert await get_household_currencies(db_session, hh_a.id) == ["USD"]
    active, avail = await resolve_active_currency(db_session, hh_a.id, None)
    assert active == "USD"
    assert avail == ["USD"]

    # Add EUR, CAD, USD + a hidden GBP account (hidden should not appear)
    await make_account(hh_a.id, name="N26 Checking", currency="EUR", current_balance=Decimal("3000.00"))
    await make_account(hh_a.id, name="TD Chequing", currency="CAD", current_balance=Decimal("5000.00"))
    await make_account(hh_a.id, name="Chase Checking", currency="USD", current_balance=Decimal("10000.00"))
    await make_account(
        hh_a.id,
        name="Hidden UK Account",
        currency="GBP",
        current_balance=Decimal("999.00"),
        is_hidden=True,
    )

    currencies = await get_household_currencies(db_session, hh_a.id)
    assert currencies == ["USD", "CAD", "EUR"]

    active_default, avail_default = await resolve_active_currency(db_session, hh_a.id, None)
    assert active_default == "USD"
    assert avail_default == ["USD", "CAD", "EUR"]

    active_cad, avail_cad = await resolve_active_currency(db_session, hh_a.id, "cad")
    assert active_cad == "CAD"
    assert avail_cad == ["USD", "CAD", "EUR"]


@pytest.mark.asyncio
async def test_accounts_and_transactions_multi_currency_isolation(
    api_client: httpx.AsyncClient,
    household_a: tuple[Any, Any],
    make_account: Callable[..., Any],
    make_transaction: Callable[..., Any],
) -> None:
    """Verify GET /accounts returns available_currencies + summary_by_currency and ?currency= filters strictly."""
    user_a, hh_a = household_a
    _authenticate_client(api_client, user_a.id, hh_a.id)

    # USD accounts: +12,000.00 asset, 1,500.00 liability -> net worth 10,500.00
    usd_chk = await make_account(
        hh_a.id,
        name="Chase Checking",
        account_type=AccountType.DEPOSITORY.value,
        currency="USD",
        current_balance=Decimal("12000.00"),
    )
    await make_account(
        hh_a.id,
        name="Chase Sapphire",
        account_type=AccountType.CREDIT.value,
        subtype="credit card",
        currency="USD",
        current_balance=Decimal("1500.00"),
    )

    # CAD accounts: +8,500.00 asset, 450.25 liability -> net worth 8,049.75
    cad_chk = await make_account(
        hh_a.id,
        name="TD Chequing",
        account_type=AccountType.DEPOSITORY.value,
        currency="CAD",
        current_balance=Decimal("8500.00"),
    )
    await make_account(
        hh_a.id,
        name="TD Aeroplan Visa",
        account_type=AccountType.CREDIT.value,
        subtype="credit card",
        currency="CAD",
        current_balance=Decimal("450.25"),
    )

    # EUR account: +4,200.50 asset, 0.00 liability -> net worth 4,200.50
    eur_chk = await make_account(
        hh_a.id,
        name="N26 Euro Account",
        account_type=AccountType.DEPOSITORY.value,
        currency="EUR",
        current_balance=Decimal("4200.50"),
    )

    # Unfiltered GET /api/v1/accounts
    all_resp = await api_client.get("/api/v1/accounts")
    assert all_resp.status_code == 200, all_resp.text
    all_data = all_resp.json()
    assert all_data["available_currencies"] == ["USD", "CAD", "EUR"]
    assert all_data["active_currency"] is None
    assert len(all_data["accounts"]) == 5

    by_cur = all_data["summary_by_currency"]
    assert set(by_cur.keys()) == {"USD", "CAD", "EUR"}
    assert by_cur["USD"] == {
        "total_assets": "12000.00",
        "total_liabilities": "1500.00",
        "net_worth": "10500.00",
    }
    assert by_cur["CAD"] == {
        "total_assets": "8500.00",
        "total_liabilities": "450.25",
        "net_worth": "8049.75",
    }
    assert by_cur["EUR"] == {
        "total_assets": "4200.50",
        "total_liabilities": "0.00",
        "net_worth": "4200.50",
    }

    # Filtered GET /api/v1/accounts?currency=CAD
    cad_resp = await api_client.get("/api/v1/accounts", params={"currency": "CAD"})
    assert cad_resp.status_code == 200, cad_resp.text
    cad_data = cad_resp.json()
    assert cad_data["active_currency"] == "CAD"
    assert cad_data["available_currencies"] == ["USD", "CAD", "EUR"]
    assert len(cad_data["accounts"]) == 2
    assert all(a["currency"] == "CAD" for a in cad_data["accounts"])
    assert cad_data["summary"] == {
        "total_assets": "8500.00",
        "total_liabilities": "450.25",
        "net_worth": "8049.75",
    }

    # Seed transactions in USD, CAD, EUR and verify GET /api/v1/transactions?currency=
    today = date.today()
    await make_transaction(
        usd_chk.id,
        posted_date=today - timedelta(days=2),
        amount=Decimal("-55.00"),
        raw_description="WHOLE FOODS US",
        currency="USD",
    )
    await make_transaction(
        cad_chk.id,
        posted_date=today - timedelta(days=1),
        amount=Decimal("-18.75"),
        raw_description="TIM HORTONS TORONTO",
        currency="CAD",
    )
    await make_transaction(
        eur_chk.id,
        posted_date=today,
        amount=Decimal("-32.10"),
        raw_description="REWE BERLIN",
        currency="EUR",
    )

    tx_cad_resp = await api_client.get("/api/v1/transactions", params={"currency": "cad"})
    assert tx_cad_resp.status_code == 200
    tx_cad = tx_cad_resp.json()
    assert tx_cad["total"] == 1
    assert tx_cad["items"][0]["currency"] == "CAD"
    assert tx_cad["items"][0]["raw_description"] == "TIM HORTONS TORONTO"


@pytest.mark.asyncio
async def test_cash_flow_and_net_worth_strict_currency_isolation(
    api_client: httpx.AsyncClient,
    household_a: tuple[Any, Any],
    system_categories: dict[str, Any],
    make_account: Callable[..., Any],
    make_transaction: Callable[..., Any],
    make_balance_snapshot: Callable[..., Any],
) -> None:
    """Verify cash-flow and net-worth endpoints strictly isolate USD vs CAD metrics and snapshots."""
    user_a, hh_a = household_a
    _authenticate_client(api_client, user_a.id, hh_a.id)

    usd_chk = await make_account(
        hh_a.id,
        name="Chase Checking",
        account_type=AccountType.DEPOSITORY.value,
        currency="USD",
        current_balance=Decimal("20000.00"),
    )
    usd_cc = await make_account(
        hh_a.id,
        name="Chase Credit",
        account_type=AccountType.CREDIT.value,
        currency="USD",
        current_balance=Decimal("2000.00"),
    )
    cad_chk = await make_account(
        hh_a.id,
        name="RBC Chequing",
        account_type=AccountType.DEPOSITORY.value,
        currency="CAD",
        current_balance=Decimal("12000.00"),
    )
    cad_cc = await make_account(
        hh_a.id,
        name="RBC Visa",
        account_type=AccountType.CREDIT.value,
        currency="CAD",
        current_balance=Decimal("1000.00"),
    )

    start_d = date(2026, 3, 1)
    end_d = date(2026, 3, 30)  # 30-day window -> monthly_burn_rate == total_outflows

    # USD cash flow: +6000 inflow, -2000 fixed rent, -500 variable groceries -> net +3500, burn 2500, runway 20000/2500 = 8.0
    await make_transaction(
        usd_chk.id,
        posted_date=date(2026, 3, 5),
        amount=Decimal("6000.00"),
        raw_description="US PAYROLL",
        auto_category_id=system_categories["Salary & Payroll"].id,
        cash_flow_type=CashFlowType.INCOME.value,
        currency="USD",
    )
    await make_transaction(
        usd_chk.id,
        posted_date=date(2026, 3, 6),
        amount=Decimal("-2000.00"),
        raw_description="NYC RENT",
        auto_category_id=system_categories["Housing & Rent"].id,
        cash_flow_type=CashFlowType.EXPENSE.value,
        currency="USD",
    )
    await make_transaction(
        usd_cc.id,
        posted_date=date(2026, 3, 10),
        amount=Decimal("-500.00"),
        raw_description="WHOLE FOODS",
        auto_category_id=system_categories["Groceries"].id,
        cash_flow_type=CashFlowType.EXPENSE.value,
        currency="USD",
    )

    # CAD cash flow: +4000 inflow, -1500 fixed rent, -500 variable dining -> net +2000, burn 2000, runway 12000/2000 = 6.0
    await make_transaction(
        cad_chk.id,
        posted_date=date(2026, 3, 5),
        amount=Decimal("4000.00"),
        raw_description="TORONTO PAYROLL",
        auto_category_id=system_categories["Salary & Payroll"].id,
        cash_flow_type=CashFlowType.INCOME.value,
        currency="CAD",
    )
    await make_transaction(
        cad_chk.id,
        posted_date=date(2026, 3, 6),
        amount=Decimal("-1500.00"),
        raw_description="TORONTO RENT",
        auto_category_id=system_categories["Housing & Rent"].id,
        cash_flow_type=CashFlowType.EXPENSE.value,
        currency="CAD",
    )
    await make_transaction(
        cad_cc.id,
        posted_date=date(2026, 3, 12),
        amount=Decimal("-500.00"),
        raw_description="TIM HORTONS & RESTAURANTS",
        auto_category_id=system_categories["Dining & Coffee"].id,
        cash_flow_type=CashFlowType.EXPENSE.value,
        currency="CAD",
    )

    # Verify USD cash flow
    cf_usd_resp = await api_client.get(
        "/api/v1/analytics/cash-flow",
        params={"start_date": start_d.isoformat(), "end_date": end_d.isoformat(), "currency": "USD"},
    )
    assert cf_usd_resp.status_code == 200, cf_usd_resp.text
    cf_usd = cf_usd_resp.json()
    assert cf_usd["currency"] == "USD"
    assert cf_usd["available_currencies"] == ["USD", "CAD"]
    assert cf_usd["total_inflows"] == "6000.00"
    assert cf_usd["total_outflows"] == "2500.00"
    assert cf_usd["fixed_expenses"] == "2000.00"
    assert cf_usd["variable_expenses"] == "500.00"
    assert cf_usd["net_cash_flow"] == "3500.00"
    assert cf_usd["monthly_burn_rate"] == "2500.00"
    assert cf_usd["liquid_cash"] == "20000.00"
    assert cf_usd["runway_months"] == 8.0
    usd_sankey_names = {n["name"] for n in cf_usd["sankey"]["nodes"]}
    assert "Groceries" in usd_sankey_names
    assert "Dining & Coffee" not in usd_sankey_names

    # Verify CAD cash flow
    cf_cad_resp = await api_client.get(
        "/api/v1/analytics/cash-flow",
        params={"start_date": start_d.isoformat(), "end_date": end_d.isoformat(), "currency": "CAD"},
    )
    assert cf_cad_resp.status_code == 200, cf_cad_resp.text
    cf_cad = cf_cad_resp.json()
    assert cf_cad["currency"] == "CAD"
    assert cf_cad["available_currencies"] == ["USD", "CAD"]
    assert cf_cad["total_inflows"] == "4000.00"
    assert cf_cad["total_outflows"] == "2000.00"
    assert cf_cad["fixed_expenses"] == "1500.00"
    assert cf_cad["variable_expenses"] == "500.00"
    assert cf_cad["net_cash_flow"] == "2000.00"
    assert cf_cad["monthly_burn_rate"] == "2000.00"
    assert cf_cad["liquid_cash"] == "12000.00"
    assert cf_cad["runway_months"] == 6.0
    cad_sankey_names = {n["name"] for n in cf_cad["sankey"]["nodes"]}
    assert "Dining & Coffee" in cad_sankey_names
    assert "Groceries" not in cad_sankey_names

    # Omitting currency in multi-currency household isolates to primary ("USD"), never sums USD + CAD
    cf_default_resp = await api_client.get(
        "/api/v1/analytics/cash-flow",
        params={"start_date": start_d.isoformat(), "end_date": end_d.isoformat()},
    )
    assert cf_default_resp.status_code == 200
    assert cf_default_resp.json()["currency"] == "USD"
    assert cf_default_resp.json()["total_inflows"] == "6000.00"

    # Historical Net Worth snapshots for USD and CAD on different dates
    await make_balance_snapshot(usd_chk.id, as_of_date=date(2026, 3, 1), current_balance=Decimal("18000.00"), currency="USD")
    await make_balance_snapshot(usd_cc.id, as_of_date=date(2026, 3, 1), current_balance=Decimal("1000.00"), currency="USD")
    await make_balance_snapshot(usd_chk.id, as_of_date=date(2026, 3, 15), current_balance=Decimal("20000.00"), currency="USD")
    await make_balance_snapshot(usd_cc.id, as_of_date=date(2026, 3, 15), current_balance=Decimal("2000.00"), currency="USD")

    await make_balance_snapshot(cad_chk.id, as_of_date=date(2026, 3, 2), current_balance=Decimal("10000.00"), currency="CAD")
    await make_balance_snapshot(cad_cc.id, as_of_date=date(2026, 3, 2), current_balance=Decimal("500.00"), currency="CAD")
    await make_balance_snapshot(cad_chk.id, as_of_date=date(2026, 3, 20), current_balance=Decimal("12000.00"), currency="CAD")
    await make_balance_snapshot(cad_cc.id, as_of_date=date(2026, 3, 20), current_balance=Decimal("1000.00"), currency="CAD")

    nw_cad_resp = await api_client.get(
        "/api/v1/analytics/net-worth",
        params={"start_date": "2026-03-01", "end_date": "2026-03-30", "currency": "CAD"},
    )
    assert nw_cad_resp.status_code == 200, nw_cad_resp.text
    nw_cad = nw_cad_resp.json()
    assert nw_cad["currency"] == "CAD"
    assert nw_cad["available_currencies"] == ["USD", "CAD"]
    assert nw_cad["total_assets"] == "12000.00"
    assert nw_cad["total_liabilities"] == "1000.00"
    assert nw_cad["current_net_worth"] == "11000.00"
    assert [p["date"] for p in nw_cad["history"]] == ["2026-03-02", "2026-03-20"]
    assert nw_cad["history"][0]["net_worth"] == "9500.00"
    assert nw_cad["history"][1]["net_worth"] == "11000.00"
    assert nw_cad["change_amount"] == "1500.00"


@pytest.mark.asyncio
async def test_transfer_pairing_enforces_same_currency_guard(
    db_session: AsyncSession,
    household_a: tuple[Any, Any],
    make_account: Callable[..., Any],
    make_transaction: Callable[..., Any],
) -> None:
    """pair_internal_transfers must NEVER pair -$500 CAD with +$500 USD, but MUST pair -$500 CAD with +$500 CAD."""
    _, hh_a = household_a

    cad_chk = await make_account(hh_a.id, name="TD Chequing", currency="CAD")
    cad_sav = await make_account(hh_a.id, name="TD Savings", subtype="savings", currency="CAD")
    usd_chk = await make_account(hh_a.id, name="Chase Checking", currency="USD")

    # Cross-currency opposite-sign pair (-500 CAD vs +500 USD) -> must NOT pair!
    tx_cross_out = await make_transaction(
        cad_chk.id,
        posted_date=date(2026, 4, 1),
        amount=Decimal("-500.0000"),
        raw_description="INTERNAL TRANSFER OUT",
        currency="CAD",
    )
    tx_cross_in = await make_transaction(
        usd_chk.id,
        posted_date=date(2026, 4, 1),
        amount=Decimal("500.0000"),
        raw_description="INTERNAL TRANSFER IN",
        currency="USD",
    )

    paired_cross = await pair_internal_transfers(db_session, hh_a.id)
    await db_session.commit()
    assert paired_cross == 0

    await db_session.refresh(tx_cross_out)
    await db_session.refresh(tx_cross_in)
    assert tx_cross_out.transfer_pair_id is None
    assert tx_cross_in.transfer_pair_id is None

    # Now add matching +500 CAD in TD Savings -> must pair with -500 CAD in TD Chequing!
    tx_cad_in = await make_transaction(
        cad_sav.id,
        posted_date=date(2026, 4, 2),
        amount=Decimal("500.0000"),
        raw_description="INTERNAL TRANSFER FROM CHEQUING",
        currency="CAD",
    )

    paired_same = await pair_internal_transfers(db_session, hh_a.id)
    await db_session.commit()
    assert paired_same == 1

    await db_session.refresh(tx_cross_out)
    await db_session.refresh(tx_cad_in)
    await db_session.refresh(tx_cross_in)
    assert tx_cross_out.transfer_pair_id == tx_cad_in.id
    assert tx_cad_in.transfer_pair_id == tx_cross_out.id
    assert tx_cross_out.cash_flow_type == CashFlowType.TRANSFER.value
    assert tx_cad_in.cash_flow_type == CashFlowType.TRANSFER.value
    # USD transaction remains unpaired
    assert tx_cross_in.transfer_pair_id is None


@pytest.mark.asyncio
async def test_csv_import_creates_eur_account_and_inherits_currency(
    api_client: httpx.AsyncClient,
    db_session: AsyncSession,
    household_a: tuple[Any, Any],
    make_account: Callable[..., Any],
) -> None:
    """CSV import with new EUR offline account adds EUR to available_currencies & stores currency='EUR' on txs."""
    user_a, hh_a = household_a
    _authenticate_client(api_client, user_a.id, hh_a.id)

    # Existing USD account so household transitions from ["USD"] -> ["USD", "EUR"]
    await make_account(
        hh_a.id,
        name="Chase Checking",
        currency="USD",
        current_balance=Decimal("5000.00"),
    )

    eur_csv = (
        "Date,Description,Amount\n"
        "2026-04-01,REWE SUPERMARKT BERLIN,-€84.50\n"
        "2026-04-05,EMPLOYER GMBH SALARY,€3500.00\n"
    )
    commit_resp = await api_client.post(
        "/api/v1/imports/csv/commit",
        json={
            "csv_text": eur_csv,
            "preset": "generic",
            "new_account": {
                "name": "N26 Euro Checking",
                "type": "DEPOSITORY",
                "subtype": "checking",
                "currency": "eur",
                "current_balance": "4250.00",
            },
        },
    )
    assert commit_resp.status_code == 200, commit_resp.text
    commit_data = commit_resp.json()
    assert commit_data["rows_imported"] == 2
    eur_acc_id = uuid.UUID(commit_data["account_id"])

    # Verify available_currencies now includes "EUR"
    acc_resp = await api_client.get("/api/v1/accounts")
    assert acc_resp.status_code == 200
    acc_data = acc_resp.json()
    assert acc_data["available_currencies"] == ["USD", "EUR"]
    assert acc_data["summary_by_currency"]["EUR"]["net_worth"] == "4250.00"

    # Verify DB account, snapshot, and transactions all have currency == "EUR"
    eur_acc = await db_session.get(Account, eur_acc_id)
    assert eur_acc is not None
    assert eur_acc.currency == "EUR"

    snaps = (
        await db_session.execute(
            select(AccountBalanceSnapshot).where(AccountBalanceSnapshot.account_id == eur_acc_id)
        )
    ).scalars().all()
    assert len(snaps) >= 1
    assert all(s.currency == "EUR" for s in snaps)

    txs = (
        await db_session.execute(
            select(Transaction).where(Transaction.account_id == eur_acc_id)
        )
    ).scalars().all()
    assert len(txs) == 2
    assert all(tx.currency == "EUR" for tx in txs)

    # Also verify importing into an existing CAD account inherits currency="CAD"
    cad_acc = await make_account(
        hh_a.id,
        name="EQ Bank CAD",
        currency="CAD",
        current_balance=Decimal("2500.00"),
    )
    cad_csv = "Date,Description,Amount\n2026-04-08,TIM HORTONS,-CA$6.25\n"
    cad_commit = await api_client.post(
        "/api/v1/imports/csv/commit",
        json={
            "csv_text": cad_csv,
            "preset": "generic",
            "account_id": str(cad_acc.id),
        },
    )
    assert cad_commit.status_code == 200, cad_commit.text
    cad_txs = (
        await db_session.execute(
            select(Transaction).where(Transaction.account_id == cad_acc.id)
        )
    ).scalars().all()
    assert len(cad_txs) == 1
    assert cad_txs[0].currency == "CAD"
    assert cad_txs[0].amount == Decimal("-6.2500")


@pytest.mark.asyncio
async def test_plaid_http_client_sends_us_and_ca_country_codes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify PlaidHttpClient.create_link_token sends country_codes=['US', 'CA'] by default."""
    assert settings.plaid_country_codes == ["US", "CA"]

    captured_payloads: list[dict[str, Any]] = []

    with respx.mock(assert_all_called=True) as respx_mock:
        def _handler(request: httpx.Request) -> httpx.Response:
            captured_payloads.append(json.loads(request.content.decode("utf-8")))
            return httpx.Response(
                200,
                json={
                    "link_token": "link-sandbox-multi-country-001",
                    "expiration": "2026-11-25T10:00:00Z",
                    "request_id": "req-mc-001",
                },
            )

        respx_mock.post("https://sandbox.plaid.com/link/token/create").mock(
            side_effect=_handler
        )

        monkeypatch.setattr(settings, "plaid_mode", "sandbox")
        monkeypatch.setattr(settings, "plaid_client_id", "test-client-id")
        monkeypatch.setattr(settings, "plaid_secret", "test-secret")
        monkeypatch.setattr(settings, "plaid_country_codes", ["US", "CA"])

        client = get_plaid_client()
        assert isinstance(client, PlaidHttpClient)
        assert client.country_codes == ["US", "CA"]

        try:
            resp = await client.create_link_token(user_id="user-123", flow_type="banking")
        finally:
            await client.aclose()

    assert resp["link_token"] == "link-sandbox-multi-country-001"
    assert len(captured_payloads) == 1
    assert captured_payloads[0]["country_codes"] == ["US", "CA"]
    assert captured_payloads[0]["transactions"] == {"days_requested": 730}


@pytest.mark.asyncio
async def test_investments_and_muse_companion_currency_isolation(
    api_client: httpx.AsyncClient,
    db_session: AsyncSession,
    household_a: tuple[Any, Any],
    system_categories: dict[str, Any],
    make_account: Callable[..., Any],
    make_transaction: Callable[..., Any],
) -> None:
    """Verify /investments/* and Muse companion tools strictly isolate metrics by currency."""
    user_a, hh_a = household_a
    _authenticate_client(api_client, user_a.id, hh_a.id)

    today = date.today()

    # USD + CAD investment accounts
    usd_brok = await make_account(
        hh_a.id,
        name="Vanguard Brokerage",
        account_type=AccountType.INVESTMENT.value,
        subtype="brokerage",
        currency="USD",
        current_balance=Decimal("50000.00"),
    )
    cad_rrsp = await make_account(
        hh_a.id,
        name="Wealthsimple RRSP",
        account_type=AccountType.INVESTMENT.value,
        subtype="rrsp",
        currency="CAD",
        current_balance=Decimal("25000.00"),
    )

    sec_vti = Security(
        id=uuid.uuid4(),
        external_security_id="sec-vti-mc",
        ticker_symbol="VTI",
        name="Vanguard Total Stock Market ETF",
        asset_class=SecurityAssetClass.ETF.value,
        currency="USD",
    )
    sec_xeqt = Security(
        id=uuid.uuid4(),
        external_security_id="sec-xeqt-mc",
        ticker_symbol="XEQT",
        name="iShares Core Equity ETF Portfolio",
        asset_class=SecurityAssetClass.ETF.value,
        currency="CAD",
    )
    db_session.add_all([sec_vti, sec_xeqt])
    await db_session.flush()

    db_session.add_all(
        [
            Holding(
                id=uuid.uuid4(),
                account_id=usd_brok.id,
                security_id=sec_vti.id,
                quantity=Decimal("200.00000000"),
                institution_price=Decimal("250.0000"),
                market_value=Decimal("50000.0000"),
                cost_basis=Decimal("40000.0000"),
            ),
            Holding(
                id=uuid.uuid4(),
                account_id=cad_rrsp.id,
                security_id=sec_xeqt.id,
                quantity=Decimal("800.00000000"),
                institution_price=Decimal("31.2500"),
                market_value=Decimal("25000.0000"),
                cost_basis=Decimal("20000.0000"),
            ),
            InvestmentTransaction(
                id=uuid.uuid4(),
                account_id=usd_brok.id,
                security_id=sec_vti.id,
                external_inv_tx_id="invtx-usd-div-1",
                date=today - timedelta(days=15),
                name="VTI Quarterly Dividend",
                inv_type=InvestmentTxType.CASH.value,
                inv_subtype="dividend",
                amount=Decimal("220.0000"),
                currency="USD",
            ),
            InvestmentTransaction(
                id=uuid.uuid4(),
                account_id=cad_rrsp.id,
                security_id=sec_xeqt.id,
                external_inv_tx_id="invtx-cad-div-1",
                date=today - timedelta(days=10),
                name="XEQT Quarterly Distribution",
                inv_type=InvestmentTxType.CASH.value,
                inv_subtype="dividend",
                amount=Decimal("145.5000"),
                currency="CAD",
            ),
        ]
    )
    await db_session.commit()

    # API: GET /api/v1/investments/portfolio?currency=CAD
    port_cad = await api_client.get("/api/v1/investments/portfolio", params={"currency": "CAD"})
    assert port_cad.status_code == 200, port_cad.text
    port_cad_data = port_cad.json()
    assert port_cad_data["currency"] == "CAD"
    assert port_cad_data["available_currencies"] == ["USD", "CAD"]
    assert port_cad_data["total_market_value"] == "25000.00"
    assert port_cad_data["trailing_12m_dividends"] == "145.50"
    assert [h["ticker_symbol"] for h in port_cad_data["holdings"]] == ["XEQT"]

    # API: GET /api/v1/investments/transactions?currency=CAD
    inv_tx_cad = await api_client.get("/api/v1/investments/transactions", params={"currency": "CAD"})
    assert inv_tx_cad.status_code == 200
    assert inv_tx_cad.json()["total"] == 1
    assert inv_tx_cad.json()["items"][0]["ticker_symbol"] == "XEQT"

    # Seed recurring CAD + USD charges for Muse companion verification
    cad_chk = await make_account(
        hh_a.id,
        name="TD Chequing",
        currency="CAD",
        current_balance=Decimal("6000.00"),
    )
    usd_chk = await make_account(
        hh_a.id,
        name="Chase Checking",
        currency="USD",
        current_balance=Decimal("9000.00"),
    )
    for days_ago in (10, 40):
        await make_transaction(
            cad_chk.id,
            posted_date=today - timedelta(days=days_ago),
            amount=Decimal("-65.0000"),
            merchant_name="Rogers Wireless",
            raw_description="ROGERS WIRELESS CANADA",
            auto_category_id=system_categories["Phone & Subscriptions"].id,
            cash_flow_type=CashFlowType.EXPENSE.value,
            currency="CAD",
        )
        await make_transaction(
            usd_chk.id,
            posted_date=today - timedelta(days=days_ago),
            amount=Decimal("-85.0000"),
            merchant_name="Verizon Wireless",
            raw_description="VERIZON WIRELESS US",
            auto_category_id=system_categories["Phone & Subscriptions"].id,
            cash_flow_type=CashFlowType.EXPENSE.value,
            currency="USD",
        )

    cad_ctx = PageContext(route="/", currency="CAD")
    sys_prompt = _build_system_instruction(cad_ctx)
    assert "CAD" in sys_prompt

    muse_accounts = await tool_get_accounts_and_net_worth(
        db_session, hh_a.id, page_context=cad_ctx
    )
    assert muse_accounts["currency"] == "CAD"
    assert all(a["currency"] == "CAD" for a in muse_accounts["accounts"])
    assert muse_accounts["net_worth"]["current_net_worth"] == "31000.00"

    muse_cf = await tool_get_cash_flow_summary(
        db_session,
        hh_a.id,
        start_date=(today - timedelta(days=20)).isoformat(),
        end_date=today.isoformat(),
        page_context=cad_ctx,
    )
    assert muse_cf["currency"] == "CAD"
    assert muse_cf["total_outflows"] == "65.00"

    muse_search = await tool_search_transactions(
        db_session, hh_a.id, search="Wireless", page_context=cad_ctx
    )
    assert muse_search["currency"] == "CAD"
    assert muse_search["total_returned"] == 2
    assert all(tx["currency"] == "CAD" for tx in muse_search["transactions"])

    muse_rec = await tool_detect_recurring_charges(
        db_session, hh_a.id, page_context=cad_ctx
    )
    assert muse_rec["currency"] == "CAD"
    assert [r["merchant"] for r in muse_rec["recurring_charges"]] == ["Rogers Wireless"]

    muse_inv = await tool_get_investment_portfolio(
        db_session, hh_a.id, page_context=cad_ctx
    )
    assert muse_inv["currency"] == "CAD"
    assert muse_inv["total_portfolio_value"] == "25000.00"
    assert [h["ticker"] for h in muse_inv["top_holdings"]] == ["XEQT"]
