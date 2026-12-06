"""Encrypted per-household integration config service (BYOK Plaid & Gemini with .env fallback)."""

from __future__ import annotations

import logging
import uuid
from typing import Literal

import httpx
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.cipher import EncryptedPayload, TokenCipher, get_token_cipher
from app.core.config import settings
from app.models.account import Account
from app.models.base import utcnow
from app.models.integration_config import HouseholdIntegrationConfig
from app.models.transaction import Transaction
from app.schemas.settings import (
    IntegrationSettingsOut,
    IntegrationSettingsUpdate,
    IntegrationTestResult,
)
from app.services.plaid_client import (
    BasePlaidClient,
    MockPlaidClient,
    PlaidClientError,
    PlaidHttpClient,
    get_plaid_client,
)

logger = logging.getLogger(__name__)

_VALID_PLAID_MODES = frozenset({"mock", "sandbox", "production"})


def _mask_secret(raw: str | None, stored_last4: str | None = None) -> str | None:
    if stored_last4:
        return f"••••{stored_last4}"
    cleaned = (raw or "").strip()
    if not cleaned:
        return None
    tail = cleaned[-4:] if len(cleaned) >= 4 else cleaned
    return f"••••{tail}"


def _clean_optional_str(value: str | None) -> str | None:
    if value is None:
        return None
    cleaned = value.strip()
    return cleaned or None


def _normalize_country_codes(codes: list[str] | None) -> list[str]:
    if not codes:
        return list(settings.plaid_country_codes)
    cleaned: list[str] = []
    for raw in codes:
        c = str(raw).strip().upper()
        if len(c) == 2 and c.isalpha() and c not in cleaned:
            cleaned.append(c)
    return cleaned or ["US", "CA"]


async def get_household_config_row(
    db: AsyncSession,
    household_id: uuid.UUID,
) -> HouseholdIntegrationConfig | None:
    res = await db.execute(
        select(HouseholdIntegrationConfig).where(
            HouseholdIntegrationConfig.household_id == household_id
        )
    )
    return res.scalar_one_or_none()


def _decrypt_plaid_secret(
    row: HouseholdIntegrationConfig,
    cipher: TokenCipher,
) -> str:
    if not row.encrypted_plaid_secret or not row.plaid_secret_iv or not row.plaid_secret_auth_tag:
        return ""
    payload = EncryptedPayload(
        ciphertext=row.encrypted_plaid_secret,
        encrypted_dek=row.plaid_secret_dek,
        iv=row.plaid_secret_iv,
        auth_tag=row.plaid_secret_auth_tag,
        key_version=row.plaid_secret_key_version,
    )
    return cipher.decrypt(payload, aad=f"plaid_secret:{row.household_id}")


def _decrypt_gemini_key(
    row: HouseholdIntegrationConfig,
    cipher: TokenCipher,
) -> str:
    if not row.encrypted_gemini_api_key or not row.gemini_key_iv or not row.gemini_key_auth_tag:
        return ""
    payload = EncryptedPayload(
        ciphertext=row.encrypted_gemini_api_key,
        encrypted_dek=row.gemini_key_dek,
        iv=row.gemini_key_iv,
        auth_tag=row.gemini_key_auth_tag,
        key_version=row.gemini_key_key_version,
    )
    return cipher.decrypt(payload, aad=f"gemini_api_key:{row.household_id}")


async def resolve_plaid_config_for_household(
    db: AsyncSession,
    household_id: uuid.UUID | None,
    *,
    cipher: TokenCipher | None = None,
) -> dict[str, object]:
    """Resolve effective Plaid settings for a household (DB BYOK overrides .env fallback)."""
    row = (
        await get_household_config_row(db, household_id)
        if household_id is not None
        else None
    )
    active_cipher = cipher or get_token_cipher()

    db_secret = ""
    if row is not None and row.encrypted_plaid_secret:
        try:
            db_secret = _decrypt_plaid_secret(row, active_cipher)
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "Failed to decrypt stored Plaid secret for household=%s: %s",
                household_id,
                exc,
            )

    db_mode = row.plaid_mode if (row and row.plaid_mode in _VALID_PLAID_MODES) else None
    db_client_id = _clean_optional_str(row.plaid_client_id) if row else None
    db_redirect_uri = _clean_optional_str(row.plaid_redirect_uri) if row else None
    db_webhook_url = _clean_optional_str(row.plaid_webhook_url) if row else None
    db_countries = (
        _normalize_country_codes(row.plaid_country_codes)
        if (row and row.plaid_country_codes)
        else None
    )

    # Effective mode: DB explicit mode > env plaid_mode
    effective_mode: Literal["mock", "sandbox", "production"] = (
        db_mode or settings.plaid_mode
    )  # type: ignore[assignment]
    effective_client_id = db_client_id or settings.plaid_client_id.strip()
    effective_secret = db_secret or settings.plaid_secret.strip()
    effective_redirect_uri = (
        db_redirect_uri
        if db_redirect_uri is not None
        else settings.plaid_redirect_uri.strip()
    )
    effective_webhook_url = (
        db_webhook_url
        if db_webhook_url is not None
        else settings.plaid_webhook_url.strip()
    )
    effective_countries = db_countries or list(settings.plaid_country_codes)

    if effective_mode == "mock":
        source: Literal["database", "environment", "mock"] = (
            "database" if db_mode == "mock" else "mock"
        )
    elif db_client_id or db_secret or db_mode:
        source = "database"
    else:
        source = "environment"

    return {
        "mode": effective_mode,
        "source": source,
        "client_id": effective_client_id,
        "secret": effective_secret,
        "redirect_uri": effective_redirect_uri,
        "webhook_url": effective_webhook_url,
        "country_codes": effective_countries,
        "db_row": row,
        "has_db_secret": bool(db_secret),
    }


async def resolve_plaid_client_for_household(
    db: AsyncSession,
    household_id: uuid.UUID | None,
    *,
    cipher: TokenCipher | None = None,
) -> tuple[BasePlaidClient, str]:
    """Return `(BasePlaidClient, effective_mode)` using household DB credentials with `.env` fallback."""
    if household_id is None:
        return get_plaid_client(), settings.plaid_mode

    resolved = await resolve_plaid_config_for_household(db, household_id, cipher=cipher)
    mode = str(resolved["mode"])
    if mode == "mock":
        return MockPlaidClient(), "mock"

    # If no DB override exists at all, delegate to get_plaid_client() so unit tests monkeypatching
    # `get_plaid_client` continue working seamlessly.
    if resolved["source"] == "environment":
        return get_plaid_client(), settings.plaid_mode

    return (
        PlaidHttpClient(
            mode=mode,  # type: ignore[arg-type]
            client_id=str(resolved["client_id"]),
            secret=str(resolved["secret"]),
            webhook_url=str(resolved["webhook_url"]),
            redirect_uri=str(resolved["redirect_uri"]),
            country_codes=list(resolved["country_codes"]),  # type: ignore[arg-type]
            transactions_days_requested=settings.plaid_transactions_days_requested,
        ),
        mode,
    )


async def resolve_gemini_config_for_household(
    db: AsyncSession,
    household_id: uuid.UUID | None,
    *,
    cipher: TokenCipher | None = None,
) -> tuple[str, str, Literal["database", "environment", "none"], str | None]:
    """Return `(api_key, model, source, masked_last4)` for the household with `.env` fallback."""
    row = (
        await get_household_config_row(db, household_id)
        if household_id is not None
        else None
    )
    active_cipher = cipher or get_token_cipher()

    db_key = ""
    if row is not None and row.encrypted_gemini_api_key:
        try:
            db_key = _decrypt_gemini_key(row, active_cipher)
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "Failed to decrypt stored Gemini key for household=%s: %s",
                household_id,
                exc,
            )

    db_model = _clean_optional_str(row.gemini_model) if row else None
    effective_model = db_model or settings.gemini_model.strip() or "gemini-3.5-flash-lite"

    if db_key:
        return db_key, effective_model, "database", _mask_secret(db_key, row.gemini_key_last4 if row else None)

    env_key = settings.effective_gemini_api_key
    if env_key:
        return env_key, effective_model, "environment", _mask_secret(env_key)

    return "", effective_model, "none", None


async def get_integration_settings_view(
    db: AsyncSession,
    household_id: uuid.UUID,
) -> IntegrationSettingsOut:
    """Build sanitized IntegrationSettingsOut for the Setup & Keys UI."""
    plaid = await resolve_plaid_config_for_household(db, household_id)
    row: HouseholdIntegrationConfig | None = plaid["db_row"]  # type: ignore[assignment]
    gemini_key, gemini_model, gemini_source, gemini_masked = (
        await resolve_gemini_config_for_household(db, household_id)
    )

    acc_count = int(
        (
            await db.execute(
                select(func.count(Account.id)).where(
                    Account.household_id == household_id,
                    Account.is_hidden.is_(False),
                )
            )
        ).scalar_one()
        or 0
    )
    tx_count = int(
        (
            await db.execute(
                select(func.count(Transaction.id))
                .join(Account, Transaction.account_id == Account.id)
                .where(
                    Account.household_id == household_id,
                    Transaction.deleted_at.is_(None),
                )
            )
        ).scalar_one()
        or 0
    )

    plaid_mode = str(plaid["mode"])
    plaid_source = str(plaid["source"])
    # Never leak host server `.env` credentials or personal tunnel URLs into a household's
    # form fields; only return values explicitly stored in THIS household's DB config row.
    db_client_id = _clean_optional_str(row.plaid_client_id) if row else None
    db_redirect_uri = _clean_optional_str(row.plaid_redirect_uri) if row else None
    db_webhook_url = _clean_optional_str(row.plaid_webhook_url) if row else None
    has_db_plaid_secret = bool(plaid["has_db_secret"])

    plaid_secret = str(plaid["secret"])
    plaid_secret_masked = (
        _mask_secret(plaid_secret, row.plaid_secret_last4 if row else None)
        if has_db_plaid_secret
        else None
    )
    plaid_configured = (
        plaid_mode == "mock"
        or bool(str(plaid["client_id"]) and plaid_secret)
    )

    google_enabled = bool(
        settings.enable_google_auth
        and settings.google_client_id.strip()
        and settings.google_client_secret.strip()
    )

    return IntegrationSettingsOut(
        plaid_mode=plaid_mode,  # type: ignore[arg-type]
        plaid_source=plaid_source,  # type: ignore[arg-type]
        plaid_client_id=db_client_id,
        has_plaid_secret=has_db_plaid_secret,
        plaid_secret_masked=plaid_secret_masked,
        plaid_redirect_uri=db_redirect_uri,
        plaid_webhook_url=db_webhook_url,
        plaid_country_codes=list(plaid["country_codes"]),  # type: ignore[arg-type]
        plaid_configured=plaid_configured,
        gemini_source=gemini_source,
        has_gemini_api_key=(gemini_source == "database"),
        gemini_api_key_masked=gemini_masked if gemini_source == "database" else None,
        gemini_model=gemini_model,
        gemini_configured=bool(gemini_key),
        google_oauth_enabled=google_enabled,
        onboarding_dismissed=bool(row.onboarding_dismissed) if row else False,
        connected_accounts_count=acc_count,
        transactions_count=tx_count,
        updated_at=row.updated_at if row else None,
    )


async def update_integration_settings(
    db: AsyncSession,
    household_id: uuid.UUID,
    payload: IntegrationSettingsUpdate,
    *,
    cipher: TokenCipher | None = None,
) -> IntegrationSettingsOut:
    """Persist encrypted per-household Plaid & Gemini credentials in PostgreSQL."""
    active_cipher = cipher or get_token_cipher()
    row = await get_household_config_row(db, household_id)
    now = utcnow()
    if row is None:
        row = HouseholdIntegrationConfig(
            id=uuid.uuid4(),
            household_id=household_id,
            created_at=now,
            updated_at=now,
        )
        db.add(row)

    fields_set = payload.model_fields_set

    if "plaid_mode" in fields_set:
        row.plaid_mode = payload.plaid_mode

    if "plaid_client_id" in fields_set:
        row.plaid_client_id = _clean_optional_str(payload.plaid_client_id)

    if payload.clear_plaid_secret:
        row.encrypted_plaid_secret = None
        row.plaid_secret_dek = None
        row.plaid_secret_iv = None
        row.plaid_secret_auth_tag = None
        row.plaid_secret_last4 = None
    elif "plaid_secret" in fields_set and payload.plaid_secret and payload.plaid_secret.strip():
        raw_secret = payload.plaid_secret.strip()
        enc = active_cipher.encrypt(raw_secret, aad=f"plaid_secret:{household_id}")
        row.encrypted_plaid_secret = enc.ciphertext
        row.plaid_secret_dek = enc.encrypted_dek
        row.plaid_secret_iv = enc.iv
        row.plaid_secret_auth_tag = enc.auth_tag
        row.plaid_secret_key_version = enc.key_version
        row.plaid_secret_last4 = raw_secret[-4:] if len(raw_secret) >= 4 else raw_secret

    if "plaid_redirect_uri" in fields_set:
        row.plaid_redirect_uri = _clean_optional_str(payload.plaid_redirect_uri)

    if "plaid_webhook_url" in fields_set:
        row.plaid_webhook_url = _clean_optional_str(payload.plaid_webhook_url)

    if "plaid_country_codes" in fields_set:
        row.plaid_country_codes = (
            _normalize_country_codes(payload.plaid_country_codes)
            if payload.plaid_country_codes
            else None
        )

    if payload.clear_gemini_api_key:
        row.encrypted_gemini_api_key = None
        row.gemini_key_dek = None
        row.gemini_key_iv = None
        row.gemini_key_auth_tag = None
        row.gemini_key_last4 = None
    elif (
        "gemini_api_key" in fields_set
        and payload.gemini_api_key
        and payload.gemini_api_key.strip()
    ):
        raw_key = payload.gemini_api_key.strip()
        enc = active_cipher.encrypt(raw_key, aad=f"gemini_api_key:{household_id}")
        row.encrypted_gemini_api_key = enc.ciphertext
        row.gemini_key_dek = enc.encrypted_dek
        row.gemini_key_iv = enc.iv
        row.gemini_key_auth_tag = enc.auth_tag
        row.gemini_key_key_version = enc.key_version
        row.gemini_key_last4 = raw_key[-4:] if len(raw_key) >= 4 else raw_key

    if "gemini_model" in fields_set:
        row.gemini_model = _clean_optional_str(payload.gemini_model)

    if "onboarding_dismissed" in fields_set and payload.onboarding_dismissed is not None:
        row.onboarding_dismissed = payload.onboarding_dismissed

    row.updated_at = now
    await db.commit()
    return await get_integration_settings_view(db, household_id)


async def test_plaid_credentials(
    db: AsyncSession,
    household_id: uuid.UUID,
    user_id: uuid.UUID,
) -> IntegrationTestResult:
    """Validate the household's active Plaid credentials by requesting a Link token."""
    client, mode = await resolve_plaid_client_for_household(db, household_id)
    if mode == "mock":
        return IntegrationTestResult(
            ok=True,
            provider="plaid",
            mode="mock",
            message="Mock mode is active — built-in synthetic bank & brokerage data is ready ($0, no Plaid keys needed).",
        )
    try:
        resp = await client.create_link_token(user_id=str(user_id), flow_type="banking")
        if resp.get("link_token"):
            return IntegrationTestResult(
                ok=True,
                provider="plaid",
                mode=mode,
                message=f"Connected to Plaid ({mode})! Link token generated successfully.",
            )
        return IntegrationTestResult(
            ok=False,
            provider="plaid",
            mode=mode,
            message="Plaid responded without a link_token. Double-check your Client ID and Secret.",
        )
    except PlaidClientError as exc:
        return IntegrationTestResult(
            ok=False,
            provider="plaid",
            mode=mode,
            message=f"Plaid rejected credentials ({exc.error_code or 'ERROR'}): {exc}",
        )
    except Exception as exc:  # noqa: BLE001
        return IntegrationTestResult(
            ok=False,
            provider="plaid",
            mode=mode,
            message=f"Unable to reach Plaid ({mode}): {exc}",
        )
    finally:
        if hasattr(client, "aclose"):
            await client.aclose()


async def test_gemini_credentials(
    db: AsyncSession,
    household_id: uuid.UUID,
) -> IntegrationTestResult:
    """Validate the household's active Gemini API key via Google's lightweight models endpoint."""
    api_key, model, source, _ = await resolve_gemini_config_for_household(db, household_id)
    if not api_key:
        return IntegrationTestResult(
            ok=False,
            provider="gemini",
            mode=source,
            message="No Gemini API key configured yet. Paste a free key from Google AI Studio and save first.",
        )
    url = "https://generativelanguage.googleapis.com/v1beta/models"
    try:
        async with httpx.AsyncClient(timeout=15.0) as client:
            resp = await client.get(url, params={"key": api_key, "pageSize": 5})
        if resp.status_code == 200:
            return IntegrationTestResult(
                ok=True,
                provider="gemini",
                mode=model,
                message=f"Gemini API key verified! AI Companion is ready using {model}.",
            )
        try:
            err_msg = resp.json().get("error", {}).get("message") or resp.text[:200]
        except Exception:  # noqa: BLE001
            err_msg = resp.text[:200]
        return IntegrationTestResult(
            ok=False,
            provider="gemini",
            mode=model,
            message=f"Gemini rejected the API key (HTTP {resp.status_code}): {err_msg}",
        )
    except Exception as exc:  # noqa: BLE001
        return IntegrationTestResult(
            ok=False,
            provider="gemini",
            mode=model,
            message=f"Could not reach Gemini API: {exc}",
        )
