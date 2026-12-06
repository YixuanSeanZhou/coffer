"""Plaid institution linking, sync trigger, disconnect, and SSE progress routes (/api/v1/institutions)."""

from __future__ import annotations

import asyncio
import json
import logging
import time
import uuid
from collections.abc import AsyncGenerator
from typing import Any

import redis.asyncio as aioredis
from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request, status
from fastapi.responses import StreamingResponse
from sqlalchemy import func, select
from sqlalchemy.engine import Engine
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.core.cipher import EncryptedPayload, get_token_cipher
from app.core.config import settings
from app.core.database import async_session_maker, get_db
from app.core.security import AuthContext, get_auth_context
from app.domain.categorizer import categorize_household_transactions
from app.domain.transfer_pairing import pair_internal_transfers
from app.models.account import Account
from app.models.base import utcnow
from app.models.enums import (
    AccountType,
    ConnectionStatus,
    SyncJobStatus,
    SyncJobType,
    SyncProgressStage,
)
from app.models.institution import InstitutionConnection
from app.models.sync_job import SyncJob
from app.models.transaction import Transaction
from app.schemas.institution import (
    DisconnectResponse,
    ExchangeTokenRequest,
    ExchangeTokenResponse,
    InstitutionConnectionOut,
    InstitutionListResponse,
    LinkTokenRequest,
    LinkTokenResponse,
    SyncTriggerResponse,
)
from app.services.integration_config_service import resolve_plaid_client_for_household
from app.services.plaid_client import PlaidClientError, get_plaid_client
from app.services.sync_service import (
    SYNC_PROGRESS_CHANNEL_PREFIX,
    SYNC_STATE_KEY_PREFIX,
    SyncService,
)
from app.workers.arq_worker import enqueue_investments_sync_job, enqueue_sync_job

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/institutions", tags=["institutions"])

_TERMINAL_STAGES = {
    SyncProgressStage.COMPLETE.value,
    SyncProgressStage.ERROR.value,
}
_SSE_KEEPALIVE_SECONDS = 20.0


async def _try_get_redis() -> aioredis.Redis | None:
    """Return a connected async Redis client or None if Redis is unreachable."""
    client: aioredis.Redis | None = None
    try:
        client = aioredis.from_url(
            settings.redis_url,
            decode_responses=True,
            socket_connect_timeout=1.0,
            socket_timeout=2.0,
        )
        await client.ping()
        return client
    except Exception:
        if client is not None:
            try:
                await client.aclose()
            except Exception:
                pass
        return None


async def _run_enrichment_for_household(
    db: AsyncSession,
    household_id: uuid.UUID,
) -> dict[str, int]:
    """Run transfer pairing and Tier-1/Tier-2 categorization inside an active session."""
    transfers_paired = await pair_internal_transfers(db, household_id)
    transactions_categorized = await categorize_household_transactions(db, household_id)
    return {
        "transfers_paired": transfers_paired,
        "transactions_categorized": transactions_categorized,
    }


def _session_factory_for_bind(bind: Any) -> async_sessionmaker[AsyncSession]:
    """Build an AsyncSession factory matching the request's DB bind (supports test overrides)."""
    if isinstance(bind, Engine):
        bind = AsyncEngine(bind)
    if isinstance(bind, AsyncEngine):
        return async_sessionmaker(
            bind=bind,
            class_=AsyncSession,
            expire_on_commit=False,
            autoflush=False,
        )
    return async_session_maker


async def _run_inline_sync_task(
    session_factory: async_sessionmaker[AsyncSession],
    connection_id: uuid.UUID,
    job_type: str,
    sync_job_id: uuid.UUID | None,
) -> None:
    """Fallback BackgroundTask when Redis/ARQ is unavailable (local dev / test mode)."""
    redis_client = await _try_get_redis()
    try:
        async with session_factory() as bg_db:
            conn = await bg_db.get(InstitutionConnection, connection_id)
            plaid_client, _ = await resolve_plaid_client_for_household(
                bg_db,
                conn.household_id if conn is not None else None,
            )
            try:
                sync_service = SyncService(
                    plaid_client=plaid_client,
                    cipher=get_token_cipher(),
                    redis_client=redis_client,
                )
                await sync_service.sync_connection_transactions(
                    db=bg_db,
                    connection_id=connection_id,
                    job_type=job_type,
                    sync_job_id=sync_job_id,
                    run_enrichment_fn=_run_enrichment_for_household,
                )
            finally:
                if hasattr(plaid_client, "aclose"):
                    await plaid_client.aclose()
    except Exception:
        logger.exception(
            "Inline background sync failed for connection=%s",
            connection_id,
        )
    finally:
        if redis_client is not None:
            try:
                await redis_client.aclose()
            except Exception:
                pass


def _serialize_connection(
    connection: InstitutionConnection,
    account_count: int,
) -> InstitutionConnectionOut:
    return InstitutionConnectionOut(
        id=connection.id,
        institution_id=connection.institution_id,
        institution_name=connection.institution_name,
        status=connection.status,
        products_enabled=list(connection.products_enabled or []),
        initial_update_complete=connection.initial_update_complete,
        historical_update_complete=connection.historical_update_complete,
        error_code=connection.error_code,
        error_message=connection.error_message,
        last_successful_sync=connection.last_successful_sync,
        account_count=account_count,
    )


async def _derive_sync_state_from_db(
    db: AsyncSession,
    connection_id: uuid.UUID,
) -> dict[str, Any]:
    """Derive a deterministic SSE SyncProgressEvent snapshot from PostgreSQL state."""
    conn = await db.get(InstitutionConnection, connection_id)
    if conn is None:
        return {
            "connection_id": str(connection_id),
            "stage": SyncProgressStage.ERROR.value,
            "transactions_imported": 0,
            "oldest_date_fetched": None,
            "updated_at": utcnow().isoformat().replace("+00:00", "Z"),
            "error_message": "Institution connection not found",
        }

    tx_stats_res = await db.execute(
        select(func.count(Transaction.id), func.min(Transaction.posted_date))
        .select_from(Transaction)
        .join(Account, Transaction.account_id == Account.id)
        .where(
            Account.connection_id == connection_id,
            Transaction.deleted_at.is_(None),
        )
    )
    tx_count_raw, oldest_date = tx_stats_res.one()
    tx_count = int(tx_count_raw or 0)

    latest_job_res = await db.execute(
        select(SyncJob)
        .where(SyncJob.connection_id == connection_id)
        .order_by(SyncJob.created_at.desc())
        .limit(1)
    )
    latest_job = latest_job_res.scalar_one_or_none()

    error_message: str | None = None
    if conn.status in {
        ConnectionStatus.ERROR.value,
        ConnectionStatus.REQUIRES_REAUTH.value,
        ConnectionStatus.DISCONNECTED.value,
    }:
        stage = SyncProgressStage.ERROR.value
        error_message = conn.error_message or (
            latest_job.error_detail if latest_job else conn.status
        )
    elif conn.status == ConnectionStatus.ACTIVE.value and (
        latest_job is None or latest_job.status == SyncJobStatus.COMPLETED.value
    ):
        stage = SyncProgressStage.COMPLETE.value
    elif latest_job is not None and latest_job.status == SyncJobStatus.FAILED.value:
        stage = SyncProgressStage.ERROR.value
        error_message = latest_job.error_detail or "Sync job failed"
    elif conn.initial_update_complete:
        stage = SyncProgressStage.HISTORICAL_BACKFILL.value
    elif latest_job is not None and latest_job.status == SyncJobStatus.PROCESSING.value:
        stage = SyncProgressStage.INITIAL_SYNC.value
    else:
        stage = SyncProgressStage.CONNECTING.value

    payload: dict[str, Any] = {
        "connection_id": str(connection_id),
        "stage": stage,
        "transactions_imported": tx_count,
        "oldest_date_fetched": oldest_date.isoformat() if oldest_date else None,
        "updated_at": utcnow().isoformat().replace("+00:00", "Z"),
    }
    if error_message is not None:
        payload["error_message"] = error_message
    return payload


@router.get("", response_model=InstitutionListResponse, status_code=status.HTTP_200_OK)
async def list_institutions(
    include_disconnected: bool = False,
    auth: AuthContext = Depends(get_auth_context),
    db: AsyncSession = Depends(get_db),
) -> InstitutionListResponse:
    """List linked institution connections scoped to the authenticated household."""
    stmt = select(InstitutionConnection).where(
        InstitutionConnection.household_id == auth.household.id
    )
    if not include_disconnected:
        stmt = stmt.where(
            InstitutionConnection.status != ConnectionStatus.DISCONNECTED.value
        )
    stmt = stmt.order_by(InstitutionConnection.created_at.desc())

    connections = list((await db.execute(stmt)).scalars().all())
    if not connections:
        return InstitutionListResponse(items=[])

    counts_res = await db.execute(
        select(Account.connection_id, func.count(Account.id))
        .where(Account.household_id == auth.household.id)
        .group_by(Account.connection_id)
    )
    account_counts: dict[uuid.UUID | None, int] = {
        conn_id: int(cnt) for conn_id, cnt in counts_res.all()
    }

    return InstitutionListResponse(
        items=[
            _serialize_connection(conn, account_counts.get(conn.id, 0))
            for conn in connections
        ]
    )


@router.post(
    "/link-token",
    response_model=LinkTokenResponse,
    status_code=status.HTTP_200_OK,
)
async def create_link_token(
    body: LinkTokenRequest,
    auth: AuthContext = Depends(get_auth_context),
    db: AsyncSession = Depends(get_db),
) -> LinkTokenResponse:
    """Generate a Plaid Link token for banking, investments, or Update Mode re-auth."""
    access_token: str | None = None
    if body.connection_id is not None:
        result = await db.execute(
            select(InstitutionConnection).where(
                InstitutionConnection.id == body.connection_id,
                InstitutionConnection.household_id == auth.household.id,
            )
        )
        connection = result.scalar_one_or_none()
        if connection is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Institution connection not found",
            )
        if not connection.encrypted_access_token:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Institution connection is disconnected and cannot be re-authenticated",
            )
        cipher = get_token_cipher()
        payload = EncryptedPayload(
            ciphertext=connection.encrypted_access_token,
            encrypted_dek=connection.encrypted_dek,
            iv=connection.iv or "",
            auth_tag=connection.auth_tag or "",
            key_version=connection.key_version,
        )
        access_token = cipher.decrypt(payload, aad=str(connection.id))

    plaid, effective_mode = await resolve_plaid_client_for_household(db, auth.household.id)
    try:
        resp = await plaid.create_link_token(
            user_id=str(auth.user.id),
            flow_type=body.flow_type,
            access_token=access_token,
            webhook_url=getattr(plaid, "webhook_url", None) or settings.plaid_webhook_url or None,
            country_codes=body.country_codes,
        )
    except PlaidClientError as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Plaid link token creation failed: {exc}",
        ) from exc
    finally:
        if hasattr(plaid, "aclose"):
            await plaid.aclose()

    mode = resp.get("mode") or effective_mode
    if mode not in {"sandbox", "production", "mock"}:
        mode = effective_mode

    return LinkTokenResponse(
        link_token=resp["link_token"],
        expiration=resp.get("expiration", ""),
        mode=mode,
    )


@router.post(
    "/exchange-token",
    response_model=ExchangeTokenResponse,
    status_code=status.HTTP_201_CREATED,
)
async def exchange_public_token(
    body: ExchangeTokenRequest,
    background_tasks: BackgroundTasks,
    auth: AuthContext = Depends(get_auth_context),
    db: AsyncSession = Depends(get_db),
) -> ExchangeTokenResponse:
    """Exchange a Plaid public_token, persist encrypted connection, and start initial backfill."""
    redis_client = await _try_get_redis()
    plaid_client, _ = await resolve_plaid_client_for_household(db, auth.household.id)
    try:
        sync_service = SyncService(
            plaid_client=plaid_client,
            cipher=get_token_cipher(),
            redis_client=redis_client,
        )
        connection, sync_job = await sync_service.create_connection_from_public_token(
            db=db,
            household_id=auth.household.id,
            user_id=auth.user.id,
            public_token=body.public_token,
            institution_id=body.institution_id,
            institution_name=body.institution_name,
            flow_type=body.flow_type or "banking",
        )
    except PlaidClientError as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Plaid token exchange failed: {exc}",
        ) from exc
    finally:
        if hasattr(plaid_client, "aclose"):
            await plaid_client.aclose()
        if redis_client is not None:
            try:
                await redis_client.aclose()
            except Exception:
                pass

    enqueued = await enqueue_sync_job(
        connection.id,
        job_type=SyncJobType.INITIAL_BACKFILL.value,
        sync_job_id=sync_job.id,
    )
    if not enqueued:
        session_factory = _session_factory_for_bind(db.bind)
        background_tasks.add_task(
            _run_inline_sync_task,
            session_factory,
            connection.id,
            SyncJobType.INITIAL_BACKFILL.value,
            sync_job.id,
        )

    # Also enqueue initial investments holdings/transactions sync when investments flow or investment accounts exist
    inv_acc_count = int(
        (
            await db.execute(
                select(func.count(Account.id)).where(
                    Account.connection_id == connection.id,
                    Account.type == AccountType.INVESTMENT.value,
                )
            )
        ).scalar_one()
        or 0
    )
    if (body.flow_type or "").lower() == "investments" or inv_acc_count > 0:
        inv_enqueued = await enqueue_investments_sync_job(
            connection.id,
            backfill_days=365,
        )
        if not inv_enqueued:
            from app.services.investment_sync_service import InvestmentSyncService

            session_factory = _session_factory_for_bind(db.bind)

            async def _run_inline_inv(
                sf: async_sessionmaker[AsyncSession],
                cid: uuid.UUID,
            ) -> None:
                try:
                    async with sf() as inv_db:
                        c = await inv_db.get(InstitutionConnection, cid)
                        pc, _ = await resolve_plaid_client_for_household(
                            inv_db, c.household_id if c else None
                        )
                        try:
                            svc = InvestmentSyncService(
                                plaid_client=pc,
                                cipher=get_token_cipher(),
                            )
                            await svc.sync_connection_investments(
                                db=inv_db,
                                connection_id=cid,
                                backfill_days=365,
                            )
                        finally:
                            if hasattr(pc, "aclose"):
                                await pc.aclose()
                except Exception:
                    logger.exception("Inline initial investments sync failed for connection=%s", cid)

            background_tasks.add_task(_run_inline_inv, session_factory, connection.id)

    count_res = await db.execute(
        select(func.count(Account.id)).where(Account.connection_id == connection.id)
    )
    account_count = int(count_res.scalar_one() or 0)

    return ExchangeTokenResponse(
        connection=_serialize_connection(connection, account_count),
        sync_job_id=str(sync_job.id),
    )


@router.post(
    "/{connection_id}/sync",
    response_model=SyncTriggerResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
async def trigger_manual_sync(
    connection_id: uuid.UUID,
    background_tasks: BackgroundTasks,
    auth: AuthContext = Depends(get_auth_context),
    db: AsyncSession = Depends(get_db),
) -> SyncTriggerResponse:
    """Trigger a manual delta/backfill sync for a household-owned institution connection."""
    result = await db.execute(
        select(InstitutionConnection).where(
            InstitutionConnection.id == connection_id,
            InstitutionConnection.household_id == auth.household.id,
        )
    )
    connection = result.scalar_one_or_none()
    if connection is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Institution connection not found",
        )

    if connection.status == ConnectionStatus.DISCONNECTED.value:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Cannot sync a disconnected institution",
        )

    sync_job = SyncJob(
        id=uuid.uuid4(),
        connection_id=connection.id,
        job_type=SyncJobType.MANUAL_REFRESH.value,
        status=SyncJobStatus.QUEUED.value,
    )
    db.add(sync_job)
    await db.commit()

    enqueued = await enqueue_sync_job(
        connection.id,
        job_type=SyncJobType.MANUAL_REFRESH.value,
        sync_job_id=sync_job.id,
    )
    if not enqueued:
        session_factory = _session_factory_for_bind(db.bind)
        background_tasks.add_task(
            _run_inline_sync_task,
            session_factory,
            connection.id,
            SyncJobType.MANUAL_REFRESH.value,
            sync_job.id,
        )

    return SyncTriggerResponse(sync_job_id=str(sync_job.id), status="QUEUED")


@router.get("/{connection_id}/sync-progress")
async def stream_sync_progress(
    connection_id: uuid.UUID,
    request: Request,
    auth: AuthContext = Depends(get_auth_context),
    db: AsyncSession = Depends(get_db),
) -> StreamingResponse:
    """Stream deterministic sync progress events over SSE (Redis Pub/Sub with DB fallback)."""
    result = await db.execute(
        select(InstitutionConnection).where(
            InstitutionConnection.id == connection_id,
            InstitutionConnection.household_id == auth.household.id,
        )
    )
    connection = result.scalar_one_or_none()
    if connection is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Institution connection not found",
        )

    session_factory = _session_factory_for_bind(db.bind)
    initial_db_state = await _derive_sync_state_from_db(db, connection_id)

    async def event_generator() -> AsyncGenerator[str, None]:
        redis_client: aioredis.Redis | None = None
        pubsub: Any = None
        try:
            # 1. Try Redis durable snapshot + live Pub/Sub stream
            try:
                redis_client = aioredis.from_url(
                    settings.redis_url,
                    decode_responses=True,
                    socket_connect_timeout=1.0,
                )
                await redis_client.ping()
            except Exception:
                if redis_client is not None:
                    try:
                        await redis_client.aclose()
                    except Exception:
                        pass
                redis_client = None

            if redis_client is not None:
                state_key = f"{SYNC_STATE_KEY_PREFIX}{connection_id}"
                channel = f"{SYNC_PROGRESS_CHANNEL_PREFIX}{connection_id}"

                # Subscribe before reading snapshot to eliminate missed-event races.
                pubsub = redis_client.pubsub()
                await pubsub.subscribe(channel)

                raw_state = await redis_client.get(state_key)
                if raw_state:
                    yield f"data: {raw_state}\n\n"
                    try:
                        parsed = json.loads(raw_state)
                        if parsed.get("stage") in _TERMINAL_STAGES:
                            return
                    except ValueError:
                        pass
                else:
                    yield f"data: {json.dumps(initial_db_state)}\n\n"
                    if initial_db_state.get("stage") in _TERMINAL_STAGES:
                        return

                last_emit = time.monotonic()
                while not await request.is_disconnected():
                    try:
                        message = await asyncio.wait_for(
                            pubsub.get_message(
                                ignore_subscribe_messages=True,
                                timeout=1.0,
                            ),
                            timeout=2.0,
                        )
                    except asyncio.TimeoutError:
                        message = None

                    if message is not None and message.get("type") == "message":
                        data = message.get("data")
                        msg_str = (
                            data.decode("utf-8")
                            if isinstance(data, bytes)
                            else str(data)
                        )
                        yield f"data: {msg_str}\n\n"
                        last_emit = time.monotonic()
                        try:
                            parsed_msg = json.loads(msg_str)
                            if parsed_msg.get("stage") in _TERMINAL_STAGES:
                                return
                        except ValueError:
                            pass
                        continue

                    if time.monotonic() - last_emit >= _SSE_KEEPALIVE_SECONDS:
                        yield ": ping\n\n"
                        last_emit = time.monotonic()
                return

            # 2. Redis unavailable fallback: stream DB-derived state until terminal
            last_payload = initial_db_state
            yield f"data: {json.dumps(last_payload)}\n\n"
            if last_payload.get("stage") in _TERMINAL_STAGES:
                return

            last_emit = time.monotonic()
            while not await request.is_disconnected():
                await asyncio.sleep(1.0)
                async with session_factory() as poll_db:
                    current_payload = await _derive_sync_state_from_db(
                        poll_db, connection_id
                    )
                if (
                    current_payload.get("stage") != last_payload.get("stage")
                    or current_payload.get("transactions_imported")
                    != last_payload.get("transactions_imported")
                ):
                    last_payload = current_payload
                    yield f"data: {json.dumps(current_payload)}\n\n"
                    last_emit = time.monotonic()
                    if current_payload.get("stage") in _TERMINAL_STAGES:
                        return
                elif time.monotonic() - last_emit >= _SSE_KEEPALIVE_SECONDS:
                    yield ": ping\n\n"
                    last_emit = time.monotonic()
        finally:
            if pubsub is not None:
                try:
                    await pubsub.unsubscribe()
                    await pubsub.aclose()
                except Exception:
                    pass
            if redis_client is not None:
                try:
                    await redis_client.aclose()
                except Exception:
                    pass

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
            "Connection": "keep-alive",
        },
    )


@router.delete(
    "/{connection_id}",
    response_model=DisconnectResponse,
    status_code=status.HTTP_200_OK,
)
async def disconnect_institution(
    connection_id: uuid.UUID,
    auth: AuthContext = Depends(get_auth_context),
    db: AsyncSession = Depends(get_db),
) -> DisconnectResponse:
    """Revoke Plaid Item via /item/remove, mark DISCONNECTED, and wipe encrypted token."""
    result = await db.execute(
        select(InstitutionConnection).where(
            InstitutionConnection.id == connection_id,
            InstitutionConnection.household_id == auth.household.id,
        )
    )
    connection = result.scalar_one_or_none()
    if connection is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Institution connection not found",
        )

    plaid_client, _ = await resolve_plaid_client_for_household(db, auth.household.id)
    sync_service = SyncService(
        plaid_client=plaid_client,
        cipher=get_token_cipher(),
    )
    try:
        await sync_service.disconnect_connection(db, connection)
    except PlaidClientError as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Failed to disconnect institution with Plaid: {exc}",
        ) from exc
    finally:
        if hasattr(plaid_client, "aclose"):
            await plaid_client.aclose()

    return DisconnectResponse(
        status=ConnectionStatus.DISCONNECTED.value,
        connection_id=str(connection.id),
    )
