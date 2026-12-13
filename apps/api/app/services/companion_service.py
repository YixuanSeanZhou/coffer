"""Coffer AI Financial Companion powered by Google Gemini API with native function calling.

Security & domain guarantees:
- Strict tenant isolation: `household_id` is ALWAYS injected server-side from `AuthContext`,
  never accepted from LLM tool arguments.
- Privacy: All transaction merchant names, raw descriptions, and user notes are scrubbed with
  `scrub_pii()` before ever being returned to Gemini in `functionResponse` payloads.
- Precision: All currency math uses `Decimal` via `compute_cash_flow`, `compute_net_worth`, and
  exact Decimal aggregation for recurring charge detection.
- Resilience: Automatic model 404 fallback chain (`[configured, gemini-2.5-flash-lite, gemini-2.5-flash]`),
  graceful 429 rate-limit handling, and live-data-grounded local fallback when no Gemini API key is set.
"""

from __future__ import annotations

import logging
import re
import uuid
from collections import defaultdict
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

import httpx
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.domain.cash_flow import compute_cash_flow, compute_net_worth
from app.domain.categorizer import scrub_pii
from app.domain.csv_importer import BANK_CSV_PRESETS, resolve_csv_preset_by_name
from app.domain.currency import (
    normalize_currency,
    resolve_active_currency,
    resolve_investment_currency,
)
from app.models.account import Account
from app.models.category import Category
from app.models.enums import AccountType, CashFlowType, ConnectionStatus
from app.models.institution import InstitutionConnection
from app.models.investment import Holding, InvestmentTransaction, Security
from app.models.transaction import Transaction
from app.schemas.assistant import (
    AssistantChatResponse,
    AssistantStatusResponse,
    ChatMessage,
    CompanionAction,
    PageContext,
)

logger = logging.getLogger(__name__)

GEMINI_API_BASE_URL = "https://generativelanguage.googleapis.com/v1beta/models"
FALLBACK_GEMINI_MODELS: tuple[str, ...] = ("gemini-2.5-flash-lite", "gemini-2.5-flash")
MAX_TOOL_ROUNDS = 4

FREE_TIER_PRIVACY_NOTICE = (
    "Coffer scrubs SSNs, emails, phone numbers, card/account numbers, and ACH personal names "
    "before sending transaction text to Google Gemini. Note: Google AI Studio's free tier may use "
    "prompts to improve Google products; use a billed Gemini API key for zero-data-retention terms."
)

_ZERO = Decimal("0.00")
_TWO_DP = Decimal("0.01")

_RECURRING_CATEGORIES = frozenset(
    {
        "Phone & Subscriptions",
        "Cloud, Dev & AI Tools",
        "Utilities & Internet",
        "Housing & Rent",
    }
)

_NORM_STRIP_RE = re.compile(r"(#\d+|\*+\d+|\b\d{3,}\b|[^a-z0-9\s&'.-])", re.IGNORECASE)
_WHITESPACE_RE = re.compile(r"\s+")


def _fmt_money(value: Decimal) -> str:
    quantized = value.quantize(_TWO_DP, rounding=ROUND_HALF_UP)
    if quantized == Decimal("-0.00"):
        quantized = _ZERO
    return f"{quantized:.2f}"


def _parse_iso_date(value: Any) -> date | None:
    if isinstance(value, date):
        return value
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        return date.fromisoformat(value.strip()[:10])
    except ValueError:
        return None


def _normalize_merchant_key(text: str) -> str:
    scrubbed = scrub_pii(text or "")
    cleaned = _NORM_STRIP_RE.sub(" ", scrubbed.lower())
    cleaned = _WHITESPACE_RE.sub(" ", cleaned).strip()
    return cleaned or "unknown merchant"


async def get_assistant_status(
    db: AsyncSession | None = None,
    household_id: uuid.UUID | None = None,
) -> AssistantStatusResponse:
    """Return Gemini companion configuration status and privacy notice (DB BYOK with .env fallback)."""
    if db is not None and household_id is not None:
        from app.services.integration_config_service import resolve_gemini_config_for_household

        api_key, model, _, _ = await resolve_gemini_config_for_household(db, household_id)
    else:
        api_key = settings.effective_gemini_api_key
        model = settings.gemini_model.strip() or "gemini-3.5-flash-lite"

    return AssistantStatusResponse(
        configured=bool(api_key),
        provider="gemini",
        model=model,
        free_tier_privacy_notice=FREE_TIER_PRIVACY_NOTICE,
    )


def _build_model_fallback_chain(preferred_model: str | None = None) -> list[str]:
    """Build deduplicated Gemini model fallback chain starting from configured model."""
    chain: list[str] = []
    first = (preferred_model or settings.gemini_model or "").strip()
    for candidate in (first, *FALLBACK_GEMINI_MODELS):
        if candidate and candidate not in chain:
            chain.append(candidate)
    return chain


# ---------------------------------------------------------------------------
# Strictly Household-Scoped Read Tools (household_id injected ONLY by server)
# ---------------------------------------------------------------------------


async def tool_get_onboarding_status(
    db: AsyncSession,
    household_id: uuid.UUID,
) -> dict[str, Any]:
    """Inspect connected institutions, account/transaction counts, uncategorized items, and next step."""
    conn_result = await db.execute(
        select(InstitutionConnection)
        .where(InstitutionConnection.household_id == household_id)
        .order_by(InstitutionConnection.created_at.desc())
    )
    connections = list(conn_result.scalars().all())

    conn_summaries = [
        {
            "institution_name": conn.institution_name,
            "status": conn.status,
            "last_successful_sync": (
                conn.last_successful_sync.isoformat()
                if conn.last_successful_sync
                else None
            ),
            "error_code": conn.error_code,
            "initial_update_complete": conn.initial_update_complete,
            "historical_update_complete": conn.historical_update_complete,
        }
        for conn in connections
    ]

    account_count = int(
        (
            await db.execute(
                select(func.count(Account.id)).where(
                    Account.household_id == household_id,
                    Account.is_hidden.is_(False),
                )
            )
        ).scalar_one()
        or 0
    )

    active_tx_count = int(
        (
            await db.execute(
                select(func.count(Transaction.id))
                .select_from(Transaction)
                .join(Account, Transaction.account_id == Account.id)
                .where(
                    Account.household_id == household_id,
                    Transaction.deleted_at.is_(None),
                )
            )
        ).scalar_one()
        or 0
    )

    uncat_cat_ids = list(
        (
            await db.execute(
                select(Category.id).where(
                    Category.name == "Uncategorized",
                    or_(
                        Category.household_id.is_(None),
                        Category.household_id == household_id,
                    ),
                )
            )
        ).scalars().all()
    )

    uncat_condition = (
        or_(
            Transaction.auto_category_id.is_(None),
            Transaction.auto_category_id.in_(uncat_cat_ids),
        )
        if uncat_cat_ids
        else Transaction.auto_category_id.is_(None)
    )
    uncategorized_count = int(
        (
            await db.execute(
                select(func.count(Transaction.id))
                .select_from(Transaction)
                .join(Account, Transaction.account_id == Account.id)
                .where(
                    Account.household_id == household_id,
                    Transaction.deleted_at.is_(None),
                    Transaction.is_excluded.is_(False),
                    Transaction.user_category_id.is_(None),
                    uncat_condition,
                )
            )
        ).scalar_one()
        or 0
    )

    active_conns = [
        c
        for c in connections
        if c.status != ConnectionStatus.DISCONNECTED.value
    ]
    reauth_conns = [
        c
        for c in connections
        if c.status == ConnectionStatus.REQUIRES_REAUTH.value
    ]
    pending_conns = [
        c
        for c in connections
        if c.status == ConnectionStatus.PENDING_INITIAL_SYNC.value
    ]

    if not active_conns:
        recommended_next_step = (
            "Connect your first checking, savings, or credit card institution via Plaid Link "
            "to unlock live balances, Cash Flow Sankey, and Net Worth tracking."
        )
    elif reauth_conns:
        names = ", ".join(c.institution_name for c in reauth_conns)
        recommended_next_step = (
            f"Reconnect {names} via Plaid Link to restore automatic balance and transaction syncing."
        )
    elif pending_conns:
        recommended_next_step = (
            "Your initial historical backfill is in progress — watch real-time SSE progress until sync completes."
        )
    elif uncategorized_count > 0:
        recommended_next_step = (
            f"Run auto-categorization & transfer matching or review your {uncategorized_count} "
            "uncategorized transaction(s) on the Transactions page for sharper cash flow insights."
        )
    elif len(active_conns) == 1:
        recommended_next_step = (
            "Your first institution is synced! Consider linking additional credit cards or "
            "investment accounts for a complete household Net Worth view."
        )
    else:
        recommended_next_step = (
            "Everything is connected, synced, and categorized. Explore your Cash Flow Sankey, "
            "monthly savings rate trend, or ask about recurring charges."
        )

    return {
        "connections": conn_summaries,
        "active_connection_count": len(active_conns),
        "needs_reauth_count": len(reauth_conns),
        "account_count": account_count,
        "active_transaction_count": active_tx_count,
        "uncategorized_count": uncategorized_count,
        "recommended_next_step": recommended_next_step,
    }


async def tool_get_accounts_and_net_worth(
    db: AsyncSession,
    household_id: uuid.UUID,
    *,
    start_date: str | None = None,
    end_date: str | None = None,
    currency: str | None = None,
    page_context: PageContext | None = None,
) -> dict[str, Any]:
    """Return active household accounts with balances and compute_net_worth() summary."""
    eff_end = (
        _parse_iso_date(end_date)
        or (page_context.end_date if page_context and page_context.end_date else None)
        or date.today()
    )
    eff_start = (
        _parse_iso_date(start_date)
        or (
            page_context.start_date
            if page_context and page_context.start_date
            else None
        )
        or (eff_end - timedelta(days=180))
    )
    if eff_start > eff_end:
        eff_start, eff_end = eff_end, eff_start

    requested_currency = normalize_currency(currency) or (
        normalize_currency(page_context.currency) if page_context else None
    )
    active_currency, available_currencies = await resolve_active_currency(
        db=db,
        household_id=household_id,
        requested_currency=requested_currency,
    )

    stmt = (
        select(Account, InstitutionConnection.institution_name)
        .outerjoin(
            InstitutionConnection,
            Account.connection_id == InstitutionConnection.id,
        )
        .where(
            Account.household_id == household_id,
            Account.is_hidden.is_(False),
            func.upper(Account.currency) == active_currency,
        )
        .order_by(Account.type.asc(), Account.name.asc())
    )
    rows = (await db.execute(stmt)).all()

    accounts_list = [
        {
            "name": scrub_pii(acc.name),
            "type": acc.type,
            "subtype": acc.subtype,
            "balance": _fmt_money(acc.current_balance),
            "credit_limit": (
                _fmt_money(acc.credit_limit) if acc.credit_limit is not None else None
            ),
            "institution": inst_name or "Manual",
            "currency": acc.currency,
        }
        for acc, inst_name in rows
    ]

    nw = await compute_net_worth(
        db=db,
        household_id=household_id,
        start_date=eff_start,
        end_date=eff_end,
        currency=active_currency,
    )
    history = nw.get("history", [])
    if len(history) > 30:
        history = [history[0], *history[-29:]]
        nw = {**nw, "history": history}

    return {
        "currency": active_currency,
        "available_currencies": available_currencies,
        "accounts": accounts_list,
        "account_count": len(accounts_list),
        "net_worth": nw,
    }


async def tool_get_cash_flow_summary(
    db: AsyncSession,
    household_id: uuid.UUID,
    *,
    start_date: str | None = None,
    end_date: str | None = None,
    currency: str | None = None,
    page_context: PageContext | None = None,
) -> dict[str, Any]:
    """Return compute_cash_flow() summary, top 8 categories, trend, and key Sankey flows."""
    eff_end = (
        _parse_iso_date(end_date)
        or (page_context.end_date if page_context and page_context.end_date else None)
        or date.today()
    )
    eff_start = (
        _parse_iso_date(start_date)
        or (
            page_context.start_date
            if page_context and page_context.start_date
            else None
        )
        or (eff_end - timedelta(days=29))
    )
    if eff_start > eff_end:
        eff_start, eff_end = eff_end, eff_start

    requested_currency = normalize_currency(currency) or (
        normalize_currency(page_context.currency) if page_context else None
    )

    cf = await compute_cash_flow(
        db=db,
        household_id=household_id,
        start_date=eff_start,
        end_date=eff_end,
        granularity="month",
        currency=requested_currency,
    )

    sankey_raw = cf.get("sankey") or {}
    nodes = sankey_raw.get("nodes") or []
    links = sankey_raw.get("links") or []
    sankey_flows: list[dict[str, Any]] = []
    for link in links:
        src_idx = link.get("source")
        tgt_idx = link.get("target")
        val = link.get("value")
        if (
            isinstance(src_idx, int)
            and isinstance(tgt_idx, int)
            and 0 <= src_idx < len(nodes)
            and 0 <= tgt_idx < len(nodes)
        ):
            sankey_flows.append(
                {
                    "from": nodes[src_idx]["name"],
                    "to": nodes[tgt_idx]["name"],
                    "amount": f"{float(val):.2f}",
                }
            )

    return {
        "currency": cf["currency"],
        "available_currencies": cf["available_currencies"],
        "start_date": cf["start_date"],
        "end_date": cf["end_date"],
        "total_inflows": cf["total_inflows"],
        "total_outflows": cf["total_outflows"],
        "fixed_expenses": cf["fixed_expenses"],
        "variable_expenses": cf["variable_expenses"],
        "net_cash_flow": cf["net_cash_flow"],
        "savings_rate": cf["savings_rate"],
        "monthly_burn_rate": cf["monthly_burn_rate"],
        "liquid_cash": cf["liquid_cash"],
        "runway_months": cf["runway_months"],
        "top_categories": cf["by_category"][:8],
        "trend": cf["trend"],
        "sankey_flows": sankey_flows,
    }


async def tool_search_transactions(
    db: AsyncSession,
    household_id: uuid.UUID,
    *,
    search: str | None = None,
    category_name: str | None = None,
    cash_flow_type: str | None = None,
    start_date: str | None = None,
    end_date: str | None = None,
    currency: str | None = None,
    limit: int = 15,
    page_context: PageContext | None = None,
) -> dict[str, Any]:
    """Search non-deleted household transactions and scrub all PII before returning to Gemini."""
    clamped_limit = max(1, min(int(limit or 15), 30))

    effective_currency = normalize_currency(currency) or (
        normalize_currency(page_context.currency) if page_context else None
    )

    cat_result = await db.execute(
        select(Category).where(
            or_(Category.household_id.is_(None), Category.household_id == household_id)
        )
    )
    categories = list(cat_result.scalars().all())
    cat_by_id: dict[uuid.UUID, Category] = {c.id: c for c in categories}

    filters: list[Any] = [
        Account.household_id == household_id,
        Transaction.deleted_at.is_(None),
    ]
    if effective_currency is not None:
        filters.append(func.upper(Transaction.currency) == effective_currency)

    parsed_start = _parse_iso_date(start_date)
    parsed_end = _parse_iso_date(end_date)
    if parsed_start and parsed_end and parsed_start > parsed_end:
        parsed_start, parsed_end = parsed_end, parsed_start
    if parsed_start is not None:
        filters.append(Transaction.posted_date >= parsed_start)
    if parsed_end is not None:
        filters.append(Transaction.posted_date <= parsed_end)

    if cash_flow_type and str(cash_flow_type).strip():
        filters.append(
            Transaction.cash_flow_type == str(cash_flow_type).strip().upper()
        )

    if category_name and str(category_name).strip():
        needle = str(category_name).strip().lower()
        matching_cat_ids = [c.id for c in categories if needle in c.name.lower()]
        if not matching_cat_ids:
            return {"transactions": [], "total_returned": 0}
        filters.append(
            func.coalesce(
                Transaction.user_category_id, Transaction.auto_category_id
            ).in_(matching_cat_ids)
        )

    if search and str(search).strip():
        pattern = f"%{str(search).strip()}%"
        filters.append(
            or_(
                Transaction.merchant_name.ilike(pattern),
                Transaction.raw_description.ilike(pattern),
                Transaction.notes.ilike(pattern),
            )
        )

    stmt = (
        select(Transaction, Account.name)
        .join(Account, Transaction.account_id == Account.id)
        .where(*filters)
        .order_by(
            Transaction.posted_date.desc(),
            Transaction.created_at.desc(),
            Transaction.id.desc(),
        )
        .limit(clamped_limit)
    )
    rows = (await db.execute(stmt)).all()

    items: list[dict[str, Any]] = []
    for tx, acc_name in rows:
        eff_cat_id = tx.user_category_id or tx.auto_category_id
        eff_cat = cat_by_id.get(eff_cat_id) if eff_cat_id else None

        scrubbed_merchant = scrub_pii(tx.merchant_name or tx.raw_description or "")
        scrubbed_description = scrub_pii(tx.raw_description or "")
        scrubbed_notes = scrub_pii(tx.notes) if tx.notes else None

        entry: dict[str, Any] = {
            "posted_date": tx.posted_date.isoformat(),
            "account_name": scrub_pii(acc_name),
            "merchant": scrubbed_merchant,
            "description": scrubbed_description,
            "amount": _fmt_money(tx.amount),
            "currency": tx.currency,
            "category": eff_cat.name if eff_cat else "Uncategorized",
            "cash_flow_type": tx.cash_flow_type,
            "is_pending": tx.is_pending,
        }
        if scrubbed_notes:
            entry["notes"] = scrubbed_notes
        items.append(entry)

    result_payload: dict[str, Any] = {
        "transactions": items,
        "total_returned": len(items),
    }
    if effective_currency is not None:
        result_payload["currency"] = effective_currency
    return result_payload


async def tool_detect_recurring_charges(
    db: AsyncSession,
    household_id: uuid.UUID,
    *,
    currency: str | None = None,
    page_context: PageContext | None = None,
) -> dict[str, Any]:
    """Detect recurring bills and subscriptions over the trailing 90 days of household expenses."""
    today = date.today()
    cutoff = today - timedelta(days=90)

    requested_currency = normalize_currency(currency) or (
        normalize_currency(page_context.currency) if page_context else None
    )
    active_currency, available_currencies = await resolve_active_currency(
        db=db,
        household_id=household_id,
        requested_currency=requested_currency,
    )

    cat_result = await db.execute(
        select(Category).where(
            or_(Category.household_id.is_(None), Category.household_id == household_id)
        )
    )
    cat_by_id: dict[uuid.UUID, Category] = {c.id: c for c in cat_result.scalars().all()}

    stmt = (
        select(Transaction)
        .join(Account, Transaction.account_id == Account.id)
        .where(
            Account.household_id == household_id,
            Account.is_hidden.is_(False),
            func.upper(Account.currency) == active_currency,
            Transaction.deleted_at.is_(None),
            Transaction.is_excluded.is_(False),
            Transaction.cash_flow_type == CashFlowType.EXPENSE.value,
            Transaction.amount < 0,
            Transaction.posted_date >= cutoff,
        )
        .order_by(Transaction.posted_date.asc())
    )
    txs = list((await db.execute(stmt)).scalars().all())

    grouped: dict[str, list[tuple[Transaction, str]]] = defaultdict(list)
    for tx in txs:
        eff_cat_id = tx.user_category_id or tx.auto_category_id
        cat_name = cat_by_id[eff_cat_id].name if eff_cat_id in cat_by_id else "Uncategorized"
        raw_label = tx.merchant_name or tx.raw_description or ""
        key = _normalize_merchant_key(raw_label)
        grouped[key].append((tx, cat_name))

    recurring_items: list[tuple[Decimal, dict[str, Any]]] = []
    for _key, entries in grouped.items():
        amounts = [abs(tx.amount) for tx, _ in entries]
        count = len(entries)
        avg_amount = sum(amounts, _ZERO) / Decimal(count)
        category_name = entries[-1][1]

        in_recurring_category = category_name in _RECURRING_CATEGORIES
        amounts_similar = False
        if count >= 2 and avg_amount > 0:
            max_dev = max(abs(a - avg_amount) for a in amounts)
            amounts_similar = (max_dev <= avg_amount * Decimal("0.25")) or (
                max_dev <= Decimal("10.00")
            )

        if not ((count >= 2 and amounts_similar) or in_recurring_category):
            continue

        dates = sorted(tx.posted_date for tx, _ in entries)
        if count >= 2:
            gaps = [
                (dates[i] - dates[i - 1]).days
                for i in range(1, len(dates))
                if (dates[i] - dates[i - 1]).days > 0
            ]
            avg_gap = (sum(gaps) / len(gaps)) if gaps else 30.0
            if avg_gap <= 10:
                cadence, per_year = "weekly", 52
            elif avg_gap <= 20:
                cadence, per_year = "biweekly", 26
            elif avg_gap <= 45:
                cadence, per_year = "monthly", 12
            elif avg_gap <= 75:
                cadence, per_year = "bimonthly", 6
            else:
                cadence, per_year = "quarterly", 4
        else:
            cadence, per_year = "monthly", 12

        estimated_annual = avg_amount * Decimal(per_year)
        display_merchant = scrub_pii(
            entries[-1][0].merchant_name or entries[-1][0].raw_description or "Unknown"
        )

        recurring_items.append(
            (
                estimated_annual,
                {
                    "merchant": display_merchant,
                    "category": category_name,
                    "occurrences_90d": count,
                    "average_amount": _fmt_money(avg_amount),
                    "cadence": cadence,
                    "estimated_annual_cost": _fmt_money(estimated_annual),
                    "last_charged_date": dates[-1].isoformat(),
                },
            )
        )

    recurring_items.sort(key=lambda pair: pair[0], reverse=True)
    top_items = recurring_items[:20]
    total_annual = sum((pair[0] for pair in top_items), _ZERO)
    total_monthly = total_annual / Decimal("12")

    return {
        "currency": active_currency,
        "available_currencies": available_currencies,
        "window_days": 90,
        "recurring_charges": [item for _, item in top_items],
        "count": len(top_items),
        "total_estimated_monthly_cost": _fmt_money(total_monthly),
        "total_estimated_annual_cost": _fmt_money(total_annual),
    }


def tool_get_csv_export_guide(
    institution_name: str,
) -> dict[str, Any]:
    """Return exact click-by-click CSV export instructions and preset metadata for a bank."""
    preset = resolve_csv_preset_by_name(institution_name)
    return {
        "preset_id": preset["id"],
        "institution_name": preset["name"],
        "account_type": preset["account_type"],
        "default_invert_signs": bool(preset["default_invert_signs"]),
        "export_steps": list(preset["export_steps"]),
        "tips": preset["notes"],
        "sample_headers": list(preset["sample_headers"]),
        "available_presets": list(BANK_CSV_PRESETS.keys()),
    }


async def tool_get_investment_portfolio(
    db: AsyncSession,
    household_id: uuid.UUID,
    *,
    currency: str | None = None,
    page_context: PageContext | None = None,
) -> dict[str, Any]:
    """Query household investment accounts, holdings, asset allocation, and trailing 12M dividends/interest."""
    requested_currency = normalize_currency(currency) or (
        normalize_currency(page_context.currency) if page_context else None
    )
    active_currency, available_currencies = await resolve_investment_currency(
        db=db,
        household_id=household_id,
        requested_currency=requested_currency,
    )

    inv_acc_stmt = (
        select(Account, InstitutionConnection.institution_name)
        .outerjoin(
            InstitutionConnection,
            Account.connection_id == InstitutionConnection.id,
        )
        .where(
            Account.household_id == household_id,
            Account.is_hidden.is_(False),
            Account.type == AccountType.INVESTMENT.value,
            func.upper(Account.currency) == active_currency,
        )
        .order_by(Account.current_balance.desc(), Account.name.asc())
    )
    inv_acc_rows = (await db.execute(inv_acc_stmt)).all()

    holdings_stmt = (
        select(Holding, Security, Account)
        .join(Security, Holding.security_id == Security.id)
        .join(Account, Holding.account_id == Account.id)
        .where(
            Account.household_id == household_id,
            Account.is_hidden.is_(False),
            func.upper(Account.currency) == active_currency,
        )
        .order_by(Holding.market_value.desc())
    )
    holding_rows = (await db.execute(holdings_stmt)).all()

    total_holdings_value = _ZERO
    total_cost_basis = _ZERO
    total_cost_basis_mv = _ZERO
    holdings_with_cost_basis = 0
    per_account_holdings_val: dict[uuid.UUID, Decimal] = defaultdict(lambda: _ZERO)
    per_account_holdings_cnt: dict[uuid.UUID, int] = defaultdict(int)
    asset_class_totals: dict[str, Decimal] = defaultdict(lambda: _ZERO)
    asset_class_counts: dict[str, int] = defaultdict(int)

    for holding, security, account in holding_rows:
        mv = holding.market_value or _ZERO
        total_holdings_value += mv
        per_account_holdings_val[account.id] += mv
        per_account_holdings_cnt[account.id] += 1
        ac = security.asset_class or "EQUITY"
        asset_class_totals[ac] += mv
        asset_class_counts[ac] += 1
        if holding.cost_basis is not None:
            holdings_with_cost_basis += 1
            total_cost_basis += holding.cost_basis
            total_cost_basis_mv += mv

    total_inv_account_balance = sum(
        (acc.current_balance for acc, _ in inv_acc_rows),
        _ZERO,
    )
    total_portfolio_value = (
        total_holdings_value if holding_rows else total_inv_account_balance
    )
    denom = total_portfolio_value if total_portfolio_value > 0 else Decimal("1")

    investment_accounts = [
        {
            "name": scrub_pii(acc.name),
            "subtype": acc.subtype,
            "institution": inst_name or "Manual",
            "current_balance": _fmt_money(acc.current_balance),
            "holdings_value": _fmt_money(per_account_holdings_val[acc.id]),
            "holdings_count": per_account_holdings_cnt[acc.id],
            "currency": acc.currency,
        }
        for acc, inst_name in inv_acc_rows
    ]

    asset_class_breakdown = [
        {
            "asset_class": ac,
            "market_value": _fmt_money(val),
            "allocation_pct": _fmt_money((val / denom) * Decimal("100"))
            if total_portfolio_value > 0
            else "0.00",
            "holding_count": asset_class_counts[ac],
        }
        for ac, val in sorted(
            asset_class_totals.items(),
            key=lambda item: item[1],
            reverse=True,
        )
    ]

    top_holdings: list[dict[str, Any]] = []
    for holding, security, account in holding_rows[:20]:
        mv = holding.market_value or _ZERO
        alloc_pct = (
            _fmt_money((mv / denom) * Decimal("100"))
            if total_portfolio_value > 0
            else "0.00"
        )
        if holding.cost_basis is not None:
            cb_str: str | None = _fmt_money(holding.cost_basis)
            gain = mv - holding.cost_basis
            gain_str: str | None = _fmt_money(gain)
            gain_pct_str: str | None = (
                _fmt_money((gain / holding.cost_basis) * Decimal("100"))
                if holding.cost_basis > 0
                else None
            )
        else:
            cb_str = None
            gain_str = None
            gain_pct_str = None

        qty_norm = holding.quantity.normalize()
        qty_str = format(qty_norm, "f")

        top_holdings.append(
            {
                "ticker": security.ticker_symbol,
                "name": scrub_pii(security.name),
                "asset_class": security.asset_class,
                "account_name": scrub_pii(account.name),
                "account_subtype": account.subtype,
                "quantity": qty_str,
                "institution_price": _fmt_money(holding.institution_price),
                "market_value": _fmt_money(mv),
                "allocation_pct": alloc_pct,
                "cost_basis": cb_str,
                "unrealized_gain_loss": gain_str,
                "unrealized_gain_loss_pct": gain_pct_str,
            }
        )

    # Trailing 12M dividends & interest from InvestmentTransaction
    cutoff_12m = date.today() - timedelta(days=365)
    inv_tx_stmt = (
        select(InvestmentTransaction, Account.name, Security.ticker_symbol)
        .join(Account, InvestmentTransaction.account_id == Account.id)
        .outerjoin(Security, InvestmentTransaction.security_id == Security.id)
        .where(
            Account.household_id == household_id,
            Account.is_hidden.is_(False),
            func.upper(Account.currency) == active_currency,
            InvestmentTransaction.date >= cutoff_12m,
        )
        .order_by(InvestmentTransaction.date.desc())
    )
    inv_tx_rows = (await db.execute(inv_tx_stmt)).all()

    total_dividends_12m = _ZERO
    total_interest_12m = _ZERO
    income_events: list[dict[str, Any]] = []

    for inv_tx, acc_name, ticker in inv_tx_rows:
        inv_type_upper = (inv_tx.inv_type or "").upper()
        inv_sub_lower = (inv_tx.inv_subtype or "").lower()
        name_lower = (inv_tx.name or "").lower()

        is_dividend = "dividend" in inv_sub_lower or "dividend" in name_lower
        is_interest = "interest" in inv_sub_lower or "interest" in name_lower
        is_cash_income = inv_type_upper == "CASH" and (
            is_dividend
            or is_interest
            or "capital gain" in inv_sub_lower
            or "distribution" in inv_sub_lower
        )

        if not (is_dividend or is_interest or is_cash_income):
            continue
        if inv_tx.amount <= 0:
            continue

        if is_interest and not is_dividend:
            total_interest_12m += inv_tx.amount
            event_kind = "interest"
        else:
            total_dividends_12m += inv_tx.amount
            event_kind = "dividend"

        if len(income_events) < 10:
            income_events.append(
                {
                    "date": inv_tx.date.isoformat(),
                    "account_name": scrub_pii(acc_name),
                    "ticker": ticker,
                    "name": scrub_pii(inv_tx.name),
                    "kind": event_kind,
                    "amount": _fmt_money(inv_tx.amount),
                }
            )

    total_income_12m = total_dividends_12m + total_interest_12m
    total_unrealized = (
        total_cost_basis_mv - total_cost_basis if holdings_with_cost_basis > 0 else None
    )

    return {
        "currency": active_currency,
        "available_currencies": available_currencies,
        "total_portfolio_value": _fmt_money(total_portfolio_value),
        "total_investment_account_balance": _fmt_money(total_inv_account_balance),
        "total_cost_basis": (
            _fmt_money(total_cost_basis) if holdings_with_cost_basis > 0 else None
        ),
        "total_unrealized_gain_loss": (
            _fmt_money(total_unrealized) if total_unrealized is not None else None
        ),
        "holdings_with_cost_basis_count": holdings_with_cost_basis,
        "total_holdings_count": len(holding_rows),
        "investment_accounts": investment_accounts,
        "asset_class_breakdown": asset_class_breakdown,
        "top_holdings": top_holdings,
        "trailing_12m_income": {
            "window_days": 365,
            "total_dividends_12m": _fmt_money(total_dividends_12m),
            "total_interest_12m": _fmt_money(total_interest_12m),
            "total_dividends_and_interest_12m": _fmt_money(total_income_12m),
            "event_count": len(income_events),
            "recent_events": income_events,
        },
    }


# ---------------------------------------------------------------------------
# Gemini Function Declarations & System Instruction
# ---------------------------------------------------------------------------

GEMINI_FUNCTION_DECLARATIONS: list[dict[str, Any]] = [
    {
        "name": "get_onboarding_status",
        "description": (
            "Inspect the household's connected banks/institutions (status, last sync, errors), "
            "active account count, transaction count, uncategorized transaction count, and recommended next step."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {},
        },
    },
    {
        "name": "get_accounts_and_net_worth",
        "description": (
            "Fetch the household's active accounts (checking, savings, credit cards, investments, loans "
            "with balances and credit limits) and historical Net Worth curve for a single ISO currency."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "start_date": {
                    "type": "STRING",
                    "description": "Optional start date in YYYY-MM-DD format.",
                },
                "end_date": {
                    "type": "STRING",
                    "description": "Optional end date in YYYY-MM-DD format.",
                },
                "currency": {
                    "type": "STRING",
                    "description": "Optional 3-letter ISO-4217 currency code (e.g. 'USD', 'CAD', 'EUR').",
                },
            },
        },
    },
    {
        "name": "get_cash_flow_summary",
        "description": (
            "Compute household cash flow metrics (total inflows, outflows, fixed vs variable expenses, "
            "net cash flow, savings rate %, monthly burn rate, liquid cash, runway months), top 8 categories, "
            "monthly trend, and key Cash Flow Sankey diagram flows for a single ISO currency."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "start_date": {
                    "type": "STRING",
                    "description": "Optional start date in YYYY-MM-DD format.",
                },
                "end_date": {
                    "type": "STRING",
                    "description": "Optional end date in YYYY-MM-DD format.",
                },
                "currency": {
                    "type": "STRING",
                    "description": "Optional 3-letter ISO-4217 currency code (e.g. 'USD', 'CAD', 'EUR').",
                },
            },
        },
    },
    {
        "name": "search_transactions",
        "description": (
            "Search the household's non-deleted transactions by merchant/description keyword, category name, "
            "cash_flow_type (INCOME, EXPENSE, TRANSFER, INVESTMENT), currency, or date range. Returns PII-scrubbed results."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "search": {
                    "type": "STRING",
                    "description": "Keyword to match merchant name, description, or notes.",
                },
                "category_name": {
                    "type": "STRING",
                    "description": "Category name filter (e.g. 'Dining & Coffee', 'Groceries', 'Housing & Rent').",
                },
                "cash_flow_type": {
                    "type": "STRING",
                    "description": "Optional cash flow type: INCOME, EXPENSE, TRANSFER, or INVESTMENT.",
                },
                "start_date": {
                    "type": "STRING",
                    "description": "Optional start date in YYYY-MM-DD format.",
                },
                "end_date": {
                    "type": "STRING",
                    "description": "Optional end date in YYYY-MM-DD format.",
                },
                "currency": {
                    "type": "STRING",
                    "description": "Optional 3-letter ISO-4217 currency code (e.g. 'USD', 'CAD', 'EUR').",
                },
                "limit": {
                    "type": "INTEGER",
                    "description": "Maximum number of transactions to return (1-30, default 15).",
                },
            },
        },
    },
    {
        "name": "detect_recurring_charges",
        "description": (
            "Scan the trailing 90 days of household expenses to identify recurring bills, subscriptions, "
            "utilities, and housing payments with average amount, cadence, and estimated annual cost for a single ISO currency."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "currency": {
                    "type": "STRING",
                    "description": "Optional 3-letter ISO-4217 currency code (e.g. 'USD', 'CAD', 'EUR').",
                },
            },
        },
    },
    {
        "name": "get_csv_export_guide",
        "description": (
            "Look up exact click-by-click CSV statement export instructions, parser tips, and preset ID "
            "for a bank or card issuer (such as Apple Card, Fidelity, Chase, American Express, Citi, "
            "Bank of America, Vanguard, or any other bank). Also opens an in-app CSV upload action card."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "institution_name": {
                    "type": "STRING",
                    "description": (
                        "Bank, card, or brokerage name (e.g. 'Apple Card', 'Fidelity', 'Chase', "
                        "'Amex', 'Citi', 'Bank of America', 'Vanguard')."
                    ),
                },
            },
            "required": ["institution_name"],
        },
    },
    {
        "name": "get_investment_portfolio",
        "description": (
            "Inspect the household's investment accounts (such as Webull 401(k), IRA, brokerage), "
            "total portfolio value, asset class allocation breakdown, top holdings (handling missing "
            "cost basis gracefully), and trailing 12-month dividends & interest income for a single ISO currency."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "currency": {
                    "type": "STRING",
                    "description": "Optional 3-letter ISO-4217 currency code (e.g. 'USD', 'CAD', 'EUR').",
                },
            },
        },
    },
]


def _build_system_instruction(page_context: PageContext | None) -> str:
    ctx_route = page_context.route if page_context else "/"
    ctx_start = (
        page_context.start_date.isoformat()
        if page_context and page_context.start_date
        else "not specified (default window)"
    )
    ctx_end = (
        page_context.end_date.isoformat()
        if page_context and page_context.end_date
        else "not specified (default window)"
    )
    ctx_focus = (
        page_context.chart_focus
        if page_context and page_context.chart_focus
        else "general overview"
    )
    ctx_currency = (
        normalize_currency(page_context.currency)
        if page_context and page_context.currency
        else None
    ) or "auto (household primary currency)"

    return (
        "You are Coffer AI, a warm, insightful, and trustworthy AI Financial Companion inside **Coffer**.\n\n"
        "### Core Rules\n"
        "1. **NEVER fabricate or guess numbers.** Always invoke the provided read tools first to inspect the user's "
        "real live household data before quoting monetary amounts, percentages, balances, categories, or counts.\n"
        "2. **Strict Multi-Currency Precision:** Always format amounts in the active ISO-4217 currency returned by tools "
        "(e.g., **CA$4,250.00 CAD**, **$4,250.00 USD**, **€1,200.00 EUR**). NEVER sum or mix amounts from different "
        "currencies together. When `available_currencies` has multiple currencies, clearly state which currency your "
        "numbers represent and pass the requested `currency` parameter when the user asks about a specific currency.\n"
        "3. **Concise, warm, scannable markdown:** Use short paragraphs, crisp bullet points, bold monetary amounts "
        "and clear percentages (e.g., **24.5%**). Avoid walls of text.\n"
        "4. **Guide onboarding clearly (Plaid Link AND Guided CSV Statement Import):** You know Coffer's exact architecture:\n"
        "   - **Authentication:** Google Sign-In (OAuth 2.0 PKCE) or email & password with HttpOnly session cookies.\n"
        "   - **Bank Connections:** Read-only Plaid Link OAuth supporting both US and Canadian banks (Coffer never sees bank passwords).\n"
        "   - **Token Security:** Plaid access tokens are encrypted at rest with **AES-256-GCM** envelope encryption "
        "bound to each connection ID.\n"
        "   - **Sync Progress:** After linking, an initial historical backfill streams live progress over SSE "
        "(Connecting -> Initial Sync -> Historical Backfill -> Enriching -> Complete).\n"
        "   - **Guided CSV Statement Importer:** For institutions that don't support Plaid OAuth — especially "
        "**Apple Card (Goldman Sachs)** and **Fidelity** — or any bank the user prefers to import via statement "
        "(Chase, Amex, Citi, Bank of America, Vanguard, or Generic CSV), call `get_csv_export_guide(institution_name)` "
        "to give exact click-by-click download steps (including iPhone Wallet & `card.apple.com` for Apple Card, and "
        "`Fidelity.com` Activity & Orders / Credit Card CSV for Fidelity) and surface an instant **Upload CSV** action card. "
        "Reassure users that CSV imports normalize signs automatically, skip duplicates idempotently on re-upload, and "
        "auto-pair cross-bank credit card payments (like Chase Checking -> Apple Card).\n"
        "   - Users can connect multiple checking, savings, credit card, and investment institutions anytime.\n"
        "5. **Explain every dashboard plot, portfolio view, & feature with real live numbers:**\n"
        "   - **Cash Flow Sankey:** Visualizes income sources flowing into the Total Inflows hub, splitting into "
        "Fixed Expenses, Variable Expenses, and Net Savings (or showing a Savings Draw if outflows exceed inflows), "
        "then branching into top spending categories.\n"
        "   - **Monthly Inflows vs Outflows & Savings Rate Trend:** Tracks period-by-period cash flow and savings rate %.\n"
        "   - **Category Breakdown:** Splits expenses across Fixed vs Variable categories with totals, % shares, and counts.\n"
        "   - **Net Worth Curve:** Total Assets (Depository + Investment accounts) minus Total Liabilities (Credit + Loan balances), "
        "plotted with carry-forward daily balance snapshots.\n"
        "   - **Investment Portfolio & Holdings:** Call `get_investment_portfolio()` to explain total portfolio value across "
        "brokerage, 401(k), and IRA accounts (including Webull 401(k) & IRA), asset class allocation, top holdings "
        "(clearly noting when a custodian doesn't report cost basis rather than assuming $0 cost basis), and trailing 12-month "
        "dividends & interest.\n"
        "   - **Transactions Ledger:** Supports manual category overrides (permanently preserved across future bank syncs), "
        "notes, exclusions, and automatic internal transfer & credit card payment pairing (`TRANSFER` rows are excluded from "
        "cash flow so moving money between your own accounts is never double-counted).\n"
        "6. Provide educational financial observations rather than licensed tax, legal, or investment advice.\n\n"
        "### Active User Context\n"
        f"- Today's date: {date.today().isoformat()}\n"
        f"- Current route: `{ctx_route}`\n"
        f"- Active date range: `{ctx_start}` to `{ctx_end}`\n"
        f"- Active currency: `{ctx_currency}`\n"
        f"- Chart focus: `{ctx_focus}`\n"
    )


async def _dispatch_tool(
    db: AsyncSession,
    household_id: uuid.UUID,
    tool_name: str,
    raw_args: dict[str, Any] | None,
    page_context: PageContext | None,
) -> dict[str, Any]:
    """Execute a strictly household-scoped read tool. Never trusts household_id from LLM args."""
    args = raw_args if isinstance(raw_args, dict) else {}

    if tool_name == "get_onboarding_status":
        return await tool_get_onboarding_status(db=db, household_id=household_id)
    if tool_name == "get_accounts_and_net_worth":
        return await tool_get_accounts_and_net_worth(
            db=db,
            household_id=household_id,
            start_date=args.get("start_date"),
            end_date=args.get("end_date"),
            currency=args.get("currency"),
            page_context=page_context,
        )
    if tool_name == "get_cash_flow_summary":
        return await tool_get_cash_flow_summary(
            db=db,
            household_id=household_id,
            start_date=args.get("start_date"),
            end_date=args.get("end_date"),
            currency=args.get("currency"),
            page_context=page_context,
        )
    if tool_name == "search_transactions":
        return await tool_search_transactions(
            db=db,
            household_id=household_id,
            search=args.get("search"),
            category_name=args.get("category_name"),
            cash_flow_type=args.get("cash_flow_type"),
            start_date=args.get("start_date"),
            end_date=args.get("end_date"),
            currency=args.get("currency"),
            limit=args.get("limit", 15),
            page_context=page_context,
        )
    if tool_name == "detect_recurring_charges":
        return await tool_detect_recurring_charges(
            db=db,
            household_id=household_id,
            currency=args.get("currency"),
            page_context=page_context,
        )
    if tool_name == "get_csv_export_guide":
        return tool_get_csv_export_guide(
            institution_name=str(args.get("institution_name") or ""),
        )
    if tool_name == "get_investment_portfolio":
        return await tool_get_investment_portfolio(
            db=db,
            household_id=household_id,
            currency=args.get("currency"),
            page_context=page_context,
        )

    return {"error": f"Unknown tool: {tool_name}"}


# ---------------------------------------------------------------------------
# Contextual Actions & Suggested Prompts
# ---------------------------------------------------------------------------


def _derive_actions(
    onboarding: dict[str, Any],
    tools_used: list[str],
    latest_user_message: str,
    page_context: PageContext | None,
    *,
    csv_guide_result: dict[str, Any] | None = None,
) -> list[CompanionAction]:
    """Derive up to 3 contextual in-app action cards from live state, tools used, and user intent."""
    actions: list[CompanionAction] = []
    seen: set[tuple[str, str | None, str | None, str | None]] = set()

    def add_action(action: CompanionAction) -> None:
        key = (action.type, action.href, action.flow_type, action.preset)
        if key not in seen and len(actions) < 3:
            seen.add(key)
            actions.append(action)

    route = page_context.route if page_context else "/"
    lower_msg = latest_user_message.lower()

    active_conns = int(onboarding.get("active_connection_count", 0))
    needs_reauth = int(onboarding.get("needs_reauth_count", 0))
    uncat_count = int(onboarding.get("uncategorized_count", 0))

    # Highest priority when get_csv_export_guide was explicitly invoked
    if csv_guide_result is not None:
        preset_id = str(csv_guide_result.get("preset_id") or "generic")
        inst_name = str(csv_guide_result.get("institution_name") or "Bank")
        add_action(
            CompanionAction(
                type="OPEN_CSV_IMPORT",
                label=f"Upload {inst_name} CSV",
                preset=preset_id,
            )
        )
    elif any(
        kw in lower_msg
        for kw in ("csv", "upload statement", "import statement", "apple card", "applecard")
    ):
        matched_preset = resolve_csv_preset_by_name(latest_user_message)
        add_action(
            CompanionAction(
                type="OPEN_CSV_IMPORT",
                label=f"Upload {matched_preset['name']} CSV",
                preset=matched_preset["id"],
            )
        )

    if active_conns == 0:
        add_action(
            CompanionAction(
                type="OPEN_PLAID_LINK",
                label="Connect a bank account",
                flow_type="banking",
            )
        )
    elif needs_reauth > 0:
        add_action(
            CompanionAction(
                type="OPEN_PLAID_LINK",
                label="Reconnect bank account",
                flow_type="banking",
            )
        )
    elif any(
        kw in lower_msg
        for kw in ("connect bank", "link bank", "add bank", "another bank", "plaid")
    ):
        add_action(
            CompanionAction(
                type="OPEN_PLAID_LINK",
                label="Connect another bank",
                flow_type="banking",
            )
        )

    if any(
        kw in lower_msg
        for kw in ("invest", "brokerage", "401k", "ira", "portfolio", "stocks", "webull")
    ):
        add_action(
            CompanionAction(
                type="OPEN_PLAID_LINK",
                label="Connect investment account",
                flow_type="investments",
            )
        )

    if uncat_count > 0 or any(
        kw in lower_msg for kw in ("uncategorized", "enrich", "categorize")
    ):
        add_action(
            CompanionAction(
                type="RUN_ENRICHMENT",
                label=(
                    f"Categorize {uncat_count} uncategorized transactions"
                    if uncat_count > 0
                    else "Run auto-categorization & transfer matching"
                ),
            )
        )

    if (
        "search_transactions" in tools_used
        or any(
            kw in lower_msg
            for kw in (
                "transaction",
                "categor",
                "merchant",
                "override",
                "transfer",
                "charge",
                "spend",
            )
        )
    ) and route != "/transactions":
        add_action(
            CompanionAction(
                type="NAVIGATE",
                label="Review Transactions",
                href="/transactions",
            )
        )

    if (
        "get_accounts_and_net_worth" in tools_used
        or "get_investment_portfolio" in tools_used
        or any(kw in lower_msg for kw in ("account", "balance", "net worth", "credit limit"))
    ) and route != "/accounts":
        add_action(
            CompanionAction(
                type="NAVIGATE",
                label="View Accounts",
                href="/accounts",
            )
        )

    if (
        "get_cash_flow_summary" in tools_used
        or any(kw in lower_msg for kw in ("sankey", "cash flow", "savings rate", "dashboard"))
    ) and route != "/":
        add_action(
            CompanionAction(
                type="NAVIGATE",
                label="Open Dashboard",
                href="/",
            )
        )

    return actions


def _derive_suggested_prompts(
    onboarding: dict[str, Any],
    tools_used: list[str],
    page_context: PageContext | None,
) -> list[str]:
    """Return 2–3 relevant next-step prompts tailored to the household's live state."""
    active_conns = int(onboarding.get("active_connection_count", 0))
    uncat_count = int(onboarding.get("uncategorized_count", 0))
    route = page_context.route if page_context else "/"

    if "get_csv_export_guide" in tools_used:
        return [
            "How does Coffer prevent duplicate transactions if I re-upload a CSV?",
            "How do Apple Card payments pair with my checking account?",
            "How do I export my Fidelity statement as CSV?",
        ]

    if "get_investment_portfolio" in tools_used:
        return [
            "How is my net worth split between investments, cash, and liabilities?",
            "Summarize my cash flow and savings rate this month",
            "How do I import a Fidelity or Vanguard CSV statement?",
        ]

    if active_conns == 0:
        return [
            "How do I export and upload my Apple Card CSV statement?",
            "How does Plaid Link protect my bank credentials?",
            "Can I link both checking and investment accounts?",
        ]

    if "get_cash_flow_summary" in tools_used:
        return [
            "Which recurring subscriptions am I paying for?",
            "Show my recent transactions in my top spending category",
            "How is my net worth trending across all accounts?",
        ]

    if "detect_recurring_charges" in tools_used:
        return [
            "Explain my Cash Flow Sankey and savings rate this month",
            "What is my current liquid cash runway?",
            "Show my largest variable expenses recently",
        ]

    if "search_transactions" in tools_used or route == "/transactions":
        prompts = [
            "Find my recurring bills and estimated annual cost",
            "How does transfer pairing prevent double-counting?",
            "Summarize my fixed vs variable spending this month",
        ]
        if uncat_count > 0:
            prompts[1] = "How do manual category overrides work on uncategorized items?"
        return prompts

    if "get_accounts_and_net_worth" in tools_used or route == "/accounts":
        return [
            "Explain my Cash Flow Sankey for this period",
            "How many months of liquid cash runway do I have?",
            "Detect my recurring subscriptions over the last 90 days",
        ]

    return [
        "Summarize my cash flow and savings rate this month",
        "What recurring bills and subscriptions am I paying for?",
        "How is my net worth broken down by assets and liabilities?",
    ]


# ---------------------------------------------------------------------------
# Local Fallback (when GEMINI_API_KEY is not configured)
# ---------------------------------------------------------------------------


async def _build_local_fallback_response(
    db: AsyncSession,
    household_id: uuid.UUID,
    latest_user_message: str,
    page_context: PageContext | None,
) -> AssistantChatResponse:
    """Return a helpful live-data-grounded onboarding summary when Gemini is unconfigured."""
    onboarding = await tool_get_onboarding_status(db=db, household_id=household_id)
    active_conns = onboarding["active_connection_count"]
    account_count = onboarding["account_count"]
    tx_count = onboarding["active_transaction_count"]
    uncat_count = onboarding["uncategorized_count"]
    next_step = onboarding["recommended_next_step"]

    conn_names = [
        f"{c['institution_name']} ({c['status']})"
        for c in onboarding["connections"]
    ]
    conn_line = ", ".join(conn_names) if conn_names else "None connected yet"

    reply = (
        "Hi! I'm **Coffer AI**, your personal financial companion. "
        "Live AI chat isn't enabled yet because `GEMINI_API_KEY` isn't configured, "
        "so here is a live snapshot of your household right now:\n\n"
        f"- **Connected institutions ({active_conns}):** {conn_line}\n"
        f"- **Active accounts:** {account_count}\n"
        f"- **Synced transactions:** {tx_count}"
        + (f" ({uncat_count} uncategorized)" if uncat_count > 0 else "")
        + f"\n- **Recommended next step:** {next_step}\n\n"
        "### Enable Free Gemini AI Chat\n"
        "1. Create a free API key at [Google AI Studio](https://aistudio.google.com/apikey).\n"
        "2. Add `GEMINI_API_KEY=your_key_here` to your `.env` file (optional: `GEMINI_MODEL=gemini-3.5-flash-lite`).\n"
        "3. Restart the API server to unlock live Q&A over your Cash Flow Sankey, Net Worth curve, "
        "recurring bills, and PII-scrubbed transaction search."
    )

    tools_used = ["get_onboarding_status"]
    actions = _derive_actions(
        onboarding=onboarding,
        tools_used=tools_used,
        latest_user_message=latest_user_message,
        page_context=page_context,
    )
    suggested_prompts = _derive_suggested_prompts(
        onboarding=onboarding,
        tools_used=tools_used,
        page_context=page_context,
    )

    return AssistantChatResponse(
        reply=reply,
        model_used="local-fallback",
        tools_used=tools_used,
        actions=actions,
        suggested_prompts=suggested_prompts,
    )


# ---------------------------------------------------------------------------
# Gemini Async Function-Calling Client
# ---------------------------------------------------------------------------


def _extract_gemini_parts(payload: dict[str, Any]) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    candidates = payload.get("candidates")
    if not isinstance(candidates, list) or not candidates:
        return {"role": "model", "parts": []}, []
    content = candidates[0].get("content")
    if not isinstance(content, dict):
        return {"role": "model", "parts": []}, []
    parts = content.get("parts")
    if not isinstance(parts, list):
        return {"role": "model", "parts": []}, []
    return content, parts


def _extract_function_calls(parts: list[dict[str, Any]]) -> list[tuple[str, dict[str, Any]]]:
    calls: list[tuple[str, dict[str, Any]]] = []
    for part in parts:
        if not isinstance(part, dict):
            continue
        fc = part.get("functionCall") or part.get("function_call")
        if isinstance(fc, dict) and isinstance(fc.get("name"), str):
            raw_args = fc.get("args")
            args = raw_args if isinstance(raw_args, dict) else {}
            calls.append((fc["name"], args))
    return calls


def _extract_text_reply(parts: list[dict[str, Any]]) -> str:
    texts = [
        p["text"].strip()
        for p in parts
        if isinstance(p, dict) and isinstance(p.get("text"), str) and p["text"].strip()
    ]
    return "\n\n".join(texts).strip()


async def _post_gemini_with_fallback(
    client: httpx.AsyncClient,
    api_key: str,
    model_chain: list[str],
    start_model_idx: int,
    request_body: dict[str, Any],
) -> tuple[str, int, httpx.Response]:
    """POST to Gemini generateContent, falling back cleanly on HTTP 404 model-not-found."""
    idx = start_model_idx
    last_resp: httpx.Response | None = None
    last_model = model_chain[idx]

    while idx < len(model_chain):
        model_name = model_chain[idx]
        last_model = model_name
        url = f"{GEMINI_API_BASE_URL}/{model_name}:generateContent"
        resp = await client.post(
            url,
            headers={
                "Content-Type": "application/json",
                "x-goog-api-key": api_key,
            },
            json=request_body,
        )
        last_resp = resp
        if resp.status_code == 404 and idx + 1 < len(model_chain):
            logger.warning(
                "Gemini model '%s' returned 404; falling back to '%s'.",
                model_name,
                model_chain[idx + 1],
            )
            idx += 1
            continue
        return model_name, idx, resp

    assert last_resp is not None
    return last_model, idx, last_resp


async def chat_with_companion(
    db: AsyncSession,
    household_id: uuid.UUID,
    messages: list[ChatMessage],
    page_context: PageContext | None = None,
) -> AssistantChatResponse:
    """Run a grounded multi-turn chat with Coffer AI via Gemini native function calling."""
    latest_user_message = next(
        (m.content for m in reversed(messages) if m.role == "user"),
        messages[-1].content,
    )

    from app.services.integration_config_service import resolve_gemini_config_for_household

    api_key, preferred_model, _, _ = await resolve_gemini_config_for_household(
        db, household_id
    )
    if not api_key:
        return await _build_local_fallback_response(
            db=db,
            household_id=household_id,
            latest_user_message=latest_user_message,
            page_context=page_context,
        )

    system_instruction = _build_system_instruction(page_context)
    contents: list[dict[str, Any]] = [
        {
            "role": "model" if msg.role == "assistant" else "user",
            "parts": [{"text": msg.content}],
        }
        for msg in messages
    ]

    model_chain = _build_model_fallback_chain(preferred_model)
    active_model_idx = 0
    model_used = model_chain[0]
    tools_used: list[str] = []
    cached_onboarding: dict[str, Any] | None = None
    csv_guide_result: dict[str, Any] | None = None
    reply_text = ""

    try:
        async with httpx.AsyncClient(timeout=30.0) as client:
            for round_idx in range(MAX_TOOL_ROUNDS + 1):
                include_tools = round_idx < MAX_TOOL_ROUNDS
                request_body: dict[str, Any] = {
                    "systemInstruction": {
                        "parts": [{"text": system_instruction}],
                    },
                    "contents": contents,
                    "generationConfig": {
                        "temperature": 0.3,
                        "maxOutputTokens": 1200,
                    },
                }
                if include_tools:
                    request_body["tools"] = [
                        {"functionDeclarations": GEMINI_FUNCTION_DECLARATIONS}
                    ]

                model_used, active_model_idx, resp = await _post_gemini_with_fallback(
                    client=client,
                    api_key=api_key,
                    model_chain=model_chain,
                    start_model_idx=active_model_idx,
                    request_body=request_body,
                )

                if resp.status_code == 429:
                    logger.warning(
                        "Gemini rate limited (429 RESOURCE_EXHAUSTED) on model '%s'.",
                        model_used,
                    )
                    onboarding = cached_onboarding or await tool_get_onboarding_status(
                        db=db, household_id=household_id
                    )
                    return AssistantChatResponse(
                        reply=(
                            "I've hit Google Gemini's free-tier rate limit (`429 RESOURCE_EXHAUSTED`) "
                            "for the moment. Please wait about 30–60 seconds and ask again — "
                            "your Coffer dashboard and transactions are unaffected."
                        ),
                        model_used=model_used,
                        tools_used=tools_used,
                        actions=_derive_actions(
                            onboarding=onboarding,
                            tools_used=tools_used,
                            latest_user_message=latest_user_message,
                            page_context=page_context,
                        ),
                        suggested_prompts=_derive_suggested_prompts(
                            onboarding=onboarding,
                            tools_used=tools_used,
                            page_context=page_context,
                        ),
                    )

                if resp.status_code in (401, 403):
                    logger.warning(
                        "Gemini authentication error (%s) on model '%s'.",
                        resp.status_code,
                        model_used,
                    )
                    onboarding = cached_onboarding or await tool_get_onboarding_status(
                        db=db, household_id=household_id
                    )
                    return AssistantChatResponse(
                        reply=(
                            "Your configured `GEMINI_API_KEY` was rejected by Google Gemini "
                            f"(HTTP {resp.status_code}). Please double-check the key in `.env` "
                            "at [Google AI Studio](https://aistudio.google.com/apikey) and restart the API."
                        ),
                        model_used=model_used,
                        tools_used=tools_used,
                        actions=_derive_actions(
                            onboarding=onboarding,
                            tools_used=tools_used,
                            latest_user_message=latest_user_message,
                            page_context=page_context,
                        ),
                        suggested_prompts=_derive_suggested_prompts(
                            onboarding=onboarding,
                            tools_used=tools_used,
                            page_context=page_context,
                        ),
                    )

                if resp.status_code >= 400:
                    body_preview = resp.text[:250]
                    logger.warning(
                        "Gemini returned HTTP %s on model '%s': %s",
                        resp.status_code,
                        model_used,
                        body_preview,
                    )
                    if "RESOURCE_EXHAUSTED" in resp.text:
                        reply_text = (
                            "Google Gemini's rate limit was reached temporarily. "
                            "Please try your question again in a moment."
                        )
                    else:
                        reply_text = (
                            "I ran into a temporary issue reaching Google Gemini. "
                            "Please try again in a moment — your ledger data is safe."
                        )
                    break

                payload = resp.json()
                model_content, parts = _extract_gemini_parts(payload)
                function_calls = _extract_function_calls(parts)

                if function_calls and include_tools:
                    # Append the model's functionCall turn verbatim (preserves role & parts)
                    contents.append(
                        {
                            "role": model_content.get("role") or "model",
                            "parts": parts,
                        }
                    )

                    response_parts: list[dict[str, Any]] = []
                    for tool_name, tool_args in function_calls:
                        if tool_name not in tools_used:
                            tools_used.append(tool_name)
                        result = await _dispatch_tool(
                            db=db,
                            household_id=household_id,
                            tool_name=tool_name,
                            raw_args=tool_args,
                            page_context=page_context,
                        )
                        if tool_name == "get_onboarding_status":
                            cached_onboarding = result
                        elif tool_name == "get_csv_export_guide":
                            csv_guide_result = result
                        response_parts.append(
                            {
                                "functionResponse": {
                                    "name": tool_name,
                                    "response": result,
                                }
                            }
                        )

                    contents.append({"role": "user", "parts": response_parts})
                    continue

                reply_text = _extract_text_reply(parts)
                break

    except httpx.HTTPError as exc:
        logger.warning("Network error calling Gemini API: %s", exc)
        reply_text = (
            "I couldn't reach Google Gemini right now due to a network error. "
            "Please check your internet connection and try again in a moment."
        )

    if not reply_text:
        reply_text = (
            "I checked your ledger data, but Gemini returned an empty response. "
            "Try rephrasing your question or asking about your cash flow, accounts, or recurring charges."
        )

    onboarding = cached_onboarding or await tool_get_onboarding_status(
        db=db, household_id=household_id
    )
    actions = _derive_actions(
        onboarding=onboarding,
        tools_used=tools_used,
        latest_user_message=latest_user_message,
        page_context=page_context,
        csv_guide_result=csv_guide_result,
    )
    suggested_prompts = _derive_suggested_prompts(
        onboarding=onboarding,
        tools_used=tools_used,
        page_context=page_context,
    )

    return AssistantChatResponse(
        reply=reply_text,
        model_used=model_used,
        tools_used=tools_used,
        actions=actions,
        suggested_prompts=suggested_prompts,
    )
