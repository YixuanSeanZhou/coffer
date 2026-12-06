"""Household cash flow, Sankey DAG builder, and historical net worth calculations.

All currency arithmetic uses exact `Decimal` with strict sign conventions:
- Transactions: `+` = inflow, `-` = outflow; `cash_flow_type == 'TRANSFER'` and `is_excluded` excluded.
- Accounts: `DEPOSITORY` + `INVESTMENT` = assets; `CREDIT` + `LOAN` = liabilities (stored positive).
"""

from __future__ import annotations

import uuid
from collections import defaultdict
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.account_classification import is_cd_account
from app.domain.currency import resolve_active_currency
from app.models.account import Account, AccountBalanceSnapshot
from app.models.base import utcnow
from app.models.category import Category
from app.models.enums import (
    AccountType,
    CashFlowType,
    CategoryGroupType,
    InvestmentTxType,
)
from app.models.institution import InstitutionConnection
from app.models.investment import InvestmentTransaction
from app.models.transaction import Transaction

_ZERO = Decimal("0.00")
_TWO_DP = Decimal("0.01")
_HUNDRED = Decimal("100")

_MAX_FIXED_SANKEY_LEAVES = 6
_MAX_VARIABLE_SANKEY_LEAVES = 8
_MAX_INVESTMENT_SANKEY_LEAVES = 6
_PASSIVE_INV_SUBTYPES = (
    "dividend",
    "interest",
    "qualified dividend",
    "non-qualified dividend",
    "long-term capital gain",
    "short-term capital gain",
)

_ASSET_ACCOUNT_TYPES = {AccountType.DEPOSITORY.value, AccountType.INVESTMENT.value}
_LIABILITY_ACCOUNT_TYPES = {AccountType.CREDIT.value, AccountType.LOAN.value}


def _fmt_money(value: Decimal) -> str:
    """Format Decimal to standard 2-decimal-place currency string."""
    quantized = value.quantize(_TWO_DP, rounding=ROUND_HALF_UP)
    if quantized == Decimal("-0.00"):
        quantized = _ZERO
    return f"{quantized:.2f}"


def _shift_months(d: date, delta_months: int) -> date:
    """Return the first day of the month shifted by `delta_months` from `d`."""
    total_months = d.year * 12 + (d.month - 1) + delta_months
    year = total_months // 12
    month = total_months % 12 + 1
    return date(year, month, 1)


def _period_key(d: date, granularity: str) -> str:
    if granularity == "week":
        iso = d.isocalendar()
        return f"{iso.year:04d}-W{iso.week:02d}"
    return f"{d.year:04d}-{d.month:02d}"


def _enumerate_periods(start: date, end: date, granularity: str) -> list[str]:
    """Return chronologically ordered period keys covering [start, end]."""
    periods: list[str] = []
    seen: set[str] = set()
    if granularity == "week":
        cur = start
        while cur <= end:
            key = _period_key(cur, "week")
            if key not in seen:
                seen.add(key)
                periods.append(key)
            cur += timedelta(days=7)
        end_key = _period_key(end, "week")
        if end_key not in seen:
            periods.append(end_key)
    else:
        cur = date(start.year, start.month, 1)
        end_month = date(end.year, end.month, 1)
        while cur <= end_month:
            periods.append(f"{cur.year:04d}-{cur.month:02d}")
            cur = _shift_months(cur, 1)
    return periods


def _is_investment_outflow(tx: Transaction, cat: Category | None) -> bool:
    """Return True when a negative banking transaction is a contribution to investments/savings."""
    if tx.amount >= 0:
        return False
    if tx.cash_flow_type == CashFlowType.INVESTMENT.value:
        return True
    if cat is not None and cat.group_type == CategoryGroupType.SAVINGS.value:
        return True
    return False


def _build_sankey(
    income_buckets: dict[str, tuple[str, str, Decimal]],
    fixed_buckets: list[tuple[str, str, str, Decimal]],
    variable_buckets: list[tuple[str, str, str, Decimal]],
    investment_buckets: list[tuple[str, str, str, Decimal]],
    total_inflows: Decimal,
    fixed_expenses: Decimal,
    variable_expenses: Decimal,
    investment_outflows: Decimal,
    net_cash_flow: Decimal,
) -> dict[str, list[dict[str, Any]]]:
    """Build a strictly acyclic, flow-conserving Sankey DAG.

    Layer 0: Income categories (+ Savings Draw if total allocations > inflows)
    Layer 1: Total Inflows hub
    Layer 2: Fixed Expenses, Variable Expenses, Investments, Net Savings (if positive)
    Layer 3: Top categories per group (with tail rolled into Other Fixed/Variable/Investments)
    """
    total_allocated = fixed_expenses + variable_expenses + investment_outflows
    if total_inflows <= 0 and total_allocated <= 0:
        return {"nodes": [], "links": []}

    unallocated_cash = total_inflows - total_allocated

    nodes: list[dict[str, Any]] = []
    links: list[dict[str, Any]] = []

    def add_node(node_id: str, name: str, group: str, color: str) -> int:
        idx = len(nodes)
        nodes.append({"id": node_id, "name": name, "group": group, "color": color})
        return idx

    def add_link(source: int, target: int, amount: Decimal) -> None:
        val = round(float(amount.quantize(_TWO_DP, rounding=ROUND_HALF_UP)), 2)
        if val > 0 and source != target:
            links.append({"source": source, "target": target, "value": val})

    # Layer 0: Income category nodes
    layer0_entries: list[tuple[int, Decimal]] = []
    sorted_incomes = sorted(
        income_buckets.items(),
        key=lambda kv: kv[1][2],
        reverse=True,
    )
    for key, (name, color, amount) in sorted_incomes:
        if amount > 0:
            idx = add_node(f"inc_{key}", name, "INCOME", color)
            layer0_entries.append((idx, amount))

    # If total allocations (spending + investments) exceed inflows, add a Savings Draw node to conserve flow at hub.
    if unallocated_cash < 0:
        deficit = abs(unallocated_cash)
        deficit_idx = add_node(
            "inc_savings_draw",
            "Savings Draw",
            "SAVINGS",
            "#f43f5e",
        )
        layer0_entries.append((deficit_idx, deficit))

    # Layer 1: Central hub node
    hub_idx = add_node("hub_total_inflows", "Total Inflows", "INCOME", "#059669")
    for src_idx, amount in layer0_entries:
        add_link(src_idx, hub_idx, amount)

    # Layer 2: Fixed Expenses, Variable Expenses, Investments, Net Savings
    fixed_hub_idx: int | None = None
    variable_hub_idx: int | None = None
    investment_hub_idx: int | None = None

    if fixed_expenses > 0:
        fixed_hub_idx = add_node("grp_fixed", "Fixed Expenses", "FIXED", "#4f46e5")
        add_link(hub_idx, fixed_hub_idx, fixed_expenses)

    if variable_expenses > 0:
        variable_hub_idx = add_node(
            "grp_variable",
            "Variable Expenses",
            "VARIABLE",
            "#f59e0b",
        )
        add_link(hub_idx, variable_hub_idx, variable_expenses)

    if investment_outflows > 0:
        investment_hub_idx = add_node(
            "grp_investments",
            "Investments",
            "INVESTMENT",
            "#8b5cf6",
        )
        add_link(hub_idx, investment_hub_idx, investment_outflows)

    if unallocated_cash > 0:
        savings_idx = add_node("grp_savings", "Net Savings", "SAVINGS", "#06b6d4")
        add_link(hub_idx, savings_idx, unallocated_cash)

    # Layer 3: Individual categories (cap top categories to keep diagram readable)
    def attach_expense_leaves(
        parent_idx: int | None,
        buckets: list[tuple[str, str, str, Decimal]],
        prefix: str,
        group_name: str,
        other_label: str,
        other_color: str,
        max_leaves: int,
    ) -> None:
        if parent_idx is None or not buckets:
            return
        top = buckets[:max_leaves]
        tail = buckets[max_leaves:]
        for key, name, color, amount in top:
            if amount > 0:
                leaf_idx = add_node(f"{prefix}_{key}", name, group_name, color)
                add_link(parent_idx, leaf_idx, amount)
        tail_total = sum((item[3] for item in tail), _ZERO)
        if tail_total > 0:
            other_idx = add_node(f"{prefix}_other", other_label, group_name, other_color)
            add_link(parent_idx, other_idx, tail_total)

    attach_expense_leaves(
        fixed_hub_idx,
        fixed_buckets,
        "exp_fixed",
        "FIXED",
        "Other Fixed",
        "#6366f1",
        max_leaves=_MAX_FIXED_SANKEY_LEAVES,
    )
    attach_expense_leaves(
        variable_hub_idx,
        variable_buckets,
        "exp_var",
        "VARIABLE",
        "Other Variable",
        "#fb923c",
        max_leaves=_MAX_VARIABLE_SANKEY_LEAVES,
    )
    attach_expense_leaves(
        investment_hub_idx,
        investment_buckets,
        "exp_inv",
        "INVESTMENT",
        "Other Investments",
        "#a855f7",
        max_leaves=_MAX_INVESTMENT_SANKEY_LEAVES,
    )

    return {"nodes": nodes, "links": links}


async def compute_cash_flow(
    db: AsyncSession,
    household_id: uuid.UUID,
    start_date: date,
    end_date: date,
    granularity: str = "month",
    currency: str | None = None,
) -> dict[str, Any]:
    """Compute exact household cash flow summary, category breakdown, trend, and Sankey DAG."""
    if granularity not in {"month", "week"}:
        granularity = "month"

    active_currency, available_currencies = await resolve_active_currency(
        db=db,
        household_id=household_id,
        requested_currency=currency,
    )

    # Load categories visible to this household for effective category resolution.
    cat_result = await db.execute(
        select(Category).where(
            or_(Category.household_id.is_(None), Category.household_id == household_id)
        )
    )
    cat_by_id: dict[uuid.UUID, Category] = {
        c.id: c for c in cat_result.scalars().all()
    }

    # Determine expanded date range for the trend series when the selected window <= 31 days.
    window_span = (end_date - start_date).days
    if window_span <= 31:
        if granularity == "month":
            trend_start = min(start_date, _shift_months(end_date, -5))
        else:
            trend_start = min(start_date, end_date - timedelta(weeks=5))
    else:
        trend_start = start_date

    # Query non-deleted, non-excluded, non-transfer transactions across non-hidden household accounts.
    tx_result = await db.execute(
        select(Transaction)
        .join(Account, Transaction.account_id == Account.id)
        .where(
            Account.household_id == household_id,
            Account.is_hidden.is_(False),
            func.upper(Account.currency) == active_currency,
            Transaction.deleted_at.is_(None),
            Transaction.is_excluded.is_(False),
            Transaction.cash_flow_type != CashFlowType.TRANSFER.value,
            Transaction.posted_date >= trend_start,
            Transaction.posted_date <= end_date,
        )
    )
    all_txs = list(tx_result.scalars().all())
    window_txs = [tx for tx in all_txs if start_date <= tx.posted_date <= end_date]

    # Query passive investment cash inflows (dividends/interest) across non-hidden household accounts.
    # Strictly exclude 401k/IRA contributions, deposits, withdrawals, BUY, SELL, TRANSFER, and FEE rows.
    inv_cash_result = await db.execute(
        select(InvestmentTransaction)
        .join(Account, InvestmentTransaction.account_id == Account.id)
        .where(
            Account.household_id == household_id,
            Account.is_hidden.is_(False),
            func.upper(Account.currency) == active_currency,
            InvestmentTransaction.inv_type == InvestmentTxType.CASH.value,
            InvestmentTransaction.amount > 0,
            InvestmentTransaction.date >= trend_start,
            InvestmentTransaction.date <= end_date,
        )
    )
    all_inv_cash_txs = [
        itx
        for itx in inv_cash_result.scalars().all()
        if itx.inv_subtype is None or itx.inv_subtype.lower() in _PASSIVE_INV_SUBTYPES
    ]
    window_inv_cash_txs = [
        itx for itx in all_inv_cash_txs if start_date <= itx.date <= end_date
    ]

    # Query non-hidden depository accounts for liquid cash / runway (excluding fixed-term CDs).
    dep_result = await db.execute(
        select(Account).where(
            Account.household_id == household_id,
            Account.is_hidden.is_(False),
            Account.type == AccountType.DEPOSITORY.value,
            func.upper(Account.currency) == active_currency,
        )
    )
    liquid_cash = sum(
        (acc.current_balance for acc in dep_result.scalars().all() if not is_cd_account(acc)),
        _ZERO,
    )

    total_inflows = _ZERO
    total_outflows = _ZERO
    fixed_expenses = _ZERO
    variable_expenses = _ZERO
    investment_outflows = _ZERO

    # Expense aggregation by effective category
    expense_agg: dict[uuid.UUID | None, dict[str, Any]] = {}
    # Investment/savings contribution aggregation (for Sankey Investments branch)
    investment_agg: dict[str, tuple[str, str, Decimal]] = {}
    # Income aggregation by effective category (for Sankey Layer 0)
    income_agg: dict[str, tuple[str, str, Decimal]] = {}

    for tx in window_txs:
        eff_cat_id = tx.user_category_id or tx.auto_category_id
        cat = cat_by_id.get(eff_cat_id) if eff_cat_id else None

        if tx.amount > 0:
            total_inflows += tx.amount
            inc_key = str(cat.id) if cat else "other_income"
            inc_name = cat.name if cat else "Other Income"
            inc_color = (cat.color if cat and cat.color else "#10b981")
            prev = income_agg.get(inc_key)
            income_agg[inc_key] = (
                inc_name,
                inc_color,
                (prev[2] if prev else _ZERO) + tx.amount,
            )
        elif tx.amount < 0:
            abs_amt = abs(tx.amount)
            if _is_investment_outflow(tx, cat):
                investment_outflows += abs_amt
                inv_key = str(cat.id) if cat else "brokerage_contribution"
                inv_name = cat.name if cat else "Brokerage Contribution"
                inv_color = (cat.color if cat and cat.color else "#8b5cf6")
                prev_inv = investment_agg.get(inv_key)
                investment_agg[inv_key] = (
                    inv_name,
                    inv_color,
                    (prev_inv[2] if prev_inv else _ZERO) + abs_amt,
                )
                continue

            total_outflows += abs_amt
            group_type = (
                cat.group_type
                if cat and cat.group_type == CategoryGroupType.FIXED.value
                else (cat.group_type if cat else CategoryGroupType.VARIABLE.value)
            )
            if group_type == CategoryGroupType.FIXED.value:
                fixed_expenses += abs_amt
            else:
                variable_expenses += abs_amt

            bucket_key = cat.id if cat else None
            bucket = expense_agg.get(bucket_key)
            if bucket is None:
                expense_agg[bucket_key] = {
                    "category_id": str(cat.id) if cat else None,
                    "name": cat.name if cat else "Uncategorized",
                    "group_type": group_type,
                    "color": (cat.color if cat and cat.color else "#64748b"),
                    "amount": abs_amt,
                    "tx_count": 1,
                }
            else:
                bucket["amount"] += abs_amt
                bucket["tx_count"] += 1

    # Credit passive investment cash inflows under "Dividends & Interest" (INCOME)
    if window_inv_cash_txs:
        div_cat = next(
            (c for c in cat_by_id.values() if c.name == "Dividends & Interest"),
            None,
        )
        div_inc_key = str(div_cat.id) if div_cat else "dividends_and_interest"
        div_inc_name = div_cat.name if div_cat else "Dividends & Interest"
        div_inc_color = (div_cat.color if div_cat and div_cat.color else "#10b981")

        for itx in window_inv_cash_txs:
            total_inflows += itx.amount
            prev = income_agg.get(div_inc_key)
            income_agg[div_inc_key] = (
                div_inc_name,
                div_inc_color,
                (prev[2] if prev else _ZERO) + itx.amount,
            )

    net_cash_flow = total_inflows - total_outflows
    savings_rate = (
        round(float((net_cash_flow / total_inflows) * _HUNDRED), 2)
        if total_inflows > 0
        else 0.0
    )

    window_days = max((end_date - start_date).days + 1, 1)
    monthly_burn_rate = (total_outflows * Decimal("30")) / Decimal(window_days)
    runway_months = (
        round(float(liquid_cash / monthly_burn_rate), 2)
        if monthly_burn_rate > 0
        else None
    )

    # Sort expense categories descending by Decimal amount
    sorted_expenses = sorted(
        expense_agg.values(),
        key=lambda item: item["amount"],
        reverse=True,
    )
    by_category: list[dict[str, Any]] = []
    fixed_sankey_buckets: list[tuple[str, str, str, Decimal]] = []
    variable_sankey_buckets: list[tuple[str, str, str, Decimal]] = []

    for item in sorted_expenses:
        amt: Decimal = item["amount"]
        pct = (
            round(float((amt / total_outflows) * _HUNDRED), 2)
            if total_outflows > 0
            else 0.0
        )
        by_category.append(
            {
                "category_id": item["category_id"],
                "name": item["name"],
                "group_type": item["group_type"],
                "color": item["color"],
                "amount": _fmt_money(amt),
                "percent": pct,
                "tx_count": item["tx_count"],
            }
        )
        key = item["category_id"] or "uncategorized"
        entry = (key, item["name"], item["color"], amt)
        if item["group_type"] == CategoryGroupType.FIXED.value:
            fixed_sankey_buckets.append(entry)
        else:
            variable_sankey_buckets.append(entry)

    investment_sankey_buckets: list[tuple[str, str, str, Decimal]] = sorted(
        [(k, name, color, amt) for k, (name, color, amt) in investment_agg.items()],
        key=lambda item: item[3],
        reverse=True,
    )

    # Build period trend across [trend_start, end_date]
    period_totals: dict[str, list[Decimal]] = defaultdict(lambda: [_ZERO, _ZERO])
    for tx in all_txs:
        key = _period_key(tx.posted_date, granularity)
        eff_cat_id = tx.user_category_id or tx.auto_category_id
        cat = cat_by_id.get(eff_cat_id) if eff_cat_id else None
        if tx.amount > 0:
            period_totals[key][0] += tx.amount
        elif tx.amount < 0 and not _is_investment_outflow(tx, cat):
            period_totals[key][1] += abs(tx.amount)
    for itx in all_inv_cash_txs:
        key = _period_key(itx.date, granularity)
        period_totals[key][0] += itx.amount

    trend: list[dict[str, Any]] = []
    for period in _enumerate_periods(trend_start, end_date, granularity):
        p_inflows, p_outflows = period_totals.get(period, [_ZERO, _ZERO])
        p_net = p_inflows - p_outflows
        p_sr = (
            round(float((p_net / p_inflows) * _HUNDRED), 2)
            if p_inflows > 0
            else 0.0
        )
        trend.append(
            {
                "period": period,
                "inflows": _fmt_money(p_inflows),
                "outflows": _fmt_money(p_outflows),
                "net": _fmt_money(p_net),
                "savings_rate": p_sr,
            }
        )

    sankey = _build_sankey(
        income_buckets=income_agg,
        fixed_buckets=fixed_sankey_buckets,
        variable_buckets=variable_sankey_buckets,
        investment_buckets=investment_sankey_buckets,
        total_inflows=total_inflows,
        fixed_expenses=fixed_expenses,
        variable_expenses=variable_expenses,
        investment_outflows=investment_outflows,
        net_cash_flow=net_cash_flow,
    )

    return {
        "currency": active_currency,
        "available_currencies": available_currencies,
        "start_date": start_date.isoformat(),
        "end_date": end_date.isoformat(),
        "total_inflows": _fmt_money(total_inflows),
        "total_outflows": _fmt_money(total_outflows),
        "fixed_expenses": _fmt_money(fixed_expenses),
        "variable_expenses": _fmt_money(variable_expenses),
        "investment_outflows": _fmt_money(investment_outflows),
        "net_cash_flow": _fmt_money(net_cash_flow),
        "savings_rate": savings_rate,
        "monthly_burn_rate": _fmt_money(monthly_burn_rate),
        "liquid_cash": _fmt_money(liquid_cash),
        "runway_months": runway_months,
        "by_category": by_category,
        "trend": trend,
        "sankey": sankey,
    }


async def compute_net_worth(
    db: AsyncSession,
    household_id: uuid.UUID,
    start_date: date,
    end_date: date,
    currency: str | None = None,
) -> dict[str, Any]:
    """Compute current net worth and carry-forward historical net worth curve."""
    active_currency, available_currencies = await resolve_active_currency(
        db=db,
        household_id=household_id,
        requested_currency=currency,
    )

    acc_result = await db.execute(
        select(Account).where(
            Account.household_id == household_id,
            Account.is_hidden.is_(False),
            func.upper(Account.currency) == active_currency,
        )
    )
    accounts = list(acc_result.scalars().all())
    acc_by_id: dict[uuid.UUID, Account] = {a.id: a for a in accounts}

    total_assets = sum(
        (a.current_balance for a in accounts if a.type in _ASSET_ACCOUNT_TYPES),
        _ZERO,
    )
    total_liabilities = sum(
        (a.current_balance for a in accounts if a.type in _LIABILITY_ACCOUNT_TYPES),
        _ZERO,
    )
    current_net_worth = total_assets - total_liabilities

    history: list[dict[str, Any]] = []
    server_today = utcnow().date()
    # Treat end_date within 1 day of server UTC date as "viewing up to today"
    # so users west of UTC (e.g. EST late evening) never lose today's UTC snapshot.
    is_current_window = end_date >= (server_today - timedelta(days=1))
    effective_snap_end = max(end_date, server_today) if is_current_window else end_date

    if acc_by_id:
        snap_result = await db.execute(
            select(AccountBalanceSnapshot)
            .where(
                AccountBalanceSnapshot.account_id.in_(acc_by_id.keys()),
                AccountBalanceSnapshot.as_of_date <= effective_snap_end,
            )
            .order_by(AccountBalanceSnapshot.as_of_date.asc())
        )
        snapshots = list(snap_result.scalars().all())

        # Seed carry-forward state:
        # 1. Latest snapshot strictly before start_date if present.
        # 2. Otherwise carry-back each account's earliest known snapshot (or current_balance)
        #    so newly linked investment/401(k) accounts without backfilled history don't appear
        #    as $0 on earlier dates and cause an artificial vertical cliff.
        latest_pre_window: dict[uuid.UUID, Decimal] = {}
        earliest_in_range: dict[uuid.UUID, Decimal] = {}
        in_range_by_date: dict[date, dict[uuid.UUID, Decimal]] = defaultdict(dict)

        for snap in snapshots:
            if snap.as_of_date < start_date:
                latest_pre_window[snap.account_id] = snap.current_balance
            else:
                if snap.account_id not in earliest_in_range:
                    earliest_in_range[snap.account_id] = snap.current_balance
                display_date = (
                    min(snap.as_of_date, end_date)
                    if is_current_window and snap.as_of_date > end_date
                    else snap.as_of_date
                )
                in_range_by_date[display_date][snap.account_id] = snap.current_balance

        running_balances: dict[uuid.UUID, Decimal] = {}
        for acc_id, acc in acc_by_id.items():
            if acc_id in latest_pre_window:
                running_balances[acc_id] = latest_pre_window[acc_id]
            elif acc_id in earliest_in_range:
                running_balances[acc_id] = earliest_in_range[acc_id]
            else:
                running_balances[acc_id] = acc.current_balance

        def _append_point(point_date: date) -> None:
            assets_d = _ZERO
            liabilities_d = _ZERO
            for acc_id, bal in running_balances.items():
                acc = acc_by_id.get(acc_id)
                if acc is None:
                    continue
                if acc.type in _ASSET_ACCOUNT_TYPES:
                    assets_d += bal
                elif acc.type in _LIABILITY_ACCOUNT_TYPES:
                    liabilities_d += bal
            history.append(
                {
                    "date": point_date.isoformat(),
                    "assets": _fmt_money(assets_d),
                    "liabilities": _fmt_money(liabilities_d),
                    "net_worth": _fmt_money(assets_d - liabilities_d),
                }
            )

        # Anchor the left edge of the selected window on start_date when pre-window history exists
        if latest_pre_window and start_date not in in_range_by_date:
            _append_point(start_date)

        for snap_date in sorted(in_range_by_date.keys()):
            running_balances.update(in_range_by_date[snap_date])
            _append_point(snap_date)

        # Ensure the rightmost point aligns with live current_net_worth when viewing up to today.
        if is_current_window:
            live_point = {
                "date": end_date.isoformat(),
                "assets": _fmt_money(total_assets),
                "liabilities": _fmt_money(total_liabilities),
                "net_worth": _fmt_money(current_net_worth),
            }
            if history and history[-1]["date"] == live_point["date"]:
                history[-1] = live_point
            else:
                history.append(live_point)
        elif not history:
            # Fallback point when accounts exist but no snapshots fell inside [start_date, end_date].
            point_date = min(end_date, server_today)
            history.append(
                {
                    "date": point_date.isoformat(),
                    "assets": _fmt_money(total_assets),
                    "liabilities": _fmt_money(total_liabilities),
                    "net_worth": _fmt_money(current_net_worth),
                }
            )

    if len(history) >= 2:
        first_nw = Decimal(history[0]["net_worth"])
        last_nw = Decimal(history[-1]["net_worth"])
        change_amount = last_nw - first_nw
        change_percent = (
            round(float((change_amount / abs(first_nw)) * _HUNDRED), 2)
            if first_nw != 0
            else 0.0
        )
    else:
        change_amount = _ZERO
        change_percent = 0.0

    return {
        "currency": active_currency,
        "available_currencies": available_currencies,
        "current_net_worth": _fmt_money(current_net_worth),
        "total_assets": _fmt_money(total_assets),
        "total_liabilities": _fmt_money(total_liabilities),
        "change_amount": _fmt_money(change_amount),
        "change_percent": change_percent,
        "history": history,
    }


async def compute_sankey_node_transactions(
    db: AsyncSession,
    household_id: uuid.UUID,
    node_id: str,
    start_date: date,
    end_date: date,
    currency: str | None = None,
) -> dict[str, Any]:
    """Return exact contributing transactions (or derived summary) for any Sankey node."""
    normalized_node_id = node_id.strip()
    if not normalized_node_id:
        raise ValueError("node_id is required")

    active_currency, _ = await resolve_active_currency(
        db=db,
        household_id=household_id,
        requested_currency=currency,
    )

    # Load categories visible to this household
    cat_result = await db.execute(
        select(Category).where(
            or_(Category.household_id.is_(None), Category.household_id == household_id)
        )
    )
    cat_by_id: dict[uuid.UUID, Category] = {
        c.id: c for c in cat_result.scalars().all()
    }
    div_cat = next(
        (c for c in cat_by_id.values() if c.name == "Dividends & Interest"),
        None,
    )
    div_inc_key = str(div_cat.id) if div_cat else "dividends_and_interest"
    div_inc_name = div_cat.name if div_cat else "Dividends & Interest"
    div_inc_color = (div_cat.color if div_cat and div_cat.color else "#10b981")

    # Query banking transactions with account + institution metadata
    tx_rows = (
        await db.execute(
            select(Transaction, Account, InstitutionConnection.institution_name)
            .join(Account, Transaction.account_id == Account.id)
            .outerjoin(
                InstitutionConnection,
                Account.connection_id == InstitutionConnection.id,
            )
            .where(
                Account.household_id == household_id,
                Account.is_hidden.is_(False),
                func.upper(Account.currency) == active_currency,
                Transaction.deleted_at.is_(None),
                Transaction.is_excluded.is_(False),
                Transaction.cash_flow_type != CashFlowType.TRANSFER.value,
                Transaction.posted_date >= start_date,
                Transaction.posted_date <= end_date,
            )
        )
    ).all()

    # Query passive investment cash inflows with account + institution metadata
    inv_rows_raw = (
        await db.execute(
            select(
                InvestmentTransaction, Account, InstitutionConnection.institution_name
            )
            .join(Account, InvestmentTransaction.account_id == Account.id)
            .outerjoin(
                InstitutionConnection,
                Account.connection_id == InstitutionConnection.id,
            )
            .where(
                Account.household_id == household_id,
                Account.is_hidden.is_(False),
                func.upper(Account.currency) == active_currency,
                InvestmentTransaction.inv_type == InvestmentTxType.CASH.value,
                InvestmentTransaction.amount > 0,
                InvestmentTransaction.date >= start_date,
                InvestmentTransaction.date <= end_date,
            )
        )
    ).all()
    inv_rows = [
        row
        for row in inv_rows_raw
        if row[0].inv_subtype is None
        or row[0].inv_subtype.lower() in _PASSIVE_INV_SUBTYPES
    ]

    # Mirror exact compute_cash_flow aggregations so totals and tail buckets reconcile to the cent
    total_inflows = _ZERO
    total_outflows = _ZERO
    fixed_expenses = _ZERO
    variable_expenses = _ZERO
    investment_outflows = _ZERO

    income_meta: dict[str, tuple[str, str]] = {}
    expense_totals: dict[tuple[str, str], tuple[str, str, Decimal]] = {}
    investment_totals: dict[str, tuple[str, str, Decimal]] = {}
    # Store classified banking entries: (tx, acc, inst_name, cat, group_key, cat_key)
    classified_inflows: list[
        tuple[Transaction, Account, str | None, Category | None, str]
    ] = []
    classified_expenses: list[
        tuple[Transaction, Account, str | None, Category | None, str, str]
    ] = []
    classified_investments: list[
        tuple[Transaction, Account, str | None, Category | None, str]
    ] = []

    for tx, acc, inst_name in tx_rows:
        eff_cat_id = tx.user_category_id or tx.auto_category_id
        cat = cat_by_id.get(eff_cat_id) if eff_cat_id else None

        if tx.amount > 0:
            total_inflows += tx.amount
            inc_key = str(cat.id) if cat else "other_income"
            inc_name = cat.name if cat else "Other Income"
            inc_color = (cat.color if cat and cat.color else "#10b981")
            income_meta[inc_key] = (inc_name, inc_color)
            classified_inflows.append((tx, acc, inst_name, cat, inc_key))
        elif tx.amount < 0:
            abs_amt = abs(tx.amount)
            if _is_investment_outflow(tx, cat):
                investment_outflows += abs_amt
                inv_key = str(cat.id) if cat else "brokerage_contribution"
                inv_name = cat.name if cat else "Brokerage Contribution"
                inv_color = (cat.color if cat and cat.color else "#8b5cf6")
                prev_inv = investment_totals.get(inv_key)
                investment_totals[inv_key] = (
                    inv_name,
                    inv_color,
                    (prev_inv[2] if prev_inv else _ZERO) + abs_amt,
                )
                classified_investments.append((tx, acc, inst_name, cat, inv_key))
                continue

            total_outflows += abs_amt
            group_type = (
                CategoryGroupType.FIXED.value
                if cat and cat.group_type == CategoryGroupType.FIXED.value
                else CategoryGroupType.VARIABLE.value
            )
            if group_type == CategoryGroupType.FIXED.value:
                fixed_expenses += abs_amt
            else:
                variable_expenses += abs_amt

            cat_key = str(cat.id) if cat else "uncategorized"
            cat_name = cat.name if cat else "Uncategorized"
            cat_color = (cat.color if cat and cat.color else "#64748b")
            prev = expense_totals.get((group_type, cat_key))
            expense_totals[(group_type, cat_key)] = (
                cat_name,
                cat_color,
                (prev[2] if prev else _ZERO) + abs_amt,
            )
            classified_expenses.append(
                (tx, acc, inst_name, cat, group_type, cat_key)
            )

    for itx, _acc, _inst_name in inv_rows:
        total_inflows += itx.amount
        income_meta.setdefault(div_inc_key, (div_inc_name, div_inc_color))

    unallocated_cash = total_inflows - total_outflows - investment_outflows

    # Compute exact tail sets matching _build_sankey
    fixed_sorted = sorted(
        [
            (cat_key, name, color, amt)
            for (grp, cat_key), (name, color, amt) in expense_totals.items()
            if grp == CategoryGroupType.FIXED.value
        ],
        key=lambda item: item[3],
        reverse=True,
    )
    variable_sorted = sorted(
        [
            (cat_key, name, color, amt)
            for (grp, cat_key), (name, color, amt) in expense_totals.items()
            if grp == CategoryGroupType.VARIABLE.value
        ],
        key=lambda item: item[3],
        reverse=True,
    )
    investment_sorted = sorted(
        [(k, name, color, amt) for k, (name, color, amt) in investment_totals.items()],
        key=lambda item: item[3],
        reverse=True,
    )
    fixed_tail_keys = {item[0] for item in fixed_sorted[_MAX_FIXED_SANKEY_LEAVES:]}
    variable_tail_keys = {
        item[0] for item in variable_sorted[_MAX_VARIABLE_SANKEY_LEAVES:]
    }
    investment_tail_keys = {
        item[0] for item in investment_sorted[_MAX_INVESTMENT_SANKEY_LEAVES:]
    }

    def _serialize_banking(
        tx: Transaction,
        acc: Account,
        inst_name: str | None,
        cat: Category | None,
    ) -> dict[str, Any]:
        return {
            "id": str(tx.id),
            "source": "BANKING",
            "editable": True,
            "account_id": str(acc.id),
            "account_name": acc.name,
            "institution_name": inst_name,
            "posted_date": tx.posted_date.isoformat(),
            "merchant_name": tx.merchant_name,
            "raw_description": tx.raw_description,
            "amount": _fmt_money(tx.amount),
            "currency": (tx.currency or acc.currency or active_currency).upper(),
            "is_pending": tx.is_pending,
            "effective_category_id": str(cat.id) if cat else None,
            "effective_category_name": cat.name if cat else "Uncategorized",
            "effective_category_group": cat.group_type if cat else None,
            "effective_category_color": (
                cat.color if cat and cat.color else "#64748b"
            ),
            "category_source": tx.category_source or "PLAID",
            "cash_flow_type": tx.cash_flow_type,
            "is_excluded": tx.is_excluded,
        }

    def _serialize_investment(
        itx: InvestmentTransaction,
        acc: Account,
        inst_name: str | None,
    ) -> dict[str, Any]:
        subtype_label = (
            itx.inv_subtype.replace("_", " ").title()
            if itx.inv_subtype
            else "Investment Cash"
        )
        return {
            "id": str(itx.id),
            "source": "INVESTMENT",
            "editable": False,
            "account_id": str(acc.id),
            "account_name": acc.name,
            "institution_name": inst_name,
            "posted_date": itx.date.isoformat(),
            "merchant_name": itx.name or subtype_label,
            "raw_description": f"{subtype_label} · {itx.name}",
            "amount": _fmt_money(itx.amount),
            "currency": (itx.currency or acc.currency or active_currency).upper(),
            "is_pending": False,
            "effective_category_id": str(div_cat.id) if div_cat else None,
            "effective_category_name": div_inc_name,
            "effective_category_group": CategoryGroupType.INCOME.value,
            "effective_category_color": div_inc_color,
            "category_source": "PLAID",
            "cash_flow_type": CashFlowType.INCOME.value,
            "is_excluded": False,
        }

    def _lookup_cat_by_key(key: str, default_name: str, default_color: str) -> tuple[str, str, str | None]:
        try:
            parsed = uuid.UUID(key)
        except ValueError:
            return default_name, default_color, None
        c = cat_by_id.get(parsed)
        if c is not None:
            return c.name, (c.color or default_color), str(c.id)
        return default_name, default_color, None

    items: list[dict[str, Any]] = []
    node_name = normalized_node_id
    node_group = "VARIABLE"
    node_color = "#64748b"
    total_amount = _ZERO
    is_derived = False
    derived_summary: dict[str, str] | None = None
    filter_category_id: str | None = None
    filter_cash_flow_type: str | None = None

    if normalized_node_id in {"grp_savings", "inc_savings_draw"}:
        is_derived = True
        node_group = "SAVINGS"
        if normalized_node_id == "grp_savings":
            node_name = "Net Savings"
            node_color = "#06b6d4"
            total_amount = max(unallocated_cash, _ZERO)
        else:
            node_name = "Savings Draw"
            node_color = "#f43f5e"
            total_amount = abs(unallocated_cash) if unallocated_cash < 0 else _ZERO
        derived_summary = {
            "total_inflows": _fmt_money(total_inflows),
            "total_outflows": _fmt_money(total_outflows),
            "fixed_expenses": _fmt_money(fixed_expenses),
            "variable_expenses": _fmt_money(variable_expenses),
            "investment_outflows": _fmt_money(investment_outflows),
            "net_cash_flow": _fmt_money(unallocated_cash),
        }
    elif normalized_node_id == "hub_total_inflows":
        node_name = "Total Inflows"
        node_group = "INCOME"
        node_color = "#059669"
        filter_cash_flow_type = CashFlowType.INCOME.value
        for tx, acc, inst_name, cat, _inc_key in classified_inflows:
            items.append(_serialize_banking(tx, acc, inst_name, cat))
            total_amount += tx.amount
        for itx, acc, inst_name in inv_rows:
            items.append(_serialize_investment(itx, acc, inst_name))
            total_amount += itx.amount
    elif normalized_node_id.startswith("inc_"):
        inc_key = normalized_node_id[len("inc_") :]
        node_group = "INCOME"
        filter_cash_flow_type = CashFlowType.INCOME.value
        if inc_key in income_meta:
            node_name, node_color = income_meta[inc_key]
            _, _, filter_category_id = _lookup_cat_by_key(
                inc_key, node_name, node_color
            )
        else:
            node_name, node_color, filter_category_id = _lookup_cat_by_key(
                inc_key,
                "Dividends & Interest" if inc_key == "dividends_and_interest" else "Other Income",
                "#10b981",
            )
        for tx, acc, inst_name, cat, row_key in classified_inflows:
            if row_key == inc_key:
                items.append(_serialize_banking(tx, acc, inst_name, cat))
                total_amount += tx.amount
        if inc_key == div_inc_key:
            for itx, acc, inst_name in inv_rows:
                items.append(_serialize_investment(itx, acc, inst_name))
                total_amount += itx.amount
    elif normalized_node_id == "grp_fixed":
        node_name = "Fixed Expenses"
        node_group = "FIXED"
        node_color = "#4f46e5"
        filter_cash_flow_type = CashFlowType.EXPENSE.value
        for tx, acc, inst_name, cat, grp, _ck in classified_expenses:
            if grp == CategoryGroupType.FIXED.value:
                items.append(_serialize_banking(tx, acc, inst_name, cat))
                total_amount += abs(tx.amount)
    elif normalized_node_id == "grp_variable":
        node_name = "Variable Expenses"
        node_group = "VARIABLE"
        node_color = "#f59e0b"
        filter_cash_flow_type = CashFlowType.EXPENSE.value
        for tx, acc, inst_name, cat, grp, _ck in classified_expenses:
            if grp == CategoryGroupType.VARIABLE.value:
                items.append(_serialize_banking(tx, acc, inst_name, cat))
                total_amount += abs(tx.amount)
    elif normalized_node_id == "exp_fixed_other":
        node_name = "Other Fixed"
        node_group = "FIXED"
        node_color = "#6366f1"
        filter_cash_flow_type = CashFlowType.EXPENSE.value
        for tx, acc, inst_name, cat, grp, ck in classified_expenses:
            if grp == CategoryGroupType.FIXED.value and ck in fixed_tail_keys:
                items.append(_serialize_banking(tx, acc, inst_name, cat))
                total_amount += abs(tx.amount)
    elif normalized_node_id == "exp_var_other":
        node_name = "Other Variable"
        node_group = "VARIABLE"
        node_color = "#fb923c"
        filter_cash_flow_type = CashFlowType.EXPENSE.value
        for tx, acc, inst_name, cat, grp, ck in classified_expenses:
            if grp == CategoryGroupType.VARIABLE.value and ck in variable_tail_keys:
                items.append(_serialize_banking(tx, acc, inst_name, cat))
                total_amount += abs(tx.amount)
    elif normalized_node_id.startswith("exp_fixed_"):
        cat_key = normalized_node_id[len("exp_fixed_") :]
        node_group = "FIXED"
        filter_cash_flow_type = CashFlowType.EXPENSE.value
        meta = expense_totals.get((CategoryGroupType.FIXED.value, cat_key))
        if meta is not None:
            node_name, node_color, _ = meta
            _, _, filter_category_id = _lookup_cat_by_key(
                cat_key, node_name, node_color
            )
        else:
            node_name, node_color, filter_category_id = _lookup_cat_by_key(
                cat_key, "Uncategorized", "#6366f1"
            )
        for tx, acc, inst_name, cat, grp, ck in classified_expenses:
            if grp == CategoryGroupType.FIXED.value and ck == cat_key:
                items.append(_serialize_banking(tx, acc, inst_name, cat))
                total_amount += abs(tx.amount)
    elif normalized_node_id == "grp_investments":
        node_name = "Investments"
        node_group = "INVESTMENT"
        node_color = "#8b5cf6"
        filter_cash_flow_type = CashFlowType.INVESTMENT.value
        for tx, acc, inst_name, cat, _ik in classified_investments:
            items.append(_serialize_banking(tx, acc, inst_name, cat))
            total_amount += abs(tx.amount)
    elif normalized_node_id == "exp_inv_other":
        node_name = "Other Investments"
        node_group = "INVESTMENT"
        node_color = "#a855f7"
        filter_cash_flow_type = CashFlowType.INVESTMENT.value
        for tx, acc, inst_name, cat, ik in classified_investments:
            if ik in investment_tail_keys:
                items.append(_serialize_banking(tx, acc, inst_name, cat))
                total_amount += abs(tx.amount)
    elif normalized_node_id.startswith("exp_inv_"):
        cat_key = normalized_node_id[len("exp_inv_") :]
        node_group = "INVESTMENT"
        filter_cash_flow_type = CashFlowType.INVESTMENT.value
        meta = investment_totals.get(cat_key)
        if meta is not None:
            node_name, node_color, _ = meta
            _, _, filter_category_id = _lookup_cat_by_key(
                cat_key, node_name, node_color
            )
        else:
            node_name, node_color, filter_category_id = _lookup_cat_by_key(
                cat_key, "Brokerage Contribution", "#8b5cf6"
            )
        for tx, acc, inst_name, cat, ik in classified_investments:
            if ik == cat_key:
                items.append(_serialize_banking(tx, acc, inst_name, cat))
                total_amount += abs(tx.amount)
    elif normalized_node_id.startswith("exp_var_"):
        cat_key = normalized_node_id[len("exp_var_") :]
        node_group = "VARIABLE"
        filter_cash_flow_type = CashFlowType.EXPENSE.value
        meta = expense_totals.get((CategoryGroupType.VARIABLE.value, cat_key))
        if meta is not None:
            node_name, node_color, _ = meta
            _, _, filter_category_id = _lookup_cat_by_key(
                cat_key, node_name, node_color
            )
        else:
            node_name, node_color, filter_category_id = _lookup_cat_by_key(
                cat_key, "Uncategorized", "#fb923c"
            )
        for tx, acc, inst_name, cat, grp, ck in classified_expenses:
            if grp == CategoryGroupType.VARIABLE.value and ck == cat_key:
                items.append(_serialize_banking(tx, acc, inst_name, cat))
                total_amount += abs(tx.amount)
    else:
        raise ValueError(f"Unknown Sankey node_id: {normalized_node_id}")

    # Sort newest first, breaking ties by largest absolute amount
    items.sort(
        key=lambda row: (row["posted_date"], abs(Decimal(row["amount"]))),
        reverse=True,
    )

    percent_of_inflows = (
        round(float((total_amount / total_inflows) * _HUNDRED), 2)
        if total_inflows > 0
        else None
    )

    return {
        "node_id": normalized_node_id,
        "node_name": node_name,
        "node_group": node_group,
        "node_color": node_color,
        "currency": active_currency,
        "start_date": start_date.isoformat(),
        "end_date": end_date.isoformat(),
        "total_amount": _fmt_money(total_amount),
        "percent_of_inflows": percent_of_inflows,
        "tx_count": len(items),
        "is_derived": is_derived,
        "derived_summary": derived_summary,
        "filter_category_id": filter_category_id,
        "filter_cash_flow_type": filter_cash_flow_type,
        "items": items,
    }
