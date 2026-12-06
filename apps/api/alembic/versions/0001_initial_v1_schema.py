"""Initial v1 Personal Ledger schema (all 13 tables, constraints, and indexes).

Revision ID: 0001_initial_v1_schema
Revises:
Create Date: 2026-11-21 00:00:00+00:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = "0001_initial_v1_schema"
down_revision: str | Sequence[str] | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

GUID = sa.Uuid(as_uuid=True)
JSONB_VARIANT = postgresql.JSONB().with_variant(sa.JSON(), "sqlite")


def upgrade() -> None:
    # 1. households
    op.create_table(
        "households",
        sa.Column("id", GUID, nullable=False),
        sa.Column("name", sa.String(length=255), nullable=False),
        sa.Column(
            "base_currency",
            sa.String(length=3),
            server_default="USD",
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id", name="pk_households"),
    )

    # 2. users
    op.create_table(
        "users",
        sa.Column("id", GUID, nullable=False),
        sa.Column("email", sa.String(length=320), nullable=False),
        sa.Column("password_hash", sa.String(length=255), nullable=False),
        sa.Column("display_name", sa.String(length=255), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id", name="pk_users"),
    )
    op.create_index("ix_users_email", "users", ["email"], unique=True)

    # 3. household_members
    op.create_table(
        "household_members",
        sa.Column("household_id", GUID, nullable=False),
        sa.Column("user_id", GUID, nullable=False),
        sa.Column(
            "role",
            sa.String(length=32),
            server_default="OWNER",
            nullable=False,
        ),
        sa.Column(
            "joined_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["household_id"],
            ["households.id"],
            name="fk_household_members_household_id_households",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name="fk_household_members_user_id_users",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("household_id", "user_id", name="pk_household_members"),
    )

    # 4. institution_connections
    op.create_table(
        "institution_connections",
        sa.Column("id", GUID, nullable=False),
        sa.Column("household_id", GUID, nullable=False),
        sa.Column("created_by_user_id", GUID, nullable=True),
        sa.Column("external_item_id", sa.String(length=255), nullable=False),
        sa.Column("institution_id", sa.String(length=255), nullable=True),
        sa.Column("institution_name", sa.String(length=255), nullable=False),
        sa.Column(
            "products_enabled",
            JSONB_VARIANT,
            server_default="[]",
            nullable=False,
        ),
        sa.Column("encrypted_access_token", sa.Text(), nullable=True),
        sa.Column("encrypted_dek", sa.Text(), nullable=True),
        sa.Column("iv", sa.String(length=64), nullable=True),
        sa.Column("auth_tag", sa.String(length=64), nullable=True),
        sa.Column(
            "key_version",
            sa.Integer(),
            server_default="1",
            nullable=False,
        ),
        sa.Column(
            "status",
            sa.String(length=32),
            server_default="PENDING_INITIAL_SYNC",
            nullable=False,
        ),
        sa.Column("sync_cursor", sa.Text(), nullable=True),
        sa.Column(
            "initial_update_complete",
            sa.Boolean(),
            server_default=sa.false(),
            nullable=False,
        ),
        sa.Column(
            "historical_update_complete",
            sa.Boolean(),
            server_default=sa.false(),
            nullable=False,
        ),
        sa.Column(
            "consent_expiration_time",
            sa.DateTime(timezone=True),
            nullable=True,
        ),
        sa.Column("error_code", sa.String(length=128), nullable=True),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column(
            "last_successful_sync",
            sa.DateTime(timezone=True),
            nullable=True,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["household_id"],
            ["households.id"],
            name="fk_institution_connections_household_id_households",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["created_by_user_id"],
            ["users.id"],
            name="fk_institution_connections_created_by_user_id_users",
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_institution_connections"),
        sa.UniqueConstraint(
            "external_item_id",
            name="uq_institution_connections_external_item_id",
        ),
    )
    op.create_index(
        "ix_institution_connections_household_id",
        "institution_connections",
        ["household_id"],
        unique=False,
    )

    # 5. accounts
    op.create_table(
        "accounts",
        sa.Column("id", GUID, nullable=False),
        sa.Column("connection_id", GUID, nullable=True),
        sa.Column("household_id", GUID, nullable=False),
        sa.Column("external_account_id", sa.String(length=255), nullable=True),
        sa.Column("name", sa.String(length=255), nullable=False),
        sa.Column("official_name", sa.String(length=255), nullable=True),
        sa.Column("mask", sa.String(length=16), nullable=True),
        sa.Column("type", sa.String(length=32), nullable=False),
        sa.Column("subtype", sa.String(length=64), nullable=True),
        sa.Column(
            "currency",
            sa.String(length=3),
            server_default="USD",
            nullable=False,
        ),
        sa.Column(
            "current_balance",
            sa.Numeric(precision=14, scale=4),
            server_default="0.0000",
            nullable=False,
        ),
        sa.Column(
            "available_balance",
            sa.Numeric(precision=14, scale=4),
            nullable=True,
        ),
        sa.Column(
            "credit_limit",
            sa.Numeric(precision=14, scale=4),
            nullable=True,
        ),
        sa.Column(
            "is_hidden",
            sa.Boolean(),
            server_default=sa.false(),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["connection_id"],
            ["institution_connections.id"],
            name="fk_accounts_connection_id_institution_connections",
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["household_id"],
            ["households.id"],
            name="fk_accounts_household_id_households",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_accounts"),
        sa.UniqueConstraint(
            "connection_id",
            "external_account_id",
            name="uq_accounts_connection_external_id",
        ),
    )
    op.create_index("ix_accounts_connection_id", "accounts", ["connection_id"], unique=False)
    op.create_index("ix_accounts_household_id", "accounts", ["household_id"], unique=False)

    # 6. account_balance_snapshots
    op.create_table(
        "account_balance_snapshots",
        sa.Column("id", GUID, nullable=False),
        sa.Column("account_id", GUID, nullable=False),
        sa.Column("as_of_date", sa.Date(), nullable=False),
        sa.Column(
            "current_balance",
            sa.Numeric(precision=14, scale=4),
            nullable=False,
        ),
        sa.Column(
            "available_balance",
            sa.Numeric(precision=14, scale=4),
            nullable=True,
        ),
        sa.Column(
            "currency",
            sa.String(length=3),
            server_default="USD",
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["account_id"],
            ["accounts.id"],
            name="fk_account_balance_snapshots_account_id_accounts",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_account_balance_snapshots"),
        sa.UniqueConstraint(
            "account_id",
            "as_of_date",
            name="uq_account_balance_snapshots_account_date",
        ),
    )
    op.create_index(
        "ix_account_balance_snapshots_account_as_of_date",
        "account_balance_snapshots",
        ["account_id", "as_of_date"],
        unique=False,
    )

    # 7. categories
    op.create_table(
        "categories",
        sa.Column("id", GUID, nullable=False),
        sa.Column("household_id", GUID, nullable=True),
        sa.Column("parent_id", GUID, nullable=True),
        sa.Column("name", sa.String(length=128), nullable=False),
        sa.Column("group_type", sa.String(length=32), nullable=False),
        sa.Column("icon", sa.String(length=64), nullable=True),
        sa.Column("color", sa.String(length=32), nullable=True),
        sa.ForeignKeyConstraint(
            ["household_id"],
            ["households.id"],
            name="fk_categories_household_id_households",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["parent_id"],
            ["categories.id"],
            name="fk_categories_parent_id_categories",
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_categories"),
        sa.UniqueConstraint(
            "household_id",
            "name",
            name="uq_categories_household_name",
        ),
    )
    op.create_index(
        "ix_categories_household_id",
        "categories",
        ["household_id"],
        unique=False,
    )

    # 8. transactions
    op.create_table(
        "transactions",
        sa.Column("id", GUID, nullable=False),
        sa.Column("account_id", GUID, nullable=False),
        sa.Column("external_tx_id", sa.String(length=255), nullable=True),
        sa.Column("pending_transaction_id", sa.String(length=255), nullable=True),
        sa.Column("authorized_date", sa.Date(), nullable=True),
        sa.Column("posted_date", sa.Date(), nullable=False),
        sa.Column("merchant_name", sa.String(length=255), nullable=True),
        sa.Column("raw_description", sa.String(length=512), nullable=False),
        sa.Column("amount", sa.Numeric(precision=14, scale=4), nullable=False),
        sa.Column(
            "currency",
            sa.String(length=3),
            server_default="USD",
            nullable=False,
        ),
        sa.Column(
            "is_pending",
            sa.Boolean(),
            server_default=sa.false(),
            nullable=False,
        ),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("auto_category_id", GUID, nullable=True),
        sa.Column("user_category_id", GUID, nullable=True),
        sa.Column("category_source", sa.String(length=32), nullable=True),
        sa.Column(
            "cash_flow_type",
            sa.String(length=32),
            server_default="EXPENSE",
            nullable=False,
        ),
        sa.Column("transfer_pair_id", GUID, nullable=True),
        sa.Column(
            "is_excluded",
            sa.Boolean(),
            server_default=sa.false(),
            nullable=False,
        ),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column("plaid_pfc_primary", sa.String(length=128), nullable=True),
        sa.Column("plaid_pfc_detailed", sa.String(length=128), nullable=True),
        sa.Column("ai_enrichment", JSONB_VARIANT, nullable=True),
        sa.Column("raw_payload", JSONB_VARIANT, nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["account_id"],
            ["accounts.id"],
            name="fk_transactions_account_id_accounts",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["auto_category_id"],
            ["categories.id"],
            name="fk_transactions_auto_category_id_categories",
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["user_category_id"],
            ["categories.id"],
            name="fk_transactions_user_category_id_categories",
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["transfer_pair_id"],
            ["transactions.id"],
            name="fk_transactions_transfer_pair_id_transactions",
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_transactions"),
        sa.UniqueConstraint("external_tx_id", name="uq_transactions_external_tx_id"),
    )
    op.create_index(
        "ix_transactions_pending_transaction_id",
        "transactions",
        ["pending_transaction_id"],
        unique=False,
    )
    op.create_index(
        "ix_transactions_account_posted_date",
        "transactions",
        ["account_id", "posted_date"],
        unique=False,
    )
    op.create_index(
        "ix_transactions_posted_date",
        "transactions",
        ["posted_date"],
        unique=False,
    )
    op.create_index(
        "ix_transactions_transfer_pair_id",
        "transactions",
        ["transfer_pair_id"],
        unique=False,
    )
    op.create_index(
        "ix_transactions_auto_category_id",
        "transactions",
        ["auto_category_id"],
        unique=False,
    )
    op.create_index(
        "ix_transactions_user_category_id",
        "transactions",
        ["user_category_id"],
        unique=False,
    )

    # 9. securities
    op.create_table(
        "securities",
        sa.Column("id", GUID, nullable=False),
        sa.Column("external_security_id", sa.String(length=255), nullable=False),
        sa.Column("ticker_symbol", sa.String(length=32), nullable=True),
        sa.Column("cusip", sa.String(length=32), nullable=True),
        sa.Column("isin", sa.String(length=32), nullable=True),
        sa.Column("name", sa.String(length=255), nullable=False),
        sa.Column(
            "asset_class",
            sa.String(length=32),
            server_default="EQUITY",
            nullable=False,
        ),
        sa.Column(
            "currency",
            sa.String(length=3),
            server_default="USD",
            nullable=False,
        ),
        sa.Column("close_price", sa.Numeric(precision=14, scale=4), nullable=True),
        sa.Column("close_price_as_of", sa.Date(), nullable=True),
        sa.PrimaryKeyConstraint("id", name="pk_securities"),
        sa.UniqueConstraint(
            "external_security_id",
            name="uq_securities_external_security_id",
        ),
    )
    op.create_index(
        "ix_securities_ticker_symbol",
        "securities",
        ["ticker_symbol"],
        unique=False,
    )

    # 10. holdings
    op.create_table(
        "holdings",
        sa.Column("id", GUID, nullable=False),
        sa.Column("account_id", GUID, nullable=False),
        sa.Column("security_id", GUID, nullable=False),
        sa.Column("quantity", sa.Numeric(precision=20, scale=8), nullable=False),
        sa.Column("cost_basis", sa.Numeric(precision=14, scale=4), nullable=True),
        sa.Column(
            "institution_price",
            sa.Numeric(precision=14, scale=4),
            nullable=False,
        ),
        sa.Column("market_value", sa.Numeric(precision=14, scale=4), nullable=False),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["account_id"],
            ["accounts.id"],
            name="fk_holdings_account_id_accounts",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["security_id"],
            ["securities.id"],
            name="fk_holdings_security_id_securities",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_holdings"),
        sa.UniqueConstraint(
            "account_id",
            "security_id",
            name="uq_holdings_account_security",
        ),
    )

    # 11. holding_snapshots
    op.create_table(
        "holding_snapshots",
        sa.Column("id", GUID, nullable=False),
        sa.Column("account_id", GUID, nullable=False),
        sa.Column("security_id", GUID, nullable=False),
        sa.Column("as_of_date", sa.Date(), nullable=False),
        sa.Column("quantity", sa.Numeric(precision=20, scale=8), nullable=False),
        sa.Column("market_value", sa.Numeric(precision=14, scale=4), nullable=False),
        sa.ForeignKeyConstraint(
            ["account_id"],
            ["accounts.id"],
            name="fk_holding_snapshots_account_id_accounts",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["security_id"],
            ["securities.id"],
            name="fk_holding_snapshots_security_id_securities",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_holding_snapshots"),
        sa.UniqueConstraint(
            "account_id",
            "security_id",
            "as_of_date",
            name="uq_holding_snapshots_account_security_date",
        ),
    )
    op.create_index(
        "ix_holding_snapshots_account_as_of_date",
        "holding_snapshots",
        ["account_id", "as_of_date"],
        unique=False,
    )

    # 12. investment_transactions
    op.create_table(
        "investment_transactions",
        sa.Column("id", GUID, nullable=False),
        sa.Column("account_id", GUID, nullable=False),
        sa.Column("security_id", GUID, nullable=True),
        sa.Column("external_inv_tx_id", sa.String(length=255), nullable=False),
        sa.Column("date", sa.Date(), nullable=False),
        sa.Column("name", sa.String(length=255), nullable=False),
        sa.Column("inv_type", sa.String(length=32), nullable=False),
        sa.Column("inv_subtype", sa.String(length=64), nullable=True),
        sa.Column("quantity", sa.Numeric(precision=20, scale=8), nullable=True),
        sa.Column("price", sa.Numeric(precision=14, scale=4), nullable=True),
        sa.Column("fees", sa.Numeric(precision=14, scale=4), nullable=True),
        sa.Column("amount", sa.Numeric(precision=14, scale=4), nullable=False),
        sa.Column(
            "currency",
            sa.String(length=3),
            server_default="USD",
            nullable=False,
        ),
        sa.Column("raw_payload", JSONB_VARIANT, nullable=True),
        sa.ForeignKeyConstraint(
            ["account_id"],
            ["accounts.id"],
            name="fk_investment_transactions_account_id_accounts",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["security_id"],
            ["securities.id"],
            name="fk_investment_transactions_security_id_securities",
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_investment_transactions"),
        sa.UniqueConstraint(
            "external_inv_tx_id",
            name="uq_investment_transactions_external_inv_tx_id",
        ),
    )
    op.create_index(
        "ix_investment_transactions_account_date",
        "investment_transactions",
        ["account_id", "date"],
        unique=False,
    )

    # 13. sync_jobs
    op.create_table(
        "sync_jobs",
        sa.Column("id", GUID, nullable=False),
        sa.Column("connection_id", GUID, nullable=False),
        sa.Column("job_type", sa.String(length=32), nullable=False),
        sa.Column(
            "status",
            sa.String(length=32),
            server_default="QUEUED",
            nullable=False,
        ),
        sa.Column(
            "records_fetched",
            sa.Integer(),
            server_default="0",
            nullable=False,
        ),
        sa.Column("error_detail", sa.Text(), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["connection_id"],
            ["institution_connections.id"],
            name="fk_sync_jobs_connection_id_institution_connections",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_sync_jobs"),
    )
    op.create_index(
        "ix_sync_jobs_connection_id",
        "sync_jobs",
        ["connection_id"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index("ix_sync_jobs_connection_id", table_name="sync_jobs")
    op.drop_table("sync_jobs")

    op.drop_index(
        "ix_investment_transactions_account_date",
        table_name="investment_transactions",
    )
    op.drop_table("investment_transactions")

    op.drop_index(
        "ix_holding_snapshots_account_as_of_date",
        table_name="holding_snapshots",
    )
    op.drop_table("holding_snapshots")

    op.drop_table("holdings")

    op.drop_index("ix_securities_ticker_symbol", table_name="securities")
    op.drop_table("securities")

    op.drop_index("ix_transactions_user_category_id", table_name="transactions")
    op.drop_index("ix_transactions_auto_category_id", table_name="transactions")
    op.drop_index("ix_transactions_transfer_pair_id", table_name="transactions")
    op.drop_index("ix_transactions_posted_date", table_name="transactions")
    op.drop_index("ix_transactions_account_posted_date", table_name="transactions")
    op.drop_index("ix_transactions_pending_transaction_id", table_name="transactions")
    op.drop_table("transactions")

    op.drop_index("ix_categories_household_id", table_name="categories")
    op.drop_table("categories")

    op.drop_index(
        "ix_account_balance_snapshots_account_as_of_date",
        table_name="account_balance_snapshots",
    )
    op.drop_table("account_balance_snapshots")

    op.drop_index("ix_accounts_household_id", table_name="accounts")
    op.drop_index("ix_accounts_connection_id", table_name="accounts")
    op.drop_table("accounts")

    op.drop_index(
        "ix_institution_connections_household_id",
        table_name="institution_connections",
    )
    op.drop_table("institution_connections")

    op.drop_table("household_members")

    op.drop_index("ix_users_email", table_name="users")
    op.drop_table("users")

    op.drop_table("households")
