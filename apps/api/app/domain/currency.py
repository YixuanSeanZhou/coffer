"""Dynamic ISO-4217 multi-currency discovery and resolution helpers.

All queries are strictly scoped by `household_id` to guarantee tenant isolation.
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.account_classification import is_cd_account
from app.models.account import Account
from app.models.enums import AccountType
from app.models.household import Household
from app.models.investment import Holding


def normalize_currency(code: str | None) -> str | None:
    """Normalize a 3-letter ISO-4217 currency code to uppercase, or return None."""
    if code is None:
        return None
    cleaned = str(code).strip().upper()
    if len(cleaned) == 3 and cleaned.isascii() and cleaned.isalpha():
        return cleaned
    return None


async def _get_preferred_base_currency(
    db: AsyncSession,
    household_id: uuid.UUID,
    fallback: str = "USD",
) -> str:
    """Resolve the household's preferred primary currency (household.base_currency or fallback)."""
    norm_fallback = normalize_currency(fallback) or "USD"
    res = await db.execute(
        select(Household.base_currency).where(Household.id == household_id)
    )
    hh_base = normalize_currency(res.scalar_one_or_none())
    return hh_base or norm_fallback


def _sort_currencies(found: set[str], preferred: str) -> list[str]:
    """Order currencies with `preferred` first if present, then alphabetically."""
    if not found:
        return [preferred]
    rest = sorted(code for code in found if code != preferred)
    if preferred in found:
        return [preferred, *rest]
    return rest


async def get_household_currencies(
    db: AsyncSession,
    household_id: uuid.UUID,
    fallback: str = "USD",
    *,
    account_types: Sequence[str] | None = None,
) -> list[str]:
    """Return distinct uppercase ISO currencies across all non-hidden accounts in a household.

    Sorted with the household's base_currency (or `fallback`) first if present, then
    alphabetically. Returns `[fallback]` (or `[household.base_currency]`) if the household
    has 0 matching non-hidden accounts.
    """
    preferred = await _get_preferred_base_currency(db, household_id, fallback=fallback)

    stmt = (
        select(Account.currency)
        .where(
            Account.household_id == household_id,
            Account.is_hidden.is_(False),
        )
        .distinct()
    )
    if account_types:
        stmt = stmt.where(Account.type.in_(tuple(account_types)))

    rows = (await db.execute(stmt)).scalars().all()
    found: set[str] = set()
    for raw in rows:
        norm = normalize_currency(raw)
        if norm is not None:
            found.add(norm)

    return _sort_currencies(found, preferred)


async def resolve_active_currency(
    db: AsyncSession,
    household_id: uuid.UUID,
    requested_currency: str | None,
    fallback: str = "USD",
    *,
    account_types: Sequence[str] | None = None,
) -> tuple[str, list[str]]:
    """Resolve `(active_currency, available_currencies)` for a household.

    When `requested_currency` is explicitly provided, uses it directly; when omitted,
    picks `available_currencies[0]` if non-empty else `fallback` so single-currency
    households behave identically and multi-currency households never sum mixed currencies.
    """
    available = await get_household_currencies(
        db,
        household_id,
        fallback=fallback,
        account_types=account_types,
    )
    norm_requested = normalize_currency(requested_currency)
    if norm_requested is not None:
        return norm_requested, available

    norm_fallback = normalize_currency(fallback) or "USD"
    active = available[0] if available else norm_fallback
    return active, available


async def resolve_investment_currency(
    db: AsyncSession,
    household_id: uuid.UUID,
    requested_currency: str | None,
    fallback: str = "USD",
) -> tuple[str, list[str]]:
    """Resolve `(active_currency, available_currencies)` for investment portfolio views.

    Discovers currencies across non-hidden INVESTMENT accounts and any non-hidden account
    holding positions; falls back to all household currencies if no investment accounts exist.
    """
    preferred = await _get_preferred_base_currency(db, household_id, fallback=fallback)

    holdings_acc_ids_stmt = (
        select(Holding.account_id)
        .join(Account, Holding.account_id == Account.id)
        .where(
            Account.household_id == household_id,
            Account.is_hidden.is_(False),
        )
        .distinct()
    )
    holdings_acc_ids = list((await db.execute(holdings_acc_ids_stmt)).scalars().all())

    holdings_acc_id_set = set(holdings_acc_ids)
    all_acc_stmt = select(Account).where(
        Account.household_id == household_id,
        Account.is_hidden.is_(False),
    )
    all_accs = list((await db.execute(all_acc_stmt)).scalars().all())
    found: set[str] = set()
    for acc in all_accs:
        if (
            acc.type == AccountType.INVESTMENT.value
            or acc.id in holdings_acc_id_set
            or is_cd_account(acc)
        ):
            norm = normalize_currency(acc.currency)
            if norm is not None:
                found.add(norm)

    if found:
        available = _sort_currencies(found, preferred)
    else:
        available = await get_household_currencies(db, household_id, fallback=fallback)

    norm_requested = normalize_currency(requested_currency)
    if norm_requested is not None:
        return norm_requested, available

    norm_fallback = normalize_currency(fallback) or "USD"
    active = available[0] if available else norm_fallback
    return active, available
