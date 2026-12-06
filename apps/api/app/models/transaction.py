"""Transaction ORM model for the normalized single-entry household ledger."""

from __future__ import annotations

import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import TYPE_CHECKING, Any

from sqlalchemy import (
    Boolean,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Numeric,
    String,
    Text,
    false,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import GUID, Base, JSONBVariant, utcnow
from app.models.enums import CashFlowType

if TYPE_CHECKING:
    from app.models.account import Account
    from app.models.category import Category


class Transaction(Base):
    """Normalized bank/credit transaction (+inflow, -outflow) with transfer pairing and user overrides."""

    __tablename__ = "transactions"
    __table_args__ = (
        Index("ix_transactions_account_posted_date", "account_id", "posted_date"),
        Index("ix_transactions_posted_date", "posted_date"),
        Index("ix_transactions_transfer_pair_id", "transfer_pair_id"),
        Index("ix_transactions_auto_category_id", "auto_category_id"),
        Index("ix_transactions_user_category_id", "user_category_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        GUID,
        primary_key=True,
        default=uuid.uuid4,
    )
    account_id: Mapped[uuid.UUID] = mapped_column(
        GUID,
        ForeignKey("accounts.id", ondelete="CASCADE"),
        nullable=False,
    )
    external_tx_id: Mapped[str | None] = mapped_column(
        String(255),
        unique=True,
        nullable=True,
    )
    pending_transaction_id: Mapped[str | None] = mapped_column(
        String(255),
        nullable=True,
        index=True,
    )
    authorized_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    posted_date: Mapped[date] = mapped_column(Date, nullable=False)
    merchant_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    raw_description: Mapped[str] = mapped_column(String(512), nullable=False)

    # Normalized sign convention: +inflow, -outflow
    amount: Mapped[Decimal] = mapped_column(Numeric(14, 4), nullable=False)
    currency: Mapped[str] = mapped_column(
        String(3),
        nullable=False,
        default="USD",
        server_default="USD",
    )
    is_pending: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        server_default=false(),
    )
    deleted_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )

    # Effective category = COALESCE(user_category_id, auto_category_id)
    auto_category_id: Mapped[uuid.UUID | None] = mapped_column(
        GUID,
        ForeignKey("categories.id", ondelete="SET NULL"),
        nullable=True,
    )
    user_category_id: Mapped[uuid.UUID | None] = mapped_column(
        GUID,
        ForeignKey("categories.id", ondelete="SET NULL"),
        nullable=True,
    )
    category_source: Mapped[str | None] = mapped_column(String(32), nullable=True)
    cash_flow_type: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default=CashFlowType.EXPENSE.value,
        server_default=CashFlowType.EXPENSE.value,
    )
    transfer_pair_id: Mapped[uuid.UUID | None] = mapped_column(
        GUID,
        ForeignKey("transactions.id", ondelete="SET NULL"),
        nullable=True,
    )
    is_excluded: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        server_default=false(),
    )
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)

    # Upstream Plaid PFCv2 & enrichment payloads
    plaid_pfc_primary: Mapped[str | None] = mapped_column(String(128), nullable=True)
    plaid_pfc_detailed: Mapped[str | None] = mapped_column(String(128), nullable=True)
    ai_enrichment: Mapped[dict[str, Any] | None] = mapped_column(
        JSONBVariant,
        nullable=True,
    )
    raw_payload: Mapped[dict[str, Any] | None] = mapped_column(
        JSONBVariant,
        nullable=True,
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

    account: Mapped[Account] = relationship(back_populates="transactions")
    auto_category: Mapped[Category | None] = relationship(
        foreign_keys=[auto_category_id]
    )
    user_category: Mapped[Category | None] = relationship(
        foreign_keys=[user_category_id]
    )
    transfer_pair: Mapped[Transaction | None] = relationship(
        remote_side="Transaction.id",
        foreign_keys=[transfer_pair_id],
        post_update=True,
    )

    @property
    def effective_category_id(self) -> uuid.UUID | None:
        """Return user override category if present, otherwise auto-assigned category."""
        return self.user_category_id or self.auto_category_id
