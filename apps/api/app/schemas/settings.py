"""Pydantic schemas for per-household integration settings (/api/v1/settings/integrations)."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field


class IntegrationSettingsOut(BaseModel):
    """Sanitized view of a household's active Plaid & Gemini configuration (never exposes raw secrets)."""

    # Effective Plaid config
    plaid_mode: Literal["mock", "sandbox", "production"]
    plaid_source: Literal["database", "environment", "mock"]
    plaid_client_id: str | None = None
    has_plaid_secret: bool = False
    plaid_secret_masked: str | None = None
    plaid_redirect_uri: str | None = None
    plaid_webhook_url: str | None = None
    plaid_country_codes: list[str] = Field(default_factory=lambda: ["US", "CA"])
    plaid_configured: bool = False

    # Effective Gemini AI config
    gemini_source: Literal["database", "environment", "none"]
    has_gemini_api_key: bool = False
    gemini_api_key_masked: str | None = None
    gemini_model: str = "gemini-3.5-flash-lite"
    gemini_configured: bool = False

    # Server feature flags & workspace progress
    google_oauth_enabled: bool = False
    onboarding_dismissed: bool = False
    connected_accounts_count: int = 0
    transactions_count: int = 0
    updated_at: datetime | None = None


class IntegrationSettingsUpdate(BaseModel):
    """Partial update payload for household-scoped encrypted Plaid & Gemini settings.

    Omitting `plaid_secret` or `gemini_api_key` (or sending None/empty) preserves any
    existing stored secret. Set `clear_plaid_secret=True` or `clear_gemini_api_key=True`
    to explicitly remove a stored secret from the database.
    """

    plaid_mode: Literal["mock", "sandbox", "production"] | None = None
    plaid_client_id: str | None = Field(default=None, max_length=255)
    plaid_secret: str | None = Field(default=None, max_length=512)
    clear_plaid_secret: bool = False
    plaid_redirect_uri: str | None = Field(default=None, max_length=512)
    plaid_webhook_url: str | None = Field(default=None, max_length=512)
    plaid_country_codes: list[str] | None = None

    gemini_api_key: str | None = Field(default=None, max_length=512)
    clear_gemini_api_key: bool = False
    gemini_model: str | None = Field(default=None, max_length=128)

    onboarding_dismissed: bool | None = None


class IntegrationTestResult(BaseModel):
    """Result of live-testing a household's Plaid or Gemini credentials."""

    ok: bool
    provider: Literal["plaid", "gemini"]
    mode: str | None = None
    message: str
