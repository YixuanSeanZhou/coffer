"""Comprehensive tests for Guided CSV Statement Importer, Cross-Bank CC Regex, and Muse CSV/Portfolio tools."""

from __future__ import annotations

import json
import uuid
from collections.abc import AsyncGenerator, Callable
from datetime import date, timedelta
from decimal import Decimal
from typing import Any

import httpx
import pytest
import pytest_asyncio
import respx
from fastapi import FastAPI
from httpx import ASGITransport
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.api.imports import router as imports_router
from app.core.config import settings
from app.core.database import get_db
from app.core.security import SESSION_COOKIE_NAME, create_session_token
from app.domain.categorizer import categorize_household_transactions
from app.domain.csv_importer import (
    commit_csv_import,
    parse_csv_preview,
)
from app.models.account import Account, AccountBalanceSnapshot
from app.models.category import Category
from app.models.enums import AccountType, CashFlowType, SecurityAssetClass
from app.models.household import Household, User
from app.models.investment import Holding, InvestmentTransaction, Security
from app.models.transaction import Transaction
from app.services.companion_service import (
    GEMINI_API_BASE_URL,
    tool_get_csv_export_guide,
    tool_get_investment_portfolio,
)


def _authenticate_client(
    client: httpx.AsyncClient,
    user_id: uuid.UUID,
    household_id: uuid.UUID,
) -> None:
    token = create_session_token(user_id=user_id, household_id=household_id)
    client.cookies.set(SESSION_COOKIE_NAME, token)


@pytest_asyncio.fixture
async def imports_api_client_factory(
    session_factory: async_sessionmaker[AsyncSession],
) -> AsyncGenerator[Callable[[], httpx.AsyncClient], None]:
    """Isolated FastAPI app mounting app.api.imports.router under /api/v1."""
    test_app = FastAPI()
    test_app.include_router(imports_router, prefix="/api/v1")

    async def _override_get_db() -> AsyncGenerator[AsyncSession, None]:
        async with session_factory() as session:
            try:
                yield session
            except Exception:
                await session.rollback()
                raise

    test_app.dependency_overrides[get_db] = _override_get_db
    clients: list[httpx.AsyncClient] = []

    def _make_client() -> httpx.AsyncClient:
        client = httpx.AsyncClient(
            transport=ASGITransport(app=test_app),
            base_url="http://testserver",
        )
        clients.append(client)
        return client

    try:
        yield _make_client
    finally:
        for client in clients:
            await client.aclose()
        test_app.dependency_overrides.pop(get_db, None)


# ---------------------------------------------------------------------------
# 1. Apple Card CSV Parsing & Idempotent Re-Upload (with same-day duplicates)
# ---------------------------------------------------------------------------

APPLE_CARD_CSV = """Transaction Date,Clearing Date,Description,Merchant,Category,Type,Amount (USD)
03/10/2026,03/11/2026,BLUE BOTTLE COFFEE SAN FRANCISCO CA,Blue Bottle Coffee,Restaurants,Purchase,5.00
03/10/2026,03/11/2026,BLUE BOTTLE COFFEE SAN FRANCISCO CA,Blue Bottle Coffee,Restaurants,Purchase,5.00
03/11/2026,03/12/2026,WHOLE FOODS MARKET #1024,Whole Foods Market,Grocery,Purchase,84.25
03/12/2026,03/12/2026,ACH DEPOSIT INTERNET TRANSFER FROM ACCOUNT ENDING IN 1234,Apple Card,Payment,Payment,-420.00
"""


@pytest.mark.asyncio
async def test_apple_card_csv_sign_inversion_and_idempotent_reupload_keeps_same_day_coffees(
    db_session: AsyncSession,
    household_a: tuple[User, Household],
    system_categories: dict[str, Category],
) -> None:
    _, hh_a = household_a

    # 1. Preview auto-detects Apple Card and flips signs (+purchases -> -, -payments -> +)
    preview = parse_csv_preview(APPLE_CARD_CSV)
    assert preview["detected_preset"] == "apple_card"
    assert preview["invert_signs_applied"] is True
    assert preview["total_rows"] == 4
    assert preview["valid_rows"] == 4
    assert preview["skipped_rows"] == 0
    assert preview["total_inflows"] == "420.00"
    assert preview["total_outflows"] == "94.25"
    assert preview["date_range"] == {"min_date": "2026-03-11", "max_date": "2026-03-12"}

    amounts = [r["amount"] for r in preview["sample_rows"]]
    assert amounts == ["-5.00", "-5.00", "-84.25", "420.00"]
    assert preview["sample_rows"][3]["category_hint"] == "Credit Card Payment"

    # 2. First commit creates offline manual Apple Card account + imports BOTH $5.00 coffees
    commit1 = await commit_csv_import(
        db=db_session,
        household_id=hh_a.id,
        csv_text=APPLE_CARD_CSV,
        new_account={
            "name": "Apple Card",
            "type": "CREDIT",
            "subtype": "credit card",
            "mask": "4242",
            "current_balance": Decimal("325.75"),
        },
    )
    assert commit1["preset_used"] == "apple_card"
    assert commit1["rows_imported"] == 4
    assert commit1["duplicates_skipped"] == 0
    assert commit1["invalid_rows_skipped"] == 0

    acc_id = commit1["account_id"]

    # Verify manual account + initial AccountBalanceSnapshot were created
    acc = (
        await db_session.execute(select(Account).where(Account.id == acc_id))
    ).scalar_one()
    assert acc.connection_id is None
    assert acc.household_id == hh_a.id
    assert acc.type == AccountType.CREDIT.value
    assert acc.current_balance == Decimal("325.7500")

    snaps = list(
        (
            await db_session.execute(
                select(AccountBalanceSnapshot).where(
                    AccountBalanceSnapshot.account_id == acc_id
                )
            )
        ).scalars().all()
    )
    assert len(snaps) >= 1
    latest_snap = max(snaps, key=lambda s: s.as_of_date)
    assert latest_snap.current_balance == Decimal("325.7500")

    # Verify BOTH same-day identical $5.00 coffees exist with distinct external_tx_ids
    txs = list(
        (
            await db_session.execute(
                select(Transaction)
                .where(Transaction.account_id == acc_id)
                .order_by(Transaction.amount.asc())
            )
        ).scalars().all()
    )
    assert len(txs) == 4
    coffees = [t for t in txs if t.amount == Decimal("-5.0000")]
    assert len(coffees) == 2
    assert coffees[0].external_tx_id != coffees[1].external_tx_id
    assert coffees[0].auto_category_id == system_categories["Dining & Coffee"].id

    payment_tx = next(t for t in txs if t.amount == Decimal("420.0000"))
    assert payment_tx.auto_category_id == system_categories["Credit Card Payment"].id
    assert payment_tx.cash_flow_type == CashFlowType.TRANSFER.value

    # 3. Re-uploading the exact same CSV skips ALL 4 rows cleanly as duplicates!
    commit2 = await commit_csv_import(
        db=db_session,
        household_id=hh_a.id,
        csv_text=APPLE_CARD_CSV,
        account_id=acc_id,
    )
    assert commit2["rows_imported"] == 0
    assert commit2["duplicates_skipped"] == 4


# ---------------------------------------------------------------------------
# 2. Citi Split Debit/Credit, Chase, BofA Summary Skip, Fidelity & Amex CSVs
# ---------------------------------------------------------------------------


def test_citi_split_debit_credit_and_chase_csv_parsing() -> None:
    citi_csv = """Status,Date,Description,Debit,Credit
Cleared,03/14/2026,TRADER JOE'S #120,62.40,
Cleared,03/15/2026,ONLINE PAYMENT THANK YOU,,-350.00
Cleared,03/16/2026,SHELL OIL 574421,$45.10,
"""
    citi_preview = parse_csv_preview(citi_csv)
    assert citi_preview["detected_preset"] == "citi"
    assert citi_preview["valid_rows"] == 3
    assert citi_preview["total_inflows"] == "350.00"
    assert citi_preview["total_outflows"] == "107.50"
    assert [r["amount"] for r in citi_preview["sample_rows"]] == [
        "-62.40",
        "350.00",
        "-45.10",
    ]

    chase_cc_csv = """Transaction Date,Post Date,Description,Category,Type,Amount
03/10/2026,03/11/2026,STARBUCKS STORE 09812,Food & Drink,Sale,-6.75
03/12/2026,03/12/2026,PAYMENT THANK YOU - WEB,,Payment,1200.00
"""
    chase_preview = parse_csv_preview(chase_cc_csv)
    assert chase_preview["detected_preset"] == "chase"
    assert chase_preview["invert_signs_applied"] is False
    assert chase_preview["valid_rows"] == 2
    assert chase_preview["total_inflows"] == "1200.00"
    assert chase_preview["total_outflows"] == "6.75"
    assert [r["amount"] for r in chase_preview["sample_rows"]] == ["-6.75", "1200.00"]

    # Bank of America with leading summary rows + accounting parentheses
    bofa_csv = """Description,,Summary Amt.
Beginning balance as of 03/01/2026,,5000.00
Total credits,,2500.00
Total debits,,-100.00

Date,Description,Amount,Running Bal.
03/01/2026,Beginning balance as of 03/01/2026,,5000.00
03/02/2026,GUSTO PAYROLL DIRECT DEP,2500.00,7500.00
03/05/2026,COMCAST XFINITY,(89.99),7410.01
"""
    bofa_preview = parse_csv_preview(bofa_csv)
    assert bofa_preview["detected_preset"] == "bofa"
    assert bofa_preview["valid_rows"] == 2
    assert bofa_preview["skipped_rows"] == 1  # Beginning balance row with empty amount
    assert bofa_preview["total_inflows"] == "2500.00"
    assert bofa_preview["total_outflows"] == "89.99"

    # Fidelity with preamble & disclaimer footer
    fidelity_csv = """
Fidelity Brokerage Activity Export

Run Date,Action,Symbol,Description,Amount ($)
03/15/2026,DIVIDEND RECEIVED,VTI,VANGUARD TOTAL STOCK MARKET ETF,48.25
03/16/2026,YOU BOUGHT,VTI,VANGUARD TOTAL STOCK MARKET ETF,-500.00

The data and information in this spreadsheet is provided for informational purposes only.
"""
    fid_preview = parse_csv_preview(fidelity_csv)
    assert fid_preview["detected_preset"] == "fidelity"
    assert fid_preview["valid_rows"] == 2
    assert fid_preview["skipped_rows"] == 1
    assert fid_preview["total_inflows"] == "48.25"
    assert fid_preview["total_outflows"] == "500.00"


# ---------------------------------------------------------------------------
# 3. Cross-Bank Credit Card Transfer Pairing & Expanded Categorizer Regexes
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_cross_bank_chase_checking_and_apple_card_csv_payment_pair(
    db_session: AsyncSession,
    household_a: tuple[User, Household],
    system_categories: dict[str, Category],
    make_account: Callable[..., Any],
    make_transaction: Callable[..., Any],
) -> None:
    """Chase Checking APPLECARD GSBANK PAYMENT -$420.00 + Apple Card CSV +$420.00 2 days later pair cleanly."""
    _, hh_a = household_a
    chase_checking = await make_account(
        hh_a.id,
        name="Chase Total Checking",
        account_type=AccountType.DEPOSITORY.value,
        subtype="checking",
        current_balance=Decimal("8500.0000"),
    )
    apple_card_acc = await make_account(
        hh_a.id,
        name="Apple Card",
        account_type=AccountType.CREDIT.value,
        subtype="credit card",
        current_balance=Decimal("420.0000"),
    )

    tx_chase_debit = await make_transaction(
        chase_checking.id,
        posted_date=date(2026, 3, 10),
        amount=Decimal("-420.0000"),
        raw_description="APPLECARD GSBANK PAYMENT",
        merchant_name="AppleCard GSBank",
    )

    apple_payment_csv = """Transaction Date,Clearing Date,Description,Merchant,Category,Type,Amount (USD)
03/12/2026,03/12/2026,ACH DEPOSIT INTERNET TRANSFER,Apple Card,Payment,Payment,-420.00
"""
    commit_res = await commit_csv_import(
        db=db_session,
        household_id=hh_a.id,
        csv_text=apple_payment_csv,
        account_id=apple_card_acc.id,
    )
    assert commit_res["rows_imported"] == 1
    assert commit_res["transfers_paired"] == 1

    await db_session.refresh(tx_chase_debit)
    tx_apple_credit = (
        await db_session.execute(
            select(Transaction).where(Transaction.account_id == apple_card_acc.id)
        )
    ).scalar_one()

    cc_pay_cat_id = system_categories["Credit Card Payment"].id

    assert tx_chase_debit.transfer_pair_id == tx_apple_credit.id
    assert tx_apple_credit.transfer_pair_id == tx_chase_debit.id
    assert tx_chase_debit.auto_category_id == cc_pay_cat_id
    assert tx_apple_credit.auto_category_id == cc_pay_cat_id
    assert tx_chase_debit.cash_flow_type == CashFlowType.TRANSFER.value
    assert tx_apple_credit.cash_flow_type == CashFlowType.TRANSFER.value


@pytest.mark.asyncio
async def test_expanded_cross_bank_credit_card_payment_regex_rules(
    db_session: AsyncSession,
    household_a: tuple[User, Household],
    system_categories: dict[str, Category],
    make_account: Callable[..., Any],
    make_transaction: Callable[..., Any],
) -> None:
    """Verify all newly added cross-bank checking-side CC payment regex patterns classify as TRANSFER."""
    _, hh_a = household_a
    checking = await make_account(
        hh_a.id,
        name="Checking",
        account_type=AccountType.DEPOSITORY.value,
    )

    cc_descriptions = [
        "APPLECARD GSBANK PAYMENT 1234",
        "APPLE CARD ONLINE PAYMENT",
        "CITI CARD ONLINE PAYMENT",
        "CITICARD AUTOPAY PAYMENT",
        "BARCLAYCARD US PAYMENT",
        "WELLS FARGO CREDIT CARD PAYMENT",
        "BOFA CREDIT CARD BILL PAY",
        "SYNCHRONY BANK PAYMENT",
        "BILT MASTERCARD PAYMENT",
    ]
    cc_txs = []
    for idx, desc in enumerate(cc_descriptions):
        tx = await make_transaction(
            checking.id,
            posted_date=date(2026, 3, 1 + idx),
            amount=Decimal("-150.0000"),
            raw_description=desc,
        )
        cc_txs.append(tx)

    # Ensure Bilt Rent Payment STILL maps to Housing & Rent, NOT Credit Card Payment!
    tx_bilt_rent = await make_transaction(
        checking.id,
        posted_date=date(2026, 3, 20),
        amount=Decimal("-2800.0000"),
        raw_description="BILT RENT PAYMENT",
    )

    await categorize_household_transactions(db_session, hh_a.id)
    await db_session.commit()

    for tx in cc_txs:
        await db_session.refresh(tx)
        assert tx.auto_category_id == system_categories["Credit Card Payment"].id, tx.raw_description
        assert tx.cash_flow_type == CashFlowType.TRANSFER.value, tx.raw_description

    await db_session.refresh(tx_bilt_rent)
    assert tx_bilt_rent.auto_category_id == system_categories["Housing & Rent"].id
    assert tx_bilt_rent.cash_flow_type == CashFlowType.EXPENSE.value


# ---------------------------------------------------------------------------
# 4. Muse AI Companion: get_csv_export_guide + get_investment_portfolio Tools
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_muse_csv_export_guide_tool_returns_apple_wallet_steps_and_action_card(
    api_client: httpx.AsyncClient,
    household_a: tuple[User, Household],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Calling get_csv_export_guide('Apple Card') returns Wallet + card.apple.com steps & triggers OPEN_CSV_IMPORT."""
    # Direct unit test of tool function
    guide = tool_get_csv_export_guide("Apple Card")
    assert guide["preset_id"] == "apple_card"
    assert guide["default_invert_signs"] is True
    steps_joined = " ".join(guide["export_steps"])
    assert "Wallet" in steps_joined
    assert "card.apple.com" in steps_joined

    # End-to-end test via /api/v1/assistant/chat with mocked Gemini functionCall
    user_a, hh_a = household_a
    _authenticate_client(api_client, user_a.id, hh_a.id)
    monkeypatch.setattr(settings, "gemini_api_key", "AIza-csv-guide-test-key")
    monkeypatch.setattr(settings, "gemini_model", "gemini-3.5-flash-lite")

    call_count = 0
    captured_tool_resp: dict[str, Any] = {}

    def _gemini_handler(request: httpx.Request) -> httpx.Response:
        nonlocal call_count
        call_count += 1
        payload = json.loads(request.content.decode("utf-8"))
        if call_count == 1:
            return httpx.Response(
                200,
                json={
                    "candidates": [
                        {
                            "content": {
                                "role": "model",
                                "parts": [
                                    {
                                        "functionCall": {
                                            "name": "get_csv_export_guide",
                                            "args": {"institution_name": "Apple Card"},
                                        }
                                    }
                                ],
                            }
                        }
                    ]
                },
            )

        tool_turn = payload["contents"][-1]
        captured_tool_resp.update(tool_turn["parts"][0]["functionResponse"]["response"])
        return httpx.Response(
            200,
            json={
                "candidates": [
                    {
                        "content": {
                            "role": "model",
                            "parts": [
                                {
                                    "text": (
                                        "Here is how to export your **Apple Card** statement as CSV:\n\n"
                                        "1. Open the **Wallet** app on your iPhone and tap **Apple Card**.\n"
                                        "2. Tap **Card Balance -> Statements**, pick a month, and tap **Export Transactions -> CSV**.\n"
                                        "3. Or download from **card.apple.com -> Statements -> Download CSV**."
                                    )
                                }
                            ],
                        }
                    }
                ]
            },
        )

    url = f"{GEMINI_API_BASE_URL}/gemini-3.5-flash-lite:generateContent"
    with respx.mock(assert_all_called=True) as mock_gemini:
        mock_gemini.post(url).mock(side_effect=_gemini_handler)
        resp = await api_client.post(
            "/api/v1/assistant/chat",
            json={
                "messages": [
                    {"role": "user", "content": "How do I import my Apple Card transactions?"}
                ],
                "page_context": {"route": "/accounts"},
            },
        )

    assert resp.status_code == 200
    body = resp.json()
    assert "get_csv_export_guide" in body["tools_used"]
    assert captured_tool_resp["preset_id"] == "apple_card"
    assert any(
        a["type"] == "OPEN_CSV_IMPORT"
        and a["preset"] == "apple_card"
        and "Apple Card" in a["label"]
        for a in body["actions"]
    )


@pytest.mark.asyncio
async def test_muse_investment_portfolio_tool_handles_nullable_cost_basis_and_isolation(
    db_session: AsyncSession,
    household_a: tuple[User, Household],
    household_b: tuple[User, Household],
    make_account: Callable[..., Any],
) -> None:
    """Verify get_investment_portfolio reports Webull 401(k)/IRA holdings, nullable cost_basis, dividends, and tenant isolation."""
    _, hh_a = household_a
    _, hh_b = household_b

    webull_ira = await make_account(
        hh_a.id,
        name="Webull Roth IRA",
        account_type=AccountType.INVESTMENT.value,
        subtype="roth",
        current_balance=Decimal("45000.0000"),
    )
    webull_401k = await make_account(
        hh_a.id,
        name="Webull 401(k)",
        account_type=AccountType.INVESTMENT.value,
        subtype="401k",
        current_balance=Decimal("30000.0000"),
    )
    bob_brokerage = await make_account(
        hh_b.id,
        name="Bob Secret Brokerage",
        account_type=AccountType.INVESTMENT.value,
        subtype="brokerage",
        current_balance=Decimal("99999.0000"),
    )

    sec_vti = Security(
        id=uuid.uuid4(),
        external_security_id="sec-vti-test",
        ticker_symbol="VTI",
        name="Vanguard Total Stock Market ETF",
        asset_class=SecurityAssetClass.ETF.value,
        close_price=Decimal("250.0000"),
    )
    sec_fxaix = Security(
        id=uuid.uuid4(),
        external_security_id="sec-fxaix-test",
        ticker_symbol="FXAIX",
        name="Fidelity 500 Index Fund",
        asset_class=SecurityAssetClass.MUTUAL_FUND.value,
        close_price=Decimal("200.0000"),
    )
    db_session.add_all([sec_vti, sec_fxaix])
    await db_session.flush()

    # Holding WITH cost_basis
    h_vti = Holding(
        id=uuid.uuid4(),
        account_id=webull_ira.id,
        security_id=sec_vti.id,
        quantity=Decimal("180.00000000"),
        cost_basis=Decimal("36000.0000"),
        institution_price=Decimal("250.0000"),
        market_value=Decimal("45000.0000"),
    )
    # Holding with NULL cost_basis (common on 401(k) custodians!)
    h_401k = Holding(
        id=uuid.uuid4(),
        account_id=webull_401k.id,
        security_id=sec_fxaix.id,
        quantity=Decimal("150.00000000"),
        cost_basis=None,
        institution_price=Decimal("200.0000"),
        market_value=Decimal("30000.0000"),
    )
    # Household B holding (must NEVER leak to Household A)
    h_bob = Holding(
        id=uuid.uuid4(),
        account_id=bob_brokerage.id,
        security_id=sec_vti.id,
        quantity=Decimal("400.00000000"),
        cost_basis=Decimal("80000.0000"),
        institution_price=Decimal("250.0000"),
        market_value=Decimal("100000.0000"),
    )
    db_session.add_all([h_vti, h_401k, h_bob])

    # Trailing 12M dividend + interest for Household A, plus stale >12M dividend
    today = date.today()
    db_session.add_all(
        [
            InvestmentTransaction(
                id=uuid.uuid4(),
                account_id=webull_ira.id,
                security_id=sec_vti.id,
                external_inv_tx_id="inv-div-1",
                date=today - timedelta(days=30),
                name="VTI Quarterly Dividend",
                inv_type="CASH",
                inv_subtype="dividend",
                amount=Decimal("215.5000"),
            ),
            InvestmentTransaction(
                id=uuid.uuid4(),
                account_id=webull_ira.id,
                security_id=None,
                external_inv_tx_id="inv-int-1",
                date=today - timedelta(days=15),
                name="Cash Sweep Interest",
                inv_type="CASH",
                inv_subtype="interest",
                amount=Decimal("14.5000"),
            ),
            InvestmentTransaction(
                id=uuid.uuid4(),
                account_id=webull_ira.id,
                security_id=sec_vti.id,
                external_inv_tx_id="inv-div-old",
                date=today - timedelta(days=400),
                name="Old Dividend Outside 12M",
                inv_type="CASH",
                inv_subtype="dividend",
                amount=Decimal("999.0000"),
            ),
            InvestmentTransaction(
                id=uuid.uuid4(),
                account_id=bob_brokerage.id,
                security_id=sec_vti.id,
                external_inv_tx_id="inv-div-bob",
                date=today - timedelta(days=10),
                name="Bob Secret Dividend",
                inv_type="CASH",
                inv_subtype="dividend",
                amount=Decimal("5432.1900"),
            ),
        ]
    )
    await db_session.commit()

    portfolio_a = await tool_get_investment_portfolio(db_session, hh_a.id)
    assert portfolio_a["total_portfolio_value"] == "75000.00"
    assert portfolio_a["total_cost_basis"] == "36000.00"
    assert portfolio_a["total_unrealized_gain_loss"] == "9000.00"
    assert portfolio_a["holdings_with_cost_basis_count"] == 1
    assert portfolio_a["total_holdings_count"] == 2

    # Check nullable cost_basis handled cleanly
    by_ticker = {h["ticker"]: h for h in portfolio_a["top_holdings"]}
    assert by_ticker["VTI"]["cost_basis"] == "36000.00"
    assert by_ticker["VTI"]["unrealized_gain_loss"] == "9000.00"
    assert by_ticker["FXAIX"]["cost_basis"] is None
    assert by_ticker["FXAIX"]["unrealized_gain_loss"] is None
    assert by_ticker["FXAIX"]["allocation_pct"] == "40.00"

    # Trailing 12M dividends & interest
    income_12m = portfolio_a["trailing_12m_income"]
    assert income_12m["total_dividends_12m"] == "215.50"
    assert income_12m["total_interest_12m"] == "14.50"
    assert income_12m["total_dividends_and_interest_12m"] == "230.00"

    # Strict tenant isolation: Household B data must NEVER appear in Household A
    serialized_a = json.dumps(portfolio_a)
    assert "Bob" not in serialized_a
    assert "100000.00" not in serialized_a
    assert "5432.19" not in serialized_a


# ---------------------------------------------------------------------------
# 5. Imports HTTP API Routes (/api/v1/imports/presets, preview, commit)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_imports_api_routes_auth_preview_commit_and_tenant_isolation(
    imports_api_client_factory: Callable[[], httpx.AsyncClient],
    household_a: tuple[User, Household],
    household_b: tuple[User, Household],
) -> None:
    user_a, hh_a = household_a
    user_b, hh_b = household_b

    client_a = imports_api_client_factory()
    # Unauthenticated request rejected
    unauth = await client_a.get("/api/v1/imports/presets")
    assert unauth.status_code == 401

    _authenticate_client(client_a, user_a.id, hh_a.id)

    # 1. GET /api/v1/imports/presets
    presets_resp = await client_a.get("/api/v1/imports/presets")
    assert presets_resp.status_code == 200
    presets = presets_resp.json()["presets"]
    preset_ids = {p["id"] for p in presets}
    assert {
        "apple_card",
        "chase",
        "amex",
        "citi",
        "bofa",
        "fidelity",
        "vanguard",
        "generic",
    }.issubset(preset_ids)

    # 2. POST /api/v1/imports/csv/commit creating manual account
    commit_resp = await client_a.post(
        "/api/v1/imports/csv/commit",
        json={
            "csv_text": APPLE_CARD_CSV,
            "new_account": {
                "name": "Alice Apple Card",
                "type": "CREDIT",
                "subtype": "credit card",
                "mask": "9999",
                "current_balance": "325.75",
            },
        },
    )
    assert commit_resp.status_code == 200
    commit_body = commit_resp.json()
    assert commit_body["preset_used"] == "apple_card"
    assert commit_body["rows_imported"] == 4
    alice_account_id = commit_body["account_id"]

    # 3. POST /api/v1/imports/csv/preview with account_id reports all 4 rows as duplicates
    preview_resp = await client_a.post(
        "/api/v1/imports/csv/preview",
        json={
            "csv_text": APPLE_CARD_CSV,
            "account_id": alice_account_id,
        },
    )
    assert preview_resp.status_code == 200
    preview_body = preview_resp.json()
    assert preview_body["duplicate_rows"] == 4
    assert all(row["is_duplicate"] is True for row in preview_body["sample_rows"])

    # 4. Strict tenant isolation: Household B CANNOT preview or commit into Alice's account
    client_b = imports_api_client_factory()
    _authenticate_client(client_b, user_b.id, hh_b.id)

    cross_preview = await client_b.post(
        "/api/v1/imports/csv/preview",
        json={
            "csv_text": APPLE_CARD_CSV,
            "account_id": alice_account_id,
        },
    )
    assert cross_preview.status_code == 404

    cross_commit = await client_b.post(
        "/api/v1/imports/csv/commit",
        json={
            "csv_text": APPLE_CARD_CSV,
            "account_id": alice_account_id,
        },
    )
    assert cross_commit.status_code == 404


@pytest.mark.asyncio
async def test_apple_card_csv_auto_derives_unpaid_balance_and_allows_manual_balance_edit(
    api_client: httpx.AsyncClient,
) -> None:
    """Omitting current_balance on Apple Card CSV auto-derives unpaid debt ($45.50) even with pre-CSV payoff."""
    reg = await api_client.post(
        "/api/v1/auth/register",
        json={
            "email": "apple-bal@example.com",
            "password": "StrongPassword123!",
            "display_name": "Apple Card User",
            "household_name": "Apple Card Household",
        },
    )
    assert reg.status_code == 201

    apple_csv = "\n".join(
        [
            "Transaction Date,Clearing Date,Description,Merchant,Category,Type,Amount (USD),Purchased By",
            "11/18/2024,11/19/2024,CORNER BISTRO,Corner Bistro,Restaurants,Purchase,80.00,User",
            "11/30/2024,11/30/2024,ACH DEPOSIT INTERNET TRANSFER,ACH Payment,Payment,Payment,-25.00,User",
            "12/31/2024,12/31/2024,ACH DEPOSIT INTERNET TRANSFER,ACH Payment,Payment,Payment,-80.00,User",
            "09/07/2026,09/08/2026,DOWNTOWN CAFE,Downtown Cafe,Restaurants,Purchase,150.00,User",
            "10/25/2026,10/26/2026,FRESH MARKET GROCERY,Fresh Market,Grocery,Purchase,35.00,User",
            "10/25/2026,10/26/2026,FRESH MARKET GROCERY,Fresh Market,Grocery,Purchase,10.50,User",
            "10/31/2026,10/31/2026,ACH DEPOSIT INTERNET TRANSFER,ACH Payment,Payment,Payment,-150.00,User",
        ]
    )

    commit = await api_client.post(
        "/api/v1/imports/csv/commit",
        json={
            "csv_text": apple_csv,
            "preset": "apple_card",
            "new_account": {
                "name": "Apple Card",
                "type": "CREDIT",
                "currency": "USD",
            },
        },
    )
    assert commit.status_code == 200, commit.text
    account_id = commit.json()["account_id"]

    accs = (await api_client.get("/api/v1/accounts")).json()["accounts"]
    apple_acc = next(a for a in accs if a["id"] == account_id)
    assert apple_acc["current_balance"] == "45.50"

    # Manual balance edit via PATCH updates live balance cleanly
    patch = await api_client.patch(
        f"/api/v1/accounts/{account_id}",
        json={"current_balance": "50.00"},
    )
    assert patch.status_code == 200, patch.text
    assert patch.json()["current_balance"] == "50.00"


@pytest.mark.asyncio
async def test_vanguard_401k_ofx_download_csv_holdings_unquoted_comma_and_portfolio_commit(
    api_client: httpx.AsyncClient,
) -> None:
    """Real Vanguard Workplace 401(k) OfxDownload.csv with unquoted comma in Plan Name and empty tx rows."""
    reg = await api_client.post(
        "/api/v1/auth/register",
        json={
            "email": "vanguard-401k@example.com",
            "password": "StrongPassword123!",
            "display_name": "Vanguard 401k User",
            "household_name": "Vanguard 401k Household",
        },
    )
    assert reg.status_code == 201

    vanguard_401k_csv = "\n".join(
        [
            "Plan Number,Plan Name,Fund Name,Shares,Price,Total Value,",
            "12345,ACME, INC. 401K RETIREMENT PLAN,Target Retirement 2065,500.500,40.00000000,20020.00,",
            "",
            "",
            "Account Number,Trade Date,Run Date,Transaction Activity,Transaction Description,Investment Name,Share Price,Transaction Shares,Dollar Amount,",
            "012345,09/04/2026,245026,",
            "012345,09/04/2026,245026,",
            "",
        ]
    )

    prev = await api_client.post(
        "/api/v1/imports/csv/preview",
        json={"csv_text": vanguard_401k_csv, "preset": "vanguard"},
    )
    assert prev.status_code == 200, prev.text
    pdata = prev.json()
    assert pdata["detected_preset"] == "vanguard"
    assert pdata["valid_rows"] == 0
    assert pdata["skipped_rows"] == 2
    assert pdata["total_holdings_value"] == "20020.00"
    assert pdata["suggested_account_name"] == "ACME, INC. 401K RETIREMENT PLAN"
    assert pdata["suggested_account_subtype"] == "401k"
    assert len(pdata["holdings"]) == 1
    h0 = pdata["holdings"][0]
    assert h0["plan_name"] == "ACME, INC. 401K RETIREMENT PLAN"
    assert h0["security_name"] == "Target Retirement 2065"
    assert h0["shares"] == "500.5"
    assert h0["price"] == "40.00"
    assert h0["total_value"] == "20020.00"
    assert h0["asset_class"] == "MUTUAL_FUND"

    # Commit holdings-only CSV without explicit current_balance or subtype
    commit = await api_client.post(
        "/api/v1/imports/csv/commit",
        json={
            "csv_text": vanguard_401k_csv,
            "preset": "vanguard",
            "new_account": {
                "name": "ACME, INC. 401K RETIREMENT PLAN",
                "type": "INVESTMENT",
                "currency": "USD",
            },
        },
    )
    assert commit.status_code == 200, commit.text
    cdata = commit.json()
    assert cdata["holdings_imported"] == 1
    assert cdata["total_holdings_value"] == "20020.00"
    assert cdata["rows_imported"] == 0

    # Account balance and subtype='401k' set automatically
    accs = (await api_client.get("/api/v1/accounts")).json()["accounts"]
    acc = next(a for a in accs if a["id"] == cdata["account_id"])
    assert acc["current_balance"] == "20020.00"
    assert acc["subtype"] == "401k"

    # Portfolio endpoint classifies it under Retirement (401k / IRA)
    port = (await api_client.get("/api/v1/investments/portfolio")).json()
    assert port["total_market_value"] == "20020.00"
    assert any(
        b["asset_class"] == "RETIREMENT" and b["market_value"] == "20020.00"
        for b in port["by_asset_class"]
    )
    assert len(port["holdings"]) == 1
    assert port["holdings"][0]["security_name"] == "Target Retirement 2065"


@pytest.mark.asyncio
async def test_all_bank_csv_presets_end_to_end_formats(
    api_client: httpx.AsyncClient,
) -> None:
    """Exercise every supported CSV bank preset and variant end-to-end via preview + commit."""
    reg = await api_client.post(
        "/api/v1/auth/register",
        json={
            "email": "all-presets@example.com",
            "password": "StrongPassword123!",
            "display_name": "All Presets User",
            "household_name": "All Presets Household",
        },
    )
    assert reg.status_code == 201

    # 1. Vanguard 401(k) WITH Dollar Amount transactions
    vg_401k_tx = "\n".join(
        [
            "Plan Number,Plan Name,Fund Name,Shares,Price,Total Value,",
            "12345,ACME, INC. 401K PLAN,Target Retirement 2060,100.000,50.00,5000.00,",
            "",
            "Account Number,Trade Date,Run Date,Transaction Activity,Transaction Description,Investment Name,Share Price,Transaction Shares,Dollar Amount,",
            "012345,09/15/2026,09/16/2026,Contribution,Employee Pre-Tax Contribution,Target Retirement 2060,50.00,25.00,1250.00,",
        ]
    )
    p = await api_client.post("/api/v1/imports/csv/preview", json={"csv_text": vg_401k_tx})
    assert p.status_code == 200, p.text
    assert p.json()["detected_preset"] == "vanguard"
    assert p.json()["valid_rows"] == 1
    assert p.json()["total_holdings_value"] == "5000.00"

    # 2. Vanguard Retail combined Holdings + Transactions
    vg_retail = "\n".join(
        [
            "Account Number,Investment Name,Symbol,Shares,Share Price,Total Value,",
            "88812345,VANGUARD 500 INDEX ETF,VOO,20.000,520.00,10400.00,",
            "88812345,VANGUARD FEDERAL MONEY MARKET,VMFXX,1500.000,1.00,1500.00,",
            "",
            "Account Number,Trade Date,Settlement Date,Transaction Type,Transaction Description,Investment Name,Symbol,Shares,Share Price,Principal Amount,Commissions and Fees,Net Amount,Accrued Interest,Account Type,",
            "88812345,09/10/2026,09/11/2026,Buy,Buy,VANGUARD 500 INDEX ETF,VOO,5.000,520.00,-2600.00,0.00,-2600.00,0.00,CASH,",
        ]
    )
    c_vg = await api_client.post(
        "/api/v1/imports/csv/commit",
        json={
            "csv_text": vg_retail,
            "new_account": {"name": "Vanguard Retail", "type": "INVESTMENT", "currency": "USD"},
        },
    )
    assert c_vg.status_code == 200, c_vg.text
    assert c_vg.json()["holdings_imported"] == 2
    assert c_vg.json()["total_holdings_value"] == "11900.00"
    assert c_vg.json()["rows_imported"] == 1

    # 3. Fidelity Positions CSV (holdings-only with Cost Basis Total + SPAXX**)
    fid_pos = "\n".join(
        [
            "Account Number,Account Name,Symbol,Description,Quantity,Last Price,Current Value,Cost Basis Total",
            "Z12345678,Individual Brokerage,FXAIX,FIDELITY 500 INDEX,50.000,$200.00,$10000.00,$8500.00",
            "Z12345678,Individual Brokerage,SPAXX**,FIDELITY GOVERNMENT MONEY MARKET,,$1.00,$2500.00,",
            "Z12345678,Individual Brokerage,Pending Activity,,,,,",
        ]
    )
    c_fid = await api_client.post(
        "/api/v1/imports/csv/commit",
        json={
            "csv_text": fid_pos,
            "new_account": {"name": "Fidelity Brokerage", "type": "INVESTMENT", "currency": "USD"},
        },
    )
    assert c_fid.status_code == 200, c_fid.text
    assert c_fid.json()["preset_used"] == "fidelity"
    assert c_fid.json()["holdings_imported"] == 2
    assert c_fid.json()["total_holdings_value"] == "12500.00"

    # 4. Fidelity Brokerage History CSV with newer 'Security Description' column
    fid_hist = "\n".join(
        [
            "Run Date,Action,Symbol,Security Description,Quantity,Price ($),Amount ($)",
            "09/12/2026,YOU BOUGHT,VTI,VANGUARD TOTAL STOCK MARKET ETF,2,280.00,-560.00",
            "09/15/2026,DIVIDEND RECEIVED,VTI,VANGUARD TOTAL STOCK MARKET ETF,,,18.45",
        ]
    )
    p_fh = await api_client.post("/api/v1/imports/csv/preview", json={"csv_text": fid_hist})
    assert p_fh.status_code == 200, p_fh.text
    assert p_fh.json()["detected_preset"] == "fidelity"
    assert p_fh.json()["valid_rows"] == 2

    # 5. Bank of America Credit Card CSV (Posted Date, Reference Number, Payee, Address, Amount)
    bofa_cc = "\n".join(
        [
            "Posted Date,Reference Number,Payee,Address,Amount",
            "09/10/2026,244921560001,TRADER JOE S #123,SAN FRANCISCO CA,-84.50",
            "09/15/2026,244921560002,ONLINE BANKING PAYMENT,CHARLOTTE NC,84.50",
        ]
    )
    p_bofa = await api_client.post("/api/v1/imports/csv/preview", json={"csv_text": bofa_cc})
    assert p_bofa.status_code == 200, p_bofa.text
    assert p_bofa.json()["detected_preset"] == "bofa"
    assert p_bofa.json()["valid_rows"] == 2
    assert p_bofa.json()["total_outflows"] == "84.50"
    assert p_bofa.json()["total_inflows"] == "84.50"

    # 6. TD Canada Trust headered CSV + headerless CSV
    td_headered = "\n".join(
        [
            "Date,Description,Withdrawals,Deposits,Balance",
            "09/10/2026,NOFRILLS #3421,62.40,,1937.60",
            "09/14/2026,PAYROLL DEPOSIT,,3200.00,5137.60",
        ]
    )
    p_td_h = await api_client.post("/api/v1/imports/csv/preview", json={"csv_text": td_headered})
    assert p_td_h.status_code == 200, p_td_h.text
    assert p_td_h.json()["detected_preset"] == "td_canada"
    assert p_td_h.json()["valid_rows"] == 2
    assert p_td_h.json()["total_outflows"] == "62.40"
    assert p_td_h.json()["total_inflows"] == "3200.00"

    td_headerless = "\n".join(
        [
            "09/10/2026,NOFRILLS #3421,62.40,,1937.60",
            "09/14/2026,PAYROLL DEPOSIT,,3200.00,5137.60",
        ]
    )
    p_td_hl = await api_client.post("/api/v1/imports/csv/preview", json={"csv_text": td_headerless})
    assert p_td_hl.status_code == 200, p_td_hl.text
    assert p_td_hl.json()["detected_preset"] == "td_canada"
    assert p_td_hl.json()["valid_rows"] == 2

    # 7. Citi Credit Card with negative Credit value
    citi_cc = "\n".join(
        [
            "Status,Date,Description,Debit,Credit",
            "Cleared,09/11/2026,WHOLE FOODS MARKET,95.20,",
            "Cleared,09/18/2026,AUTOPAY PAYMENT THANK YOU,,-95.20",
        ]
    )
    p_citi = await api_client.post("/api/v1/imports/csv/preview", json={"csv_text": citi_cc})
    assert p_citi.status_code == 200, p_citi.text
    assert p_citi.json()["detected_preset"] == "citi"
    assert p_citi.json()["total_outflows"] == "95.20"
    assert p_citi.json()["total_inflows"] == "95.20"

    # 8. Chase Checking + Amex + Generic
    chase_chk = "\n".join(
        [
            "Details,Posting Date,Description,Amount,Type,Balance,Check or Slip #",
            "DEBIT,09/12/2026,CON EDISON BILL PAY,-112.40,ACH_DEBIT,4887.60,",
            "CREDIT,09/15/2026,DIRECT DEPOSIT PAYROLL,4500.00,ACH_CREDIT,9387.60,",
        ]
    )
    p_ch = await api_client.post("/api/v1/imports/csv/preview", json={"csv_text": chase_chk})
    assert p_ch.status_code == 200 and p_ch.json()["detected_preset"] == "chase"

    amex_csv = "\n".join(
        [
            "Date,Description,Card Member,Account #,Amount",
            "09/10/2026,DELTA AIR LINES,ALEX RIVERA,-11005,420.00",
            "09/15/2026,AUTOPAY PAYMENT - THANK YOU,ALEX RIVERA,-11005,-420.00",
        ]
    )
    p_ax = await api_client.post("/api/v1/imports/csv/preview", json={"csv_text": amex_csv})
    assert p_ax.status_code == 200 and p_ax.json()["detected_preset"] == "amex"
    assert p_ax.json()["invert_signs_applied"] is True
    assert p_ax.json()["total_outflows"] == "420.00"
    assert p_ax.json()["total_inflows"] == "420.00"

    generic_csv = "Date,Description,Amount\n2026-09-10,LOCAL COFFEE,-6.75\n2026-09-15,REFUND,6.75\n"
    p_gen = await api_client.post(
        "/api/v1/imports/csv/preview", json={"csv_text": generic_csv, "preset": "generic"}
    )
    assert p_gen.status_code == 200 and p_gen.json()["valid_rows"] == 2

