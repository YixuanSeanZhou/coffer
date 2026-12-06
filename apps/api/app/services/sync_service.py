"""Atomic Plaid sync service, sign normalization, pending->posted reconciliation, and SSE state publishing."""

from __future__ import annotations

import asyncio
import json
import logging
import uuid
from collections import defaultdict
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from typing import Any, Awaitable, Callable

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.cipher import EncryptedPayload, TokenCipher
from app.models.account import Account, AccountBalanceSnapshot
from app.models.base import utcnow
from app.models.enums import (
    AccountType,
    CashFlowType,
    CategorySource,
    ConnectionStatus,
    InvestmentTxType,
    SyncJobStatus,
    SyncJobType,
    SyncProgressStage,
)
from app.models.institution import InstitutionConnection
from app.models.investment import InvestmentTransaction
from app.models.sync_job import SyncJob
from app.models.transaction import Transaction
from app.services.plaid_client import (
    BasePlaidClient,
    MutationDuringPaginationError,
    PlaidClientError,
)

logger = logging.getLogger(__name__)

SYNC_STATE_KEY_PREFIX = "sync_state:"
SYNC_PROGRESS_CHANNEL_PREFIX = "sync_progress:"
SYNC_STATE_TTL_SECONDS = 3600
MAX_PAGINATION_RETRIES = 5

QUANT_4DP = Decimal("0.0001")
ZERO_4DP = Decimal("0.0000")

EnrichmentCallback = Callable[[AsyncSession, uuid.UUID], Awaitable[Any]]


async def publish_sync_state(
    redis_client: Any,
    connection_id: uuid.UUID,
    stage: str | SyncProgressStage,
    transactions_imported: int = 0,
    oldest_date_fetched: str | None = None,
    error_message: str | None = None,
) -> dict[str, Any]:
    """Persist durable sync snapshot to Redis and publish live SSE update on Pub/Sub."""
    stage_str = stage.value if isinstance(stage, SyncProgressStage) else str(stage)
    payload: dict[str, Any] = {
        "connection_id": str(connection_id),
        "stage": stage_str,
        "transactions_imported": int(transactions_imported),
        "oldest_date_fetched": oldest_date_fetched,
        "updated_at": utcnow().isoformat().replace("+00:00", "Z"),
    }
    if error_message is not None:
        payload["error_message"] = error_message

    if redis_client is not None:
        serialized = json.dumps(payload)
        state_key = f"{SYNC_STATE_KEY_PREFIX}{connection_id}"
        channel = f"{SYNC_PROGRESS_CHANNEL_PREFIX}{connection_id}"
        try:
            await redis_client.set(state_key, serialized, ex=SYNC_STATE_TTL_SECONDS)
            await redis_client.publish(channel, serialized)
        except Exception as exc:
            logger.warning(
                "Failed to publish sync state to Redis for connection=%s stage=%s: %s",
                connection_id,
                stage_str,
                exc,
            )

    return payload


def normalize_plaid_amount(raw_amount: Decimal | float | str) -> Decimal:
    """Invert Plaid sign convention (+outflow, -inflow) -> (+inflow, -outflow) at 4dp."""
    dec = Decimal(str(raw_amount))
    inverted = (-dec).quantize(QUANT_4DP, rounding=ROUND_HALF_UP)
    if inverted == 0:
        return ZERO_4DP
    return inverted


def _to_decimal(value: Any, default: Decimal = ZERO_4DP) -> Decimal:
    if value is None:
        return default
    try:
        dec = Decimal(str(value)).quantize(QUANT_4DP, rounding=ROUND_HALF_UP)
        return ZERO_4DP if dec == 0 else dec
    except (InvalidOperation, ValueError, TypeError):
        return default


def _to_decimal_or_none(value: Any) -> Decimal | None:
    if value is None:
        return None
    try:
        dec = Decimal(str(value)).quantize(QUANT_4DP, rounding=ROUND_HALF_UP)
        return ZERO_4DP if dec == 0 else dec
    except (InvalidOperation, ValueError, TypeError):
        return None


def _parse_iso_date(value: Any) -> date | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value)[:10])
    except ValueError:
        return None


def _map_plaid_account_type(plaid_type: str | None) -> str:
    normalized = (plaid_type or "").strip().lower()
    mapping = {
        "depository": AccountType.DEPOSITORY.value,
        "credit": AccountType.CREDIT.value,
        "investment": AccountType.INVESTMENT.value,
        "brokerage": AccountType.INVESTMENT.value,
        "loan": AccountType.LOAN.value,
    }
    return mapping.get(normalized, AccountType.DEPOSITORY.value)


def _min_plaid_date(raw_txs: list[dict[str, Any]]) -> date | None:
    dates = [_parse_iso_date(tx.get("date")) for tx in raw_txs]
    valid = [d for d in dates if d is not None]
    return min(valid) if valid else None


def _build_historical_snapshot_dates(oldest_date: date, today: date) -> list[date]:
    """Build consistent calendar weekly (Sunday) + month-start dates strictly before today.

    Using a shared calendar cadence across all institutions guarantees evenly aligned
    snapshot dates instead of 1-day clusters from different per-bank oldest transaction dates.
    """
    if oldest_date >= today:
        return []

    dates: set[date] = set()

    # Every Sunday strictly before today down to oldest_date
    days_since_sunday = (today.weekday() + 1) % 7
    cursor = today - timedelta(days=days_since_sunday or 7)
    while cursor >= oldest_date:
        dates.add(cursor)
        cursor -= timedelta(days=7)

    # First day of every month covered by the historical window
    y, m = today.year, today.month
    while True:
        first_of_month = date(y, m, 1)
        if first_of_month < today and first_of_month >= oldest_date:
            dates.add(first_of_month)
        if first_of_month <= oldest_date:
            break
        m -= 1
        if m == 0:
            m = 12
            y -= 1

    if not dates:
        dates.add(oldest_date)
    return sorted(dates, reverse=True)


async def reconstruct_account_balance_snapshots(
    db: AsyncSession,
    accounts: list[Account],
    today: date,
    *,
    force_rebuild: bool = False,
) -> int:
    """Reconstruct trailing historical balance snapshots backwards from persisted transactions.

    Safe to call on both INITIAL_UPDATE and subsequent HISTORICAL_UPDATE / investment syncs:
    - Rebuilds reconstructed pre-today snapshots whenever older transactions arrive for a
      newly linked account (created within 1 day of `today`) or when `force_rebuild=True`.
    - For established accounts with genuine daily snapshots, only backfills dates strictly
      older than the earliest existing snapshot (anchoring from that snapshot) so genuine
      daily snapshots are never overwritten.
    """
    if not accounts:
        return 0

    account_ids = [acc.id for acc in accounts]
    connection_ids = {acc.connection_id for acc in accounts if acc.connection_id is not None}
    conn_created_by_id: dict[uuid.UUID, date] = {}
    if connection_ids:
        conn_res = await db.execute(
            select(InstitutionConnection.id, InstitutionConnection.created_at).where(
                InstitutionConnection.id.in_(connection_ids)
            )
        )
        for cid, created_at in conn_res.all():
            if created_at is not None:
                conn_created_by_id[cid] = created_at.date()

    # 1. Inspect existing snapshots per account
    snap_res = await db.execute(
        select(AccountBalanceSnapshot)
        .where(AccountBalanceSnapshot.account_id.in_(account_ids))
        .order_by(AccountBalanceSnapshot.as_of_date.asc())
    )
    snaps_by_account: dict[uuid.UUID, list[AccountBalanceSnapshot]] = defaultdict(list)
    for snap in snap_res.scalars().all():
        snaps_by_account[snap.account_id].append(snap)

    # 2. Load full posted non-deleted banking transactions for these accounts
    tx_res = await db.execute(
        select(Transaction.account_id, Transaction.posted_date, Transaction.amount)
        .where(
            Transaction.account_id.in_(account_ids),
            Transaction.deleted_at.is_(None),
            Transaction.is_pending.is_(False),
            Transaction.posted_date <= today,
        )
        .order_by(Transaction.posted_date.desc())
    )
    events_by_account: dict[uuid.UUID, list[tuple[date, Decimal]]] = defaultdict(list)
    for acc_id, tx_date, amt in tx_res.all():
        events_by_account[acc_id].append((tx_date, amt))

    # 3. For INVESTMENT accounts without banking transactions, use cash/transfer/fee investment flows
    inv_acc_ids = [
        acc.id
        for acc in accounts
        if acc.type == AccountType.INVESTMENT.value and not events_by_account.get(acc.id)
    ]
    if inv_acc_ids:
        inv_res = await db.execute(
            select(
                InvestmentTransaction.account_id,
                InvestmentTransaction.date,
                InvestmentTransaction.inv_type,
                InvestmentTransaction.inv_subtype,
                InvestmentTransaction.name,
                InvestmentTransaction.amount,
            )
            .where(
                InvestmentTransaction.account_id.in_(inv_acc_ids),
                InvestmentTransaction.inv_type.in_(
                    (
                        InvestmentTxType.CASH.value,
                        InvestmentTxType.TRANSFER.value,
                        InvestmentTxType.FEE.value,
                    )
                ),
                InvestmentTransaction.date <= today,
            )
            .order_by(InvestmentTransaction.date.desc())
        )
        for acc_id, inv_date, inv_type, inv_subtype, inv_name, amt in inv_res.all():
            signed_amt = amt
            # Guard against institutions (e.g. Wealthfront) where Plaid emits negative raw amounts
            # for transfer-out rows, causing sign inversion to flip outflows into positive inflows.
            if inv_type == InvestmentTxType.TRANSFER.value:
                desc_lower = f"{inv_subtype or ''} {inv_name or ''}".lower()
                if any(
                    tok in desc_lower
                    for tok in ("transfer-out", "transfer out", "withdrawal", "distribution")
                ):
                    signed_amt = -abs(amt)
                elif any(
                    tok in desc_lower
                    for tok in ("transfer-in", "transfer in", "deposit", "contribution")
                ):
                    signed_amt = abs(amt)
            events_by_account[acc_id].append((inv_date, signed_amt))

    # 3b. Credit depository -> linked brokerage contributions onto target INVESTMENT accounts when
    #     the brokerage did not emit a matching TRANSFER/CASH deposit (e.g., Wealthfront automated
    #     cross-account stock buys, Webull pre-30d ACH deposits, TD MHA PPP recurring purchases).
    #     This keeps checking -> own brokerage transfers Net-Worth-neutral during reconstruction.
    inv_accounts = [acc for acc in accounts if acc.type == AccountType.INVESTMENT.value]
    if inv_accounts:
        hh_ids = {acc.household_id for acc in inv_accounts}
        conn_name_by_id: dict[uuid.UUID, str] = {}
        inv_conn_ids = {
            acc.connection_id for acc in inv_accounts if acc.connection_id is not None
        }
        if inv_conn_ids:
            cn_res = await db.execute(
                select(InstitutionConnection.id, InstitutionConnection.institution_name).where(
                    InstitutionConnection.id.in_(inv_conn_ids)
                )
            )
            for cid, cname in cn_res.all():
                if cname:
                    conn_name_by_id[cid] = cname

        # Fetch all depository brokerage-contribution outflows across the same household(s)
        dep_contrib_res = await db.execute(
            select(
                Transaction.posted_date,
                Transaction.amount,
                Transaction.currency,
                Transaction.raw_description,
                Transaction.merchant_name,
                Account.connection_id,
            )
            .join(Account, Transaction.account_id == Account.id)
            .where(
                Account.household_id.in_(hh_ids),
                Account.is_hidden.is_(False),
                Account.type == AccountType.DEPOSITORY.value,
                Transaction.deleted_at.is_(None),
                Transaction.is_pending.is_(False),
                Transaction.transfer_pair_id.is_(None),
                Transaction.cash_flow_type == CashFlowType.INVESTMENT.value,
                Transaction.amount < ZERO_4DP,
                Transaction.posted_date <= today,
            )
        )

        # Group target INVESTMENT accounts by currency
        inv_by_cur: dict[str, list[tuple[Account, str]]] = defaultdict(list)
        for acc in inv_accounts:
            cur = (acc.currency or "USD").strip().upper()
            inst_name = (
                conn_name_by_id.get(acc.connection_id, "")
                if acc.connection_id is not None
                else ""
            )
            inv_by_cur[cur].append((acc, inst_name))

        def _resolve_target_investment_account(
            cur: str,
            src_conn_id: uuid.UUID | None,
            desc: str,
        ) -> Account | None:
            candidates = inv_by_cur.get(cur)
            if not candidates:
                return None
            low = desc.lower()

            # 1. Exact trailing mask match (e.g. "TO: 0001112223334455" or "NREG 4455")
            for acc, _ in candidates:
                mask = (acc.mask or "").strip()
                if len(mask) >= 4 and mask.isdigit() and mask in desc:
                    return acc

            # 2. Specific account-name phrase match (e.g. "Individual Wealthfront Portfolio")
            for acc, _ in candidates:
                aname = (acc.name or "").strip().lower()
                if len(aname) >= 8 and aname in low:
                    return acc

            # 3. Same-institution cross-account brokerage transfer (e.g. Wealthfront Stock Portfolio -> Brokerage Account)
            if src_conn_id is not None and (
                "cross_account_transfer" in low
                or "stock portfolio" in low
                or "td mha" in low
            ):
                same_conn = [acc for acc, _ in candidates if acc.connection_id == src_conn_id]
                if len(same_conn) == 1:
                    return same_conn[0]
                if "stock portfolio" in low:
                    for acc in same_conn:
                        if "brokerage" in (acc.name or "").lower() or "stock" in (acc.official_name or "").lower():
                            return acc

            # 4. Institution keyword match (prefer non-retirement brokerage account at that institution)
            inst_matches: list[Account] = []
            for acc, inst_name in candidates:
                inst_low = inst_name.lower()
                if not inst_low:
                    continue
                first_word = inst_low.split()[0]
                matched = False
                if first_word in low and len(first_word) >= 4:
                    matched = True
                elif "fidelity" in inst_low and ("fid bkg" in low or "fidelity" in low):
                    matched = True
                elif "td" in inst_low.split() and "td mha" in low:
                    matched = True
                if matched:
                    inst_matches.append(acc)

            if len(inst_matches) == 1:
                return inst_matches[0]
            if len(inst_matches) > 1:
                non_ret = [
                    acc
                    for acc in inst_matches
                    if (acc.subtype or "").lower() == "brokerage"
                    and "401" not in (acc.name or "").lower()
                    and "hsa" not in (acc.name or "").lower()
                ]
                if len(non_ret) == 1:
                    return non_ret[0]
            return None

        # Track existing positive events per investment account to prevent double-counting
        # contributions that Plaid already reported in investment_transactions.
        existing_pos_events: dict[uuid.UUID, list[tuple[date, Decimal]]] = {
            acc.id: [(d, a) for d, a in events_by_account.get(acc.id, []) if a > ZERO_4DP]
            for acc in inv_accounts
        }

        for tx_date, tx_amt, tx_cur, raw_desc, merch_name, src_conn_id in dep_contrib_res.all():
            cur = (tx_cur or "USD").strip().upper()
            full_desc = f"{merch_name or ''} {raw_desc or ''}".strip()
            target_acc = _resolve_target_investment_account(cur, src_conn_id, full_desc)
            if target_acc is None:
                continue
            inflow_amt = abs(tx_amt)
            # Check if an equal-magnitude positive event already exists within +/- 3 days
            existing_list = existing_pos_events.setdefault(target_acc.id, [])
            matched_idx: int | None = None
            for idx, (ev_date, ev_amt) in enumerate(existing_list):
                if ev_amt == inflow_amt and abs((ev_date - tx_date).days) <= 3:
                    matched_idx = idx
                    break
            if matched_idx is not None:
                existing_list.pop(matched_idx)
                continue
            events_by_account[target_acc.id].append((tx_date, inflow_amt))

    inserted = 0
    for account in accounts:
        tx_events = events_by_account.get(account.id, [])
        prior_event_dates = [d for d, _ in tx_events if d < today]
        if not prior_event_dates:
            continue

        oldest_tx_date = min(prior_event_dates)
        existing_snaps = snaps_by_account.get(account.id, [])
        existing_prior = [s for s in existing_snaps if s.as_of_date < today]
        earliest_snap = existing_prior[0] if existing_prior else None

        # Check if this account's connection is newly linked (all pre-today snapshots are synthetic reconstructions)
        created_date = (
            conn_created_by_id.get(account.connection_id, today)
            if account.connection_id is not None
            else today
        )
        is_newly_linked = created_date >= (today - timedelta(days=1))

        # Skip if existing snapshots already reach oldest_tx_date (unless force_rebuild)
        if not force_rebuild and earliest_snap is not None:
            # Within 7 days of oldest_tx_date counts as covered on weekly Sunday cadence
            if earliest_snap.as_of_date <= oldest_tx_date + timedelta(days=7):
                continue

        if force_rebuild or is_newly_linked or earliest_snap is None:
            # Replace synthetic pre-today snapshots and walk cleanly from (today, current_balance)
            if existing_prior:
                await db.execute(
                    delete(AccountBalanceSnapshot).where(
                        AccountBalanceSnapshot.account_id == account.id,
                        AccountBalanceSnapshot.as_of_date < today,
                    )
                )
            anchor_date = today
            anchor_balance = account.current_balance
            snapshot_dates = _build_historical_snapshot_dates(oldest_tx_date, today)
        else:
            # Established account: preserve real daily snapshots and backfill strictly before earliest_snap
            anchor_date = earliest_snap.as_of_date
            anchor_balance = earliest_snap.current_balance
            snapshot_dates = _build_historical_snapshot_dates(
                oldest_tx_date, anchor_date
            )

        if not snapshot_dates:
            continue

        # Only reverse transactions occurring strictly on or before anchor_date
        relevant_events = sorted(
            [(d, a) for d, a in tx_events if d <= anchor_date],
            key=lambda pair: pair[0],
            reverse=True,
        )
        is_liability = account.type in (
            AccountType.CREDIT.value,
            AccountType.LOAN.value,
        )
        is_investment = account.type == AccountType.INVESTMENT.value
        running_balance = anchor_balance
        tx_idx = 0
        total_events = len(relevant_events)

        for snap_date in snapshot_dates:
            while tx_idx < total_events and relevant_events[tx_idx][0] > snap_date:
                _, norm_amount = relevant_events[tx_idx]
                if is_liability:
                    running_balance = (running_balance + norm_amount).quantize(
                        QUANT_4DP, rounding=ROUND_HALF_UP
                    )
                else:
                    running_balance = (running_balance - norm_amount).quantize(
                        QUANT_4DP, rounding=ROUND_HALF_UP
                    )
                tx_idx += 1

            recorded_balance = (
                max(ZERO_4DP, running_balance)
                if (is_liability or is_investment)
                else running_balance
            )
            db.add(
                AccountBalanceSnapshot(
                    id=uuid.uuid4(),
                    account_id=account.id,
                    as_of_date=snap_date,
                    current_balance=recorded_balance,
                    available_balance=(
                        None if (is_liability or is_investment) else recorded_balance
                    ),
                    currency=account.currency,
                )
            )
            inserted += 1

    await db.flush()
    return inserted


class SyncService:
    """Orchestrates Plaid connection onboarding, atomic /transactions/sync, and revocation."""

    def __init__(
        self,
        plaid_client: BasePlaidClient,
        cipher: TokenCipher,
        redis_client: Any = None,
        *,
        retry_base_delay: float = 1.0,
    ) -> None:
        self.plaid_client = plaid_client
        self.cipher = cipher
        self.redis_client = redis_client
        self.retry_base_delay = retry_base_delay

    def _decrypt_access_token(self, connection: InstitutionConnection) -> str:
        if not connection.encrypted_access_token:
            raise ValueError(f"Connection {connection.id} has no encrypted access token")
        payload = EncryptedPayload(
            ciphertext=connection.encrypted_access_token,
            encrypted_dek=connection.encrypted_dek,
            iv=connection.iv or "",
            auth_tag=connection.auth_tag or "",
            key_version=connection.key_version,
        )
        return self.cipher.decrypt(payload, aad=str(connection.id))

    async def _upsert_accounts_and_today_snapshots(
        self,
        db: AsyncSession,
        connection: InstitutionConnection,
        plaid_accounts: list[dict[str, Any]],
        today: date,
    ) -> dict[str, Account]:
        """Upsert Account rows for a connection and record today's AccountBalanceSnapshot."""
        existing_result = await db.execute(
            select(Account).where(Account.connection_id == connection.id)
        )
        accounts_by_ext: dict[str, Account] = {
            acc.external_account_id: acc
            for acc in existing_result.scalars().all()
            if acc.external_account_id
        }

        touched_accounts: list[Account] = []
        now = utcnow()

        for raw in plaid_accounts:
            ext_id = raw.get("account_id")
            if not ext_id:
                continue

            balances = raw.get("balances") or {}
            current_balance = _to_decimal(balances.get("current"), default=ZERO_4DP)
            available_balance = _to_decimal_or_none(balances.get("available"))
            credit_limit = _to_decimal_or_none(balances.get("limit"))
            currency = (
                balances.get("iso_currency_code")
                or balances.get("unofficial_currency_code")
                or "USD"
            )[:3]
            account_type = _map_plaid_account_type(raw.get("type"))
            subtype = raw.get("subtype")
            name = raw.get("name") or raw.get("official_name") or "Account"
            official_name = raw.get("official_name")
            mask = raw.get("mask")

            account = accounts_by_ext.get(ext_id)
            if account is None:
                account = Account(
                    id=uuid.uuid4(),
                    connection_id=connection.id,
                    household_id=connection.household_id,
                    external_account_id=ext_id,
                    name=name,
                    official_name=official_name,
                    mask=mask,
                    type=account_type,
                    subtype=subtype,
                    currency=currency,
                    current_balance=current_balance,
                    available_balance=available_balance,
                    credit_limit=credit_limit,
                    updated_at=now,
                )
                db.add(account)
                accounts_by_ext[ext_id] = account
            else:
                account.name = name
                account.official_name = official_name
                account.mask = mask
                account.type = account_type
                account.subtype = subtype
                account.currency = currency
                account.current_balance = current_balance
                account.available_balance = available_balance
                account.credit_limit = credit_limit
                account.updated_at = now

            touched_accounts.append(account)

        await db.flush()

        # Upsert today's AccountBalanceSnapshot for each touched account
        if touched_accounts:
            account_ids = [acc.id for acc in touched_accounts]
            snap_result = await db.execute(
                select(AccountBalanceSnapshot).where(
                    AccountBalanceSnapshot.account_id.in_(account_ids),
                    AccountBalanceSnapshot.as_of_date == today,
                )
            )
            snaps_by_account: dict[uuid.UUID, AccountBalanceSnapshot] = {
                snap.account_id: snap for snap in snap_result.scalars().all()
            }

            for account in touched_accounts:
                snap = snaps_by_account.get(account.id)
                if snap is None:
                    db.add(
                        AccountBalanceSnapshot(
                            id=uuid.uuid4(),
                            account_id=account.id,
                            as_of_date=today,
                            current_balance=account.current_balance,
                            available_balance=account.available_balance,
                            currency=account.currency,
                        )
                    )
                else:
                    snap.current_balance = account.current_balance
                    snap.available_balance = account.available_balance
                    snap.currency = account.currency

            await db.flush()

        return accounts_by_ext

    async def _reconstruct_historical_snapshots(
        self,
        db: AsyncSession,
        accounts_by_ext: dict[str, Account],
        normalized_txs_by_account: dict[uuid.UUID, list[tuple[date, Decimal]]],
        today: date,
    ) -> None:
        """Reconstruct trailing historical balance snapshots backwards from persisted transactions."""
        del normalized_txs_by_account  # Full persisted history is queried directly for completeness
        await reconstruct_account_balance_snapshots(
            db,
            list(accounts_by_ext.values()),
            today,
        )

    async def create_connection_from_public_token(
        self,
        db: AsyncSession,
        household_id: uuid.UUID,
        user_id: uuid.UUID,
        public_token: str,
        institution_id: str | None = None,
        institution_name: str | None = None,
        flow_type: str = "banking",
    ) -> tuple[InstitutionConnection, SyncJob]:
        """Exchange Plaid public_token, encrypt access_token with AAD, persist connection + initial accounts."""
        exchange = await self.plaid_client.exchange_public_token(public_token)
        access_token: str = exchange["access_token"]
        item_id: str = exchange["item_id"]

        connection_id = uuid.uuid4()
        encrypted = self.cipher.encrypt(access_token, aad=str(connection_id))

        plaid_accounts = await self.plaid_client.get_accounts(access_token)

        products_enabled = (
            ["investments"] if flow_type == "investments" else ["transactions"]
        )
        resolved_institution_id = institution_id or exchange.get("institution_id")
        resolved_institution_name = (
            institution_name
            or exchange.get("institution_name")
            or "Linked Institution"
        )

        connection = InstitutionConnection(
            id=connection_id,
            household_id=household_id,
            created_by_user_id=user_id,
            external_item_id=item_id,
            institution_id=resolved_institution_id,
            institution_name=resolved_institution_name,
            products_enabled=products_enabled,
            encrypted_access_token=encrypted.ciphertext,
            encrypted_dek=encrypted.encrypted_dek,
            iv=encrypted.iv,
            auth_tag=encrypted.auth_tag,
            key_version=encrypted.key_version,
            status=ConnectionStatus.PENDING_INITIAL_SYNC.value,
        )
        db.add(connection)
        await db.flush()

        today = utcnow().date()
        if plaid_accounts:
            await self._upsert_accounts_and_today_snapshots(
                db,
                connection,
                plaid_accounts,
                today,
            )

        sync_job = SyncJob(
            id=uuid.uuid4(),
            connection_id=connection.id,
            job_type=SyncJobType.INITIAL_BACKFILL.value,
            status=SyncJobStatus.QUEUED.value,
        )
        db.add(sync_job)
        await db.commit()

        await publish_sync_state(
            self.redis_client,
            connection.id,
            stage=SyncProgressStage.CONNECTING.value,
            transactions_imported=0,
        )

        return connection, sync_job

    async def sync_connection_transactions(
        self,
        db: AsyncSession,
        connection_id: uuid.UUID,
        job_type: str = SyncJobType.DELTA_SYNC.value,
        sync_job_id: uuid.UUID | None = None,
        run_enrichment_fn: EnrichmentCallback | None = None,
    ) -> dict[str, Any]:
        """Run an atomic /transactions/sync loop with bounded retries and end-of-loop cursor commit."""
        connection = await db.get(InstitutionConnection, connection_id)
        if connection is None:
            raise ValueError(f"InstitutionConnection {connection_id} not found")

        if (
            connection.status == ConnectionStatus.DISCONNECTED.value
            or not connection.encrypted_access_token
        ):
            raise ValueError(
                f"InstitutionConnection {connection_id} is disconnected or lacks credentials"
            )

        sync_job: SyncJob | None = None
        if sync_job_id is not None:
            sync_job = await db.get(SyncJob, sync_job_id)

        if sync_job is None:
            sync_job = SyncJob(
                id=sync_job_id or uuid.uuid4(),
                connection_id=connection.id,
                job_type=job_type,
                status=SyncJobStatus.PROCESSING.value,
                started_at=utcnow(),
            )
            db.add(sync_job)
        else:
            sync_job.status = SyncJobStatus.PROCESSING.value
            sync_job.started_at = utcnow()

        # Persist PROCESSING status before network I/O so we don't hold a DB transaction open
        await db.commit()

        access_token = self._decrypt_access_token(connection)
        original_cursor = connection.sync_cursor or ""
        is_initial_backfill = (
            not original_cursor or job_type == SyncJobType.INITIAL_BACKFILL.value
        )

        await publish_sync_state(
            self.redis_client,
            connection.id,
            stage=(
                SyncProgressStage.INITIAL_SYNC.value
                if not original_cursor
                else SyncProgressStage.HISTORICAL_BACKFILL.value
            ),
            transactions_imported=0,
        )

        # Accumulate full /transactions/sync pagination WITHOUT committing intermediate cursors
        cursor = original_cursor
        added: list[dict[str, Any]] = []
        modified: list[dict[str, Any]] = []
        removed_ids: list[str] = []
        latest_accounts: list[dict[str, Any]] = []

        for attempt in range(1, MAX_PAGINATION_RETRIES + 1):
            cursor = original_cursor
            has_more = True
            added = []
            modified = []
            removed_ids = []
            latest_accounts = []

            try:
                while has_more:
                    resp = await self.plaid_client.transactions_sync(
                        access_token=access_token,
                        cursor=cursor,
                        count=500,
                    )
                    added.extend(resp.get("added", []))
                    modified.extend(resp.get("modified", []))
                    for item in resp.get("removed", []):
                        tx_id = (
                            item.get("transaction_id")
                            if isinstance(item, dict)
                            else str(item)
                        )
                        if tx_id:
                            removed_ids.append(tx_id)
                    if resp.get("accounts"):
                        latest_accounts = resp["accounts"]

                    has_more = bool(resp.get("has_more", False))
                    cursor = resp.get("next_cursor", cursor)

                    if has_more and added:
                        oldest_so_far = _min_plaid_date(added)
                        await publish_sync_state(
                            self.redis_client,
                            connection.id,
                            stage=SyncProgressStage.HISTORICAL_BACKFILL.value,
                            transactions_imported=len(added),
                            oldest_date_fetched=(
                                oldest_so_far.isoformat() if oldest_so_far else None
                            ),
                        )
                break  # Full pagination succeeded; has_more == False
            except MutationDuringPaginationError as exc:
                if attempt == MAX_PAGINATION_RETRIES:
                    error_detail = (
                        f"Max pagination retries ({MAX_PAGINATION_RETRIES}) exceeded: {exc}"
                    )
                    sync_job.status = SyncJobStatus.FAILED.value
                    sync_job.error_detail = error_detail
                    sync_job.completed_at = utcnow()
                    connection.error_code = "TRANSACTIONS_SYNC_MUTATION_DURING_PAGINATION"
                    connection.error_message = error_detail
                    await db.commit()
                    await publish_sync_state(
                        self.redis_client,
                        connection.id,
                        stage=SyncProgressStage.ERROR.value,
                        error_message=error_detail,
                    )
                    raise

                # Discard all partial pages, reset cursor to original_cursor, backoff exponentially
                backoff_seconds = self.retry_base_delay * (2 ** (attempt - 1))
                logger.warning(
                    "Mutation during pagination for connection=%s (attempt %d/%d); "
                    "retrying from original cursor in %.2fs",
                    connection.id,
                    attempt,
                    MAX_PAGINATION_RETRIES,
                    backoff_seconds,
                )
                await asyncio.sleep(backoff_seconds)
            except PlaidClientError as exc:
                error_detail = str(exc)
                if exc.error_code in ("ITEM_LOGIN_REQUIRED", "PENDING_EXPIRATION"):
                    connection.status = ConnectionStatus.REQUIRES_REAUTH.value
                else:
                    connection.status = ConnectionStatus.ERROR.value
                connection.error_code = exc.error_code
                connection.error_message = error_detail
                sync_job.status = SyncJobStatus.FAILED.value
                sync_job.error_detail = error_detail
                sync_job.completed_at = utcnow()
                await db.commit()
                await publish_sync_state(
                    self.redis_client,
                    connection.id,
                    stage=SyncProgressStage.ERROR.value,
                    error_message=error_detail,
                )
                raise

        # ------------------------------------------------------------------
        # Single atomic DB transaction: accounts, snapshots, transactions,
        # soft-deletes, and final next_cursor committed together.
        # ------------------------------------------------------------------
        today = utcnow().date()
        now = utcnow()
        upserts_raw = added + modified
        normalized_txs_by_account: dict[uuid.UUID, list[tuple[date, Decimal]]] = (
            defaultdict(list)
        )

        try:
            # 1. Upsert accounts & today's snapshots (or load existing accounts if Plaid omitted them)
            if latest_accounts:
                accounts_by_ext = await self._upsert_accounts_and_today_snapshots(
                    db,
                    connection,
                    latest_accounts,
                    today,
                )
            else:
                existing_acc_res = await db.execute(
                    select(Account).where(Account.connection_id == connection.id)
                )
                accounts_by_ext = {
                    acc.external_account_id: acc
                    for acc in existing_acc_res.scalars().all()
                    if acc.external_account_id
                }

            # 2. Upsert added + modified transactions (normalized signs, user override preservation,
            #    and pending -> posted reconciliation)
            if upserts_raw:
                lookup_ext_ids: set[str] = set()
                for raw_tx in upserts_raw:
                    if raw_tx.get("transaction_id"):
                        lookup_ext_ids.add(str(raw_tx["transaction_id"]))
                    if raw_tx.get("pending_transaction_id"):
                        lookup_ext_ids.add(str(raw_tx["pending_transaction_id"]))

                existing_tx_by_ext: dict[str, Transaction] = {}
                if lookup_ext_ids:
                    existing_tx_res = await db.execute(
                        select(Transaction).where(
                            Transaction.external_tx_id.in_(lookup_ext_ids)
                        )
                    )
                    existing_tx_by_ext = {
                        tx.external_tx_id: tx
                        for tx in existing_tx_res.scalars().all()
                        if tx.external_tx_id
                    }

                for raw_tx in upserts_raw:
                    ext_tx_id = raw_tx.get("transaction_id")
                    ext_account_id = raw_tx.get("account_id")
                    if not ext_tx_id or not ext_account_id:
                        continue

                    account = accounts_by_ext.get(ext_account_id)
                    if account is None:
                        logger.warning(
                            "Skipping transaction %s for unknown external_account_id=%s",
                            ext_tx_id,
                            ext_account_id,
                        )
                        continue

                    posted_date = _parse_iso_date(raw_tx.get("date")) or today
                    authorized_date = _parse_iso_date(raw_tx.get("authorized_date"))
                    merchant_name = raw_tx.get("merchant_name")
                    raw_description = (
                        raw_tx.get("name")
                        or raw_tx.get("original_description")
                        or merchant_name
                        or "Transaction"
                    )
                    amount = normalize_plaid_amount(raw_tx["amount"])
                    currency = (
                        raw_tx.get("iso_currency_code")
                        or raw_tx.get("unofficial_currency_code")
                        or account.currency
                        or "USD"
                    )[:3]
                    is_pending = bool(raw_tx.get("pending", False))
                    pending_tx_id = raw_tx.get("pending_transaction_id")
                    pfc = raw_tx.get("personal_finance_category") or {}
                    pfc_primary = pfc.get("primary")
                    pfc_detailed = pfc.get("detailed")
                    default_cash_flow = (
                        CashFlowType.INCOME.value
                        if amount > ZERO_4DP
                        else CashFlowType.EXPENSE.value
                    )

                    if not is_pending:
                        normalized_txs_by_account[account.id].append(
                            (posted_date, amount)
                        )

                    # Pending -> Posted reconciliation
                    carried_user_category_id: uuid.UUID | None = None
                    carried_category_source: str | None = None
                    carried_notes: str | None = None
                    carried_is_excluded = False
                    carried_cash_flow_type: str | None = None

                    if not is_pending and pending_tx_id:
                        pending_row = existing_tx_by_ext.get(pending_tx_id)
                        if pending_row is not None:
                            carried_user_category_id = pending_row.user_category_id
                            if pending_row.category_source == CategorySource.USER.value:
                                carried_category_source = CategorySource.USER.value
                                carried_cash_flow_type = pending_row.cash_flow_type
                            carried_notes = pending_row.notes
                            carried_is_excluded = bool(pending_row.is_excluded)
                            # Soft-delete the superseded pending transaction
                            pending_row.deleted_at = now
                            pending_row.updated_at = now

                    existing_tx = existing_tx_by_ext.get(ext_tx_id)
                    if existing_tx is not None:
                        # Update Plaid-owned fields ONLY; NEVER overwrite user_category_id,
                        # notes, is_excluded, or category_source when category_source == "USER"
                        existing_tx.account_id = account.id
                        existing_tx.pending_transaction_id = pending_tx_id
                        existing_tx.authorized_date = authorized_date
                        existing_tx.posted_date = posted_date
                        existing_tx.merchant_name = merchant_name
                        existing_tx.raw_description = raw_description
                        existing_tx.amount = amount
                        existing_tx.currency = currency
                        existing_tx.is_pending = is_pending
                        existing_tx.plaid_pfc_primary = pfc_primary
                        existing_tx.plaid_pfc_detailed = pfc_detailed
                        existing_tx.raw_payload = raw_tx
                        existing_tx.deleted_at = None
                        existing_tx.updated_at = now

                        if (
                            existing_tx.user_category_id is None
                            and carried_user_category_id is not None
                        ):
                            existing_tx.user_category_id = carried_user_category_id
                        if existing_tx.notes is None and carried_notes is not None:
                            existing_tx.notes = carried_notes
                        if not existing_tx.is_excluded and carried_is_excluded:
                            existing_tx.is_excluded = True
                        if (
                            existing_tx.category_source != CategorySource.USER.value
                            and carried_category_source == CategorySource.USER.value
                        ):
                            existing_tx.category_source = CategorySource.USER.value
                            if carried_cash_flow_type:
                                existing_tx.cash_flow_type = carried_cash_flow_type
                    else:
                        new_tx = Transaction(
                            id=uuid.uuid4(),
                            account_id=account.id,
                            external_tx_id=ext_tx_id,
                            pending_transaction_id=pending_tx_id,
                            authorized_date=authorized_date,
                            posted_date=posted_date,
                            merchant_name=merchant_name,
                            raw_description=raw_description,
                            amount=amount,
                            currency=currency,
                            is_pending=is_pending,
                            user_category_id=carried_user_category_id,
                            category_source=carried_category_source,
                            cash_flow_type=carried_cash_flow_type or default_cash_flow,
                            is_excluded=carried_is_excluded,
                            notes=carried_notes,
                            plaid_pfc_primary=pfc_primary,
                            plaid_pfc_detailed=pfc_detailed,
                            raw_payload=raw_tx,
                        )
                        db.add(new_tx)
                        existing_tx_by_ext[ext_tx_id] = new_tx

                await db.flush()

            # Reconstruct / extend trailing historical balance snapshots whenever transactions are synced
            # (covers both INITIAL_UPDATE 30-day batch and follow-up HISTORICAL_UPDATE 730-day batch).
            if accounts_by_ext and (is_initial_backfill or normalized_txs_by_account):
                await self._reconstruct_historical_snapshots(
                    db,
                    accounts_by_ext,
                    normalized_txs_by_account,
                    today,
                )

            # 3. Soft-delete removed transactions
            if removed_ids:
                account_ids = [acc.id for acc in accounts_by_ext.values()]
                removed_stmt = select(Transaction).where(
                    Transaction.external_tx_id.in_(removed_ids),
                    Transaction.deleted_at.is_(None),
                )
                if account_ids:
                    removed_stmt = removed_stmt.where(
                        Transaction.account_id.in_(account_ids)
                    )
                removed_res = await db.execute(removed_stmt)
                for removed_tx in removed_res.scalars().all():
                    removed_tx.deleted_at = now
                    removed_tx.updated_at = now

            # 4. Commit final cursor + connection status + COMPLETED sync_job atomically
            connection.sync_cursor = cursor
            connection.status = ConnectionStatus.ACTIVE.value
            connection.initial_update_complete = True
            if is_initial_backfill:
                connection.historical_update_complete = True
            connection.error_code = None
            connection.error_message = None
            connection.last_successful_sync = now
            connection.updated_at = now

            sync_job.status = SyncJobStatus.COMPLETED.value
            sync_job.records_fetched = len(added) + len(modified)
            sync_job.completed_at = now

            await db.commit()
        except Exception as exc:
            await db.rollback()
            logger.exception(
                "Atomic commit failed during transactions sync for connection=%s",
                connection.id,
            )
            try:
                failed_job = await db.get(SyncJob, sync_job.id)
                if failed_job is not None:
                    failed_job.status = SyncJobStatus.FAILED.value
                    failed_job.error_detail = str(exc)
                    failed_job.completed_at = utcnow()
                    await db.commit()
            except Exception:
                await db.rollback()
            await publish_sync_state(
                self.redis_client,
                connection.id,
                stage=SyncProgressStage.ERROR.value,
                error_message=str(exc),
            )
            raise

        # Post-commit SSE progress & optional enrichment (transfer pairing + categorization)
        oldest_date = _min_plaid_date(upserts_raw)
        oldest_date_str = oldest_date.isoformat() if oldest_date else None
        enrichment_result: Any = None

        if added or modified:
            await publish_sync_state(
                self.redis_client,
                connection.id,
                stage=SyncProgressStage.ENRICHING.value,
                transactions_imported=len(added),
                oldest_date_fetched=oldest_date_str,
            )
            if run_enrichment_fn is not None:
                enrichment_result = await run_enrichment_fn(db, connection.household_id)
                await db.commit()

        await publish_sync_state(
            self.redis_client,
            connection.id,
            stage=SyncProgressStage.COMPLETE.value,
            transactions_imported=len(added),
            oldest_date_fetched=oldest_date_str,
        )

        return {
            "connection_id": str(connection.id),
            "sync_job_id": str(sync_job.id),
            "added": len(added),
            "modified": len(modified),
            "removed": len(removed_ids),
            "accounts": len(accounts_by_ext),
            "cursor": cursor,
            "oldest_date_fetched": oldest_date_str,
            "enrichment": enrichment_result,
        }

    async def disconnect_connection(
        self,
        db: AsyncSession,
        connection: InstitutionConnection,
    ) -> InstitutionConnection:
        """Revoke Plaid Item via /item/remove to stop billing, mark DISCONNECTED, and wipe token."""
        if connection.encrypted_access_token:
            access_token = self._decrypt_access_token(connection)
            await self.plaid_client.remove_item(access_token)

        connection.status = ConnectionStatus.DISCONNECTED.value
        connection.encrypted_access_token = ""
        connection.encrypted_dek = None
        connection.iv = ""
        connection.auth_tag = ""
        connection.error_code = None
        connection.error_message = None
        connection.updated_at = utcnow()

        # Hide disconnected connection's accounts so re-linking the same institution
        # (e.g. to refresh history window) never double-counts balances or transactions.
        acc_res = await db.execute(
            select(Account).where(Account.connection_id == connection.id)
        )
        for acc in acc_res.scalars().all():
            acc.is_hidden = True

        await db.commit()
        return connection
