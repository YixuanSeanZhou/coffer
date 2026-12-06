"""Unit & DB integration tests for atomic Plaid SyncService operations."""

from __future__ import annotations

import uuid
from collections.abc import Awaitable, Callable
from datetime import date
from decimal import Decimal
from typing import Any

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.cipher import LocalAesGcmCipher
from app.models.category import Category
from app.models.enums import (
    AccountType,
    CashFlowType,
    CategorySource,
    ConnectionStatus,
    SyncJobStatus,
    SyncJobType,
)
from app.models.household import Household, User
from app.models.institution import InstitutionConnection
from app.models.sync_job import SyncJob
from app.models.transaction import Transaction
from app.services.plaid_client import BasePlaidClient, MutationDuringPaginationError
from app.services.sync_service import SyncService


class _ScriptedPlaidClient(BasePlaidClient):
    """Programmable BasePlaidClient stub for exercising pagination, retries, and removal."""

    def __init__(
        self,
        *,
        sync_handler: Callable[[str, str, int], Awaitable[dict[str, Any]]] | None = None,
    ) -> None:
        self._sync_handler = sync_handler
        self.sync_calls: list[tuple[str, str, int]] = []
        self.removed_tokens: list[str] = []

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
        self.sync_calls.append((access_token, cursor, count))
        assert self._sync_handler is not None
        return await self._sync_handler(access_token, cursor, count)

    async def remove_item(self, access_token: str) -> dict[str, Any]:
        self.removed_tokens.append(access_token)
        return {"request_id": "req-remove-test-1"}

    async def get_webhook_verification_key(self, key_id: str) -> dict[str, Any]:
        raise NotImplementedError


def _make_plaid_account(ext_id: str, *, acc_type: str = "depository", balance: float = 5000.0) -> dict[str, Any]:
    return {
        "account_id": ext_id,
        "name": "Chase Total Checking",
        "official_name": "Chase Total Checking Account",
        "mask": "4821",
        "type": acc_type,
        "subtype": "checking" if acc_type == "depository" else "credit card",
        "balances": {
            "current": balance,
            "available": balance,
            "limit": None,
            "iso_currency_code": "USD",
        },
    }


def _make_plaid_tx(
    tx_id: str,
    account_id: str,
    *,
    amount_plaid: float,
    tx_date: str = "2026-03-10",
    name: str = "TEST MERCHANT",
    merchant_name: str | None = "Test Merchant",
    pending: bool = False,
    pending_transaction_id: str | None = None,
    pfc_primary: str = "FOOD_AND_DRINK",
    pfc_detailed: str = "FOOD_AND_DRINK_RESTAURANT",
) -> dict[str, Any]:
    return {
        "transaction_id": tx_id,
        "account_id": account_id,
        "amount": amount_plaid,
        "iso_currency_code": "USD",
        "date": tx_date,
        "authorized_date": tx_date,
        "name": name,
        "merchant_name": merchant_name,
        "pending": pending,
        "pending_transaction_id": pending_transaction_id,
        "personal_finance_category": {
            "primary": pfc_primary,
            "detailed": pfc_detailed,
        },
    }


@pytest.mark.asyncio
async def test_atomic_cursor_commit_and_mutation_during_pagination_retry(
    db_session: AsyncSession,
    session_factory: async_sessionmaker[AsyncSession],
    test_cipher: LocalAesGcmCipher,
    household_a: tuple[User, Household],
    make_connection: Callable[..., Any],
) -> None:
    """Page 1 -> MutationDuringPaginationError on Page 2 -> reset to original cursor -> 2 clean pages."""
    user, household = household_a
    raw_token = "access-sandbox-atomic-retry-token"
    connection = await make_connection(
        household.id,
        user.id,
        access_token=raw_token,
        status=ConnectionStatus.PENDING_INITIAL_SYNC.value,
        sync_cursor="cursor_initial_v0",
    )

    ext_acc_id = "acc-plaid-chk-1"
    plaid_accounts = [_make_plaid_account(ext_acc_id, balance=12500.00)]
    mid_loop_cursors: list[str | None] = []
    call_index = 0

    async def scripted_sync(
        access_token: str,
        cursor: str,
        count: int,
    ) -> dict[str, Any]:
        nonlocal call_index
        call_index += 1
        assert access_token == raw_token

        # Inspect committed DB cursor mid-loop via independent session
        async with session_factory() as check_db:
            persisted = await check_db.get(InstitutionConnection, connection.id)
            assert persisted is not None
            mid_loop_cursors.append(persisted.sync_cursor)

        if call_index == 1:
            assert cursor == "cursor_initial_v0"
            return {
                "accounts": plaid_accounts,
                "added": [
                    _make_plaid_tx(
                        "tx_stale_should_be_discarded",
                        ext_acc_id,
                        amount_plaid=99.99,
                        name="STALE PAGE 1 TX",
                    )
                ],
                "modified": [],
                "removed": [],
                "next_cursor": "cursor_stale_mid_page",
                "has_more": True,
            }

        if call_index == 2:
            assert cursor == "cursor_stale_mid_page"
            raise MutationDuringPaginationError(
                "Underlying data mutated during pagination",
                error_code="TRANSACTIONS_SYNC_MUTATION_DURING_PAGINATION",
                error_type="TRANSACTIONS_ERROR",
                status_code=400,
            )

        if call_index == 3:
            # Must have reset back to original_cursor after discarding partial attempt 1!
            assert cursor == "cursor_initial_v0"
            return {
                "accounts": plaid_accounts,
                "added": [
                    _make_plaid_tx(
                        "tx_salary_inflow",
                        ext_acc_id,
                        amount_plaid=-4250.00,  # Plaid negative = inflow -> normalized +4250.00
                        tx_date="2026-03-01",
                        name="ACME CORP PAYROLL",
                        merchant_name="Acme Corp",
                        pfc_primary="INCOME",
                        pfc_detailed="INCOME_WAGES",
                    ),
                    _make_plaid_tx(
                        "tx_rent_outflow",
                        ext_acc_id,
                        amount_plaid=2450.00,  # Plaid positive = outflow -> normalized -2450.00
                        tx_date="2026-03-02",
                        name="AVALON BAY RENT",
                        merchant_name="Avalon Bay",
                        pfc_primary="RENT_AND_UTILITIES",
                        pfc_detailed="RENT_AND_UTILITIES_RENT",
                    ),
                ],
                "modified": [],
                "removed": [],
                "next_cursor": "cursor_retry_page_1",
                "has_more": True,
            }

        if call_index == 4:
            assert cursor == "cursor_retry_page_1"
            return {
                "accounts": plaid_accounts,
                "added": [
                    _make_plaid_tx(
                        "tx_coffee_outflow",
                        ext_acc_id,
                        amount_plaid=7.50,  # Plaid positive = outflow -> normalized -7.50
                        tx_date="2026-03-03",
                        name="BLUE BOTTLE COFFEE",
                        merchant_name="Blue Bottle Coffee",
                        pfc_primary="FOOD_AND_DRINK",
                        pfc_detailed="FOOD_AND_DRINK_COFFEE",
                    )
                ],
                "modified": [],
                "removed": [],
                "next_cursor": "cursor_final_committed",
                "has_more": False,
            }

        raise AssertionError(f"Unexpected extra sync call #{call_index}")

    plaid_stub = _ScriptedPlaidClient(sync_handler=scripted_sync)
    sync_service = SyncService(
        plaid_client=plaid_stub,
        cipher=test_cipher,
        retry_base_delay=0.001,
    )

    result = await sync_service.sync_connection_transactions(
        db=db_session,
        connection_id=connection.id,
        job_type=SyncJobType.DELTA_SYNC.value,
    )

    # Mid-loop DB cursor was NEVER mutated before final atomic commit
    assert mid_loop_cursors == [
        "cursor_initial_v0",
        "cursor_initial_v0",
        "cursor_initial_v0",
        "cursor_initial_v0",
    ]
    assert len(plaid_stub.sync_calls) == 4
    assert result["added"] == 3
    assert result["cursor"] == "cursor_final_committed"

    await db_session.refresh(connection)
    assert connection.sync_cursor == "cursor_final_committed"
    assert connection.status == ConnectionStatus.ACTIVE.value
    assert connection.error_code is None

    # Verify completed SyncJob
    sync_job = await db_session.get(SyncJob, uuid.UUID(result["sync_job_id"]))
    assert sync_job is not None
    assert sync_job.status == SyncJobStatus.COMPLETED.value
    assert sync_job.records_fetched == 3

    # Verify stale page 1 tx was discarded & all 3 retry txs persisted with normalized signs
    txs_res = await db_session.execute(select(Transaction))
    txs_by_ext = {tx.external_tx_id: tx for tx in txs_res.scalars().all()}

    assert "tx_stale_should_be_discarded" not in txs_by_ext
    assert set(txs_by_ext.keys()) == {
        "tx_salary_inflow",
        "tx_rent_outflow",
        "tx_coffee_outflow",
    }
    assert txs_by_ext["tx_salary_inflow"].amount == Decimal("4250.0000")
    assert txs_by_ext["tx_salary_inflow"].cash_flow_type == CashFlowType.INCOME.value
    assert txs_by_ext["tx_rent_outflow"].amount == Decimal("-2450.0000")
    assert txs_by_ext["tx_rent_outflow"].cash_flow_type == CashFlowType.EXPENSE.value
    assert txs_by_ext["tx_coffee_outflow"].amount == Decimal("-7.5000")
    assert txs_by_ext["tx_coffee_outflow"].cash_flow_type == CashFlowType.EXPENSE.value


@pytest.mark.asyncio
async def test_pending_to_posted_reconciliation_preserves_user_edits_and_soft_deletes_pending(
    db_session: AsyncSession,
    test_cipher: LocalAesGcmCipher,
    household_a: tuple[User, Household],
    system_categories: dict[str, Category],
    make_connection: Callable[..., Any],
    make_account: Callable[..., Any],
    make_transaction: Callable[..., Any],
) -> None:
    user, household = household_a
    connection = await make_connection(household.id, user.id, sync_cursor="cur_1")
    ext_acc_id = "acc-plaid-cc-1"
    account = await make_account(
        household.id,
        connection_id=connection.id,
        external_account_id=ext_acc_id,
        name="Sapphire Preferred",
        account_type=AccountType.CREDIT.value,
        subtype="credit card",
    )

    transport_cat = system_categories["Transportation & Gas"]
    pending_tx = await make_transaction(
        account.id,
        posted_date=date(2026, 3, 14),
        amount=Decimal("-50.0000"),
        raw_description="SHELL SERVICE STATION PENDING",
        merchant_name="Shell",
        external_tx_id="tx_pending_shell_001",
        is_pending=True,
        user_category_id=transport_cat.id,
        category_source=CategorySource.USER.value,
        cash_flow_type=CashFlowType.EXPENSE.value,
        notes="Gas receipt",
        is_excluded=True,
    )

    async def sync_posted(_token: str, _cursor: str, _count: int) -> dict[str, Any]:
        return {
            "accounts": [],
            "added": [
                _make_plaid_tx(
                    "tx_posted_shell_001",
                    ext_acc_id,
                    amount_plaid=52.35,  # Final settled amount differs slightly (tip/final auth)
                    tx_date="2026-03-16",
                    name="SHELL OIL 574421",
                    merchant_name="Shell",
                    pending=False,
                    pending_transaction_id="tx_pending_shell_001",
                    pfc_primary="TRANSPORTATION",
                    pfc_detailed="TRANSPORTATION_GAS",
                )
            ],
            "modified": [],
            "removed": [],
            "next_cursor": "cur_2",
            "has_more": False,
        }

    sync_service = SyncService(
        plaid_client=_ScriptedPlaidClient(sync_handler=sync_posted),
        cipher=test_cipher,
        retry_base_delay=0.001,
    )
    await sync_service.sync_connection_transactions(
        db=db_session,
        connection_id=connection.id,
    )

    await db_session.refresh(pending_tx)
    posted_res = await db_session.execute(
        select(Transaction).where(Transaction.external_tx_id == "tx_posted_shell_001")
    )
    posted_tx = posted_res.scalar_one()

    # Pending row soft-deleted
    assert pending_tx.deleted_at is not None

    # Posted row inherited ALL manual user edits and normalized final amount
    assert posted_tx.deleted_at is None
    assert posted_tx.is_pending is False
    assert posted_tx.pending_transaction_id == "tx_pending_shell_001"
    assert posted_tx.amount == Decimal("-52.3500")
    assert posted_tx.user_category_id == transport_cat.id
    assert posted_tx.category_source == CategorySource.USER.value
    assert posted_tx.notes == "Gas receipt"
    assert posted_tx.is_excluded is True


@pytest.mark.asyncio
async def test_modified_sync_preserves_manual_user_overrides_and_removed_soft_deletes(
    db_session: AsyncSession,
    test_cipher: LocalAesGcmCipher,
    household_a: tuple[User, Household],
    system_categories: dict[str, Category],
    make_connection: Callable[..., Any],
    make_account: Callable[..., Any],
    make_transaction: Callable[..., Any],
) -> None:
    user, household = household_a
    connection = await make_connection(household.id, user.id, sync_cursor="cur_mod_1")
    ext_acc_id = "acc-plaid-chk-mod"
    account = await make_account(
        household.id,
        connection_id=connection.id,
        external_account_id=ext_acc_id,
        name="Checking",
    )

    dining_cat = system_categories["Dining & Coffee"]
    existing_tx = await make_transaction(
        account.id,
        posted_date=date(2026, 3, 10),
        amount=Decimal("-45.0000"),
        raw_description="ORIGINAL RESTAURANT DESC",
        merchant_name="Old Name",
        external_tx_id="tx_user_edited_1",
        user_category_id=dining_cat.id,
        category_source=CategorySource.USER.value,
        cash_flow_type=CashFlowType.EXPENSE.value,
        notes="Client dinner - keep receipt",
        is_excluded=True,
    )
    to_remove_tx = await make_transaction(
        account.id,
        posted_date=date(2026, 3, 11),
        amount=Decimal("-12.0000"),
        raw_description="DUPLICATE CHARGE",
        external_tx_id="tx_to_be_removed",
    )

    async def sync_modified_and_removed(
        _token: str, _cursor: str, _count: int
    ) -> dict[str, Any]:
        return {
            "accounts": [],
            "added": [],
            "modified": [
                _make_plaid_tx(
                    "tx_user_edited_1",
                    ext_acc_id,
                    amount_plaid=47.50,
                    tx_date="2026-03-10",
                    name="UPDATED RESTAURANT DESC",
                    merchant_name="Updated Bistro",
                    pending=False,
                    pfc_primary="GENERAL_MERCHANDISE",
                    pfc_detailed="GENERAL_MERCHANDISE_OTHER_GENERAL_MERCHANDISE",
                )
            ],
            "removed": [{"transaction_id": "tx_to_be_removed"}],
            "next_cursor": "cur_mod_2",
            "has_more": False,
        }

    sync_service = SyncService(
        plaid_client=_ScriptedPlaidClient(sync_handler=sync_modified_and_removed),
        cipher=test_cipher,
        retry_base_delay=0.001,
    )
    result = await sync_service.sync_connection_transactions(
        db=db_session,
        connection_id=connection.id,
    )

    await db_session.refresh(existing_tx)
    await db_session.refresh(to_remove_tx)

    assert result["modified"] == 1
    assert result["removed"] == 1

    # Plaid-owned fields updated
    assert existing_tx.raw_description == "UPDATED RESTAURANT DESC"
    assert existing_tx.merchant_name == "Updated Bistro"
    assert existing_tx.amount == Decimal("-47.5000")
    assert existing_tx.plaid_pfc_detailed == "GENERAL_MERCHANDISE_OTHER_GENERAL_MERCHANDISE"

    # User-owned override fields strictly preserved!
    assert existing_tx.user_category_id == dining_cat.id
    assert existing_tx.category_source == CategorySource.USER.value
    assert existing_tx.notes == "Client dinner - keep receipt"
    assert existing_tx.is_excluded is True
    assert existing_tx.cash_flow_type == CashFlowType.EXPENSE.value

    # Removed transaction soft-deleted
    assert to_remove_tx.deleted_at is not None


@pytest.mark.asyncio
async def test_disconnect_calls_item_remove_marks_disconnected_and_wipes_tokens(
    db_session: AsyncSession,
    test_cipher: LocalAesGcmCipher,
    household_a: tuple[User, Household],
    make_connection: Callable[..., Any],
) -> None:
    user, household = household_a
    raw_access_token = "access-prod-revoke-me-9999"
    connection = await make_connection(
        household.id,
        user.id,
        access_token=raw_access_token,
        status=ConnectionStatus.ACTIVE.value,
    )
    assert connection.encrypted_access_token
    assert connection.iv
    assert connection.auth_tag

    plaid_stub = _ScriptedPlaidClient()
    sync_service = SyncService(plaid_client=plaid_stub, cipher=test_cipher)

    disconnected = await sync_service.disconnect_connection(db_session, connection)
    await db_session.refresh(disconnected)

    assert plaid_stub.removed_tokens == [raw_access_token]
    assert disconnected.status == ConnectionStatus.DISCONNECTED.value
    assert disconnected.encrypted_access_token == ""
    assert disconnected.encrypted_dek is None
    assert disconnected.iv == ""
    assert disconnected.auth_tag == ""


@pytest.mark.asyncio
async def test_historical_update_extends_reconstructed_balance_snapshots(
    db_session: AsyncSession,
    test_cipher: LocalAesGcmCipher,
    household_a: tuple[User, Household],
    make_connection: Callable[..., Any],
) -> None:
    """When HISTORICAL_UPDATE arrives after INITIAL_UPDATE, reconstructed balance snapshots extend across the full history."""
    from datetime import timedelta
    from app.models.account import Account, AccountBalanceSnapshot
    from app.models.base import utcnow

    user, household = household_a
    connection = await make_connection(
        household.id,
        user.id,
        access_token="access-hist-extend-1",
        status=ConnectionStatus.PENDING_INITIAL_SYNC.value,
    )
    today = utcnow().date()
    recent_date = (today - timedelta(days=15)).isoformat()
    old_date = (today - timedelta(days=300)).isoformat()

    call_idx = {"n": 0}

    async def scripted_sync(
        access_token: str, cursor: str, count: int
    ) -> dict[str, Any]:
        del access_token, count
        call_idx["n"] += 1
        if call_idx["n"] == 1:
            assert cursor == ""
            return {
                "accounts": [_make_plaid_account("ext-chk-hist", balance=10000.0)],
                "added": [
                    _make_plaid_tx(
                        "tx-recent",
                        "ext-chk-hist",
                        amount_plaid=-2000.0,  # +$2,000 inflow
                        tx_date=recent_date,
                        name="PAYROLL RECENT",
                    )
                ],
                "modified": [],
                "removed": [],
                "next_cursor": "cursor-initial-30d",
                "has_more": False,
            }
        assert cursor == "cursor-initial-30d"
        return {
            "accounts": [_make_plaid_account("ext-chk-hist", balance=10000.0)],
            "added": [
                _make_plaid_tx(
                    "tx-old",
                    "ext-chk-hist",
                    amount_plaid=-3000.0,  # +$3,000 inflow 300 days ago
                    tx_date=old_date,
                    name="PAYROLL 300D AGO",
                )
            ],
            "modified": [],
            "removed": [],
            "next_cursor": "cursor-historical-730d",
            "has_more": False,
        }

    plaid_stub = _ScriptedPlaidClient(sync_handler=scripted_sync)
    sync_service = SyncService(plaid_client=plaid_stub, cipher=test_cipher)

    # Sync #1: INITIAL_UPDATE (only 15 days back)
    await sync_service.sync_connection_transactions(db_session, connection.id)
    acc = (
        await db_session.execute(
            select(Account).where(Account.external_account_id == "ext-chk-hist")
        )
    ).scalar_one()
    snaps_after_initial = list(
        (
            await db_session.execute(
                select(AccountBalanceSnapshot)
                .where(AccountBalanceSnapshot.account_id == acc.id)
                .order_by(AccountBalanceSnapshot.as_of_date.asc())
            )
        )
        .scalars()
        .all()
    )
    assert snaps_after_initial[0].as_of_date >= today - timedelta(days=20)

    # Sync #2: HISTORICAL_UPDATE (300 days back)
    await sync_service.sync_connection_transactions(db_session, connection.id)
    snaps_after_hist = list(
        (
            await db_session.execute(
                select(AccountBalanceSnapshot)
                .where(AccountBalanceSnapshot.account_id == acc.id)
                .order_by(AccountBalanceSnapshot.as_of_date.asc())
            )
        )
        .scalars()
        .all()
    )
    assert len(snaps_after_hist) > 35
    assert snaps_after_hist[0].as_of_date <= today - timedelta(days=290)
    # Before tx-recent (+2000) and after tx-old (+3000), balance should be 10000 - 2000 = 8000
    mid_snap = next(
        s for s in snaps_after_hist if today - timedelta(days=200) <= s.as_of_date <= today - timedelta(days=100)
    )
    assert mid_snap.current_balance == Decimal("8000.0000")
