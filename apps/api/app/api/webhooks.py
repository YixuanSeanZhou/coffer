"""Cryptographically verified Plaid webhook receiver (/api/v1/webhooks/plaid)."""

from __future__ import annotations

import json
import logging
import uuid
from datetime import datetime
from typing import Any

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.api.institutions import (
    _run_inline_sync_task,
    _session_factory_for_bind,
    _try_get_redis,
)
from app.core.cipher import get_token_cipher
from app.core.database import get_db
from app.models.base import utcnow
from app.models.enums import ConnectionStatus, SyncJobType
from app.models.institution import InstitutionConnection
from app.services.integration_config_service import resolve_plaid_client_for_household
from app.services.investment_sync_service import InvestmentSyncService
from app.services.plaid_client import get_plaid_client
from app.services.webhook_verifier import WebhookVerificationError, verify_plaid_webhook
from app.workers.arq_worker import enqueue_investments_sync_job, enqueue_sync_job

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/webhooks", tags=["webhooks"])


async def _run_inline_investments_sync_task(
    session_factory: async_sessionmaker[AsyncSession],
    connection_id: uuid.UUID,
    backfill_days: int,
) -> None:
    """Fallback BackgroundTask for investment webhooks when Redis/ARQ is unavailable."""
    try:
        async with session_factory() as bg_db:
            conn = await bg_db.get(InstitutionConnection, connection_id)
            plaid_client, _ = await resolve_plaid_client_for_household(
                bg_db,
                conn.household_id if conn is not None else None,
            )
            try:
                inv_service = InvestmentSyncService(
                    plaid_client=plaid_client,
                    cipher=get_token_cipher(),
                )
                await inv_service.sync_connection_investments(
                    db=bg_db,
                    connection_id=connection_id,
                    backfill_days=backfill_days,
                )
            finally:
                if hasattr(plaid_client, "aclose"):
                    await plaid_client.aclose()
    except Exception:
        logger.exception(
            "Inline background investments sync failed for connection=%s",
            connection_id,
        )


def _parse_iso_datetime(value: Any) -> datetime | None:
    if not value or not isinstance(value, str):
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


@router.post("/plaid", status_code=status.HTTP_200_OK)
async def receive_plaid_webhook(
    request: Request,
    background_tasks: BackgroundTasks,
    db: AsyncSession = Depends(get_db),
) -> dict[str, bool]:
    """Verify Plaid ES256 JWT + raw-body SHA-256 and handle Transactions/Item webhooks."""
    raw_body = await request.body()
    verification_header = request.headers.get("Plaid-Verification")

    # Peek at item_id before signature verification ONLY to resolve per-household Plaid JWK credentials;
    # full signature & SHA-256 verification still gates every downstream action.
    peek_household_id: uuid.UUID | None = None
    try:
        peek_payload = json.loads(raw_body.decode("utf-8"))
        peek_item_id = peek_payload.get("item_id") if isinstance(peek_payload, dict) else None
        if peek_item_id:
            peek_res = await db.execute(
                select(InstitutionConnection.household_id).where(
                    InstitutionConnection.external_item_id == str(peek_item_id)
                )
            )
            peek_household_id = peek_res.scalar_one_or_none()
    except Exception:  # noqa: BLE001
        peek_household_id = None

    redis_client = await _try_get_redis()
    plaid_client, _ = await resolve_plaid_client_for_household(db, peek_household_id)
    try:
        await verify_plaid_webhook(
            raw_body=raw_body,
            plaid_verification_header=verification_header,
            plaid_client=plaid_client,
            redis_client=redis_client,
        )
    except WebhookVerificationError as exc:
        logger.warning("Rejected unverified Plaid webhook: %s", exc)
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=f"Plaid webhook verification failed: {exc}",
        ) from exc
    finally:
        if hasattr(plaid_client, "aclose"):
            await plaid_client.aclose()
        if redis_client is not None:
            try:
                await redis_client.aclose()
            except Exception:
                pass

    try:
        payload: dict[str, Any] = json.loads(raw_body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Malformed JSON webhook payload",
        ) from exc

    webhook_type = str(payload.get("webhook_type") or "").upper()
    webhook_code = str(payload.get("webhook_code") or "").upper()
    item_id = payload.get("item_id")

    if not item_id:
        return {"received": True}

    result = await db.execute(
        select(InstitutionConnection).where(
            InstitutionConnection.external_item_id == str(item_id)
        )
    )
    connection = result.scalar_one_or_none()
    if connection is None:
        logger.info(
            "Ignoring Plaid webhook %s:%s for unknown item_id=%s",
            webhook_type,
            webhook_code,
            item_id,
        )
        return {"received": True}

    if webhook_type == "TRANSACTIONS" and webhook_code in {
        "SYNC_UPDATES_AVAILABLE",
        "INITIAL_UPDATE",
        "HISTORICAL_UPDATE",
        "DEFAULT_UPDATE",
    }:
        if (
            payload.get("initial_update_complete") is True
            or webhook_code == "INITIAL_UPDATE"
        ):
            connection.initial_update_complete = True
        if (
            payload.get("historical_update_complete") is True
            or webhook_code == "HISTORICAL_UPDATE"
        ):
            connection.historical_update_complete = True
        connection.updated_at = utcnow()
        await db.commit()

        if connection.status != ConnectionStatus.DISCONNECTED.value:
            enqueued = await enqueue_sync_job(
                connection.id,
                job_type=SyncJobType.DELTA_SYNC.value,
            )
            if not enqueued:
                session_factory = _session_factory_for_bind(db.bind)
                background_tasks.add_task(
                    _run_inline_sync_task,
                    session_factory,
                    connection.id,
                    SyncJobType.DELTA_SYNC.value,
                    None,
                )

    elif (
        (webhook_type == "HOLDINGS" and webhook_code == "DEFAULT_UPDATE")
        or (
            webhook_type == "INVESTMENTS_TRANSACTIONS"
            and webhook_code in {"DEFAULT_UPDATE", "HISTORICAL_UPDATE"}
        )
    ):
        backfill_days = 730 if webhook_code == "HISTORICAL_UPDATE" else 30
        if connection.status != ConnectionStatus.DISCONNECTED.value:
            enqueued = await enqueue_investments_sync_job(
                connection.id,
                backfill_days=backfill_days,
            )
            if not enqueued:
                session_factory = _session_factory_for_bind(db.bind)
                background_tasks.add_task(
                    _run_inline_investments_sync_task,
                    session_factory,
                    connection.id,
                    backfill_days,
                )

    elif webhook_type == "ITEM":
        if webhook_code == "ERROR":
            err_obj = payload.get("error") or {}
            err_code = err_obj.get("error_code")
            err_msg = err_obj.get("display_message") or err_obj.get("error_message")
            if err_code == "ITEM_LOGIN_REQUIRED":
                connection.status = ConnectionStatus.REQUIRES_REAUTH.value
            else:
                connection.status = ConnectionStatus.ERROR.value
            connection.error_code = err_code
            connection.error_message = err_msg
            connection.updated_at = utcnow()
            await db.commit()
        elif webhook_code == "PENDING_EXPIRATION":
            connection.status = ConnectionStatus.REQUIRES_REAUTH.value
            connection.error_code = "PENDING_EXPIRATION"
            connection.error_message = (
                "Bank consent is expiring soon; please re-authenticate."
            )
            exp_dt = _parse_iso_datetime(payload.get("consent_expiration_time"))
            if exp_dt is not None:
                connection.consent_expiration_time = exp_dt
            connection.updated_at = utcnow()
            await db.commit()
        elif webhook_code == "USER_PERMISSION_REVOKED":
            connection.status = ConnectionStatus.REQUIRES_REAUTH.value
            connection.error_code = "USER_PERMISSION_REVOKED"
            connection.error_message = "User revoked bank access permissions."
            connection.updated_at = utcnow()
            await db.commit()

    return {"received": True}
