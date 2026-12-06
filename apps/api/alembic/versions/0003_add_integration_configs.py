"""Add household_integration_configs table for encrypted per-household Plaid & Gemini credentials.

Revision ID: 0003_add_integration_configs
Revises: 0002_add_google_oauth_to_users
Create Date: 2026-11-29 17:35:00+00:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0003_add_integration_configs"
down_revision: str | Sequence[str] | None = "0002_add_google_oauth_to_users"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "household_integration_configs",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("household_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("plaid_mode", sa.String(length=16), nullable=True),
        sa.Column("plaid_client_id", sa.String(length=255), nullable=True),
        sa.Column("encrypted_plaid_secret", sa.Text(), nullable=True),
        sa.Column("plaid_secret_dek", sa.Text(), nullable=True),
        sa.Column("plaid_secret_iv", sa.String(length=64), nullable=True),
        sa.Column("plaid_secret_auth_tag", sa.String(length=64), nullable=True),
        sa.Column(
            "plaid_secret_key_version",
            sa.Integer(),
            nullable=False,
            server_default="1",
        ),
        sa.Column("plaid_secret_last4", sa.String(length=8), nullable=True),
        sa.Column("plaid_redirect_uri", sa.String(length=512), nullable=True),
        sa.Column("plaid_webhook_url", sa.String(length=512), nullable=True),
        sa.Column(
            "plaid_country_codes",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=True,
        ),
        sa.Column("encrypted_gemini_api_key", sa.Text(), nullable=True),
        sa.Column("gemini_key_dek", sa.Text(), nullable=True),
        sa.Column("gemini_key_iv", sa.String(length=64), nullable=True),
        sa.Column("gemini_key_auth_tag", sa.String(length=64), nullable=True),
        sa.Column(
            "gemini_key_key_version",
            sa.Integer(),
            nullable=False,
            server_default="1",
        ),
        sa.Column("gemini_key_last4", sa.String(length=8), nullable=True),
        sa.Column("gemini_model", sa.String(length=128), nullable=True),
        sa.Column(
            "onboarding_dismissed",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("false"),
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.ForeignKeyConstraint(
            ["household_id"],
            ["households.id"],
            name="fk_household_integration_configs_household_id_households",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_household_integration_configs"),
        sa.UniqueConstraint(
            "household_id",
            name="uq_household_integration_configs_household_id",
        ),
    )
    op.create_index(
        "ix_household_integration_configs_household_id",
        "household_integration_configs",
        ["household_id"],
        unique=True,
    )


def downgrade() -> None:
    op.drop_index(
        "ix_household_integration_configs_household_id",
        table_name="household_integration_configs",
    )
    op.drop_table("household_integration_configs")
