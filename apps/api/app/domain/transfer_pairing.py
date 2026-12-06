"""Internal transfer & credit card payment matching engine.

Pairs equal-magnitude, opposite-sign transactions occurring across distinct accounts
within the same household within a configurable business-day window (default 5 business days).
"""

from __future__ import annotations

import re
import uuid
from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.seed import seed_system_categories
from app.models.account import Account
from app.models.category import Category
from app.models.enums import (
    AccountType,
    CashFlowType,
    CategoryGroupType,
    CategorySource,
)
from app.models.transaction import Transaction

_CREDIT_CARD_PAYMENT_RE = re.compile(
    r"(credit\s*card|card\s*pymt|card\s*payment|autopay|auto\s*pay|epay|epayment|"
    r"online\s*pymt|payment\s*thank\s*you|payment\s*received|chase\s*card|"
    r"amex|american\s*express|citi\s*card|capital\s*one|discover\s*e-?payment|"
    r"barclaycard|apple\s*card)",
    re.IGNORECASE,
)

_TRANSFER_KEYWORD_RE = re.compile(
    r"(transfer|xfer|ach\s*(credit|debit|transfer)?|internal|savings|checking|"
    r"wire|venmo|zelle|bill\s*pay|payment|brokerage|vanguard|fidelity|schwab)",
    re.IGNORECASE,
)


def business_days_between(d1: date, d2: date) -> int:
    """Return the count of weekdays (Mon-Fri) between two dates."""
    if d1 == d2:
        return 0
    start, end = (d1, d2) if d1 < d2 else (d2, d1)
    days = 0
    cur = start
    while cur < end:
        cur += timedelta(days=1)
        if cur.weekday() < 5:
            days += 1
    return days


def _tx_text(tx: Transaction) -> str:
    return f"{tx.merchant_name or ''} {tx.raw_description or ''}".strip()


def _is_credit_card_payment_pair(
    tx_a: Transaction,
    acc_a: Account,
    tx_b: Transaction,
    acc_b: Account,
) -> bool:
    if AccountType.CREDIT.value in {acc_a.type, acc_b.type}:
        return True
    for tx in (tx_a, tx_b):
        if tx.plaid_pfc_detailed == "LOAN_PAYMENTS_CREDIT_CARD_PAYMENT":
            return True
        if _CREDIT_CARD_PAYMENT_RE.search(_tx_text(tx)):
            return True
    return False


def _has_transfer_signal(tx: Transaction) -> bool:
    if tx.plaid_pfc_primary in {"TRANSFER_IN", "TRANSFER_OUT", "LOAN_PAYMENTS"}:
        return True
    text = _tx_text(tx)
    return bool(_CREDIT_CARD_PAYMENT_RE.search(text) or _TRANSFER_KEYWORD_RE.search(text))


async def pair_internal_transfers(
    db: AsyncSession,
    household_id: uuid.UUID,
    max_business_days: int = 5,
) -> int:
    """Match unpaired opposite-sign transactions across accounts in a household.

    Returns the number of transfer pairs matched.
    """
    # Load categories visible to this household (seed system defaults if empty).
    cat_result = await db.execute(
        select(Category).where(
            or_(Category.household_id.is_(None), Category.household_id == household_id)
        )
    )
    categories = list(cat_result.scalars().all())
    if not any(c.household_id is None for c in categories):
        await seed_system_categories(db)
        cat_result = await db.execute(
            select(Category).where(
                or_(
                    Category.household_id.is_(None),
                    Category.household_id == household_id,
                )
            )
        )
        categories = list(cat_result.scalars().all())

    cat_by_id: dict[uuid.UUID, Category] = {c.id: c for c in categories}
    sys_cat_by_name: dict[str, Category] = {
        c.name: c for c in categories if c.household_id is None
    }
    cc_payment_cat = sys_cat_by_name.get("Credit Card Payment")
    internal_transfer_cat = sys_cat_by_name.get("Internal Transfer")
    investment_transfer_cat = sys_cat_by_name.get("Investment Transfer")

    # Fetch accounts owned by this household.
    acc_result = await db.execute(
        select(Account).where(Account.household_id == household_id)
    )
    accounts = list(acc_result.scalars().all())
    if len(accounts) < 2:
        return 0
    acc_by_id: dict[uuid.UUID, Account] = {a.id: a for a in accounts}

    # Fetch non-deleted, unpaired transactions across all household accounts.
    tx_result = await db.execute(
        select(Transaction)
        .join(Account, Transaction.account_id == Account.id)
        .where(
            Account.household_id == household_id,
            Transaction.deleted_at.is_(None),
            Transaction.transfer_pair_id.is_(None),
        )
    )
    candidates = list(tx_result.scalars().all())
    if len(candidates) < 2:
        return 0

    # Filter out transactions explicitly overridden by user to a non-transfer category.
    eligible: list[Transaction] = []
    for tx in candidates:
        if tx.amount == Decimal("0"):
            continue
        if tx.category_source == CategorySource.USER.value:
            user_cat = cat_by_id.get(tx.user_category_id) if tx.user_category_id else None
            if (
                user_cat is not None
                and user_cat.group_type != CategoryGroupType.TRANSFER.value
            ) or (
                user_cat is None
                and tx.cash_flow_type != CashFlowType.TRANSFER.value
            ):
                continue
        eligible.append(tx)

    # Bucket by exact (currency, absolute amount) for O(N) lookup and strict currency isolation.
    outflows_by_key: dict[tuple[str, Decimal], list[Transaction]] = defaultdict(list)
    inflows_by_key: dict[tuple[str, Decimal], list[Transaction]] = defaultdict(list)
    for tx in eligible:
        amt = tx.amount
        tx_currency = (tx.currency or "USD").strip().upper()
        if amt < 0:
            outflows_by_key[(tx_currency, -amt)].append(tx)
        elif amt > 0:
            inflows_by_key[(tx_currency, amt)].append(tx)

    # Max calendar span that could still be <= max_business_days (plus weekend buffer).
    max_calendar_days = max_business_days + (max_business_days // 5 + 2) * 2

    # Build scored candidate pairs: (score_tuple, out_tx, in_tx)
    scored_pairs: list[tuple[tuple[int, int, int, int, str, str], Transaction, Transaction]] = []
    for key, outflows in outflows_by_key.items():
        inflows = inflows_by_key.get(key)
        if not inflows:
            continue
        for out_tx in outflows:
            out_acc = acc_by_id[out_tx.account_id]
            out_cur = (out_tx.currency or "USD").strip().upper()
            for in_tx in inflows:
                if out_tx.account_id == in_tx.account_id:
                    continue
                if out_cur != (in_tx.currency or "USD").strip().upper():
                    continue
                if out_tx.amount != -in_tx.amount:
                    continue
                cal_days = abs((in_tx.posted_date - out_tx.posted_date).days)
                if cal_days > max_calendar_days:
                    continue
                bdays = business_days_between(out_tx.posted_date, in_tx.posted_date)
                if bdays > max_business_days:
                    continue

                in_acc = acc_by_id[in_tx.account_id]
                # Never cancel checking <-> investment/brokerage transfers; contributions into
                # brokerage/investment accounts should flow visibly from Income -> Investments.
                if AccountType.INVESTMENT.value in {out_acc.type, in_acc.type}:
                    continue
                is_cc = _is_credit_card_payment_pair(out_tx, out_acc, in_tx, in_acc)
                out_sig = _has_transfer_signal(out_tx)
                in_sig = _has_transfer_signal(in_tx)
                if is_cc or (out_sig and in_sig):
                    keyword_rank = 0
                elif out_sig or in_sig:
                    keyword_rank = 1
                else:
                    keyword_rank = 2

                # Prefer outflow posting on or before inflow (standard ACH settlement order).
                direction_rank = 0 if in_tx.posted_date >= out_tx.posted_date else 1
                score = (
                    bdays,
                    cal_days,
                    keyword_rank,
                    direction_rank,
                    str(out_tx.id),
                    str(in_tx.id),
                )
                scored_pairs.append((score, out_tx, in_tx))

    if not scored_pairs:
        return 0

    scored_pairs.sort(key=lambda item: item[0])

    matched_ids: set[uuid.UUID] = set()
    pairs_matched = 0

    for _, out_tx, in_tx in scored_pairs:
        if out_tx.id in matched_ids or in_tx.id in matched_ids:
            continue

        out_acc = acc_by_id[out_tx.account_id]
        in_acc = acc_by_id[in_tx.account_id]

        if _is_credit_card_payment_pair(out_tx, out_acc, in_tx, in_acc):
            target_cat = cc_payment_cat or internal_transfer_cat
        elif AccountType.INVESTMENT.value in {out_acc.type, in_acc.type}:
            target_cat = investment_transfer_cat or internal_transfer_cat
        else:
            target_cat = internal_transfer_cat

        out_tx.transfer_pair_id = in_tx.id
        in_tx.transfer_pair_id = out_tx.id
        out_tx.cash_flow_type = CashFlowType.TRANSFER.value
        in_tx.cash_flow_type = CashFlowType.TRANSFER.value

        if target_cat is not None:
            out_tx.auto_category_id = target_cat.id
            in_tx.auto_category_id = target_cat.id

        if out_tx.category_source != CategorySource.USER.value:
            out_tx.category_source = CategorySource.RULE.value
        if in_tx.category_source != CategorySource.USER.value:
            in_tx.category_source = CategorySource.RULE.value

        matched_ids.add(out_tx.id)
        matched_ids.add(in_tx.id)
        pairs_matched += 1

    await db.flush()
    return pairs_matched
