"""Atomic Plaid Investments ingestion service (Holdings snapshots + Investment Transactions)."""

from __future__ import annotations

import logging
import uuid
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.cipher import EncryptedPayload, TokenCipher
from app.models.account import Account, AccountBalanceSnapshot
from app.models.base import utcnow
from app.models.enums import (
    AccountType,
    ConnectionStatus,
    InvestmentTxType,
    SecurityAssetClass,
    SyncJobStatus,
)
from app.models.institution import InstitutionConnection
from app.models.investment import (
    Holding,
    HoldingSnapshot,
    InvestmentTransaction,
    Security,
)
from app.models.sync_job import SyncJob
from app.services.plaid_client import BasePlaidClient, PlaidClientError

logger = logging.getLogger(__name__)

QUANT_4DP = Decimal("0.0001")
QUANT_8DP = Decimal("0.00000001")
ZERO_4DP = Decimal("0.0000")
ZERO_8DP = Decimal("0.00000000")

MAX_INV_TX_ROWS = 5000
INV_TX_PAGE_SIZE = 500

_SKIPPABLE_PLAID_CODES = {
    "PRODUCTS_NOT_SUPPORTED",
    "NO_INVESTMENT_ACCOUNTS",
    "ITEM_NOT_SUPPORTED",
}


def map_plaid_security_asset_class(plaid_type: str | None) -> str:
    """Map Plaid security.type to canonical SecurityAssetClass enum string."""
    normalized = (plaid_type or "").strip().lower()
    mapping = {
        "equity": SecurityAssetClass.EQUITY.value,
        "etf": SecurityAssetClass.ETF.value,
        "mutual fund": SecurityAssetClass.MUTUAL_FUND.value,
        "cryptocurrency": SecurityAssetClass.CRYPTO.value,
        "crypto": SecurityAssetClass.CRYPTO.value,
        "cash": SecurityAssetClass.CASH.value,
        "derivative": SecurityAssetClass.DERIVATIVE.value,
    }
    return mapping.get(normalized, SecurityAssetClass.EQUITY.value)


def map_plaid_investment_tx_type(plaid_type: str | None) -> str:
    """Map Plaid investment transaction type to canonical InvestmentTxType enum string."""
    normalized = (plaid_type or "").strip().lower()
    mapping = {
        "buy": InvestmentTxType.BUY.value,
        "sell": InvestmentTxType.SELL.value,
        "cash": InvestmentTxType.CASH.value,
        "fee": InvestmentTxType.FEE.value,
        "transfer": InvestmentTxType.TRANSFER.value,
        "cancel": InvestmentTxType.CANCEL.value,
    }
    return mapping.get(normalized, InvestmentTxType.TRANSFER.value)


def normalize_plaid_inv_amount(raw_amount: Decimal | float | str) -> Decimal:
    """Invert Plaid investment tx sign (+outflow, -inflow) -> (+inflow, -outflow) at 4dp."""
    dec = Decimal(str(raw_amount))
    inverted = (-dec).quantize(QUANT_4DP, rounding=ROUND_HALF_UP)
    return ZERO_4DP if inverted == 0 else inverted


def _to_decimal_4dp(value: Any, default: Decimal = ZERO_4DP) -> Decimal:
    if value is None:
        return default
    try:
        dec = Decimal(str(value)).quantize(QUANT_4DP, rounding=ROUND_HALF_UP)
        return ZERO_4DP if dec == 0 else dec
    except (InvalidOperation, ValueError, TypeError):
        return default


def _to_decimal_4dp_or_none(value: Any) -> Decimal | None:
    if value is None:
        return None
    try:
        dec = Decimal(str(value)).quantize(QUANT_4DP, rounding=ROUND_HALF_UP)
        return ZERO_4DP if dec == 0 else dec
    except (InvalidOperation, ValueError, TypeError):
        return None


def _to_decimal_8dp(value: Any, default: Decimal = ZERO_8DP) -> Decimal:
    if value is None:
        return default
    try:
        dec = Decimal(str(value)).quantize(QUANT_8DP, rounding=ROUND_HALF_UP)
        return ZERO_8DP if dec == 0 else dec
    except (InvalidOperation, ValueError, TypeError):
        return default


def _to_decimal_8dp_or_none(value: Any) -> Decimal | None:
    if value is None:
        return None
    try:
        dec = Decimal(str(value)).quantize(QUANT_8DP, rounding=ROUND_HALF_UP)
        return ZERO_8DP if dec == 0 else dec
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
    return mapping.get(normalized, AccountType.INVESTMENT.value)


class InvestmentSyncService:
    """Orchestrates Plaid /investments/holdings/get and /investments/transactions/get syncs."""

    def __init__(
        self,
        plaid_client: BasePlaidClient,
        cipher: TokenCipher,
        redis_client: Any = None,
    ) -> None:
        self.plaid_client = plaid_client
        self.cipher = cipher
        self.redis_client = redis_client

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
        """Upsert Account rows for the connection and record today's AccountBalanceSnapshot."""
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
            current_balance = _to_decimal_4dp(balances.get("current"), default=ZERO_4DP)
            available_balance = _to_decimal_4dp_or_none(balances.get("available"))
            credit_limit = _to_decimal_4dp_or_none(balances.get("limit"))
            currency = (
                balances.get("iso_currency_code")
                or balances.get("unofficial_currency_code")
                or "USD"
            )[:3]
            account_type = _map_plaid_account_type(raw.get("type"))
            subtype = raw.get("subtype")
            name = raw.get("name") or raw.get("official_name") or "Investment Account"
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

    async def _upsert_securities(
        self,
        db: AsyncSession,
        plaid_securities: list[dict[str, Any]],
    ) -> dict[str, Security]:
        """Upsert Security rows by external_security_id."""
        ext_ids = {
            str(sec["security_id"])
            for sec in plaid_securities
            if sec.get("security_id")
        }
        if not ext_ids:
            return {}

        existing_res = await db.execute(
            select(Security).where(Security.external_security_id.in_(ext_ids))
        )
        securities_by_ext: dict[str, Security] = {
            sec.external_security_id: sec for sec in existing_res.scalars().all()
        }

        for raw in plaid_securities:
            ext_sec_id = raw.get("security_id")
            if not ext_sec_id:
                continue
            ext_sec_id = str(ext_sec_id)

            ticker_symbol = raw.get("ticker_symbol")
            if ticker_symbol is not None:
                ticker_symbol = str(ticker_symbol).strip()[:32] or None
            cusip = raw.get("cusip")
            if cusip is not None:
                cusip = str(cusip).strip()[:32] or None
            isin = raw.get("isin")
            if isin is not None:
                isin = str(isin).strip()[:32] or None
            name = (
                raw.get("name")
                or ticker_symbol
                or "Unknown Security"
            )[:255]
            asset_class = map_plaid_security_asset_class(raw.get("type"))
            currency = (
                raw.get("iso_currency_code")
                or raw.get("unofficial_currency_code")
                or "USD"
            )[:3]
            close_price = _to_decimal_4dp_or_none(raw.get("close_price"))
            close_price_as_of = _parse_iso_date(raw.get("close_price_as_of"))

            sec = securities_by_ext.get(ext_sec_id)
            if sec is None:
                sec = Security(
                    id=uuid.uuid4(),
                    external_security_id=ext_sec_id,
                    ticker_symbol=ticker_symbol,
                    cusip=cusip,
                    isin=isin,
                    name=name,
                    asset_class=asset_class,
                    currency=currency,
                    close_price=close_price,
                    close_price_as_of=close_price_as_of,
                )
                db.add(sec)
                securities_by_ext[ext_sec_id] = sec
            else:
                sec.ticker_symbol = ticker_symbol
                sec.cusip = cusip
                sec.isin = isin
                sec.name = name
                sec.asset_class = asset_class
                sec.currency = currency
                sec.close_price = close_price
                sec.close_price_as_of = close_price_as_of

        await db.flush()
        return securities_by_ext

    async def sync_connection_investments(
        self,
        db: AsyncSession,
        connection_id: uuid.UUID,
        backfill_days: int = 365,
        sync_job_id: uuid.UUID | None = None,
    ) -> dict[str, Any]:
        """Sync Plaid investment holdings, daily snapshots, and investment transactions atomically."""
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
            if sync_job is not None:
                sync_job.status = SyncJobStatus.PROCESSING.value
                sync_job.started_at = utcnow()
                await db.commit()

        access_token = self._decrypt_access_token(connection)

        # 1. Fetch live investment holdings snapshot (outside DB write transaction)
        try:
            holdings_resp = await self.plaid_client.get_investment_holdings(access_token)
        except PlaidClientError as exc:
            if exc.error_code in _SKIPPABLE_PLAID_CODES:
                logger.info(
                    "Skipping investments sync for connection=%s: Plaid returned %s (%s)",
                    connection.id,
                    exc.error_code,
                    exc,
                )
                if sync_job is not None:
                    sync_job.status = SyncJobStatus.COMPLETED.value
                    sync_job.records_fetched = 0
                    sync_job.completed_at = utcnow()
                    await db.commit()
                return {
                    "connection_id": str(connection.id),
                    "skipped": True,
                    "reason": exc.error_code,
                    "holdings_synced": 0,
                    "transactions_synced": 0,
                }

            error_detail = str(exc)
            if exc.error_code in ("ITEM_LOGIN_REQUIRED", "PENDING_EXPIRATION"):
                connection.status = ConnectionStatus.REQUIRES_REAUTH.value
            else:
                connection.status = ConnectionStatus.ERROR.value
            connection.error_code = exc.error_code
            connection.error_message = error_detail
            connection.updated_at = utcnow()
            if sync_job is not None:
                sync_job.status = SyncJobStatus.FAILED.value
                sync_job.error_detail = error_detail
                sync_job.completed_at = utcnow()
            await db.commit()
            raise

        holdings_accounts: list[dict[str, Any]] = list(holdings_resp.get("accounts", []))
        raw_holdings: list[dict[str, Any]] = list(holdings_resp.get("holdings", []))
        merged_securities: dict[str, dict[str, Any]] = {
            str(s["security_id"]): s
            for s in holdings_resp.get("securities", [])
            if s.get("security_id")
        }
        merged_accounts: dict[str, dict[str, Any]] = {
            str(a["account_id"]): a
            for a in holdings_accounts
            if a.get("account_id")
        }

        # 2. Paginate investment transactions over [today - backfill_days, today]
        today = utcnow().date()
        start_date_str = (today - timedelta(days=max(1, int(backfill_days)))).isoformat()
        end_date_str = today.isoformat()

        raw_inv_txs: list[dict[str, Any]] = []
        offset = 0
        try:
            while len(raw_inv_txs) < MAX_INV_TX_ROWS:
                tx_resp = await self.plaid_client.get_investment_transactions(
                    access_token=access_token,
                    start_date=start_date_str,
                    end_date=end_date_str,
                    count=INV_TX_PAGE_SIZE,
                    offset=offset,
                )
                for sec in tx_resp.get("securities", []):
                    sec_id = sec.get("security_id")
                    if sec_id and str(sec_id) not in merged_securities:
                        merged_securities[str(sec_id)] = sec
                for acc in tx_resp.get("accounts", []):
                    acc_id = acc.get("account_id")
                    if acc_id and str(acc_id) not in merged_accounts:
                        merged_accounts[str(acc_id)] = acc

                page_txs = list(tx_resp.get("investment_transactions", []))
                total_txs = int(tx_resp.get("total_investment_transactions", 0))
                if not page_txs:
                    break

                raw_inv_txs.extend(page_txs)
                offset += len(page_txs)
                if offset >= total_txs:
                    break
        except PlaidClientError as exc:
            if exc.error_code in _SKIPPABLE_PLAID_CODES:
                logger.info(
                    "Investment transactions unavailable for connection=%s (%s); "
                    "continuing with holdings snapshot only",
                    connection.id,
                    exc.error_code,
                )
            else:
                error_detail = str(exc)
                if exc.error_code in ("ITEM_LOGIN_REQUIRED", "PENDING_EXPIRATION"):
                    connection.status = ConnectionStatus.REQUIRES_REAUTH.value
                else:
                    connection.status = ConnectionStatus.ERROR.value
                connection.error_code = exc.error_code
                connection.error_message = error_detail
                connection.updated_at = utcnow()
                if sync_job is not None:
                    sync_job.status = SyncJobStatus.FAILED.value
                    sync_job.error_detail = error_detail
                    sync_job.completed_at = utcnow()
                await db.commit()
                raise

        if len(raw_inv_txs) > MAX_INV_TX_ROWS:
            raw_inv_txs = raw_inv_txs[:MAX_INV_TX_ROWS]

        # ------------------------------------------------------------------
        # Single atomic DB commit for accounts, securities, active holdings,
        # stale position removal, daily holding_snapshots, investment_txs,
        # connection metadata, and optional SyncJob.
        # ------------------------------------------------------------------
        now = utcnow()
        try:
            # A. Upsert accounts & today's account_balance_snapshots
            accounts_by_ext = await self._upsert_accounts_and_today_snapshots(
                db=db,
                connection=connection,
                plaid_accounts=list(merged_accounts.values()),
                today=today,
            )

            # B. Upsert securities by external_security_id
            securities_by_ext = await self._upsert_securities(
                db=db,
                plaid_securities=list(merged_securities.values()),
            )

            # C. Deduplicate / aggregate raw holdings by (account_id, security_id)
            aggregated_holdings: dict[tuple[uuid.UUID, uuid.UUID], dict[str, Any]] = {}
            synced_account_ids: set[uuid.UUID] = {
                accounts_by_ext[str(a["account_id"])].id
                for a in holdings_accounts
                if a.get("account_id") and str(a["account_id"]) in accounts_by_ext
            }

            for raw_h in raw_holdings:
                ext_acc_id = raw_h.get("account_id")
                ext_sec_id = raw_h.get("security_id")
                if not ext_acc_id or not ext_sec_id:
                    continue
                account = accounts_by_ext.get(str(ext_acc_id))
                security = securities_by_ext.get(str(ext_sec_id))
                if account is None or security is None:
                    continue

                synced_account_ids.add(account.id)
                qty = _to_decimal_8dp(raw_h.get("quantity"), default=ZERO_8DP)
                inst_price = _to_decimal_4dp(
                    raw_h.get("institution_price"),
                    default=security.close_price or ZERO_4DP,
                )
                raw_mv = raw_h.get("institution_value")
                if raw_mv is not None:
                    market_value = _to_decimal_4dp(raw_mv, default=ZERO_4DP)
                else:
                    market_value = (qty * inst_price).quantize(
                        QUANT_4DP, rounding=ROUND_HALF_UP
                    )
                cost_basis = _to_decimal_4dp_or_none(raw_h.get("cost_basis"))

                key = (account.id, security.id)
                if key not in aggregated_holdings:
                    aggregated_holdings[key] = {
                        "quantity": qty,
                        "institution_price": inst_price,
                        "market_value": market_value,
                        "cost_basis": cost_basis,
                    }
                else:
                    existing_agg = aggregated_holdings[key]
                    existing_agg["quantity"] = (existing_agg["quantity"] + qty).quantize(
                        QUANT_8DP, rounding=ROUND_HALF_UP
                    )
                    existing_agg["market_value"] = (
                        existing_agg["market_value"] + market_value
                    ).quantize(QUANT_4DP, rounding=ROUND_HALF_UP)
                    existing_agg["institution_price"] = inst_price
                    if (
                        existing_agg["cost_basis"] is not None
                        and cost_basis is not None
                    ):
                        existing_agg["cost_basis"] = (
                            existing_agg["cost_basis"] + cost_basis
                        ).quantize(QUANT_4DP, rounding=ROUND_HALF_UP)
                    else:
                        existing_agg["cost_basis"] = None

            # D. Upsert active holdings & delete stale holdings (closed positions)
            holdings_synced = 0
            holdings_removed = 0

            existing_holdings_by_key: dict[tuple[uuid.UUID, uuid.UUID], Holding] = {}
            if synced_account_ids:
                existing_h_res = await db.execute(
                    select(Holding).where(Holding.account_id.in_(synced_account_ids))
                )
                for h in existing_h_res.scalars().all():
                    existing_holdings_by_key[(h.account_id, h.security_id)] = h

            for key, payload in aggregated_holdings.items():
                acc_id, sec_id = key
                holding = existing_holdings_by_key.get(key)
                if holding is None:
                    holding = Holding(
                        id=uuid.uuid4(),
                        account_id=acc_id,
                        security_id=sec_id,
                        quantity=payload["quantity"],
                        cost_basis=payload["cost_basis"],
                        institution_price=payload["institution_price"],
                        market_value=payload["market_value"],
                        updated_at=now,
                    )
                    db.add(holding)
                else:
                    holding.quantity = payload["quantity"]
                    holding.cost_basis = payload["cost_basis"]
                    holding.institution_price = payload["institution_price"]
                    holding.market_value = payload["market_value"]
                    holding.updated_at = now
                holdings_synced += 1

            # Remove closed positions absent from the current snapshot
            for key, stale_holding in existing_holdings_by_key.items():
                if key not in aggregated_holdings:
                    await db.delete(stale_holding)
                    holdings_removed += 1

            await db.flush()

            # E. Upsert today's holding_snapshots for all active holdings
            if aggregated_holdings:
                snap_res = await db.execute(
                    select(HoldingSnapshot).where(
                        HoldingSnapshot.account_id.in_(synced_account_ids),
                        HoldingSnapshot.as_of_date == today,
                    )
                )
                existing_snaps_by_key: dict[
                    tuple[uuid.UUID, uuid.UUID], HoldingSnapshot
                ] = {
                    (s.account_id, s.security_id): s
                    for s in snap_res.scalars().all()
                }
                for key, payload in aggregated_holdings.items():
                    acc_id, sec_id = key
                    h_snap = existing_snaps_by_key.get(key)
                    if h_snap is None:
                        db.add(
                            HoldingSnapshot(
                                id=uuid.uuid4(),
                                account_id=acc_id,
                                security_id=sec_id,
                                as_of_date=today,
                                quantity=payload["quantity"],
                                market_value=payload["market_value"],
                            )
                        )
                    else:
                        h_snap.quantity = payload["quantity"]
                        h_snap.market_value = payload["market_value"]

                await db.flush()

            # F. Upsert investment_transactions by external_inv_tx_id
            transactions_synced = 0
            if raw_inv_txs:
                ext_tx_ids = {
                    str(tx["investment_transaction_id"])
                    for tx in raw_inv_txs
                    if tx.get("investment_transaction_id")
                }
                existing_tx_by_ext: dict[str, InvestmentTransaction] = {}
                if ext_tx_ids:
                    existing_tx_res = await db.execute(
                        select(InvestmentTransaction).where(
                            InvestmentTransaction.external_inv_tx_id.in_(ext_tx_ids)
                        )
                    )
                    existing_tx_by_ext = {
                        row.external_inv_tx_id: row
                        for row in existing_tx_res.scalars().all()
                    }

                for raw_tx in raw_inv_txs:
                    ext_tx_id = raw_tx.get("investment_transaction_id")
                    ext_acc_id = raw_tx.get("account_id")
                    if not ext_tx_id or not ext_acc_id:
                        continue
                    ext_tx_id = str(ext_tx_id)
                    account = accounts_by_ext.get(str(ext_acc_id))
                    if account is None:
                        continue

                    ext_sec_id = raw_tx.get("security_id")
                    security = (
                        securities_by_ext.get(str(ext_sec_id))
                        if ext_sec_id
                        else None
                    )
                    tx_date = _parse_iso_date(raw_tx.get("date")) or today
                    tx_name = (raw_tx.get("name") or "Investment Activity")[:255]
                    inv_type = map_plaid_investment_tx_type(raw_tx.get("type"))
                    inv_subtype = raw_tx.get("subtype")
                    if inv_subtype is not None:
                        inv_subtype = str(inv_subtype)[:64]
                    quantity = _to_decimal_8dp_or_none(raw_tx.get("quantity"))
                    price = _to_decimal_4dp_or_none(raw_tx.get("price"))
                    fees = _to_decimal_4dp_or_none(raw_tx.get("fees"))
                    amount = normalize_plaid_inv_amount(raw_tx.get("amount", 0))
                    currency = (
                        raw_tx.get("iso_currency_code")
                        or raw_tx.get("unofficial_currency_code")
                        or account.currency
                        or "USD"
                    )[:3]

                    existing_inv_tx = existing_tx_by_ext.get(ext_tx_id)
                    if existing_inv_tx is None:
                        inv_tx = InvestmentTransaction(
                            id=uuid.uuid4(),
                            account_id=account.id,
                            security_id=security.id if security else None,
                            external_inv_tx_id=ext_tx_id,
                            date=tx_date,
                            name=tx_name,
                            inv_type=inv_type,
                            inv_subtype=inv_subtype,
                            quantity=quantity,
                            price=price,
                            fees=fees,
                            amount=amount,
                            currency=currency,
                            raw_payload=raw_tx,
                        )
                        db.add(inv_tx)
                        existing_tx_by_ext[ext_tx_id] = inv_tx
                    else:
                        existing_inv_tx.account_id = account.id
                        existing_inv_tx.security_id = security.id if security else None
                        existing_inv_tx.date = tx_date
                        existing_inv_tx.name = tx_name
                        existing_inv_tx.inv_type = inv_type
                        existing_inv_tx.inv_subtype = inv_subtype
                        existing_inv_tx.quantity = quantity
                        existing_inv_tx.price = price
                        existing_inv_tx.fees = fees
                        existing_inv_tx.amount = amount
                        existing_inv_tx.currency = currency
                        existing_inv_tx.raw_payload = raw_tx

                    transactions_synced += 1

                await db.flush()

            # F2. Reconstruct / extend historical balance snapshots for synced investment accounts
            if accounts_by_ext:
                from app.services.sync_service import reconstruct_account_balance_snapshots

                await reconstruct_account_balance_snapshots(
                    db,
                    list(accounts_by_ext.values()),
                    today,
                )

            # G. Update connection.products_enabled (deduplicated) and status
            existing_products = list(connection.products_enabled or [])
            if "investments" not in existing_products:
                connection.products_enabled = existing_products + ["investments"]
            if connection.status == ConnectionStatus.PENDING_INITIAL_SYNC.value:
                connection.status = ConnectionStatus.ACTIVE.value
            connection.error_code = None
            connection.error_message = None
            connection.last_successful_sync = now
            connection.updated_at = now

            if sync_job is not None:
                sync_job.status = SyncJobStatus.COMPLETED.value
                sync_job.records_fetched = holdings_synced + transactions_synced
                sync_job.completed_at = now

            await db.commit()
        except Exception as exc:
            await db.rollback()
            logger.exception(
                "Atomic commit failed during investments sync for connection=%s",
                connection.id,
            )
            if sync_job is not None:
                try:
                    failed_job = await db.get(SyncJob, sync_job.id)
                    if failed_job is not None:
                        failed_job.status = SyncJobStatus.FAILED.value
                        failed_job.error_detail = str(exc)
                        failed_job.completed_at = utcnow()
                        await db.commit()
                except Exception:
                    await db.rollback()
            raise

        return {
            "connection_id": str(connection.id),
            "skipped": False,
            "accounts_synced": len(synced_account_ids),
            "securities_synced": len(securities_by_ext),
            "holdings_synced": holdings_synced,
            "holdings_removed": holdings_removed,
            "transactions_synced": transactions_synced,
        }
