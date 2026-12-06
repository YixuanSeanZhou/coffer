"""Household-scoped financial accounts API routes (/api/v1/accounts)."""

from __future__ import annotations

from collections import defaultdict
import uuid
from decimal import ROUND_HALF_UP, Decimal

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.security import AuthContext, get_auth_context
from app.domain.currency import get_household_currencies, normalize_currency
from app.models.account import Account
from app.models.enums import AccountType
from app.models.institution import InstitutionConnection
from app.schemas.account import (
    AccountListResponse,
    AccountOut,
    AccountSummary,
    AccountUpdateRequest,
)

router = APIRouter(prefix="/accounts", tags=["accounts"])

_ZERO = Decimal("0.00")
_TWO_DP = Decimal("0.01")
_ASSET_TYPES = {AccountType.DEPOSITORY.value, AccountType.INVESTMENT.value}
_LIABILITY_TYPES = {AccountType.CREDIT.value, AccountType.LOAN.value}


def _fmt_decimal(value: Decimal | None) -> str | None:
    if value is None:
        return None
    q = value.quantize(_TWO_DP, rounding=ROUND_HALF_UP)
    if q == Decimal("-0.00"):
        q = _ZERO
    return f"{q:.2f}"


def _serialize_account(account: Account, institution_name: str | None) -> AccountOut:
    return AccountOut(
        id=account.id,
        connection_id=account.connection_id,
        institution_name=institution_name,
        name=account.name,
        official_name=account.official_name,
        mask=account.mask,
        type=account.type,
        subtype=account.subtype,
        currency=account.currency,
        current_balance=_fmt_decimal(account.current_balance) or "0.00",
        available_balance=_fmt_decimal(account.available_balance),
        credit_limit=_fmt_decimal(account.credit_limit),
        is_hidden=account.is_hidden,
        updated_at=account.updated_at,
    )


@router.get("", response_model=AccountListResponse, status_code=status.HTTP_200_OK)
async def list_accounts(
    currency: str | None = Query(default=None),
    auth: AuthContext = Depends(get_auth_context),
    db: AsyncSession = Depends(get_db),
) -> AccountListResponse:
    """List accounts belonging to the authenticated household with per-currency net worth summary."""
    available_currencies = await get_household_currencies(db, auth.household.id)
    active_currency = normalize_currency(currency)

    stmt = (
        select(Account, InstitutionConnection.institution_name)
        .outerjoin(
            InstitutionConnection,
            Account.connection_id == InstitutionConnection.id,
        )
        .where(Account.household_id == auth.household.id)
        .order_by(Account.type.asc(), Account.name.asc())
    )
    rows = (await db.execute(stmt)).all()

    account_outs: list[AccountOut] = []
    totals_by_currency: dict[str, list[Decimal]] = defaultdict(lambda: [_ZERO, _ZERO])

    for acc, inst_name in rows:
        acc_currency = (acc.currency or "USD").strip().upper()
        if not acc.is_hidden:
            if acc.type in _ASSET_TYPES:
                totals_by_currency[acc_currency][0] += acc.current_balance
            elif acc.type in _LIABILITY_TYPES:
                totals_by_currency[acc_currency][1] += acc.current_balance

        if active_currency is None or acc_currency == active_currency:
            account_outs.append(_serialize_account(acc, inst_name))

    # Build deterministic ordered summary_by_currency mapping
    ordered_currencies = [c for c in available_currencies if c in totals_by_currency]
    for c in sorted(totals_by_currency.keys()):
        if c not in ordered_currencies:
            ordered_currencies.append(c)

    summary_by_currency: dict[str, AccountSummary] = {}
    for cur in ordered_currencies:
        c_assets, c_liabilities = totals_by_currency[cur]
        summary_by_currency[cur] = AccountSummary(
            total_assets=_fmt_decimal(c_assets) or "0.00",
            total_liabilities=_fmt_decimal(c_liabilities) or "0.00",
            net_worth=_fmt_decimal(c_assets - c_liabilities) or "0.00",
        )

    zero_summary = AccountSummary(
        total_assets="0.00",
        total_liabilities="0.00",
        net_worth="0.00",
    )
    if active_currency is not None:
        summary = summary_by_currency.get(active_currency, zero_summary)
    else:
        primary_currency = available_currencies[0] if available_currencies else "USD"
        summary = summary_by_currency.get(primary_currency, zero_summary)

    return AccountListResponse(
        accounts=account_outs,
        summary=summary,
        available_currencies=available_currencies,
        active_currency=active_currency,
        summary_by_currency=summary_by_currency,
    )


@router.patch(
    "/{account_id}",
    response_model=AccountOut,
    status_code=status.HTTP_200_OK,
)
async def update_account(
    account_id: uuid.UUID,
    body: AccountUpdateRequest,
    auth: AuthContext = Depends(get_auth_context),
    db: AsyncSession = Depends(get_db),
) -> AccountOut:
    """Update visibility or custom display name for a household-owned account."""
    stmt = (
        select(Account, InstitutionConnection.institution_name)
        .outerjoin(
            InstitutionConnection,
            Account.connection_id == InstitutionConnection.id,
        )
        .where(
            Account.id == account_id,
            Account.household_id == auth.household.id,
        )
    )
    row = (await db.execute(stmt)).first()
    if row is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Account not found",
        )

    account, inst_name = row
    if body.is_hidden is not None:
        account.is_hidden = body.is_hidden
    if body.name is not None:
        stripped = body.name.strip()
        if not stripped:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="Account name must not be blank",
            )
        account.name = stripped
    if body.current_balance is not None:
        from app.models.account import AccountBalanceSnapshot
        from app.models.base import utcnow
        from app.services.sync_service import reconstruct_account_balance_snapshots

        today = utcnow().date()
        new_bal = body.current_balance.quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)
        account.current_balance = new_bal
        snap_res = await db.execute(
            select(AccountBalanceSnapshot).where(
                AccountBalanceSnapshot.account_id == account.id,
                AccountBalanceSnapshot.as_of_date == today,
            )
        )
        snap = snap_res.scalar_one_or_none()
        if snap is None:
            db.add(
                AccountBalanceSnapshot(
                    account_id=account.id,
                    as_of_date=today,
                    current_balance=new_bal,
                    available_balance=None,
                    currency=account.currency,
                )
            )
        else:
            snap.current_balance = new_bal
        await db.flush()
        if account.connection_id is None:
            await reconstruct_account_balance_snapshots(
                db, [account], today, force_rebuild=True
            )

    await db.commit()
    await db.refresh(account)
    return _serialize_account(account, inst_name)
