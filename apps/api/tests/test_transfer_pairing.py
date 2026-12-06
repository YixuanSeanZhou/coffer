"""Unit tests for +/-5 business day internal transfer & credit card payment pairing."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Any, Callable

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.transfer_pairing import business_days_between, pair_internal_transfers
from app.models.category import Category
from app.models.enums import AccountType, CashFlowType, CategorySource
from app.models.household import Household, User


def test_business_days_between_skips_weekends() -> None:
    # Mon 2026-03-02 -> Thu 2026-03-05 = 3 business days
    assert business_days_between(date(2026, 3, 2), date(2026, 3, 5)) == 3
    # Fri 2026-03-06 -> Mon 2026-03-09 = 1 business day (Sat/Sun skipped)
    assert business_days_between(date(2026, 3, 6), date(2026, 3, 9)) == 1
    # Fri 2026-03-06 -> Fri 2026-03-13 = 5 business days
    assert business_days_between(date(2026, 3, 6), date(2026, 3, 13)) == 5
    # Mon 2026-03-02 -> Wed 2026-03-11 = 7 business days
    assert business_days_between(date(2026, 3, 2), date(2026, 3, 11)) == 7
    # Symmetric regardless of order
    assert business_days_between(date(2026, 3, 11), date(2026, 3, 2)) == 7
    assert business_days_between(date(2026, 3, 2), date(2026, 3, 2)) == 0


@pytest.mark.asyncio
async def test_pairs_checking_outflow_and_credit_card_inflow_3_business_days_apart(
    db_session: AsyncSession,
    household_a: tuple[User, Household],
    system_categories: dict[str, Category],
    make_account: Callable[..., Any],
    make_transaction: Callable[..., Any],
) -> None:
    _, household = household_a
    checking = await make_account(
        household.id,
        name="Chase Checking",
        account_type=AccountType.DEPOSITORY.value,
        subtype="checking",
    )
    credit_card = await make_account(
        household.id,
        name="Chase Sapphire Preferred",
        account_type=AccountType.CREDIT.value,
        subtype="credit card",
    )

    # Monday 2026-03-02 checking outflow -500.00; Thursday 2026-03-05 credit card inflow +500.00
    tx_out = await make_transaction(
        checking.id,
        posted_date=date(2026, 3, 2),
        amount=Decimal("-500.0000"),
        raw_description="CHASE CREDIT CRD AUTOPAY",
        merchant_name="Chase Card Services",
        plaid_pfc_primary="LOAN_PAYMENTS",
        plaid_pfc_detailed="LOAN_PAYMENTS_CREDIT_CARD_PAYMENT",
    )
    tx_in = await make_transaction(
        credit_card.id,
        posted_date=date(2026, 3, 5),
        amount=Decimal("500.0000"),
        raw_description="PAYMENT THANK YOU - AUTOPAY",
        merchant_name="Chase Card Services",
        plaid_pfc_primary="LOAN_PAYMENTS",
        plaid_pfc_detailed="LOAN_PAYMENTS_CREDIT_CARD_PAYMENT",
    )

    matched = await pair_internal_transfers(db_session, household.id)
    await db_session.commit()
    await db_session.refresh(tx_out)
    await db_session.refresh(tx_in)

    assert matched == 1
    assert tx_out.transfer_pair_id == tx_in.id
    assert tx_in.transfer_pair_id == tx_out.id
    assert tx_out.cash_flow_type == CashFlowType.TRANSFER.value
    assert tx_in.cash_flow_type == CashFlowType.TRANSFER.value
    assert tx_out.auto_category_id == system_categories["Credit Card Payment"].id
    assert tx_in.auto_category_id == system_categories["Credit Card Payment"].id
    assert tx_out.category_source == CategorySource.RULE.value
    assert tx_in.category_source == CategorySource.RULE.value


@pytest.mark.asyncio
async def test_pairs_across_weekend_at_5_business_day_boundary(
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
        subtype="checking",
    )
    savings = await make_account(
        household.id,
        name="High Yield Savings",
        account_type=AccountType.DEPOSITORY.value,
        subtype="savings",
    )

    # Fri 2026-03-06 -> Fri 2026-03-13 = 7 calendar days, exactly 5 business days
    tx_out = await make_transaction(
        checking.id,
        posted_date=date(2026, 3, 6),
        amount=Decimal("-1000.0000"),
        raw_description="ONLINE TRANSFER TO SAVINGS",
    )
    tx_in = await make_transaction(
        savings.id,
        posted_date=date(2026, 3, 13),
        amount=Decimal("1000.0000"),
        raw_description="ONLINE TRANSFER FROM CHECKING",
    )

    matched = await pair_internal_transfers(db_session, household.id)
    await db_session.commit()
    await db_session.refresh(tx_out)
    await db_session.refresh(tx_in)

    assert matched == 1
    assert tx_out.transfer_pair_id == tx_in.id
    assert tx_in.transfer_pair_id == tx_out.id
    assert tx_out.cash_flow_type == CashFlowType.TRANSFER.value
    assert tx_in.cash_flow_type == CashFlowType.TRANSFER.value
    assert tx_out.auto_category_id == system_categories["Internal Transfer"].id
    assert tx_in.auto_category_id == system_categories["Internal Transfer"].id


@pytest.mark.asyncio
async def test_does_not_pair_transactions_7_business_days_apart(
    db_session: AsyncSession,
    household_a: tuple[User, Household],
    make_account: Callable[..., Any],
    make_transaction: Callable[..., Any],
) -> None:
    _, household = household_a
    checking = await make_account(
        household.id,
        name="Checking",
        account_type=AccountType.DEPOSITORY.value,
    )
    credit_card = await make_account(
        household.id,
        name="Credit Card",
        account_type=AccountType.CREDIT.value,
    )

    # Mon 2026-03-02 -> Wed 2026-03-11 = 7 business days (> 5 business day window)
    tx_out = await make_transaction(
        checking.id,
        posted_date=date(2026, 3, 2),
        amount=Decimal("-500.0000"),
        raw_description="CHASE CREDIT CRD AUTOPAY",
    )
    tx_in = await make_transaction(
        credit_card.id,
        posted_date=date(2026, 3, 11),
        amount=Decimal("500.0000"),
        raw_description="PAYMENT THANK YOU",
    )

    matched = await pair_internal_transfers(db_session, household.id)
    await db_session.commit()
    await db_session.refresh(tx_out)
    await db_session.refresh(tx_in)

    assert matched == 0
    assert tx_out.transfer_pair_id is None
    assert tx_in.transfer_pair_id is None
    assert tx_out.cash_flow_type == CashFlowType.EXPENSE.value
    assert tx_in.cash_flow_type == CashFlowType.INCOME.value


@pytest.mark.asyncio
async def test_does_not_pair_transactions_in_same_account(
    db_session: AsyncSession,
    household_a: tuple[User, Household],
    make_account: Callable[..., Any],
    make_transaction: Callable[..., Any],
) -> None:
    _, household = household_a
    checking = await make_account(
        household.id,
        name="Checking",
        account_type=AccountType.DEPOSITORY.value,
    )
    # Create a second account so household passes the >= 2 accounts check
    await make_account(
        household.id,
        name="Savings",
        account_type=AccountType.DEPOSITORY.value,
        subtype="savings",
    )

    # Same account, opposite signs on the same day (e.g., merchant refund) -> NOT a transfer
    tx_out = await make_transaction(
        checking.id,
        posted_date=date(2026, 3, 4),
        amount=Decimal("-500.0000"),
        raw_description="MERCHANT PURCHASE",
    )
    tx_in = await make_transaction(
        checking.id,
        posted_date=date(2026, 3, 4),
        amount=Decimal("500.0000"),
        raw_description="MERCHANT REFUND",
    )

    matched = await pair_internal_transfers(db_session, household.id)
    await db_session.commit()
    await db_session.refresh(tx_out)
    await db_session.refresh(tx_in)

    assert matched == 0
    assert tx_out.transfer_pair_id is None
    assert tx_in.transfer_pair_id is None


@pytest.mark.asyncio
async def test_does_not_pair_across_different_households_or_user_non_transfer_override(
    db_session: AsyncSession,
    household_a: tuple[User, Household],
    household_b: tuple[User, Household],
    system_categories: dict[str, Category],
    make_account: Callable[..., Any],
    make_transaction: Callable[..., Any],
) -> None:
    _, hh_a = household_a
    _, hh_b = household_b

    acc_a1 = await make_account(hh_a.id, name="A Checking", account_type=AccountType.DEPOSITORY.value)
    acc_a2 = await make_account(hh_a.id, name="A Credit", account_type=AccountType.CREDIT.value)
    acc_b1 = await make_account(hh_b.id, name="B Credit", account_type=AccountType.CREDIT.value)

    # Cross-household equal/opposite amounts must NEVER pair
    tx_a_out = await make_transaction(
        acc_a1.id,
        posted_date=date(2026, 3, 2),
        amount=Decimal("-250.0000"),
        raw_description="ACH TRANSFER",
    )
    tx_b_in = await make_transaction(
        acc_b1.id,
        posted_date=date(2026, 3, 3),
        amount=Decimal("250.0000"),
        raw_description="ACH TRANSFER",
    )

    # User-overridden non-transfer category within Household A must be skipped
    groceries_cat = system_categories["Groceries"]
    tx_user_out = await make_transaction(
        acc_a1.id,
        posted_date=date(2026, 3, 2),
        amount=Decimal("-300.0000"),
        raw_description="COSTCO REBATE",
        user_category_id=groceries_cat.id,
        category_source=CategorySource.USER.value,
        cash_flow_type=CashFlowType.EXPENSE.value,
    )
    tx_a2_in = await make_transaction(
        acc_a2.id,
        posted_date=date(2026, 3, 3),
        amount=Decimal("300.0000"),
        raw_description="CREDIT ADJUSTMENT",
    )

    matched = await pair_internal_transfers(db_session, hh_a.id)
    await db_session.commit()
    for tx in (tx_a_out, tx_b_in, tx_user_out, tx_a2_in):
        await db_session.refresh(tx)

    assert matched == 0
    assert tx_a_out.transfer_pair_id is None
    assert tx_b_in.transfer_pair_id is None
    assert tx_user_out.transfer_pair_id is None
    assert tx_user_out.user_category_id == groceries_cat.id
    assert tx_user_out.cash_flow_type == CashFlowType.EXPENSE.value
