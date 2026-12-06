"""Comprehensive tests for Phase 4A Plaid Investments ingestion, portfolio analytics, cash flow, worker, and API."""

from __future__ import annotations

import uuid
from collections import deque
from datetime import date, timedelta
from decimal import Decimal
from typing import Any, Callable

import httpx
import pytest
from fastapi import FastAPI
from httpx import ASGITransport
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

import app.api.webhooks as webhooks_api
from app.api.investments import router as investments_router
from app.core.cipher import LocalAesGcmCipher
from app.core.database import get_db
from app.core.security import AuthContext, get_auth_context
from app.domain.cash_flow import compute_cash_flow
from app.domain.investments import (
    compute_investment_portfolio,
    list_investment_transactions,
)
from app.models.account import Account, AccountBalanceSnapshot
from app.models.category import Category
from app.models.enums import (
    AccountType,
    CashFlowType,
    ConnectionStatus,
    HouseholdRole,
    InvestmentTxType,
    SecurityAssetClass,
    SyncJobStatus,
    SyncJobType,
)
from app.models.household import Household, User
from app.models.institution import InstitutionConnection
from app.models.investment import (
    Holding,
    HoldingSnapshot,
    InvestmentTransaction,
    Security,
)
from app.models.sync_job import SyncJob
from app.services.investment_sync_service import InvestmentSyncService
from app.services.plaid_client import (
    BasePlaidClient,
    MockPlaidClient,
    PlaidClientError,
)
from app.workers.arq_worker import (
    WorkerSettings,
    daily_investments_snapshot_cron,
    run_investments_sync_job,
)


class _ScriptedInvestmentsPlaidClient(BasePlaidClient):
    """Programmable Plaid client stub for testing holdings snapshots, closed positions, pagination, and errors."""

    def __init__(
        self,
        *,
        holdings_snapshots: list[dict[str, Any]] | None = None,
        transactions_pages: list[dict[str, Any]] | None = None,
        holdings_error: PlaidClientError | None = None,
    ) -> None:
        self._holdings_snapshots = list(holdings_snapshots or [])
        self._transactions_pages = list(transactions_pages or [])
        self._holdings_error = holdings_error
        self.holdings_calls = 0
        self.tx_calls: list[dict[str, Any]] = []

    async def create_link_token(
        self,
        user_id: str,
        flow_type: str = "banking",
        access_token: str | None = None,
        webhook_url: str | None = None,
    ) -> dict[str, Any]:
        raise NotImplementedError

    async def exchange_public_token(self, public_token: str) -> dict[str, Any]:
        raise NotImplementedError

    async def get_accounts(self, access_token: str) -> list[dict[str, Any]]:
        return []

    async def transactions_sync(
        self,
        access_token: str,
        cursor: str = "",
        count: int = 500,
    ) -> dict[str, Any]:
        raise NotImplementedError

    async def remove_item(self, access_token: str) -> dict[str, Any]:
        return {"request_id": "req-remove-1"}

    async def get_webhook_verification_key(self, key_id: str) -> dict[str, Any]:
        raise NotImplementedError

    async def get_investment_holdings(self, access_token: str) -> dict[str, Any]:
        self.holdings_calls += 1
        if self._holdings_error is not None:
            raise self._holdings_error
        idx = min(self.holdings_calls - 1, len(self._holdings_snapshots) - 1)
        return self._holdings_snapshots[idx]

    async def get_investment_transactions(
        self,
        access_token: str,
        start_date: str,
        end_date: str,
        count: int = 500,
        offset: int = 0,
    ) -> dict[str, Any]:
        self.tx_calls.append(
            {
                "access_token": access_token,
                "start_date": start_date,
                "end_date": end_date,
                "count": count,
                "offset": offset,
            }
        )
        if not self._transactions_pages:
            return {
                "accounts": [],
                "securities": [],
                "investment_transactions": [],
                "total_investment_transactions": 0,
            }
        page_idx = min(len(self.tx_calls) - 1, len(self._transactions_pages) - 1)
        return self._transactions_pages[page_idx]


def _assert_valid_sankey_dag(sankey: dict[str, list[dict[str, Any]]]) -> None:
    nodes = sankey["nodes"]
    links = sankey["links"]
    n = len(nodes)
    assert n > 0 and len(links) > 0
    in_degree = [0] * n
    adj: list[list[int]] = [[] for _ in range(n)]
    for link in links:
        src, tgt, val = link["source"], link["target"], link["value"]
        assert 0 <= src < n and 0 <= tgt < n and src != tgt and val > 0
        adj[src].append(tgt)
        in_degree[tgt] += 1
    queue = deque(idx for idx in range(n) if in_degree[idx] == 0)
    visited = 0
    while queue:
        u = queue.popleft()
        visited += 1
        for v in adj[u]:
            in_degree[v] -= 1
            if in_degree[v] == 0:
                queue.append(v)
    assert visited == n


@pytest.mark.asyncio
async def test_investment_sync_service_upserts_holdings_nullable_cost_basis_and_sign_normalization(
    db_session: AsyncSession,
    household_a: tuple[User, Household],
    make_connection: Callable[..., Any],
    test_cipher: LocalAesGcmCipher,
) -> None:
    user, household = household_a
    conn: InstitutionConnection = await make_connection(
        household.id,
        user.id,
        access_token="access-mock-vanguard-abcdef1234",
        institution_id="ins_115617",
        institution_name="Vanguard",
    )
    sync_job = SyncJob(
        id=uuid.uuid4(),
        connection_id=conn.id,
        job_type=SyncJobType.INVESTMENTS_SYNC.value,
        status=SyncJobStatus.QUEUED.value,
    )
    db_session.add(sync_job)
    await db_session.commit()

    mock_plaid = MockPlaidClient()
    service = InvestmentSyncService(plaid_client=mock_plaid, cipher=test_cipher)
    result = await service.sync_connection_investments(
        db=db_session,
        connection_id=conn.id,
        backfill_days=365,
        sync_job_id=sync_job.id,
    )

    assert result["skipped"] is False
    assert result["accounts_synced"] == 3
    assert result["holdings_synced"] == 7
    assert result["holdings_removed"] == 0
    assert result["transactions_synced"] == 8

    # Verify products_enabled updated & deduplicated
    await db_session.refresh(conn)
    assert "investments" in conn.products_enabled
    assert conn.products_enabled.count("investments") == 1
    assert conn.status == ConnectionStatus.ACTIVE.value

    await db_session.refresh(sync_job)
    assert sync_job.status == SyncJobStatus.COMPLETED.value
    assert sync_job.records_fetched == 15

    # Verify securities asset class mapping
    sec_res = await db_session.execute(select(Security))
    sec_by_ticker = {s.ticker_symbol: s for s in sec_res.scalars().all()}
    assert sec_by_ticker["VOO"].asset_class == SecurityAssetClass.ETF.value
    assert sec_by_ticker["AAPL"].asset_class == SecurityAssetClass.EQUITY.value
    assert sec_by_ticker["SPAXX"].asset_class == SecurityAssetClass.CASH.value
    assert sec_by_ticker["BTC"].asset_class == SecurityAssetClass.CRYPTO.value
    assert sec_by_ticker["VFIAX"].asset_class == SecurityAssetClass.MUTUAL_FUND.value

    # Verify nullable cost_basis preserved for 401(k) mutual fund VFIAX
    vfiax_holding = (
        await db_session.execute(
            select(Holding).where(Holding.security_id == sec_by_ticker["VFIAX"].id)
        )
    ).scalar_one()
    assert vfiax_holding.cost_basis is None
    assert vfiax_holding.market_value == Decimal("32400.0000")

    # Verify daily account balance snapshots (3 for today + historical reconstructions) & holding snapshots created
    acc_snaps = list((await db_session.execute(select(AccountBalanceSnapshot))).scalars().all())
    latest_snap_date = max(s.as_of_date for s in acc_snaps)
    today_acc_snaps = [s for s in acc_snaps if s.as_of_date == latest_snap_date]
    assert len(today_acc_snaps) == 3
    assert len(acc_snaps) >= 3
    h_snaps = list((await db_session.execute(select(HoldingSnapshot))).scalars().all())
    assert len(h_snaps) == 7

    # Verify sign normalization: BUY (-), FEE (-), SELL (+), CASH dividend/interest (+)
    inv_txs = list((await db_session.execute(select(InvestmentTransaction))).scalars().all())
    by_type: dict[str, list[InvestmentTransaction]] = {}
    for tx in inv_txs:
        by_type.setdefault(tx.inv_type, []).append(tx)

    assert all(tx.amount < 0 for tx in by_type[InvestmentTxType.BUY.value])
    assert all(tx.amount < 0 for tx in by_type[InvestmentTxType.FEE.value])
    assert all(tx.amount > 0 for tx in by_type[InvestmentTxType.SELL.value])
    assert all(tx.amount > 0 for tx in by_type[InvestmentTxType.CASH.value])

    # Exact values check
    sell_tx = by_type[InvestmentTxType.SELL.value][0]
    assert sell_tx.amount == Decimal("2250.0000")
    fee_tx = by_type[InvestmentTxType.FEE.value][0]
    assert fee_tx.amount == Decimal("-25.0000")


@pytest.mark.asyncio
async def test_investment_sync_removes_closed_positions_and_paginates_transactions(
    db_session: AsyncSession,
    household_a: tuple[User, Household],
    make_connection: Callable[..., Any],
    test_cipher: LocalAesGcmCipher,
) -> None:
    user, household = household_a
    conn: InstitutionConnection = await make_connection(
        household.id,
        user.id,
        access_token="access-mock-vanguard-closedpos",
        institution_name="Vanguard",
    )

    acc_payload = {
        "account_id": "acc-brok-1",
        "name": "Brokerage",
        "official_name": "Individual Brokerage",
        "mask": "1111",
        "type": "investment",
        "subtype": "brokerage",
        "balances": {"current": 60000.0, "available": 1000.0, "iso_currency_code": "USD"},
    }
    sec_voo = {
        "security_id": "sec-voo",
        "ticker_symbol": "VOO",
        "name": "Vanguard S&P 500 ETF",
        "type": "etf",
        "iso_currency_code": "USD",
        "close_price": 500.0,
    }
    sec_btc = {
        "security_id": "sec-btc",
        "ticker_symbol": "BTC",
        "name": "Bitcoin",
        "type": "cryptocurrency",
        "iso_currency_code": "USD",
        "close_price": 80000.0,
    }

    snapshot_1 = {
        "accounts": [acc_payload],
        "securities": [sec_voo, sec_btc],
        "holdings": [
            {
                "account_id": "acc-brok-1",
                "security_id": "sec-voo",
                "quantity": 100.0,
                "institution_price": 500.0,
                "institution_value": 50000.0,
                "cost_basis": 40000.0,
            },
            {
                "account_id": "acc-brok-1",
                "security_id": "sec-btc",
                "quantity": 0.125,
                "institution_price": 80000.0,
                "institution_value": 10000.0,
                "cost_basis": 6000.0,
            },
        ],
    }
    # Snapshot 2: BTC completely sold (closed position!), VOO price rose to $520
    snapshot_2 = {
        "accounts": [
            {
                **acc_payload,
                "balances": {"current": 52000.0, "available": 1000.0, "iso_currency_code": "USD"},
            }
        ],
        "securities": [sec_voo],
        "holdings": [
            {
                "account_id": "acc-brok-1",
                "security_id": "sec-voo",
                "quantity": 100.0,
                "institution_price": 520.0,
                "institution_value": 52000.0,
                "cost_basis": 40000.0,
            },
        ],
    }

    today_str = date.today().isoformat()
    tx_page_1 = {
        "accounts": [acc_payload],
        "securities": [sec_voo],
        "investment_transactions": [
            {
                "investment_transaction_id": "invtx-p1",
                "account_id": "acc-brok-1",
                "security_id": "sec-voo",
                "date": today_str,
                "name": "BUY VOO",
                "type": "buy",
                "subtype": "buy",
                "quantity": 10.0,
                "price": 500.0,
                "fees": 0.0,
                "amount": 5000.0,
            }
        ],
        "total_investment_transactions": 2,
    }
    tx_page_2 = {
        "accounts": [acc_payload],
        "securities": [sec_btc],
        "investment_transactions": [
            {
                "investment_transaction_id": "invtx-p2",
                "account_id": "acc-brok-1",
                "security_id": "sec-btc",
                "date": today_str,
                "name": "SELL BTC",
                "type": "sell",
                "subtype": "sell",
                "quantity": -0.125,
                "price": 80000.0,
                "fees": 0.0,
                "amount": -10000.0,
            }
        ],
        "total_investment_transactions": 2,
    }

    plaid_stub = _ScriptedInvestmentsPlaidClient(
        holdings_snapshots=[snapshot_1, snapshot_2],
        transactions_pages=[tx_page_1, tx_page_2],
    )
    service = InvestmentSyncService(plaid_client=plaid_stub, cipher=test_cipher)

    # First sync: 2 holdings + 2 paginated investment transactions
    res1 = await service.sync_connection_investments(db_session, conn.id, backfill_days=90)
    assert res1["holdings_synced"] == 2
    assert res1["holdings_removed"] == 0
    assert res1["transactions_synced"] == 2
    assert len(plaid_stub.tx_calls) == 2
    assert plaid_stub.tx_calls[0]["offset"] == 0
    assert plaid_stub.tx_calls[1]["offset"] == 1

    holdings_after_1 = list((await db_session.execute(select(Holding))).scalars().all())
    assert len(holdings_after_1) == 2

    # Second sync: BTC position removed, VOO updated to 52,000
    plaid_stub._transactions_pages = []
    res2 = await service.sync_connection_investments(db_session, conn.id, backfill_days=30)
    assert res2["holdings_synced"] == 1
    assert res2["holdings_removed"] == 1

    holdings_after_2 = list((await db_session.execute(select(Holding))).scalars().all())
    assert len(holdings_after_2) == 1
    assert holdings_after_2[0].market_value == Decimal("52000.0000")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "error_code",
    ["PRODUCTS_NOT_SUPPORTED", "NO_INVESTMENT_ACCOUNTS", "ITEM_NOT_SUPPORTED"],
)
async def test_investment_sync_skips_gracefully_without_marking_connection_error(
    db_session: AsyncSession,
    household_a: tuple[User, Household],
    make_connection: Callable[..., Any],
    test_cipher: LocalAesGcmCipher,
    error_code: str,
) -> None:
    user, household = household_a
    conn: InstitutionConnection = await make_connection(
        household.id,
        user.id,
        status=ConnectionStatus.ACTIVE.value,
    )
    plaid_stub = _ScriptedInvestmentsPlaidClient(
        holdings_error=PlaidClientError(
            "Not supported",
            error_code=error_code,
            error_type="ITEM_ERROR",
            status_code=400,
        )
    )
    service = InvestmentSyncService(plaid_client=plaid_stub, cipher=test_cipher)
    result = await service.sync_connection_investments(db_session, conn.id)

    assert result["skipped"] is True
    assert result["reason"] == error_code
    await db_session.refresh(conn)
    assert conn.status == ConnectionStatus.ACTIVE.value
    assert conn.error_code is None


@pytest.mark.asyncio
async def test_compute_investment_portfolio_exact_totals_weights_and_null_cost_basis(
    db_session: AsyncSession,
    household_a: tuple[User, Household],
    household_b: tuple[User, Household],
    make_connection: Callable[..., Any],
    make_account: Callable[..., Any],
    test_cipher: LocalAesGcmCipher,
) -> None:
    user_a, hh_a = household_a
    _, hh_b = household_b

    conn_a = await make_connection(
        hh_a.id,
        user_a.id,
        access_token="access-mock-vanguard-portfolio1",
        institution_name="Vanguard",
    )
    # Create a hidden investment account in household A that MUST be excluded
    await make_account(
        hh_a.id,
        name="Hidden Brokerage",
        account_type=AccountType.INVESTMENT.value,
        subtype="brokerage",
        current_balance=Decimal("99999.0000"),
        is_hidden=True,
    )
    # Create an investment account in household B that MUST NOT leak into household A
    await make_account(
        hh_b.id,
        name="Bob's Brokerage",
        account_type=AccountType.INVESTMENT.value,
        subtype="brokerage",
        current_balance=Decimal("75000.0000"),
    )

    ref_date = date(2026, 11, 20)
    mock_plaid = MockPlaidClient(reference_date=ref_date)
    service = InvestmentSyncService(plaid_client=mock_plaid, cipher=test_cipher)
    await service.sync_connection_investments(db_session, conn_a.id, backfill_days=365)

    portfolio = await compute_investment_portfolio(
        db_session,
        hh_a.id,
        as_of_date=ref_date,
    )

    # MockPlaidClient holdings:
    # Brokerage: VOO (52,000 / cb 41,500) + AAPL (18,000 / cb 14,400) + BTC (11,500 / cb 7,800) + SPAXX (3,000 / cb 3,000) = 84,500
    # Roth IRA:  VOO (39,000 / cb 31,000) + SPAXX (2,200 / cb 2,200) = 41,200
    # 401(k):    VFIAX (32,400 / cb None) = 32,400
    # Total MV = 84,500 + 41,200 + 32,400 = 158,100.00
    # Cost Basis (non-null only) = 41,500 + 14,400 + 7,800 + 3,000 + 31,000 + 2,200 = 99,900.00
    # MV with Cost Basis = 84,500 + 41,200 = 125,700.00
    # Unrealized Gain (strictly over holdings with cost_basis) = 125,700 - 99,900 = 25,800.00
    # Unrealized Gain % = 25,800 / 99,900 * 100 = 25.83%
    assert portfolio["total_market_value"] == "158100.00"
    assert portfolio["total_cost_basis"] == "99900.00"
    assert portfolio["total_unrealized_gain"] == "25800.00"
    assert portfolio["total_unrealized_gain_pct"] == round(
        float(Decimal("25800") / Decimal("99900") * 100), 2
    )
    assert portfolio["holdings_missing_cost_basis"] == 1

    # Trailing 12m dividends/interest: 245.60 + 18.40 + 168.75 = 432.75
    assert portfolio["trailing_12m_dividends"] == "432.75"

    # Asset allocation weights must sum to 100%
    weights_sum = sum(Decimal(str(a["weight_pct"])) for a in portfolio["by_asset_class"])
    assert weights_sum == Decimal("100.00")

    # Holdings sorted by market_value DESC
    mvs = [Decimal(h["market_value"]) for h in portfolio["holdings"]]
    assert mvs == sorted(mvs, reverse=True)
    assert portfolio["holdings"][0]["ticker_symbol"] == "VOO"
    assert portfolio["holdings"][0]["market_value"] == "52000.00"

    # Verify VFIAX holding exposes null cost_basis & null unrealized gain
    vfiax_out = next(h for h in portfolio["holdings"] if h["ticker_symbol"] == "VFIAX")
    assert vfiax_out["cost_basis"] is None
    assert vfiax_out["unrealized_gain"] is None
    assert vfiax_out["unrealized_gain_pct"] is None

    # Verify 401k account rollup has null cost_basis & unrealized_gain
    acc_401k = next(a for a in portfolio["by_account"] if a["subtype"] == "401k")
    assert acc_401k["market_value"] == "32400.00"
    assert acc_401k["cost_basis"] is None
    assert acc_401k["unrealized_gain"] is None


@pytest.mark.asyncio
async def test_compute_cash_flow_includes_cash_dividends_and_excludes_trades(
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
        current_balance=Decimal("10000.0000"),
    )
    brokerage = await make_account(
        household.id,
        name="Vanguard Brokerage",
        account_type=AccountType.INVESTMENT.value,
        subtype="brokerage",
        current_balance=Decimal("50000.0000"),
    )
    hidden_brokerage = await make_account(
        household.id,
        name="Hidden Brokerage",
        account_type=AccountType.INVESTMENT.value,
        subtype="brokerage",
        current_balance=Decimal("25000.0000"),
        is_hidden=True,
    )

    # Regular banking income + expense
    await make_transaction(
        checking.id,
        posted_date=date(2026, 4, 1),
        amount=Decimal("5000.0000"),
        raw_description="PAYROLL",
        auto_category_id=system_categories["Salary & Payroll"].id,
        cash_flow_type=CashFlowType.INCOME.value,
    )
    await make_transaction(
        checking.id,
        posted_date=date(2026, 4, 5),
        amount=Decimal("-2000.0000"),
        raw_description="RENT",
        auto_category_id=system_categories["Housing & Rent"].id,
        cash_flow_type=CashFlowType.EXPENSE.value,
    )

    # Investment transactions:
    # 1) CASH dividend (+350.00) -> MUST be counted in total_inflows, net, trend, and Sankey!
    # 2) BUY (-4000.00) -> MUST NOT be counted as an expense!
    # 3) SELL (+1500.00) -> MUST NOT be counted as income or expense!
    # 4) TRANSFER (-1000.00) -> MUST NOT be counted!
    # 5) CASH dividend on hidden brokerage (+999.00) -> MUST NOT be counted!
    db_session.add_all(
        [
            InvestmentTransaction(
                id=uuid.uuid4(),
                account_id=brokerage.id,
                external_inv_tx_id="invtx-cf-div",
                date=date(2026, 4, 15),
                name="VOO DIVIDEND",
                inv_type=InvestmentTxType.CASH.value,
                inv_subtype="dividend",
                amount=Decimal("350.0000"),
                currency="USD",
            ),
            InvestmentTransaction(
                id=uuid.uuid4(),
                account_id=brokerage.id,
                external_inv_tx_id="invtx-cf-buy",
                date=date(2026, 4, 16),
                name="BUY VOO",
                inv_type=InvestmentTxType.BUY.value,
                inv_subtype="buy",
                amount=Decimal("-4000.0000"),
                currency="USD",
            ),
            InvestmentTransaction(
                id=uuid.uuid4(),
                account_id=brokerage.id,
                external_inv_tx_id="invtx-cf-sell",
                date=date(2026, 4, 17),
                name="SELL AAPL",
                inv_type=InvestmentTxType.SELL.value,
                inv_subtype="sell",
                amount=Decimal("1500.0000"),
                currency="USD",
            ),
            InvestmentTransaction(
                id=uuid.uuid4(),
                account_id=brokerage.id,
                external_inv_tx_id="invtx-cf-xfer",
                date=date(2026, 4, 18),
                name="INTERNAL TRANSFER",
                inv_type=InvestmentTxType.TRANSFER.value,
                inv_subtype="transfer",
                amount=Decimal("-1000.0000"),
                currency="USD",
            ),
            InvestmentTransaction(
                id=uuid.uuid4(),
                account_id=hidden_brokerage.id,
                external_inv_tx_id="invtx-cf-hidden-div",
                date=date(2026, 4, 19),
                name="HIDDEN DIVIDEND",
                inv_type=InvestmentTxType.CASH.value,
                inv_subtype="dividend",
                amount=Decimal("999.0000"),
                currency="USD",
            ),
        ]
    )
    await db_session.commit()

    res = await compute_cash_flow(
        db=db_session,
        household_id=household.id,
        start_date=date(2026, 4, 1),
        end_date=date(2026, 4, 30),
        granularity="month",
    )

    assert res["total_inflows"] == "5350.00"
    assert res["total_outflows"] == "2000.00"
    assert res["net_cash_flow"] == "3350.00"
    assert res["savings_rate"] == round(float(Decimal("3350") / Decimal("5350") * 100), 2)

    # Trend for 2026-04 includes the $350 dividend in inflows and excludes BUY/SELL from outflows
    april_trend = next(p for p in res["trend"] if p["period"] == "2026-04")
    assert april_trend["inflows"] == "5350.00"
    assert april_trend["outflows"] == "2000.00"

    # Sankey contains "Dividends & Interest" node with value 350.0 and conserves total flow 5350.00
    sankey = res["sankey"]
    _assert_valid_sankey_dag(sankey)
    node_by_name = {node["name"]: idx for idx, node in enumerate(sankey["nodes"])}
    assert "Dividends & Interest" in node_by_name
    div_idx = node_by_name["Dividends & Interest"]
    hub_idx = node_by_name["Total Inflows"]

    div_link = next(
        l for l in sankey["links"] if l["source"] == div_idx and l["target"] == hub_idx
    )
    assert Decimal(str(div_link["value"])) == Decimal("350.00")

    in_sum = sum(
        Decimal(str(l["value"])) for l in sankey["links"] if l["target"] == hub_idx
    )
    out_sum = sum(
        Decimal(str(l["value"])) for l in sankey["links"] if l["source"] == hub_idx
    )
    assert in_sum == Decimal("5350.00")
    assert out_sum == Decimal("5350.00")


@pytest.mark.asyncio
async def test_list_investment_transactions_filtering_and_api_routes(
    db_session: AsyncSession,
    session_factory: async_sessionmaker[AsyncSession],
    household_a: tuple[User, Household],
    make_connection: Callable[..., Any],
) -> None:
    user, household = household_a
    conn = await make_connection(
        household.id,
        user.id,
        access_token="access-mock-vanguard-api123",
        institution_name="Vanguard",
    )
    conn.products_enabled = ["investments"]
    await db_session.commit()

    # Mount investments router on a lightweight test FastAPI app with auth/db overrides
    test_app = FastAPI()
    test_app.include_router(investments_router, prefix="/api/v1")

    async def _override_db():
        async with session_factory() as session:
            yield session

    async def _override_auth() -> AuthContext:
        return AuthContext(
            user=user,
            household=household,
            role=HouseholdRole.OWNER.value,
        )

    test_app.dependency_overrides[get_db] = _override_db
    test_app.dependency_overrides[get_auth_context] = _override_auth

    async with httpx.AsyncClient(
        transport=ASGITransport(app=test_app),
        base_url="http://testserver",
    ) as client:
        # 1. POST /api/v1/investments/sync
        sync_resp = await client.post("/api/v1/investments/sync")
        assert sync_resp.status_code == 200
        sync_body = sync_resp.json()
        assert sync_body["connections_synced"] == 1
        assert sync_body["holdings_synced"] == 7
        assert sync_body["transactions_synced"] == 8

        # 2. GET /api/v1/investments/portfolio
        port_resp = await client.get("/api/v1/investments/portfolio")
        assert port_resp.status_code == 200
        port_body = port_resp.json()
        assert port_body["total_market_value"] == "158100.00"
        assert port_body["holdings_missing_cost_basis"] == 1
        assert len(port_body["holdings"]) == 7

        # 3. GET /api/v1/investments/transactions with inv_type & search filters
        tx_resp = await client.get(
            "/api/v1/investments/transactions",
            params={"inv_type": "CASH", "search": "VOO"},
        )
        assert tx_resp.status_code == 200
        tx_body = tx_resp.json()
        assert tx_body["total"] == 2
        assert all(item["inv_type"] == "CASH" for item in tx_body["items"])
        assert all(item["ticker_symbol"] == "VOO" for item in tx_body["items"])


@pytest.mark.asyncio
async def test_arq_worker_investments_job_cron_and_webhooks(
    db_session: AsyncSession,
    session_factory: async_sessionmaker[AsyncSession],
    household_a: tuple[User, Household],
    make_connection: Callable[..., Any],
    test_cipher: LocalAesGcmCipher,
    api_client: httpx.AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user, household = household_a
    inv_conn = await make_connection(
        household.id,
        user.id,
        access_token="access-mock-vanguard-worker1",
        external_item_id="item-inv-webhook-1",
        institution_name="Vanguard",
    )
    inv_conn.products_enabled = ["investments"]
    # Banking-only connection should NOT be picked up by daily_investments_snapshot_cron
    bank_conn = await make_connection(
        household.id,
        user.id,
        access_token="access-mock-chase-worker1",
        external_item_id="item-bank-only-1",
        institution_name="Chase",
    )
    bank_conn.products_enabled = ["transactions"]
    await db_session.commit()

    # Verify WorkerSettings registration
    assert run_investments_sync_job in WorkerSettings.functions
    cron_coros = {c.coroutine for c in WorkerSettings.cron_jobs}
    assert daily_investments_snapshot_cron in cron_coros

    # Execute run_investments_sync_job directly
    ctx: dict[str, Any] = {
        "session_factory": session_factory,
        "plaid": MockPlaidClient(),
        "cipher": test_cipher,
    }
    job_res = await run_investments_sync_job(ctx, str(inv_conn.id), backfill_days=365)
    assert job_res["skipped"] is False
    assert job_res["holdings_synced"] == 7

    # Execute daily_investments_snapshot_cron with a fake ARQ pool
    enqueued_calls: list[tuple[Any, ...]] = []

    class _FakeArqPool:
        async def enqueue_job(self, *args: Any) -> None:
            enqueued_calls.append(args)

    cron_res = await daily_investments_snapshot_cron(
        {"session_factory": session_factory, "arq_pool": _FakeArqPool()}
    )
    assert cron_res["enqueued"] == 1
    assert cron_res["connection_ids"] == [str(inv_conn.id)]
    assert enqueued_calls == [("run_investments_sync_job", str(inv_conn.id), 30)]

    # Verify Plaid investment webhooks enqueue run_investments_sync_job with exact lookback days
    webhook_enqueued: list[tuple[uuid.UUID, int]] = []

    async def _fake_verify_webhook(**_kwargs: Any) -> dict[str, Any]:
        return {"iat": 0}

    async def _fake_enqueue_inv(
        connection_id: uuid.UUID,
        backfill_days: int = 365,
        sync_job_id: uuid.UUID | None = None,
    ) -> bool:
        webhook_enqueued.append((connection_id, backfill_days))
        return True

    monkeypatch.setattr(webhooks_api, "verify_plaid_webhook", _fake_verify_webhook)
    monkeypatch.setattr(webhooks_api, "enqueue_investments_sync_job", _fake_enqueue_inv)

    for wh_type, wh_code, expected_days in [
        ("HOLDINGS", "DEFAULT_UPDATE", 30),
        ("INVESTMENTS_TRANSACTIONS", "DEFAULT_UPDATE", 30),
        ("INVESTMENTS_TRANSACTIONS", "HISTORICAL_UPDATE", 730),
    ]:
        resp = await api_client.post(
            "/api/v1/webhooks/plaid",
            json={
                "webhook_type": wh_type,
                "webhook_code": wh_code,
                "item_id": "item-inv-webhook-1",
            },
            headers={"Plaid-Verification": "dummy.jwt.sig"},
        )
        assert resp.status_code == 200
        assert resp.json() == {"received": True}
        assert webhook_enqueued[-1] == (inv_conn.id, expected_days)


@pytest.mark.asyncio
async def test_retirement_bucket_and_asset_class_tx_filtering(
    db_session: AsyncSession,
    household_a: tuple[User, Household],
    make_account: Callable[..., Any],
) -> None:
    """401(k) accounts (even with 0 itemized holdings) appear in RETIREMENT allocation and support asset_class tx filtering."""
    _, hh = household_a
    today = date.today()

    taxable = await make_account(
        hh.id,
        name="Individual Cash",
        account_type=AccountType.INVESTMENT.value,
        subtype="brokerage",
        current_balance=Decimal("10000.00"),
    )
    k401 = await make_account(
        hh.id,
        name="BLOCK 401(K) PLAN",
        account_type=AccountType.INVESTMENT.value,
        subtype="401k",
        current_balance=Decimal("90000.00"),
    )
    unitemized = await make_account(
        hh.id,
        name="Individual - TOD",
        account_type=AccountType.INVESTMENT.value,
        subtype="brokerage",
        current_balance=Decimal("20000.00"),
    )

    sec_voo = Security(
        external_security_id="sec-voo-ret-test",
        ticker_symbol="VOO",
        name="Vanguard S&P 500 ETF",
        asset_class=SecurityAssetClass.ETF.value,
        currency="USD",
    )
    db_session.add(sec_voo)
    await db_session.flush()

    db_session.add(
        Holding(
            account_id=taxable.id,
            security_id=sec_voo.id,
            quantity=Decimal("20"),
            institution_price=Decimal("500.00"),
            market_value=Decimal("10000.00"),
            cost_basis=Decimal("8000.00"),
        )
    )
    db_session.add_all(
        [
            InvestmentTransaction(
                account_id=taxable.id,
                security_id=sec_voo.id,
                external_inv_tx_id="inv-tx-etf-1",
                date=today - timedelta(days=5),
                name="BUY VOO",
                inv_type=InvestmentTxType.BUY.value,
                inv_subtype="buy",
                amount=Decimal("-500.00"),
                currency="USD",
            ),
            InvestmentTransaction(
                account_id=k401.id,
                external_inv_tx_id="inv-tx-401k-1",
                date=today - timedelta(days=4),
                name="401k Contribution",
                inv_type=InvestmentTxType.CASH.value,
                inv_subtype="contribution",
                amount=Decimal("1500.00"),
                currency="USD",
            ),
        ]
    )
    await db_session.commit()

    portfolio = await compute_investment_portfolio(db_session, hh.id, as_of_date=today)
    assert portfolio["total_market_value"] == "120000.00"
    by_ac = {item["asset_class"]: item for item in portfolio["by_asset_class"]}
    assert by_ac["RETIREMENT"]["market_value"] == "90000.00"
    assert by_ac["UNITEMIZED"]["market_value"] == "20000.00"
    assert by_ac["ETF"]["market_value"] == "10000.00"

    # Filter investment transactions by RETIREMENT vs ETF
    ret_txs = await list_investment_transactions(db_session, hh.id, asset_class="RETIREMENT")
    assert ret_txs["total"] == 1
    assert ret_txs["items"][0]["account_id"] == k401.id
    assert ret_txs["items"][0]["is_retirement"] is True

    etf_txs = await list_investment_transactions(db_session, hh.id, asset_class="ETF")
    assert etf_txs["total"] == 1
    assert etf_txs["items"][0]["account_id"] == taxable.id
    assert etf_txs["items"][0]["asset_class"] == "ETF"


@pytest.mark.asyncio
async def test_etf_subclassification_cash_bond_commodity_crypto_vs_equity(
    db_session: AsyncSession,
    household_a: tuple[User, Household],
    make_account: Callable[..., Any],
) -> None:
    """ETFs are sub-classified into Cash & T-Bill (SGOV), Bond (VTEB), Gold/Commodity (GLD), Crypto (IBIT), and Equity ETFs (VOO/QQQ)."""
    _, hh = household_a
    today = date.today()
    brokerage = await make_account(
        hh.id,
        name="Taxable Brokerage",
        account_type=AccountType.INVESTMENT.value,
        subtype="brokerage",
        current_balance=Decimal("100000.00"),
    )

    secs = [
        Security(
            external_security_id="etf-sub-sgov",
            ticker_symbol="SGOV",
            name="iShares 0-3 Month Treasury Bond ETF",
            asset_class=SecurityAssetClass.ETF.value,
            currency="USD",
        ),
        Security(
            external_security_id="etf-sub-qqq",
            ticker_symbol="QQQ",
            name="Invesco QQQ Trust",
            asset_class=SecurityAssetClass.ETF.value,
            currency="USD",
        ),
        Security(
            external_security_id="etf-sub-vteb",
            ticker_symbol="VTEB",
            name="Vanguard Tax-Exempt Bond ETF",
            asset_class=SecurityAssetClass.ETF.value,
            currency="USD",
        ),
        Security(
            external_security_id="etf-sub-gld",
            ticker_symbol="GLD",
            name="SPDR Gold Shares",
            asset_class=SecurityAssetClass.ETF.value,
            currency="USD",
        ),
        Security(
            external_security_id="etf-sub-ibit",
            ticker_symbol="IBIT",
            name="iShares Bitcoin Trust ETF",
            asset_class=SecurityAssetClass.ETF.value,
            currency="USD",
        ),
    ]
    db_session.add_all(secs)
    await db_session.flush()

    mvs = [
        Decimal("50000.00"),
        Decimal("30000.00"),
        Decimal("10000.00"),
        Decimal("6000.00"),
        Decimal("4000.00"),
    ]
    for sec, mv in zip(secs, mvs, strict=True):
        db_session.add(
            Holding(
                account_id=brokerage.id,
                security_id=sec.id,
                quantity=Decimal("100"),
                institution_price=mv / Decimal("100"),
                market_value=mv,
                cost_basis=mv,
            )
        )
    db_session.add_all(
        [
            InvestmentTransaction(
                account_id=brokerage.id,
                security_id=secs[0].id,  # SGOV
                external_inv_tx_id="inv-tx-sgov-1",
                date=today - timedelta(days=2),
                name="BUY SGOV",
                inv_type=InvestmentTxType.BUY.value,
                inv_subtype="buy",
                amount=Decimal("-1000.00"),
                currency="USD",
            ),
            InvestmentTransaction(
                account_id=brokerage.id,
                security_id=secs[1].id,  # QQQ
                external_inv_tx_id="inv-tx-qqq-1",
                date=today - timedelta(days=1),
                name="BUY QQQ",
                inv_type=InvestmentTxType.BUY.value,
                inv_subtype="buy",
                amount=Decimal("-500.00"),
                currency="USD",
            ),
        ]
    )
    await db_session.commit()

    portfolio = await compute_investment_portfolio(db_session, hh.id, as_of_date=today)
    by_ac = {item["asset_class"]: item for item in portfolio["by_asset_class"]}
    assert by_ac["CASH_ETF"]["market_value"] == "50000.00"
    assert by_ac["ETF"]["market_value"] == "30000.00"
    assert by_ac["ETF"]["label"] == "Equity ETFs"
    assert by_ac["BOND_ETF"]["market_value"] == "10000.00"
    assert by_ac["COMMODITY_ETF"]["market_value"] == "6000.00"
    assert by_ac["CRYPTO"]["market_value"] == "4000.00"

    # Activity filtering cleanly separates SGOV (CASH_ETF) from QQQ (ETF)
    cash_etf_txs = await list_investment_transactions(db_session, hh.id, asset_class="CASH_ETF")
    assert cash_etf_txs["total"] == 1
    assert cash_etf_txs["items"][0]["ticker_symbol"] == "SGOV"

    eq_etf_txs = await list_investment_transactions(db_session, hh.id, asset_class="ETF")
    assert eq_etf_txs["total"] == 1
    assert eq_etf_txs["items"][0]["ticker_symbol"] == "QQQ"


@pytest.mark.asyncio
async def test_certificate_of_deposit_counts_as_investment_and_excludes_from_liquid_cash(
    db_session: AsyncSession,
    household_a: tuple[User, Household],
    make_account: Callable[..., Any],
    make_transaction: Callable[..., Any],
) -> None:
    """Bank-reported CDs (e.g. Citi DEPOSITORY/savings 'Certificate of Deposit') appear in Investments under CDs & Term Deposits."""
    from app.domain.cash_flow import compute_cash_flow
    from app.models.enums import CashFlowType

    _, hh = household_a
    today = date.today()

    cd_acc = await make_account(
        hh.id,
        name="Certificate of Deposit",
        account_type=AccountType.DEPOSITORY.value,
        subtype="savings",
        current_balance=Decimal("25000.0000"),
    )
    savings_acc = await make_account(
        hh.id,
        name="High-Yield Savings",
        account_type=AccountType.DEPOSITORY.value,
        subtype="savings",
        current_balance=Decimal("8000.0000"),
    )
    # Trailing 12M interest on the CD
    await make_transaction(
        cd_acc.id,
        posted_date=today - timedelta(days=30),
        amount=Decimal("100.0000"),
        raw_description="INTEREST PAYMENT",
        plaid_pfc_primary="INCOME",
        plaid_pfc_detailed="INCOME_INTEREST_EARNED",
        cash_flow_type=CashFlowType.INCOME.value,
    )
    await make_transaction(
        cd_acc.id,
        posted_date=today - timedelta(days=60),
        amount=Decimal("150.0000"),
        raw_description="INTEREST PAYMENT",
        plaid_pfc_primary="INCOME",
        plaid_pfc_detailed="INCOME_INTEREST_EARNED",
        cash_flow_type=CashFlowType.INCOME.value,
    )
    # Regular savings interest should NOT be added to investment portfolio dividends
    await make_transaction(
        savings_acc.id,
        posted_date=today - timedelta(days=30),
        amount=Decimal("20.0000"),
        raw_description="Interest Payment",
        plaid_pfc_primary="INCOME",
        plaid_pfc_detailed="INCOME_INTEREST_EARNED",
        cash_flow_type=CashFlowType.INCOME.value,
    )
    await db_session.commit()

    portfolio = await compute_investment_portfolio(db_session, hh.id, as_of_date=today)
    assert portfolio["total_market_value"] == "25000.00"
    assert portfolio["trailing_12m_dividends"] == "250.00"
    assert len(portfolio["by_account"]) == 1
    assert portfolio["by_account"][0]["account_id"] == cd_acc.id
    assert portfolio["by_account"][0]["subtype"] == "cd"
    assert portfolio["by_account"][0]["trailing_12m_dividends"] == "250.00"

    by_ac = {item["asset_class"]: item for item in portfolio["by_asset_class"]}
    assert "CD" in by_ac
    assert by_ac["CD"]["label"] == "CDs & Term Deposits"
    assert by_ac["CD"]["market_value"] == "25000.00"
    assert by_ac["CD"]["weight_pct"] == 100.0

    # Activity filter for CD works cleanly without errors
    cd_txs = await list_investment_transactions(db_session, hh.id, asset_class="CD")
    assert cd_txs["total"] == 0

    # Cash flow liquid_cash excludes locked CD balance (only counts High-Yield Savings)
    cf = await compute_cash_flow(
        db_session,
        hh.id,
        start_date=today - timedelta(days=90),
        end_date=today,
        currency="USD",
    )
    assert cf["liquid_cash"] == "8000.00"
