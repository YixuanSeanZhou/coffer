"""Per-household encrypted integration configuration (Plaid & Gemini API credentials)."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import Boolean, DateTime, ForeignKey, Integer, String, Text, func
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import GUID, Base, JSONBVariant, utcnow


class HouseholdIntegrationConfig(Base):
    """Stores optional per-household BYOK (Bring-Your-Own-Key) credentials encrypted at rest.

    Each household can enter their own Plaid and Google Gemini credentials via the Setup UI
    instead of editing `.env` files. Secrets (`plaid_secret`, `gemini_api_key`) are encrypted
    using the application's AES-256-GCM envelope `TokenCipher` with household-scoped AAD.
    Fields left NULL cleanly fall back to server environment variables.
    """

    __tablename__ = "household_integration_configs"

    id: Mapped[uuid.UUID] = mapped_column(
        GUID,
        primary_key=True,
        default=uuid.uuid4,
    )
    household_id: Mapped[uuid.UUID] = mapped_column(
        GUID,
        ForeignKey("households.id", ondelete="CASCADE"),
        nullable=False,
        unique=True,
        index=True,
    )

    # Plaid configuration (non-secret metadata + AES-256-GCM encrypted secret)
    plaid_mode: Mapped[str | None] = mapped_column(String(16), nullable=True)
    plaid_client_id: Mapped[str | None] = mapped_column(String(255), nullable=True)
    encrypted_plaid_secret: Mapped[str | None] = mapped_column(Text, nullable=True)
    plaid_secret_dek: Mapped[str | None] = mapped_column(Text, nullable=True)
    plaid_secret_iv: Mapped[str | None] = mapped_column(String(64), nullable=True)
    plaid_secret_auth_tag: Mapped[str | None] = mapped_column(String(64), nullable=True)
    plaid_secret_key_version: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=1,
        server_default="1",
    )
    plaid_secret_last4: Mapped[str | None] = mapped_column(String(8), nullable=True)
    plaid_redirect_uri: Mapped[str | None] = mapped_column(String(512), nullable=True)
    plaid_webhook_url: Mapped[str | None] = mapped_column(String(512), nullable=True)
    plaid_country_codes: Mapped[list[str] | None] = mapped_column(
        JSONBVariant,
        nullable=True,
    )

    # Google Gemini AI Companion configuration (AES-256-GCM encrypted API key)
    encrypted_gemini_api_key: Mapped[str | None] = mapped_column(Text, nullable=True)
    gemini_key_dek: Mapped[str | None] = mapped_column(Text, nullable=True)
    gemini_key_iv: Mapped[str | None] = mapped_column(String(64), nullable=True)
    gemini_key_auth_tag: Mapped[str | None] = mapped_column(String(64), nullable=True)
    gemini_key_key_version: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=1,
        server_default="1",
    )
    gemini_key_last4: Mapped[str | None] = mapped_column(String(8), nullable=True)
    gemini_model: Mapped[str | None] = mapped_column(String(128), nullable=True)

    onboarding_dismissed: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        server_default="false",
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=utcnow,
        server_default=func.now(),
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=utcnow,
        onupdate=utcnow,
        server_default=func.now(),
    )
