"""Normalized household transaction ledger API routes (/api/v1/transactions)."""

from __future__ import annotations

import uuid
from datetime import date
from decimal import ROUND_HALF_UP, Decimal

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.security import AuthContext, get_auth_context
from app.domain.currency import normalize_currency
from app.models.account import Account
from app.models.category import Category
from app.models.enums import CashFlowType, CategoryGroupType, CategorySource
from app.models.institution import InstitutionConnection
from app.models.transaction import Transaction
from app.schemas.transaction import (
    TransactionListResponse,
    TransactionOut,
    TransactionUpdateRequest,
)

router = APIRouter(prefix="/transactions", tags=["transactions"])

_ZERO = Decimal("0.00")
_TWO_DP = Decimal("0.01")


def _fmt_amount(amount: Decimal) -> str:
    q = amount.quantize(_TWO_DP, rounding=ROUND_HALF_UP)
    if q == Decimal("-0.00"):
        q = _ZERO
    return f"{q:.2f}"


def _serialize_transaction(
    tx: Transaction,
    account_name: str,
    institution_name: str | None,
    cat_by_id: dict[uuid.UUID, Category],
) -> TransactionOut:
    eff_cat_id = tx.user_category_id or tx.auto_category_id
    eff_cat = cat_by_id.get(eff_cat_id) if eff_cat_id else None
    return TransactionOut(
        id=tx.id,
        account_id=tx.account_id,
        account_name=account_name,
        institution_name=institution_name,
        authorized_date=tx.authorized_date,
        posted_date=tx.posted_date,
        merchant_name=tx.merchant_name,
        raw_description=tx.raw_description,
        amount=_fmt_amount(tx.amount),
        currency=tx.currency,
        is_pending=tx.is_pending,
        effective_category_id=eff_cat.id if eff_cat else eff_cat_id,
        effective_category_name=eff_cat.name if eff_cat else None,
        effective_category_group=eff_cat.group_type if eff_cat else None,
        effective_category_color=eff_cat.color if eff_cat else None,
        auto_category_id=tx.auto_category_id,
        user_category_id=tx.user_category_id,
        category_source=tx.category_source,
        cash_flow_type=tx.cash_flow_type,
        transfer_pair_id=tx.transfer_pair_id,
        is_excluded=tx.is_excluded,
        notes=tx.notes,
        plaid_pfc_primary=tx.plaid_pfc_primary,
    )


async def _load_household_categories(
    db: AsyncSession,
    household_id: uuid.UUID,
) -> dict[uuid.UUID, Category]:
    result = await db.execute(
        select(Category).where(
            or_(Category.household_id.is_(None), Category.household_id == household_id)
        )
    )
    return {c.id: c for c in result.scalars().all()}


@router.get("", response_model=TransactionListResponse, status_code=status.HTTP_200_OK)
async def list_transactions(
    start_date: date | None = Query(default=None),
    end_date: date | None = Query(default=None),
    account_id: uuid.UUID | None = Query(default=None),
    category_id: uuid.UUID | None = Query(default=None),
    cash_flow_type: str | None = Query(default=None),
    currency: str | None = Query(default=None),
    search: str | None = Query(default=None),
    include_pending: bool = Query(default=True),
    include_excluded: bool = Query(default=False),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=50, ge=1, le=200),
    auth: AuthContext = Depends(get_auth_context),
    db: AsyncSession = Depends(get_db),
) -> TransactionListResponse:
    """List paginated, filtered transactions strictly scoped to the active household."""
    filters = [
        Account.household_id == auth.household.id,
        Transaction.deleted_at.is_(None),
    ]

    if start_date is not None and end_date is not None and start_date > end_date:
        start_date, end_date = end_date, start_date

    if start_date is not None:
        filters.append(Transaction.posted_date >= start_date)
    if end_date is not None:
        filters.append(Transaction.posted_date <= end_date)
    if account_id is not None:
        filters.append(Transaction.account_id == account_id)
    if category_id is not None:
        filters.append(
            func.coalesce(Transaction.user_category_id, Transaction.auto_category_id)
            == category_id
        )
    if cash_flow_type is not None:
        filters.append(Transaction.cash_flow_type == cash_flow_type.upper())
    norm_currency = normalize_currency(currency)
    if norm_currency is not None:
        filters.append(func.upper(Transaction.currency) == norm_currency)
    if not include_pending:
        filters.append(Transaction.is_pending.is_(False))
    if not include_excluded:
        filters.append(Transaction.is_excluded.is_(False))
    if search and search.strip():
        pattern = f"%{search.strip()}%"
        filters.append(
            or_(
                Transaction.merchant_name.ilike(pattern),
                Transaction.raw_description.ilike(pattern),
                Transaction.notes.ilike(pattern),
            )
        )

    count_stmt = (
        select(func.count(Transaction.id))
        .select_from(Transaction)
        .join(Account, Transaction.account_id == Account.id)
        .where(*filters)
    )
    total = int((await db.execute(count_stmt)).scalar_one() or 0)

    offset = (page - 1) * page_size
    data_stmt = (
        select(
            Transaction,
            Account.name,
            InstitutionConnection.institution_name,
        )
        .join(Account, Transaction.account_id == Account.id)
        .outerjoin(
            InstitutionConnection,
            Account.connection_id == InstitutionConnection.id,
        )
        .where(*filters)
        .order_by(
            Transaction.posted_date.desc(),
            Transaction.created_at.desc(),
            Transaction.id.desc(),
        )
        .offset(offset)
        .limit(page_size)
    )
    rows = (await db.execute(data_stmt)).all()
    cat_by_id = await _load_household_categories(db, auth.household.id)

    items = [
        _serialize_transaction(tx, acc_name, inst_name, cat_by_id)
        for tx, acc_name, inst_name in rows
    ]
    return TransactionListResponse(
        items=items,
        total=total,
        page=page,
        page_size=page_size,
    )


@router.patch(
    "/{transaction_id}",
    response_model=TransactionOut,
    status_code=status.HTTP_200_OK,
)
async def update_transaction(
    transaction_id: uuid.UUID,
    body: TransactionUpdateRequest,
    auth: AuthContext = Depends(get_auth_context),
    db: AsyncSession = Depends(get_db),
) -> TransactionOut:
    """Apply manual user overrides (category, cash_flow_type, exclusion, notes).

    Sets `category_source = 'USER'` whenever `user_category_id` is assigned so future
    syncs and enrichment runs strictly preserve the override.
    """
    stmt = (
        select(
            Transaction,
            Account.name,
            InstitutionConnection.institution_name,
        )
        .join(Account, Transaction.account_id == Account.id)
        .outerjoin(
            InstitutionConnection,
            Account.connection_id == InstitutionConnection.id,
        )
        .where(
            Transaction.id == transaction_id,
            Account.household_id == auth.household.id,
            Transaction.deleted_at.is_(None),
        )
    )
    row = (await db.execute(stmt)).first()
    if row is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Transaction not found",
        )

    tx, acc_name, inst_name = row
    fields_set = body.model_fields_set

    if "user_category_id" in fields_set:
        if body.user_category_id is not None:
            cat_result = await db.execute(
                select(Category).where(
                    Category.id == body.user_category_id,
                    or_(
                        Category.household_id.is_(None),
                        Category.household_id == auth.household.id,
                    ),
                )
            )
            chosen_cat = cat_result.scalar_one_or_none()
            if chosen_cat is None:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail="Category not found",
                )
            tx.user_category_id = chosen_cat.id
            tx.category_source = CategorySource.USER.value

            # Keep cash_flow_type aligned with chosen category unless explicitly overridden.
            if "cash_flow_type" not in fields_set or body.cash_flow_type is None:
                if chosen_cat.group_type == CategoryGroupType.TRANSFER.value:
                    tx.cash_flow_type = CashFlowType.TRANSFER.value
                elif chosen_cat.group_type == CategoryGroupType.INCOME.value:
                    tx.cash_flow_type = CashFlowType.INCOME.value
                else:
                    tx.cash_flow_type = (
                        CashFlowType.INCOME.value
                        if tx.amount > 0
                        else CashFlowType.EXPENSE.value
                    )
        else:
            tx.user_category_id = None
            if tx.category_source == CategorySource.USER.value:
                tx.category_source = (
                    CategorySource.RULE.value if tx.auto_category_id else None
                )

    if "cash_flow_type" in fields_set and body.cash_flow_type is not None:
        tx.cash_flow_type = body.cash_flow_type
    if "is_excluded" in fields_set and body.is_excluded is not None:
        tx.is_excluded = body.is_excluded
    if "notes" in fields_set:
        tx.notes = body.notes

    await db.commit()
    await db.refresh(tx)
    cat_by_id = await _load_household_categories(db, auth.household.id)
    return _serialize_transaction(tx, acc_name, inst_name, cat_by_id)
