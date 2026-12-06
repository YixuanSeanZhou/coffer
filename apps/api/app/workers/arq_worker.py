"""ARQ + Redis background worker pipeline for Plaid syncs, coalescing, and periodic refreshes."""

from __future__ import annotations

import asyncio
import logging
import uuid
from datetime import timedelta
from typing import Any

import redis.asyncio as aioredis
from arq import create_pool, cron
from arq.connections import RedisSettings
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.cipher import get_token_cipher
from app.core.config import settings
from app.core.database import async_session_maker
from app.models.account import Account
from app.models.base import utcnow
from app.models.enums import AccountType, ConnectionStatus, SyncJobType
from app.models.institution import InstitutionConnection
from app.services.integration_config_service import resolve_plaid_client_for_household
from app.services.investment_sync_service import InvestmentSyncService
from app.services.plaid_client import get_plaid_client
from app.services.sync_service import SyncService
from app.workers.locks import InstitutionRateLimiter, SyncLockManager

logger = logging.getLogger(__name__)

LOCK_RENEW_INTERVAL_SECONDS = 60.0
PERIODIC_SYNC_STALE_DAYS = 7


async def _run_household_enrichment(
    db: AsyncSession,
    household_id: uuid.UUID,
) -> dict[str, Any]:
    """Lazily import and execute transfer pairing + transaction categorization."""
    transfers_paired = 0
    transactions_categorized = 0

    try:
        from app.domain.transfer_pairing import pair_internal_transfers

        pair_result = await pair_internal_transfers(db, household_id)
        if isinstance(pair_result, int):
            transfers_paired = pair_result
        elif isinstance(pair_result, (list, tuple, set)):
            transfers_paired = len(pair_result)
        elif isinstance(pair_result, dict):
            transfers_paired = int(pair_result.get("transfers_paired", 0))
    except ImportError:
        logger.debug("app.domain.transfer_pairing not yet available; skipping transfer pairing")
    except Exception as exc:
        logger.warning(
            "Transfer pairing failed for household=%s: %s",
            household_id,
            exc,
        )

    try:
        from app.domain.categorizer import categorize_household_transactions

        cat_result = await categorize_household_transactions(db, household_id)
        if isinstance(cat_result, int):
            transactions_categorized = cat_result
        elif isinstance(cat_result, (list, tuple, set)):
            transactions_categorized = len(cat_result)
        elif isinstance(cat_result, dict):
            transactions_categorized = int(cat_result.get("transactions_categorized", 0))
    except ImportError:
        logger.debug("app.domain.categorizer not yet available; skipping categorization")
    except Exception as exc:
        logger.warning(
            "Categorization failed for household=%s: %s",
            household_id,
            exc,
        )

    return {
        "transfers_paired": transfers_paired,
        "transactions_categorized": transactions_categorized,
    }


async def _renew_lock_periodically(
    lock_manager: SyncLockManager,
    connection_id: str,
    owner: str,
    interval: float = LOCK_RENEW_INTERVAL_SECONDS,
) -> None:
    """Keep the distributed sync lock alive during long historical backfills."""
    try:
        while True:
            await asyncio.sleep(interval)
            renewed = await lock_manager.renew_lock(connection_id, owner)
            if not renewed:
                logger.warning(
                    "Lost sync lock ownership during renewal for connection=%s",
                    connection_id,
                )
                return
    except asyncio.CancelledError:
        return


async def run_transactions_sync_job(
    ctx: dict[str, Any],
    connection_id: str,
    job_type: str = SyncJobType.DELTA_SYNC.value,
    sync_job_id: str | None = None,
) -> dict[str, Any]:
    """ARQ task executing an atomic Plaid sync guarded by SyncLockManager + sync_dirty."""
    redis_client = ctx.get("redis")
    arq_pool = ctx.get("arq_pool")
    session_factory = ctx.get("session_factory", async_session_maker)
    injected_plaid = ctx.get("plaid")
    cipher = ctx.get("cipher") or get_token_cipher()
    enrichment_fn = ctx.get("enrichment_fn", _run_household_enrichment)

    lock_manager = SyncLockManager(redis_client) if redis_client is not None else None
    owner: str | None = None
    renew_task: asyncio.Task[None] | None = None

    if lock_manager is not None:
        owner = await lock_manager.acquire_or_mark_dirty(connection_id)
        if owner is None:
            logger.info(
                "Sync already active for connection=%s; marked sync_dirty and exiting cleanly",
                connection_id,
            )
            return {
                "connection_id": connection_id,
                "status": "COALESCED_DIRTY",
            }
        renew_task = asyncio.create_task(
            _renew_lock_periodically(lock_manager, connection_id, owner)
        )

    conn_uuid = uuid.UUID(connection_id)
    job_uuid = uuid.UUID(sync_job_id) if sync_job_id else None

    try:
        async with session_factory() as db:
            connection = await db.get(InstitutionConnection, conn_uuid)
            # Apply per-institution sliding-window rate limit when Redis is configured
            if redis_client is not None and connection is not None and connection.institution_id:
                limiter = InstitutionRateLimiter(redis_client)
                await limiter.wait_and_acquire(connection.institution_id)

            ephemeral_plaid = None
            if injected_plaid is not None:
                plaid_client = injected_plaid
            else:
                plaid_client, _ = await resolve_plaid_client_for_household(
                    db,
                    connection.household_id if connection is not None else None,
                    cipher=cipher,
                )
                ephemeral_plaid = plaid_client

            try:
                sync_service = SyncService(
                    plaid_client=plaid_client,
                    cipher=cipher,
                    redis_client=redis_client,
                )
                result = await sync_service.sync_connection_transactions(
                    db=db,
                    connection_id=conn_uuid,
                    job_type=job_type,
                    sync_job_id=job_uuid,
                    run_enrichment_fn=enrichment_fn,
                )
                return result
            finally:
                if ephemeral_plaid is not None and hasattr(ephemeral_plaid, "aclose"):
                    await ephemeral_plaid.aclose()
    finally:
        if renew_task is not None:
            renew_task.cancel()
            try:
                await renew_task
            except asyncio.CancelledError:
                pass

        if lock_manager is not None and owner is not None:
            was_dirty = await lock_manager.release_and_check_dirty(
                connection_id,
                owner,
            )
            if was_dirty:
                logger.info(
                    "sync_dirty was set during sync for connection=%s; enqueueing follow-up DELTA_SYNC",
                    connection_id,
                )
                if arq_pool is not None and hasattr(arq_pool, "enqueue_job"):
                    await arq_pool.enqueue_job(
                        "run_transactions_sync_job",
                        connection_id,
                        SyncJobType.DELTA_SYNC.value,
                        None,
                    )
                else:
                    await enqueue_sync_job(
                        conn_uuid,
                        job_type=SyncJobType.DELTA_SYNC.value,
                    )


async def weekly_periodic_sync_cron(ctx: dict[str, Any]) -> dict[str, Any]:
    """Periodic cron job enqueueing PERIODIC_SYNC for active connections stale > 7 days."""
    session_factory = ctx.get("session_factory", async_session_maker)
    arq_pool = ctx.get("arq_pool")
    cutoff = utcnow() - timedelta(days=PERIODIC_SYNC_STALE_DAYS)

    enqueued_ids: list[str] = []
    async with session_factory() as db:
        stmt = select(InstitutionConnection).where(
            InstitutionConnection.status == ConnectionStatus.ACTIVE.value,
            or_(
                InstitutionConnection.last_successful_sync.is_(None),
                InstitutionConnection.last_successful_sync < cutoff,
            ),
        )
        result = await db.execute(stmt)
        stale_connections = result.scalars().all()

        for connection in stale_connections:
            conn_str = str(connection.id)
            if arq_pool is not None and hasattr(arq_pool, "enqueue_job"):
                await arq_pool.enqueue_job(
                    "run_transactions_sync_job",
                    conn_str,
                    SyncJobType.PERIODIC_SYNC.value,
                    None,
                )
                enqueued_ids.append(conn_str)
            else:
                ok = await enqueue_sync_job(
                    connection.id,
                    job_type=SyncJobType.PERIODIC_SYNC.value,
                )
                if ok:
                    enqueued_ids.append(conn_str)

    logger.info("weekly_periodic_sync_cron enqueued %d stale connections", len(enqueued_ids))
    return {"enqueued": len(enqueued_ids), "connection_ids": enqueued_ids}


async def run_investments_sync_job(
    ctx: dict[str, Any],
    connection_id: str,
    backfill_days: int = 365,
    sync_job_id: str | None = None,
) -> dict[str, Any]:
    """ARQ task executing an atomic Plaid Investments holdings + transactions sync."""
    redis_client = ctx.get("redis")
    arq_pool = ctx.get("arq_pool")
    session_factory = ctx.get("session_factory", async_session_maker)
    injected_plaid = ctx.get("plaid")
    cipher = ctx.get("cipher") or get_token_cipher()

    lock_key_id = f"investments:{connection_id}"
    lock_manager = SyncLockManager(redis_client) if redis_client is not None else None
    owner: str | None = None
    renew_task: asyncio.Task[None] | None = None

    if lock_manager is not None:
        owner = await lock_manager.acquire_or_mark_dirty(lock_key_id)
        if owner is None:
            logger.info(
                "Investments sync already active for connection=%s; marked dirty and exiting cleanly",
                connection_id,
            )
            return {
                "connection_id": connection_id,
                "status": "COALESCED_DIRTY",
            }
        renew_task = asyncio.create_task(
            _renew_lock_periodically(lock_manager, lock_key_id, owner)
        )

    conn_uuid = uuid.UUID(connection_id)
    job_uuid = uuid.UUID(sync_job_id) if sync_job_id else None

    try:
        async with session_factory() as db:
            connection = await db.get(InstitutionConnection, conn_uuid)
            if redis_client is not None and connection is not None and connection.institution_id:
                limiter = InstitutionRateLimiter(redis_client)
                await limiter.wait_and_acquire(connection.institution_id)

            ephemeral_plaid = None
            if injected_plaid is not None:
                plaid_client = injected_plaid
            else:
                plaid_client, _ = await resolve_plaid_client_for_household(
                    db,
                    connection.household_id if connection is not None else None,
                    cipher=cipher,
                )
                ephemeral_plaid = plaid_client

            try:
                inv_service = InvestmentSyncService(
                    plaid_client=plaid_client,
                    cipher=cipher,
                    redis_client=redis_client,
                )
                result = await inv_service.sync_connection_investments(
                    db=db,
                    connection_id=conn_uuid,
                    backfill_days=backfill_days,
                    sync_job_id=job_uuid,
                )
                return result
            finally:
                if ephemeral_plaid is not None and hasattr(ephemeral_plaid, "aclose"):
                    await ephemeral_plaid.aclose()
    finally:
        if renew_task is not None:
            renew_task.cancel()
            try:
                await renew_task
            except asyncio.CancelledError:
                pass

        if lock_manager is not None and owner is not None:
            was_dirty = await lock_manager.release_and_check_dirty(
                lock_key_id,
                owner,
            )
            if was_dirty:
                logger.info(
                    "Investments sync_dirty set for connection=%s; enqueueing 30d follow-up",
                    connection_id,
                )
                if arq_pool is not None and hasattr(arq_pool, "enqueue_job"):
                    await arq_pool.enqueue_job(
                        "run_investments_sync_job",
                        connection_id,
                        30,
                    )
                else:
                    await enqueue_investments_sync_job(
                        conn_uuid,
                        backfill_days=30,
                    )


async def daily_investments_snapshot_cron(ctx: dict[str, Any]) -> dict[str, Any]:
    """Daily post-market-close cron (21:00 UTC) refreshing holdings & daily snapshots."""
    session_factory = ctx.get("session_factory", async_session_maker)
    arq_pool = ctx.get("arq_pool")

    enqueued_ids: list[str] = []
    async with session_factory() as db:
        conn_res = await db.execute(
            select(InstitutionConnection).where(
                InstitutionConnection.status == ConnectionStatus.ACTIVE.value
            )
        )
        active_connections = list(conn_res.scalars().all())

        inv_acc_res = await db.execute(
            select(Account.connection_id)
            .where(
                Account.type == AccountType.INVESTMENT.value,
                Account.connection_id.is_not(None),
            )
            .distinct()
        )
        inv_conn_ids = {cid for cid in inv_acc_res.scalars().all() if cid is not None}

        for connection in active_connections:
            products = [str(p).lower() for p in (connection.products_enabled or [])]
            if "investments" not in products and connection.id not in inv_conn_ids:
                continue

            conn_str = str(connection.id)
            if arq_pool is not None and hasattr(arq_pool, "enqueue_job"):
                await arq_pool.enqueue_job(
                    "run_investments_sync_job",
                    conn_str,
                    30,
                )
                enqueued_ids.append(conn_str)
            else:
                ok = await enqueue_investments_sync_job(
                    connection.id,
                    backfill_days=30,
                )
                if ok:
                    enqueued_ids.append(conn_str)

    logger.info(
        "daily_investments_snapshot_cron enqueued %d investment connections",
        len(enqueued_ids),
    )
    return {"enqueued": len(enqueued_ids), "connection_ids": enqueued_ids}


async def startup(ctx: dict[str, Any]) -> None:
    """Initialize shared Redis, ARQ pool, and TokenCipher on worker startup.

    NOTE: Do NOT pre-populate `ctx["plaid"]` here so each sync job resolves per-household
    BYOK credentials from PostgreSQL (with `.env` fallback) via `resolve_plaid_client_for_household`.
    """
    ctx["redis"] = aioredis.from_url(settings.redis_url, decode_responses=True)
    ctx["arq_pool"] = await create_pool(RedisSettings.from_dsn(settings.redis_url))
    ctx["cipher"] = get_token_cipher()
    ctx["session_factory"] = async_session_maker


async def shutdown(ctx: dict[str, Any]) -> None:
    """Gracefully close worker network clients on shutdown."""
    redis_client = ctx.get("redis")
    if redis_client is not None:
        await redis_client.aclose()

    arq_pool = ctx.get("arq_pool")
    if arq_pool is not None:
        await arq_pool.aclose()

    plaid_client = ctx.get("plaid")
    if plaid_client is not None and hasattr(plaid_client, "aclose"):
        await plaid_client.aclose()


class WorkerSettings:
    """ARQ WorkerSettings entrypoint (`arq app.workers.arq_worker.WorkerSettings`)."""

    functions = [run_transactions_sync_job, run_investments_sync_job]
    cron_jobs = [
        cron(weekly_periodic_sync_cron, weekday=6, hour=6, minute=0),
        cron(daily_investments_snapshot_cron, hour=21, minute=0),
    ]
    on_startup = startup
    on_shutdown = shutdown
    redis_settings = RedisSettings.from_dsn(settings.redis_url)
    max_jobs = 10
    job_timeout = 600


async def enqueue_sync_job(
    connection_id: uuid.UUID,
    job_type: str = SyncJobType.DELTA_SYNC.value,
    sync_job_id: uuid.UUID | None = None,
) -> bool:
    """Enqueue a sync job in ARQ/Redis; returns False gracefully if Redis is unreachable."""
    pool = None
    try:
        pool = await create_pool(RedisSettings.from_dsn(settings.redis_url))
        await pool.enqueue_job(
            "run_transactions_sync_job",
            str(connection_id),
            job_type,
            str(sync_job_id) if sync_job_id is not None else None,
        )
        return True
    except Exception as exc:
        logger.warning(
            "ARQ/Redis unavailable when enqueueing sync job for connection=%s (%s); "
            "caller may fall back to FastAPI BackgroundTasks",
            connection_id,
            exc,
        )
        return False
    finally:
        if pool is not None:
            try:
                await pool.aclose()
            except Exception:
                pass


async def enqueue_investments_sync_job(
    connection_id: uuid.UUID,
    backfill_days: int = 365,
    sync_job_id: uuid.UUID | None = None,
) -> bool:
    """Enqueue an investments sync job in ARQ/Redis; returns False if Redis is unreachable."""
    pool = None
    try:
        pool = await create_pool(RedisSettings.from_dsn(settings.redis_url))
        await pool.enqueue_job(
            "run_investments_sync_job",
            str(connection_id),
            backfill_days,
            str(sync_job_id) if sync_job_id is not None else None,
        )
        return True
    except Exception as exc:
        logger.warning(
            "ARQ/Redis unavailable when enqueueing investments sync job for connection=%s (%s); "
            "caller may fall back to FastAPI BackgroundTasks",
            connection_id,
            exc,
        )
        return False
    finally:
        if pool is not None:
            try:
                await pool.aclose()
            except Exception:
                pass
