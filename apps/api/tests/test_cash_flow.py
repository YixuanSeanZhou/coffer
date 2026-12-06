"""Unit tests for exact Decimal cash flow math, Sankey DAG invariants, and net worth carry-forward."""

from __future__ import annotations

from collections import deque
from datetime import date
from decimal import Decimal
from typing import Any, Callable

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.cash_flow import compute_cash_flow, compute_net_worth
from app.models.base import utcnow
from app.models.category import Category
from app.models.enums import AccountType, CashFlowType
from app.models.household import Household, User


def _assert_valid_sankey_dag(sankey: dict[str, list[dict[str, Any]]]) -> None:
    """Assert every Sankey link is strictly positive, valid, and forms a strict DAG."""
    nodes = sankey["nodes"]
    links = sankey["links"]
    n = len(nodes)
    assert n > 0
    assert len(links) > 0

    in_degree = [0] * n
    adj: list[list[int]] = [[] for _ in range(n)]

    for link in links:
        src = link["source"]
        tgt = link["target"]
        val = link["value"]
        assert isinstance(src, int) and 0 <= src < n
        assert isinstance(tgt, int) and 0 <= tgt < n
        assert src != tgt
        assert val > 0
        adj[src].append(tgt)
        in_degree[tgt] += 1

    # Kahn's algorithm topological sort: must visit every node (proves acyclicity)
    queue = deque(idx for idx in range(n) if in_degree[idx] == 0)
    visited = 0
    while queue:
        u = queue.popleft()
        visited += 1
        for v in adj[u]:
            in_degree[v] -= 1
            if in_degree[v] == 0:
                queue.append(v)

    assert visited == n, "Sankey graph contains a cycle!"


@pytest.mark.asyncio
async def test_cash_flow_exact_decimal_math_exclusions_and_sankey_conservation(
    db_session: AsyncSession,
    household_a: tuple[User, Household],
    system_categories: dict[str, Category],
    make_account: Callable[..., Any],
    make_transaction: Callable[..., Any],
) -> None:
    _, household = household_a

    # Liquid depository accounts: 12,000 + 6,000 = 18,000.00
    checking = await make_account(
        household.id,
        name="Checking",
        account_type=AccountType.DEPOSITORY.value,
        subtype="checking",
        current_balance=Decimal("12000.0000"),
    )
    savings = await make_account(
        household.id,
        name="Savings",
        account_type=AccountType.DEPOSITORY.value,
        subtype="savings",
        current_balance=Decimal("6000.0000"),
    )
    credit_card = await make_account(
        household.id,
        name="Credit Card",
        account_type=AccountType.CREDIT.value,
        subtype="credit card",
        current_balance=Decimal("1500.0000"),
    )
    # Hidden account must be excluded from liquid cash and cash flow
    hidden_acc = await make_account(
        household.id,
        name="Hidden Vault",
        account_type=AccountType.DEPOSITORY.value,
        current_balance=Decimal("50000.0000"),
        is_hidden=True,
    )

    # 30-day window: 2026-04-01 through 2026-04-30 (window_days == 30)
    # Inflows: 6000.00 + 500.00 = 6500.00
    await make_transaction(
        checking.id,
        posted_date=date(2026, 4, 1),
        amount=Decimal("6000.0000"),
        raw_description="ACME PAYROLL",
        auto_category_id=system_categories["Salary & Payroll"].id,
        cash_flow_type=CashFlowType.INCOME.value,
    )
    await make_transaction(
        savings.id,
        posted_date=date(2026, 4, 15),
        amount=Decimal("500.0000"),
        raw_description="SAVINGS INTEREST",
        auto_category_id=system_categories["Dividends & Interest"].id,
        cash_flow_type=CashFlowType.INCOME.value,
    )

    # Fixed expenses: 2000.00 + 150.00 = 2150.00
    await make_transaction(
        checking.id,
        posted_date=date(2026, 4, 2),
        amount=Decimal("-2000.0000"),
        raw_description="RENT",
        auto_category_id=system_categories["Housing & Rent"].id,
        cash_flow_type=CashFlowType.EXPENSE.value,
    )
    await make_transaction(
        checking.id,
        posted_date=date(2026, 4, 8),
        amount=Decimal("-150.0000"),
        raw_description="CON EDISON",
        auto_category_id=system_categories["Utilities & Internet"].id,
        cash_flow_type=CashFlowType.EXPENSE.value,
    )

    # Variable expenses: 600.00 + 250.00 = 850.00
    await make_transaction(
        credit_card.id,
        posted_date=date(2026, 4, 10),
        amount=Decimal("-600.0000"),
        raw_description="WHOLE FOODS",
        auto_category_id=system_categories["Groceries"].id,
        cash_flow_type=CashFlowType.EXPENSE.value,
    )
    await make_transaction(
        credit_card.id,
        posted_date=date(2026, 4, 18),
        amount=Decimal("-250.0000"),
        raw_description="OSTERIA DINING",
        auto_category_id=system_categories["Dining & Coffee"].id,
        cash_flow_type=CashFlowType.EXPENSE.value,
    )

    # Rows that MUST BE EXCLUDED from cash flow totals:
    # 1) Internal transfer legs (cash_flow_type == TRANSFER)
    await make_transaction(
        checking.id,
        posted_date=date(2026, 4, 12),
        amount=Decimal("-1000.0000"),
        raw_description="TRANSFER TO SAVINGS",
        auto_category_id=system_categories["Internal Transfer"].id,
        cash_flow_type=CashFlowType.TRANSFER.value,
    )
    await make_transaction(
        savings.id,
        posted_date=date(2026, 4, 13),
        amount=Decimal("1000.0000"),
        raw_description="TRANSFER FROM CHECKING",
        auto_category_id=system_categories["Internal Transfer"].id,
        cash_flow_type=CashFlowType.TRANSFER.value,
    )
    # 2) is_excluded=True row
    await make_transaction(
        credit_card.id,
        posted_date=date(2026, 4, 20),
        amount=Decimal("-999.9900"),
        raw_description="REIMBURSED WORK EXPENSE",
        auto_category_id=system_categories["Shopping & Retail"].id,
        cash_flow_type=CashFlowType.EXPENSE.value,
        is_excluded=True,
    )
    # 3) Soft-deleted row
    await make_transaction(
        credit_card.id,
        posted_date=date(2026, 4, 21),
        amount=Decimal("-777.7700"),
        raw_description="SOFT DELETED PENDING",
        auto_category_id=system_categories["Shopping & Retail"].id,
        cash_flow_type=CashFlowType.EXPENSE.value,
        deleted_at=utcnow(),
    )
    # 4) Transaction on hidden account
    await make_transaction(
        hidden_acc.id,
        posted_date=date(2026, 4, 22),
        amount=Decimal("-500.0000"),
        raw_description="HIDDEN ACCOUNT TX",
        auto_category_id=system_categories["Shopping & Retail"].id,
        cash_flow_type=CashFlowType.EXPENSE.value,
    )

    res = await compute_cash_flow(
        db=db_session,
        household_id=household.id,
        start_date=date(2026, 4, 1),
        end_date=date(2026, 4, 30),
        granularity="month",
    )

    # Exact Decimal accounting assertions
    assert res["total_inflows"] == "6500.00"
    assert res["total_outflows"] == "3000.00"
    assert res["fixed_expenses"] == "2150.00"
    assert res["variable_expenses"] == "850.00"
    assert res["net_cash_flow"] == "3500.00"
    assert res["savings_rate"] == round(float(Decimal("3500") / Decimal("6500") * 100), 2)
    assert res["monthly_burn_rate"] == "3000.00"
    assert res["liquid_cash"] == "18000.00"
    assert res["runway_months"] == 6.0

    # Sankey DAG & flow conservation assertions
    sankey = res["sankey"]
    _assert_valid_sankey_dag(sankey)

    node_idx_by_id = {node["id"]: idx for idx, node in enumerate(sankey["nodes"])}
    hub_idx = node_idx_by_id["hub_total_inflows"]
    fixed_idx = node_idx_by_id["grp_fixed"]
    var_idx = node_idx_by_id["grp_variable"]
    savings_idx = node_idx_by_id["grp_savings"]

    income_links_sum = sum(
        Decimal(str(link["value"]))
        for link in sankey["links"]
        if link["target"] == hub_idx
    )
    outflow_plus_savings_sum = sum(
        Decimal(str(link["value"]))
        for link in sankey["links"]
        if link["source"] == hub_idx
    )
    fixed_leaves_sum = sum(
        Decimal(str(link["value"]))
        for link in sankey["links"]
        if link["source"] == fixed_idx
    )
    variable_leaves_sum = sum(
        Decimal(str(link["value"]))
        for link in sankey["links"]
        if link["source"] == var_idx
    )
    savings_link_val = sum(
        Decimal(str(link["value"]))
        for link in sankey["links"]
        if link["source"] == hub_idx and link["target"] == savings_idx
    )

    total_inflows_dec = Decimal(res["total_inflows"])
    assert income_links_sum == total_inflows_dec
    assert outflow_plus_savings_sum == total_inflows_dec
    assert fixed_leaves_sum == Decimal(res["fixed_expenses"])
    assert variable_leaves_sum == Decimal(res["variable_expenses"])
    assert savings_link_val == Decimal(res["net_cash_flow"])


@pytest.mark.asyncio
async def test_sankey_deficit_period_conserves_flow_via_savings_draw(
    db_session: AsyncSession,
    household_a: tuple[User, Household],
    system_categories: dict[str, Category],
    make_account: Callable[..., Any],
    make_transaction: Callable[..., Any],
) -> None:
    _, household = household_a
    checking = await make_account(
        household.id,
        name="Checking",
        account_type=AccountType.DEPOSITORY.value,
        current_balance=Decimal("5000.0000"),
    )
    await make_transaction(
        checking.id,
        posted_date=date(2026, 4, 1),
        amount=Decimal("2000.0000"),
        raw_description="FREELANCE",
        auto_category_id=system_categories["Freelance & Consulting"].id,
        cash_flow_type=CashFlowType.INCOME.value,
    )
    await make_transaction(
        checking.id,
        posted_date=date(2026, 4, 5),
        amount=Decimal("-3200.0000"),
        raw_description="RENT",
        auto_category_id=system_categories["Housing & Rent"].id,
        cash_flow_type=CashFlowType.EXPENSE.value,
    )

    res = await compute_cash_flow(
        db=db_session,
        household_id=household.id,
        start_date=date(2026, 4, 1),
        end_date=date(2026, 4, 30),
    )
    assert res["net_cash_flow"] == "-1200.00"

    sankey = res["sankey"]
    _assert_valid_sankey_dag(sankey)
    node_idx_by_id = {node["id"]: idx for idx, node in enumerate(sankey["nodes"])}
    assert "inc_savings_draw" in node_idx_by_id
    assert "grp_savings" not in node_idx_by_id

    hub_idx = node_idx_by_id["hub_total_inflows"]
    in_sum = sum(
        Decimal(str(link["value"])) for link in sankey["links"] if link["target"] == hub_idx
    )
    out_sum = sum(
        Decimal(str(link["value"])) for link in sankey["links"] if link["source"] == hub_idx
    )
    assert in_sum == Decimal("3200.00")
    assert out_sum == Decimal("3200.00")


@pytest.mark.asyncio
async def test_compute_net_worth_and_carry_forward_historical_snapshots(
    db_session: AsyncSession,
    household_a: tuple[User, Household],
    make_account: Callable[..., Any],
    make_balance_snapshot: Callable[..., Any],
) -> None:
    _, household = household_a

    # Current live balances:
    # Assets = 10,000 + 50,000 = 60,000.00; Liabilities = 2,500 + 7,500 = 10,000.00; NW = 50,000.00
    checking = await make_account(
        household.id,
        name="Checking",
        account_type=AccountType.DEPOSITORY.value,
        current_balance=Decimal("10000.0000"),
    )
    brokerage = await make_account(
        household.id,
        name="Vanguard Brokerage",
        account_type=AccountType.INVESTMENT.value,
        subtype="brokerage",
        current_balance=Decimal("50000.0000"),
    )
    credit = await make_account(
        household.id,
        name="Credit Card",
        account_type=AccountType.CREDIT.value,
        subtype="credit card",
        current_balance=Decimal("2500.0000"),
    )
    loan = await make_account(
        household.id,
        name="Auto Loan",
        account_type=AccountType.LOAN.value,
        subtype="auto",
        current_balance=Decimal("7500.0000"),
    )
    # Hidden account must NOT count toward net worth or history
    hidden = await make_account(
        household.id,
        name="Hidden Account",
        account_type=AccountType.DEPOSITORY.value,
        current_balance=Decimal("99999.0000"),
        is_hidden=True,
    )

    # Pre-window baseline snapshots (< 2026-02-01) that must seed carry-forward state
    await make_balance_snapshot(checking.id, as_of_date=date(2026, 1, 15), current_balance=Decimal("8000.0000"))
    await make_balance_snapshot(brokerage.id, as_of_date=date(2026, 1, 15), current_balance=Decimal("45000.0000"))
    await make_balance_snapshot(credit.id, as_of_date=date(2026, 1, 15), current_balance=Decimal("3000.0000"))
    await make_balance_snapshot(loan.id, as_of_date=date(2026, 1, 15), current_balance=Decimal("8000.0000"))
    await make_balance_snapshot(hidden.id, as_of_date=date(2026, 2, 1), current_balance=Decimal("99999.0000"))

    # Staggered in-range snapshots:
    # 2026-02-01: only checking & credit snapshot -> brokerage (45k) & loan (8k) carry forward
    await make_balance_snapshot(checking.id, as_of_date=date(2026, 2, 1), current_balance=Decimal("9000.0000"))
    await make_balance_snapshot(credit.id, as_of_date=date(2026, 2, 1), current_balance=Decimal("2800.0000"))

    # 2026-02-15: only brokerage & loan snapshot -> checking (9k) & credit (2.8k) carry forward
    await make_balance_snapshot(brokerage.id, as_of_date=date(2026, 2, 15), current_balance=Decimal("48000.0000"))
    await make_balance_snapshot(loan.id, as_of_date=date(2026, 2, 15), current_balance=Decimal("7500.0000"))

    # 2026-03-01: all accounts updated
    await make_balance_snapshot(checking.id, as_of_date=date(2026, 3, 1), current_balance=Decimal("10000.0000"))
    await make_balance_snapshot(brokerage.id, as_of_date=date(2026, 3, 1), current_balance=Decimal("50000.0000"))
    await make_balance_snapshot(credit.id, as_of_date=date(2026, 3, 1), current_balance=Decimal("2500.0000"))
    await make_balance_snapshot(loan.id, as_of_date=date(2026, 3, 1), current_balance=Decimal("7500.0000"))

    nw = await compute_net_worth(
        db=db_session,
        household_id=household.id,
        start_date=date(2026, 2, 1),
        end_date=date(2026, 3, 1),
    )

    assert nw["total_assets"] == "60000.00"
    assert nw["total_liabilities"] == "10000.00"
    assert nw["current_net_worth"] == "50000.00"

    assert nw["history"] == [
        {
            "date": "2026-02-01",
            "assets": "54000.00",
            "liabilities": "10800.00",
            "net_worth": "43200.00",
        },
        {
            "date": "2026-02-15",
            "assets": "57000.00",
            "liabilities": "10300.00",
            "net_worth": "46700.00",
        },
        {
            "date": "2026-03-01",
            "assets": "60000.00",
            "liabilities": "10000.00",
            "net_worth": "50000.00",
        },
    ]

    # Change from first history point (43,200.00) to last (50,000.00) = +6,800.00
    assert nw["change_amount"] == "6800.00"
    assert nw["change_percent"] == round(float(Decimal("6800") / Decimal("43200") * 100), 2)


@pytest.mark.asyncio
async def test_compute_net_worth_carries_back_newly_linked_accounts_and_handles_utc_offset(
    db_session: AsyncSession,
    household_a: tuple[User, Household],
    make_account: Callable[..., Any],
    make_balance_snapshot: Callable[..., Any],
) -> None:
    """Newly linked 401(k) with 1 snapshot on UTC today must not cause a $0 cliff on earlier dates or vanish for EST browser end_date."""
    from datetime import timedelta
    from app.models.base import utcnow

    _, household = household_a
    server_today = utcnow().date()
    browser_yesterday = server_today - timedelta(days=1)

    checking = await make_account(
        household.id,
        name="Checking",
        account_type=AccountType.DEPOSITORY.value,
        current_balance=Decimal("20000.00"),
    )
    k401 = await make_account(
        household.id,
        name="BLOCK 401(K) PLAN",
        account_type=AccountType.INVESTMENT.value,
        subtype="401k",
        current_balance=Decimal("90000.00"),
    )

    # Checking has historical snapshots; 401(k) only has today's UTC snapshot
    await make_balance_snapshot(
        checking.id, as_of_date=server_today - timedelta(days=14), current_balance=Decimal("18000.00")
    )
    await make_balance_snapshot(
        checking.id, as_of_date=server_today - timedelta(days=7), current_balance=Decimal("19000.00")
    )
    await make_balance_snapshot(
        checking.id, as_of_date=server_today, current_balance=Decimal("20000.00")
    )
    await make_balance_snapshot(
        k401.id, as_of_date=server_today, current_balance=Decimal("90000.00")
    )

    # Browser west of UTC sends end_date = server_today - 1
    nw = await compute_net_worth(
        db=db_session,
        household_id=household.id,
        start_date=server_today - timedelta(days=30),
        end_date=browser_yesterday,
    )

    assert nw["current_net_worth"] == "110000.00"
    # First point carries back 401(k) baseline ($90k) + $18k checking = $108k (NOT $18k!)
    assert nw["history"][0]["net_worth"] == "108000.00"
    # Final point reconciles exactly with current_net_worth ($110k)
    assert nw["history"][-1]["net_worth"] == "110000.00"
    # Period change reflects real +$2k growth, not a fake +$92k cliff
    assert nw["change_amount"] == "2000.00"
