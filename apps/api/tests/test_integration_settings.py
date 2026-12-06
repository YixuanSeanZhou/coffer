"""Tests for per-household encrypted BYOK integration settings (Plaid & Gemini)."""

from __future__ import annotations

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.models.integration_config import HouseholdIntegrationConfig
from app.services.integration_config_service import (
    resolve_gemini_config_for_household,
    resolve_plaid_client_for_household,
)
from app.services.plaid_client import MockPlaidClient, PlaidHttpClient


@pytest.mark.asyncio
async def test_byok_integration_settings_encrypted_storage_masking_and_resolution(
    api_client: httpx.AsyncClient,
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Users can store encrypted Plaid & Gemini keys in DB via /settings/integrations without leaking secrets."""
    monkeypatch.setattr(settings, "plaid_mode", "mock")
    monkeypatch.setattr(settings, "plaid_client_id", "")
    monkeypatch.setattr(settings, "plaid_secret", "")
    monkeypatch.setattr(settings, "gemini_api_key", "")
    monkeypatch.setattr(settings, "llm_api_key", "")
    monkeypatch.setattr(settings, "enable_google_auth", False)

    reg = await api_client.post(
        "/api/v1/auth/register",
        json={
            "email": "byok-owner@example.com",
            "password": "StrongPassword123!",
            "display_name": "Self Hoster",
            "household_name": "Self Hosted Household",
        },
    )
    assert reg.status_code == 201, reg.text
    household_id = reg.json()["household"]["id"]

    # Initial GET reflects default mock mode and unconfigured Gemini
    init_resp = await api_client.get("/api/v1/settings/integrations")
    assert init_resp.status_code == 200
    init_data = init_resp.json()
    assert init_data["plaid_mode"] == "mock"
    assert init_data["plaid_source"] == "mock"
    assert init_data["gemini_configured"] is False
    assert init_data["google_oauth_enabled"] is False

    # Save Plaid sandbox credentials + Gemini API key in DB
    raw_plaid_secret = "plaid-sandbox-secret-987654"
    raw_gemini_key = "AIzaSyFakeTestGeminiKey9999"
    put_resp = await api_client.put(
        "/api/v1/settings/integrations",
        json={
            "plaid_mode": "sandbox",
            "plaid_client_id": "plaid-client-12345",
            "plaid_secret": raw_plaid_secret,
            "plaid_redirect_uri": "https://example.ngrok-free.dev/oauth-callback",
            "plaid_country_codes": ["US", "CA"],
            "gemini_api_key": raw_gemini_key,
            "gemini_model": "gemini-2.5-flash-lite",
        },
    )
    assert put_resp.status_code == 200, put_resp.text
    saved = put_resp.json()

    # Raw secrets must NEVER appear in API response
    assert raw_plaid_secret not in put_resp.text
    assert raw_gemini_key not in put_resp.text
    assert saved["plaid_mode"] == "sandbox"
    assert saved["plaid_source"] == "database"
    assert saved["plaid_client_id"] == "plaid-client-12345"
    assert saved["has_plaid_secret"] is True
    assert saved["plaid_secret_masked"] == "••••7654"
    assert saved["plaid_configured"] is True
    assert saved["gemini_source"] == "database"
    assert saved["has_gemini_api_key"] is True
    assert saved["gemini_api_key_masked"] == "••••9999"
    assert saved["gemini_configured"] is True
    assert saved["gemini_model"] == "gemini-2.5-flash-lite"

    # Verify DB row stores ciphertext, not plaintext
    import uuid as _uuid

    row = (
        await db_session.execute(
            select(HouseholdIntegrationConfig).where(
                HouseholdIntegrationConfig.household_id == _uuid.UUID(household_id)
            )
        )
    ).scalar_one()
    assert row.encrypted_plaid_secret and raw_plaid_secret not in row.encrypted_plaid_secret
    assert row.encrypted_gemini_api_key and raw_gemini_key not in row.encrypted_gemini_api_key

    # Verify service resolvers decrypt DB-stored credentials for this household
    plaid_client, eff_mode = await resolve_plaid_client_for_household(
        db_session, _uuid.UUID(household_id)
    )
    assert eff_mode == "sandbox"
    assert isinstance(plaid_client, PlaidHttpClient)
    assert plaid_client.client_id == "plaid-client-12345"
    assert plaid_client.secret == raw_plaid_secret
    await plaid_client.aclose()

    g_key, g_model, g_src, _ = await resolve_gemini_config_for_household(
        db_session, _uuid.UUID(household_id)
    )
    assert g_key == raw_gemini_key
    assert g_model == "gemini-2.5-flash-lite"
    assert g_src == "database"

    # Assistant /status endpoint now reports configured=True using DB key
    ast_resp = await api_client.get("/api/v1/assistant/status")
    assert ast_resp.status_code == 200
    assert ast_resp.json()["configured"] is True
    assert ast_resp.json()["model"] == "gemini-2.5-flash-lite"

    # Clear secrets and switch back to mock
    clear_resp = await api_client.put(
        "/api/v1/settings/integrations",
        json={
            "plaid_mode": "mock",
            "clear_plaid_secret": True,
            "clear_gemini_api_key": True,
        },
    )
    assert clear_resp.status_code == 200
    cleared = clear_resp.json()
    assert cleared["has_plaid_secret"] is False
    assert cleared["has_gemini_api_key"] is False
    assert cleared["gemini_configured"] is False

    db_session.expire_all()
    plaid_mock, mock_mode = await resolve_plaid_client_for_household(
        db_session, _uuid.UUID(household_id)
    )
    assert mock_mode == "mock"
    assert isinstance(plaid_mock, MockPlaidClient)

    # Test-plaid endpoint succeeds cleanly in mock mode
    test_resp = await api_client.post("/api/v1/settings/integrations/test-plaid")
    assert test_resp.status_code == 200
    assert test_resp.json()["ok"] is True
    assert test_resp.json()["mode"] == "mock"


@pytest.mark.asyncio
async def test_env_credentials_never_leak_into_new_household_settings_form(
    api_client: httpx.AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Server .env credentials must not be exposed as prefilled form fields to another household."""
    monkeypatch.setattr(settings, "plaid_mode", "production")
    monkeypatch.setattr(settings, "plaid_client_id", "host-env-client-id-secret")
    monkeypatch.setattr(settings, "plaid_secret", "host-env-plaid-secret-xyz")
    monkeypatch.setattr(settings, "plaid_redirect_uri", "https://host-private.ngrok-free.dev/oauth-callback")
    monkeypatch.setattr(settings, "plaid_webhook_url", "https://host-private.ngrok-free.dev/api/v1/webhooks/plaid")
    monkeypatch.setattr(settings, "gemini_api_key", "AIzaSyHostPrivateGeminiKey1234")

    reg = await api_client.post(
        "/api/v1/auth/register",
        json={
            "email": "incognito-new@example.com",
            "password": "StrongPassword123!",
            "display_name": "New Tester",
            "household_name": "New Household",
        },
    )
    assert reg.status_code == 201

    resp = await api_client.get("/api/v1/settings/integrations")
    assert resp.status_code == 200
    body = resp.json()
    assert "host-env-client-id-secret" not in resp.text
    assert "host-private.ngrok-free.dev" not in resp.text
    assert "1234" not in resp.text
    assert body["plaid_source"] == "environment"
    assert body["plaid_client_id"] is None
    assert body["plaid_redirect_uri"] is None
    assert body["plaid_webhook_url"] is None
    assert body["has_plaid_secret"] is False
    assert body["gemini_source"] == "environment"
    assert body["has_gemini_api_key"] is False


@pytest.mark.asyncio
async def test_mock_plaid_institution_id_detection_and_vanguard_investments_exchange(
    api_client: httpx.AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """MockPlaidClient maps Plaid institution IDs (ins_115616 -> vanguard, ins_10 -> amex, ins_127989 -> bofa)
    and exchanging a Vanguard mock public token creates Vanguard investment accounts + syncs holdings."""
    assert MockPlaidClient._detect_profile_key("public-mock-ins_115616-abc") == "vanguard"
    assert MockPlaidClient._detect_profile_key("public-mock-ins_115617-abc") == "vanguard"
    assert MockPlaidClient._detect_profile_key("public-mock-ins_10-abc") == "amex"
    assert MockPlaidClient._detect_profile_key("public-mock-ins_127989-abc") == "bofa"
    assert MockPlaidClient._detect_profile_key("public-mock-ins_56-abc") == "chase"

    # Even if host .env is in production mode, a household explicitly set to Mock Mode
    # must resolve MockPlaidClient cleanly end-to-end.
    monkeypatch.setattr(settings, "plaid_mode", "production")
    monkeypatch.setattr(settings, "plaid_client_id", "host-prod-client")
    monkeypatch.setattr(settings, "plaid_secret", "host-prod-secret")

    reg = await api_client.post(
        "/api/v1/auth/register",
        json={
            "email": "mock-vanguard-qa@example.com",
            "password": "StrongPassword123!",
            "display_name": "Mock Vanguard QA",
            "household_name": "Mock Vanguard Household",
        },
    )
    assert reg.status_code == 201

    put_resp = await api_client.put(
        "/api/v1/settings/integrations",
        json={"plaid_mode": "mock"},
    )
    assert put_resp.status_code == 200

    # Exchange Vanguard mock token with flow_type="investments"
    ex_resp = await api_client.post(
        "/api/v1/institutions/exchange-token",
        json={
            "public_token": "public-mock-ins_115616-999999",
            "institution_id": "ins_115616",
            "institution_name": "Vanguard",
            "flow_type": "investments",
        },
    )
    assert ex_resp.status_code == 201, ex_resp.text
    ex_data = ex_resp.json()
    assert ex_data["connection"]["institution_name"] == "Vanguard"
    assert ex_data["connection"]["account_count"] == 3

    acc_resp = await api_client.get("/api/v1/accounts")
    assert acc_resp.status_code == 200, acc_resp.text
    accounts = acc_resp.json()["accounts"]
    account_names = {a["name"] for a in accounts}
    assert "Vanguard Individual Brokerage" in account_names
    assert "Vanguard Roth IRA" in account_names
    assert "Vanguard 401(k) Plan" in account_names
    assert all(a["type"] == "INVESTMENT" for a in accounts)

    # Initial investments sync runs inline when Redis isn't available -> portfolio populated
    port_resp = await api_client.get("/api/v1/investments/portfolio")
    assert port_resp.status_code == 200, port_resp.text
    port = port_resp.json()
    assert float(port["total_market_value"]) > 0
    assert len(port["holdings"]) > 0
    assert any(a["asset_class"] == "RETIREMENT" for a in port["by_asset_class"])


