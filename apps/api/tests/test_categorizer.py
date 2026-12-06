"""Unit tests for PII scrubbing, Tier-1 rules/PFCv2, Tier-2 LLM redaction, and user override preservation."""

from __future__ import annotations

import json
from datetime import date
from decimal import Decimal
from typing import Any, Callable

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.domain.categorizer import categorize_household_transactions, scrub_pii
from app.models.category import Category
from app.models.enums import AccountType, CashFlowType, CategorySource
from app.models.household import Household, User


class TestPiiScrubbing:
    """Verify deterministic PII redaction prior to any external LLM call."""

    def test_scrub_pii_strips_ssn_email_phone_account_numbers_and_ach_names(self) -> None:
        raw = (
            "ZELLE PAYMENT TO JOHN DOE SSN 123-45-6789 "
            "EMAIL john.doe@example.com PHONE (415) 555-0199 "
            "ACCT 9876543210 CARD 4111-2222-3333-4444"
        )
        cleaned = scrub_pii(raw)

        assert "123-45-6789" not in cleaned
        assert "john.doe@example.com" not in cleaned
        assert "415" not in cleaned
        assert "555-0199" not in cleaned
        assert "9876543210" not in cleaned
        assert "4111-2222-3333-4444" not in cleaned
        assert "JOHN DOE" not in cleaned

        assert "[REDACTED_SSN]" in cleaned
        assert "[REDACTED_EMAIL]" in cleaned
        assert "[REDACTED_PHONE]" in cleaned
        assert "[REDACTED_NUMBER]" in cleaned
        assert "[REDACTED_ACCOUNT]" in cleaned
        assert "TO [REDACTED_NAME]" in cleaned

    def test_scrub_pii_preserves_merchant_name_and_short_store_numbers(self) -> None:
        merchant = "WHOLE FOODS MARKET #1024"
        assert scrub_pii(merchant) == "WHOLE FOODS MARKET #1024"

        # 6-digit store/reference numbers get scrubbed while merchant name remains intact
        shell_desc = "SHELL OIL 574421"
        cleaned_shell = scrub_pii(shell_desc)
        assert "SHELL OIL" in cleaned_shell
        assert "574421" not in cleaned_shell
        assert "[REDACTED_NUMBER]" in cleaned_shell

        # Generic merchant phrases like "TO GO" are not falsely scrubbed as person names
        assert scrub_pii("SUSHI TO GO") == "SUSHI TO GO"

        # ACH FROM personal name is scrubbed while ACH prefix remains
        ach = "ACH CREDIT FROM JANE MARIE SMITH REF 1234567"
        cleaned_ach = scrub_pii(ach)
        assert "JANE" not in cleaned_ach
        assert "SMITH" not in cleaned_ach
        assert "1234567" not in cleaned_ach
        assert "ACH CREDIT FROM [REDACTED_NAME]" in cleaned_ach


@pytest.mark.asyncio
async def test_tier1_plaid_pfcv2_and_merchant_rules_assign_expected_categories(
    db_session: AsyncSession,
    household_a: tuple[User, Household],
    system_categories: dict[str, Category],
    make_account: Callable[..., Any],
    make_transaction: Callable[..., Any],
) -> None:
    _, household = household_a
    acc = await make_account(household.id, name="Primary Card")

    # 1. Deterministic merchant rule matches
    tx_groceries = await make_transaction(
        acc.id,
        posted_date=date(2026, 3, 10),
        amount=Decimal("-142.3500"),
        raw_description="WHOLE FOODS MARKET #1024",
        merchant_name="Whole Foods Market",
    )
    tx_netflix = await make_transaction(
        acc.id,
        posted_date=date(2026, 3, 11),
        amount=Decimal("-22.9900"),
        raw_description="NETFLIX.COM",
        merchant_name="Netflix",
    )
    tx_payroll = await make_transaction(
        acc.id,
        posted_date=date(2026, 3, 1),
        amount=Decimal("4250.0000"),
        raw_description="ACME CORP PAYROLL DIRECT DEP",
        merchant_name="Acme Corp Payroll",
    )
    tx_uber_ride = await make_transaction(
        acc.id,
        posted_date=date(2026, 3, 12),
        amount=Decimal("-24.5000"),
        raw_description="UBER TRIP HELP.UBER.COM",
        merchant_name="Uber",
    )
    tx_uber_eats = await make_transaction(
        acc.id,
        posted_date=date(2026, 3, 12),
        amount=Decimal("-31.2000"),
        raw_description="UBER EATS ORDER",
        merchant_name="Uber Eats",
    )

    # 2. Plaid PFCv2 detailed & primary matches (no merchant regex rule)
    tx_pfc_detailed = await make_transaction(
        acc.id,
        posted_date=date(2026, 3, 13),
        amount=Decimal("-86.0000"),
        raw_description="OSTERIA MOZZA",
        merchant_name="Osteria Mozza",
        plaid_pfc_primary="FOOD_AND_DRINK",
        plaid_pfc_detailed="FOOD_AND_DRINK_RESTAURANT",
    )
    tx_pfc_primary_only = await make_transaction(
        acc.id,
        posted_date=date(2026, 3, 14),
        amount=Decimal("-120.0000"),
        raw_description="DOWNTOWN CLINIC LLC",
        merchant_name="Downtown Clinic",
        plaid_pfc_primary="MEDICAL",
        plaid_pfc_detailed=None,
    )

    # 3. Unmatched fallback -> Uncategorized
    tx_unknown = await make_transaction(
        acc.id,
        posted_date=date(2026, 3, 15),
        amount=Decimal("-19.0000"),
        raw_description="MYSTERY VENDOR XYZ",
        merchant_name=None,
    )

    count = await categorize_household_transactions(db_session, household.id)
    await db_session.commit()
    for tx in (
        tx_groceries,
        tx_netflix,
        tx_payroll,
        tx_uber_ride,
        tx_uber_eats,
        tx_pfc_detailed,
        tx_pfc_primary_only,
        tx_unknown,
    ):
        await db_session.refresh(tx)

    assert count == 7  # 7 matched by Tier-1; tx_unknown falls back to Uncategorized

    assert tx_groceries.auto_category_id == system_categories["Groceries"].id
    assert tx_groceries.category_source == CategorySource.RULE.value
    assert tx_groceries.cash_flow_type == CashFlowType.EXPENSE.value

    assert tx_netflix.auto_category_id == system_categories["Phone & Subscriptions"].id
    assert tx_netflix.category_source == CategorySource.RULE.value

    assert tx_payroll.auto_category_id == system_categories["Salary & Payroll"].id
    assert tx_payroll.category_source == CategorySource.RULE.value
    assert tx_payroll.cash_flow_type == CashFlowType.INCOME.value

    assert tx_uber_ride.auto_category_id == system_categories["Transportation & Gas"].id
    assert tx_uber_eats.auto_category_id == system_categories["Dining & Coffee"].id

    assert tx_pfc_detailed.auto_category_id == system_categories["Dining & Coffee"].id
    assert tx_pfc_detailed.category_source == CategorySource.PLAID.value

    assert tx_pfc_primary_only.auto_category_id == system_categories["Health & Fitness"].id
    assert tx_pfc_primary_only.category_source == CategorySource.PLAID.value

    assert tx_unknown.auto_category_id == system_categories["Uncategorized"].id


@pytest.mark.asyncio
async def test_user_overridden_transactions_are_never_overwritten(
    db_session: AsyncSession,
    household_a: tuple[User, Household],
    system_categories: dict[str, Category],
    make_account: Callable[..., Any],
    make_transaction: Callable[..., Any],
) -> None:
    _, household = household_a
    acc = await make_account(household.id, name="Checking")

    travel_cat = system_categories["Travel & Flights"]
    # Matches Whole Foods rule AND Groceries PFCv2, yet manually overridden by USER!
    tx_user = await make_transaction(
        acc.id,
        posted_date=date(2026, 3, 10),
        amount=Decimal("-88.0000"),
        raw_description="WHOLE FOODS MARKET #1024",
        merchant_name="Whole Foods Market",
        plaid_pfc_primary="FOOD_AND_DRINK",
        plaid_pfc_detailed="FOOD_AND_DRINK_GROCERIES",
        auto_category_id=None,
        user_category_id=travel_cat.id,
        category_source=CategorySource.USER.value,
        cash_flow_type=CashFlowType.EXPENSE.value,
        notes="Road trip snacks",
    )

    count = await categorize_household_transactions(db_session, household.id)
    await db_session.commit()
    await db_session.refresh(tx_user)

    assert count == 0
    assert tx_user.user_category_id == travel_cat.id
    assert tx_user.auto_category_id is None
    assert tx_user.category_source == CategorySource.USER.value
    assert tx_user.notes == "Road trip snacks"


@pytest.mark.asyncio
async def test_tier2_llm_fallback_scrubs_pii_before_outbound_request(
    db_session: AsyncSession,
    household_a: tuple[User, Household],
    system_categories: dict[str, Category],
    make_account: Callable[..., Any],
    make_transaction: Callable[..., Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, household = household_a
    acc = await make_account(household.id, name="Checking")

    tx = await make_transaction(
        acc.id,
        posted_date=date(2026, 3, 15),
        amount=Decimal("-75.0000"),
        raw_description=(
            "ARTISAN BAKERY TO JOHN DOE 123-45-6789 "
            "john@example.com ACCT 99887766"
        ),
        merchant_name="Artisan Bakery",
    )

    monkeypatch.setattr(settings, "llm_provider", "openai")
    monkeypatch.setattr(settings, "llm_api_key", "sk-test-zdr-key")

    captured_payloads: list[dict[str, Any]] = []

    async def fake_post(
        self: httpx.AsyncClient,
        url: str,
        *,
        headers: dict[str, str] | None = None,
        json: dict[str, Any] | None = None,
        **_kwargs: Any,
    ) -> httpx.Response:
        assert "openai.com" in url
        assert json is not None
        captured_payloads.append(json)
        content = {str(tx.id): "Dining & Coffee"}
        return httpx.Response(
            status_code=200,
            request=httpx.Request("POST", url),
            json={"choices": [{"message": {"content": json_dumps(content)}}]},
        )

    json_dumps = json.dumps
    monkeypatch.setattr(httpx.AsyncClient, "post", fake_post)

    count = await categorize_household_transactions(db_session, household.id)
    await db_session.commit()
    await db_session.refresh(tx)

    assert count == 1
    assert len(captured_payloads) == 1

    outbound_user_msg = captured_payloads[0]["messages"][1]["content"]
    assert "123-45-6789" not in outbound_user_msg
    assert "john@example.com" not in outbound_user_msg
    assert "99887766" not in outbound_user_msg
    assert "JOHN DOE" not in outbound_user_msg
    assert "Artisan Bakery" in outbound_user_msg
    assert "[REDACTED_SSN]" in outbound_user_msg
    assert "[REDACTED_EMAIL]" in outbound_user_msg
    assert "[REDACTED_NUMBER]" in outbound_user_msg
    assert "[REDACTED_NAME]" in outbound_user_msg

    assert tx.auto_category_id == system_categories["Dining & Coffee"].id
    assert tx.category_source == CategorySource.AI.value
    assert tx.ai_enrichment is not None
    assert tx.ai_enrichment["suggested_category"] == "Dining & Coffee"
    assert "123-45-6789" not in tx.ai_enrichment["scrubbed_description"]


@pytest.mark.asyncio
async def test_positive_expense_refund_and_abbreviated_interest_classified_accurately(
    db_session: AsyncSession,
    household_a: tuple[User, Household],
    system_categories: dict[str, Category],
    make_account: Callable[..., Any],
    make_transaction: Callable[..., Any],
) -> None:
    """Positive inflows on expense categories map to Refunds & Reimbursements; INTRST PYMNT maps to Dividends & Interest."""
    _, household = household_a
    acc_chk = await make_account(household.id, name="Checking")
    acc_sav = await make_account(household.id, name="Savings", subtype="savings")

    tx_flight_refund = await make_transaction(
        acc_chk.id,
        posted_date=date(2026, 11, 8),
        amount=Decimal("500.0000"),
        raw_description="United Airlines",
        merchant_name="United Airlines",
        plaid_pfc_primary="TRAVEL",
        plaid_pfc_detailed="TRAVEL_FLIGHTS",
    )
    tx_interest = await make_transaction(
        acc_sav.id,
        posted_date=date(2026, 11, 5),
        amount=Decimal("4.2200"),
        raw_description="INTRST PYMNT",
        merchant_name=None,
        plaid_pfc_primary="TRANSFER_IN",
        plaid_pfc_detailed="TRANSFER_IN_OTHER_TRANSFER_IN",
    )

    count = await categorize_household_transactions(db_session, household.id)
    await db_session.commit()
    await db_session.refresh(tx_flight_refund)
    await db_session.refresh(tx_interest)

    assert count == 2
    assert tx_flight_refund.auto_category_id == system_categories["Refunds & Reimbursements"].id
    assert tx_flight_refund.cash_flow_type == CashFlowType.INCOME.value
    assert tx_flight_refund.ai_enrichment is not None
    assert tx_flight_refund.ai_enrichment["refund_for_category"] == "Travel & Flights"

    assert tx_interest.auto_category_id == system_categories["Dividends & Interest"].id
    assert tx_interest.cash_flow_type == CashFlowType.INCOME.value


@pytest.mark.asyncio
async def test_credit_card_autopayment_is_transfer_and_not_double_counted(
    db_session: AsyncSession,
    household_a: tuple[User, Household],
    system_categories: dict[str, Category],
    make_account: Callable[..., Any],
    make_transaction: Callable[..., Any],
) -> None:
    """Credit card autopayments (even if Plaid tags LOAN_PAYMENTS_OTHER_PAYMENT) must be TRANSFER."""
    _, household = household_a
    acc_cc = await make_account(
        household.id,
        name="Plaid Credit Card",
        account_type="CREDIT",
        subtype="credit card",
    )

    tx_autopay = await make_transaction(
        acc_cc.id,
        posted_date=date(2026, 11, 19),
        amount=Decimal("-2078.5000"),
        raw_description="AUTOMATIC PAYMENT - THANK",
        merchant_name=None,
        plaid_pfc_primary="LOAN_PAYMENTS",
        plaid_pfc_detailed="LOAN_PAYMENTS_OTHER_PAYMENT",
    )
    tx_generic_cc_loan = await make_transaction(
        acc_cc.id,
        posted_date=date(2026, 11, 20),
        amount=Decimal("-400.0000"),
        raw_description="EPAYMENT RECEIVED",
        merchant_name=None,
        plaid_pfc_primary="LOAN_PAYMENTS",
        plaid_pfc_detailed="LOAN_PAYMENTS_OTHER_PAYMENT",
    )

    count = await categorize_household_transactions(db_session, household.id)
    await db_session.commit()
    await db_session.refresh(tx_autopay)
    await db_session.refresh(tx_generic_cc_loan)

    assert count == 2
    assert tx_autopay.auto_category_id == system_categories["Credit Card Payment"].id
    assert tx_autopay.cash_flow_type == CashFlowType.TRANSFER.value
    assert tx_generic_cc_loan.auto_category_id == system_categories["Credit Card Payment"].id
    assert tx_generic_cc_loan.cash_flow_type == CashFlowType.TRANSFER.value


@pytest.mark.asyncio
async def test_cloud_dev_ai_and_work_business_categories_and_rule_upgrade(
    db_session: AsyncSession,
    household_a: tuple[User, Household],
    system_categories: dict[str, Category],
    make_account: Callable[..., Any],
    make_transaction: Callable[..., Any],
) -> None:
    """Google One, AWS, AI/dev tools route to Cloud, Dev & AI Tools; office/work routes to Work & Business."""
    _, household = household_a
    acc = await make_account(household.id, name="Main Card", account_type="CREDIT")

    # Existing Google One previously auto-tagged by Plaid as Entertainment & Media -> should upgrade!
    tx_google_one = await make_transaction(
        acc.id,
        posted_date=date(2026, 11, 10),
        amount=Decimal("-9.9900"),
        raw_description="GOOGLE *Google One g.co/helppay#",
        merchant_name="Google One",
        plaid_pfc_primary="ENTERTAINMENT",
        plaid_pfc_detailed="ENTERTAINMENT_OTHER_ENTERTAINMENT",
        auto_category_id=system_categories["Entertainment & Media"].id,
        category_source=CategorySource.PLAID.value,
    )
    # AWS must match Cloud, Dev & AI Tools rather than Shopping & Retail (Amazon)
    tx_aws = await make_transaction(
        acc.id,
        posted_date=date(2026, 11, 11),
        amount=Decimal("-42.1500"),
        raw_description="AMAZON WEB SERVICES AWS.AMAZON.CO",
        merchant_name="Amazon Web Services",
    )
    tx_cursor = await make_transaction(
        acc.id,
        posted_date=date(2026, 11, 12),
        amount=Decimal("-20.0000"),
        raw_description="CURSOR, AI POWERED IDE",
        merchant_name="Cursor",
    )
    # Work & Business via merchant rule + Plaid PFCv2
    tx_wework = await make_transaction(
        acc.id,
        posted_date=date(2026, 11, 13),
        amount=Decimal("-150.0000"),
        raw_description="WEWORK COWORKING DAY PASS",
        merchant_name="WeWork",
    )
    tx_office_pfc = await make_transaction(
        acc.id,
        posted_date=date(2026, 11, 14),
        amount=Decimal("-38.5000"),
        raw_description="ACME DESK STAND",
        merchant_name=None,
        plaid_pfc_primary="GENERAL_MERCHANDISE",
        plaid_pfc_detailed="GENERAL_MERCHANDISE_OFFICE_SUPPLIES",
    )
    # User-overridden Google One must NEVER be overwritten by rule upgrade
    tx_user_override = await make_transaction(
        acc.id,
        posted_date=date(2026, 11, 15),
        amount=Decimal("-1.9900"),
        raw_description="GOOGLE *Google One",
        merchant_name="Google One",
        auto_category_id=system_categories["Entertainment & Media"].id,
        user_category_id=system_categories["Personal Care"].id,
        category_source=CategorySource.USER.value,
    )

    count = await categorize_household_transactions(db_session, household.id)
    await db_session.commit()

    for tx in (
        tx_google_one,
        tx_aws,
        tx_cursor,
        tx_wework,
        tx_office_pfc,
        tx_user_override,
    ):
        await db_session.refresh(tx)

    assert count == 5
    assert tx_google_one.auto_category_id == system_categories["Cloud, Dev & AI Tools"].id
    assert tx_google_one.category_source == CategorySource.RULE.value
    assert tx_aws.auto_category_id == system_categories["Cloud, Dev & AI Tools"].id
    assert tx_cursor.auto_category_id == system_categories["Cloud, Dev & AI Tools"].id
    assert tx_wework.auto_category_id == system_categories["Work & Business"].id
    assert tx_office_pfc.auto_category_id == system_categories["Work & Business"].id
    assert tx_user_override.user_category_id == system_categories["Personal Care"].id
    assert tx_user_override.category_source == CategorySource.USER.value


@pytest.mark.asyncio
async def test_canadian_td_brokerage_contributions_and_cc_transfers(
    db_session: AsyncSession,
    household_a: tuple[User, Household],
    system_categories: dict[str, Category],
    make_account: Callable[..., Any],
    make_transaction: Callable[..., Any],
) -> None:
    """TD MHA PPP weekly plans, savings->brokerage account-mask transfers, and TFR-TO C/C upgrade cleanly."""
    _, household = household_a
    chequing = await make_account(
        household.id,
        name="TD UNLIMITED CHEQUING ACCOUNT",
        account_type=AccountType.DEPOSITORY.value,
        subtype="checking",
        currency="CAD",
    )
    chequing.mask = "1101"
    savings = await make_account(
        household.id,
        name="TD EVERY DAY SAVINGS ACCOUNT",
        account_type=AccountType.DEPOSITORY.value,
        subtype="savings",
        currency="CAD",
    )
    savings.mask = "2202"
    brokerage = await make_account(
        household.id,
        name="Multi-Holding Non-Registered Account",
        account_type=AccountType.INVESTMENT.value,
        subtype="brokerage",
        currency="CAD",
    )
    brokerage.mask = "4455"
    await db_session.flush()

    # Weekly TD MHA PPP plans previously misclassified by Plaid as mortgage -> Housing & Rent
    tx_ppp_inv = await make_transaction(
        chequing.id,
        posted_date=date(2026, 8, 31),
        amount=Decimal("-750.0000"),
        currency="CAD",
        raw_description="TD MHA PPP INV",
        plaid_pfc_primary="LOAN_PAYMENTS",
        plaid_pfc_detailed="LOAN_PAYMENTS_MORTGAGE_PAYMENT",
        auto_category_id=system_categories["Housing & Rent"].id,
        category_source=CategorySource.PLAID.value,
        cash_flow_type=CashFlowType.EXPENSE.value,
    )
    tx_ppp_nreg = await make_transaction(
        chequing.id,
        posted_date=date(2026, 11, 23),
        amount=Decimal("-750.0000"),
        currency="CAD",
        raw_description="TD MHA PPP NREG 4455",
        plaid_pfc_primary="LOAN_PAYMENTS",
        plaid_pfc_detailed="LOAN_PAYMENTS_MORTGAGE_PAYMENT",
        auto_category_id=system_categories["Housing & Rent"].id,
        category_source=CategorySource.PLAID.value,
        cash_flow_type=CashFlowType.EXPENSE.value,
    )
    # Lump-sum transfer from savings to brokerage identified by trailing account mask 4455
    tx_savings_to_brokerage = await make_transaction(
        savings.id,
        posted_date=date(2025, 11, 10),
        amount=Decimal("-10000.0000"),
        currency="CAD",
        raw_description="TO: 0001112223334455",
        plaid_pfc_primary="TRANSFER_OUT",
        plaid_pfc_detailed="TRANSFER_OUT_ACCOUNT_TRANSFER",
        auto_category_id=system_categories["Transfers & Wires Out"].id,
        category_source=CategorySource.PLAID.value,
        cash_flow_type=CashFlowType.EXPENSE.value,
    )
    # TD credit card transfer tagged inconsistently by Plaid as TRANSFER_OUT_ACCOUNT_TRANSFER
    tx_cc_tfr = await make_transaction(
        chequing.id,
        posted_date=date(2025, 11, 3),
        amount=Decimal("-1500.0000"),
        currency="CAD",
        raw_description="RT540 TFR-TO C/C",
        plaid_pfc_primary="TRANSFER_OUT",
        plaid_pfc_detailed="TRANSFER_OUT_ACCOUNT_TRANSFER",
        auto_category_id=system_categories["Transfers & Wires Out"].id,
        category_source=CategorySource.PLAID.value,
        cash_flow_type=CashFlowType.EXPENSE.value,
    )
    # Outgoing wire must remain Transfers & Wires Out (EXPENSE)
    tx_wire = await make_transaction(
        chequing.id,
        posted_date=date(2026, 11, 4),
        amount=Decimal("-12000.0000"),
        currency="CAD",
        raw_description="WIRE TO CUSTOMER",
        plaid_pfc_primary="TRANSFER_OUT",
        plaid_pfc_detailed="TRANSFER_OUT_WIRE",
    )
    # Positive inflow from brokerage withdrawal must be INCOME (Transfers & Wires In)
    tx_brokerage_inflow = await make_transaction(
        chequing.id,
        posted_date=date(2026, 11, 5),
        amount=Decimal("2000.0000"),
        currency="CAD",
        raw_description="QUESTRADE WITHDRAWAL",
        plaid_pfc_primary="TRANSFER_IN",
        plaid_pfc_detailed="TRANSFER_IN_INVESTMENT_AND_RETIREMENT_FUNDS",
    )

    await categorize_household_transactions(db_session, household.id)
    await db_session.commit()

    for tx in (
        tx_ppp_inv,
        tx_ppp_nreg,
        tx_savings_to_brokerage,
        tx_cc_tfr,
        tx_wire,
        tx_brokerage_inflow,
    ):
        await db_session.refresh(tx)

    assert tx_ppp_inv.auto_category_id == system_categories["Brokerage Contribution"].id
    assert tx_ppp_inv.cash_flow_type == CashFlowType.INVESTMENT.value
    assert tx_ppp_nreg.auto_category_id == system_categories["Brokerage Contribution"].id
    assert tx_ppp_nreg.cash_flow_type == CashFlowType.INVESTMENT.value
    assert tx_savings_to_brokerage.auto_category_id == system_categories["Brokerage Contribution"].id
    assert tx_savings_to_brokerage.cash_flow_type == CashFlowType.INVESTMENT.value
    assert tx_cc_tfr.auto_category_id == system_categories["Credit Card Payment"].id
    assert tx_cc_tfr.cash_flow_type == CashFlowType.TRANSFER.value
    assert tx_wire.auto_category_id == system_categories["Transfers & Wires Out"].id
    assert tx_wire.cash_flow_type == CashFlowType.EXPENSE.value
    assert tx_brokerage_inflow.auto_category_id == system_categories["Transfers & Wires In"].id
    assert tx_brokerage_inflow.cash_flow_type == CashFlowType.INCOME.value
