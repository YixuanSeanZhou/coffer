"""Account and AccountBalanceSnapshot ORM models."""

from __future__ import annotations

import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import TYPE_CHECKING

from sqlalchemy import (
    Boolean,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Numeric,
    String,
    UniqueConstraint,
    false,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import GUID, Base, utcnow

if TYPE_CHECKING:
    from app.models.household import Household
    from app.models.institution import InstitutionConnection
    from app.models.investment import Holding, HoldingSnapshot, InvestmentTransaction
    from app.models.transaction import Transaction


class Account(Base):
    """Linked or manual financial account (checking, savings, credit card, brokerage, loan)."""

    __tablename__ = "accounts"
    __table_args__ = (
        UniqueConstraint(
            "connection_id",
            "external_account_id",
            name="uq_accounts_connection_external_id",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        GUID,
        primary_key=True,
        default=uuid.uuid4,
    )
    connection_id: Mapped[uuid.UUID | None] = mapped_column(
        GUID,
        ForeignKey("institution_connections.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    household_id: Mapped[uuid.UUID] = mapped_column(
        GUID,
        ForeignKey("households.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    external_account_id: Mapped[str | None] = mapped_column(String(255), nullable=True)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    official_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    mask: Mapped[str | None] = mapped_column(String(16), nullable=True)
    type: Mapped[str] = mapped_column(String(32), nullable=False)
    subtype: Mapped[str | None] = mapped_column(String(64), nullable=True)
    currency: Mapped[str] = mapped_column(
        String(3),
        nullable=False,
        default="USD",
        server_default="USD",
    )
    current_balance: Mapped[Decimal] = mapped_column(
        Numeric(14, 4),
        nullable=False,
        default=Decimal("0.0000"),
        server_default="0.0000",
    )
    available_balance: Mapped[Decimal | None] = mapped_column(
        Numeric(14, 4),
        nullable=True,
    )
    credit_limit: Mapped[Decimal | None] = mapped_column(
        Numeric(14, 4),
        nullable=True,
    )
    is_hidden: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        server_default=false(),
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=utcnow,
        onupdate=utcnow,
        server_default=func.now(),
    )

    connection: Mapped[InstitutionConnection | None] = relationship(
        back_populates="accounts"
    )
    household: Mapped[Household] = relationship(back_populates="accounts")
    balance_snapshots: Mapped[list[AccountBalanceSnapshot]] = relationship(
        back_populates="account",
        cascade="all, delete-orphan",
    )
    transactions: Mapped[list[Transaction]] = relationship(
        back_populates="account",
        cascade="all, delete-orphan",
    )
    holdings: Mapped[list[Holding]] = relationship(
        back_populates="account",
        cascade="all, delete-orphan",
    )
    holding_snapshots: Mapped[list[HoldingSnapshot]] = relationship(
        back_populates="account",
        cascade="all, delete-orphan",
    )
    investment_transactions: Mapped[list[InvestmentTransaction]] = relationship(
        back_populates="account",
        cascade="all, delete-orphan",
    )


class AccountBalanceSnapshot(Base):
    """Daily end-of-day account balance snapshot powering historical Net Worth curves."""

    __tablename__ = "account_balance_snapshots"
    __table_args__ = (
        UniqueConstraint(
            "account_id",
            "as_of_date",
            name="uq_account_balance_snapshots_account_date",
        ),
        Index(
            "ix_account_balance_snapshots_account_as_of_date",
            "account_id",
            "as_of_date",
        ),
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
    as_of_date: Mapped[date] = mapped_column(Date, nullable=False)
    current_balance: Mapped[Decimal] = mapped_column(Numeric(14, 4), nullable=False)
    available_balance: Mapped[Decimal | None] = mapped_column(
        Numeric(14, 4),
        nullable=True,
    )
    currency: Mapped[str] = mapped_column(
        String(3),
        nullable=False,
        default="USD",
        server_default="USD",
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=utcnow,
        server_default=func.now(),
    )

    account: Mapped[Account] = relationship(back_populates="balance_snapshots")
