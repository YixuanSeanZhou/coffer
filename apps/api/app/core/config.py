"""Application configuration powered by Pydantic Settings."""

from __future__ import annotations

from functools import lru_cache
from typing import Literal

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Runtime settings loaded from environment variables and `.env`."""

    model_config = SettingsConfigDict(
        env_file=(".env", "../../.env"),
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    # Application
    app_name: str = "Coffer API"
    app_env: str = "development"
    api_v1_prefix: str = "/api/v1"
    sql_echo: bool = False
    cors_origins: list[str] = ["http://localhost:3000", "http://127.0.0.1:3000"]

    # Storage & Queue
    database_url: str = (
        "postgresql+asyncpg://ledger:ledger_dev_password@localhost:5432/personal_ledger"
    )
    redis_url: str = "redis://localhost:6379/0"

    # Auth & Sessions
    session_secret: str = (
        "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef"
    )
    session_cookie_name: str = "ledger_session"
    session_expire_hours: int = 168  # 7 days
    cookie_secure: bool = False

    # Google OAuth 2.0 Sign-In (hidden by default for self-hosted setups; set ENABLE_GOOGLE_AUTH=true + client keys to activate)
    enable_google_auth: bool = False
    google_client_id: str = ""
    google_client_secret: str = ""
    google_redirect_uri: str = ""

    # Token Encryption
    token_encryption_key: str = (
        "4e6f74466f7250726f645f506572736f6e616c4c65646765725f333242797465"
    )
    token_cipher_backend: Literal["local", "aws_kms"] = "local"
    aws_kms_key_id: str = ""

    # Plaid Integration
    plaid_mode: Literal["mock", "sandbox", "production"] = "mock"
    plaid_client_id: str = ""
    plaid_secret: str = ""
    plaid_webhook_url: str = ""
    plaid_redirect_uri: str = ""
    plaid_country_codes: list[str] = ["US", "CA"]
    plaid_transactions_days_requested: int = 730

    # Optional Tier-2 LLM Categorizer & Coffer AI Companion
    llm_provider: Literal["none", "openai", "gemini"] = "none"
    llm_api_key: str = ""
    gemini_api_key: str = ""
    gemini_model: str = "gemini-3.5-flash-lite"

    @property
    def effective_gemini_api_key(self) -> str:
        """Return active Gemini API key from GEMINI_API_KEY or fallback LLM_API_KEY."""
        return self.gemini_api_key.strip() or (
            self.llm_api_key.strip() if self.llm_provider == "gemini" else ""
        )


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return cached Settings instance."""
    return Settings()


settings = get_settings()
