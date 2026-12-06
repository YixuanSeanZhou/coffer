"""Investment ORM models: Security, Holding, HoldingSnapshot, and InvestmentTransaction."""

from __future__ import annotations

import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import TYPE_CHECKING, Any

from sqlalchemy import (
    Date,
    DateTime,
    ForeignKey,
    Index,
    Numeric,
    String,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import GUID, Base, JSONBVariant, utcnow
from app.models.enums import SecurityAssetClass

if TYPE_CHECKING:
    from app.models.account import Account


class Security(Base):
    """Financial security / instrument reported by Plaid Investments."""

    __tablename__ = "securities"

    id: Mapped[uuid.UUID] = mapped_column(
        GUID,
        primary_key=True,
        default=uuid.uuid4,
    )
    external_security_id: Mapped[str] = mapped_column(
        String(255),
        unique=True,
        nullable=False,
    )
    ticker_symbol: Mapped[str | None] = mapped_column(
        String(32),
        nullable=True,
        index=True,
    )
    cusip: Mapped[str | None] = mapped_column(String(32), nullable=True)
    isin: Mapped[str | None] = mapped_column(String(32), nullable=True)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    asset_class: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default=SecurityAssetClass.EQUITY.value,
        server_default=SecurityAssetClass.EQUITY.value,
    )
    currency: Mapped[str] = mapped_column(
        String(3),
        nullable=False,
        default="USD",
        server_default="USD",
    )
    close_price: Mapped[Decimal | None] = mapped_column(Numeric(14, 4), nullable=True)
    close_price_as_of: Mapped[date | None] = mapped_column(Date, nullable=True)

    holdings: Mapped[list[Holding]] = relationship(
        back_populates="security",
        cascade="all, delete-orphan",
    )
    holding_snapshots: Mapped[list[HoldingSnapshot]] = relationship(
        back_populates="security",
        cascade="all, delete-orphan",
    )
    investment_transactions: Mapped[list[InvestmentTransaction]] = relationship(
        back_populates="security"
    )


class Holding(Base):
    """Current point-in-time brokerage position for an account & security."""

    __tablename__ = "holdings"
    __table_args__ = (
        UniqueConstraint(
            "account_id",
            "security_id",
            name="uq_holdings_account_security",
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
    security_id: Mapped[uuid.UUID] = mapped_column(
        GUID,
        ForeignKey("securities.id", ondelete="CASCADE"),
        nullable=False,
    )
    quantity: Mapped[Decimal] = mapped_column(Numeric(20, 8), nullable=False)
    cost_basis: Mapped[Decimal | None] = mapped_column(Numeric(14, 4), nullable=True)
    institution_price: Mapped[Decimal] = mapped_column(Numeric(14, 4), nullable=False)
    market_value: Mapped[Decimal] = mapped_column(Numeric(14, 4), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=utcnow,
        onupdate=utcnow,
        server_default=func.now(),
    )

    account: Mapped[Account] = relationship(back_populates="holdings")
    security: Mapped[Security] = relationship(back_populates="holdings")


class HoldingSnapshot(Base):
    """Daily end-of-day security position snapshot for historical portfolio tracking."""

    __tablename__ = "holding_snapshots"
    __table_args__ = (
        UniqueConstraint(
            "account_id",
            "security_id",
            "as_of_date",
            name="uq_holding_snapshots_account_security_date",
        ),
        Index(
            "ix_holding_snapshots_account_as_of_date",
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
    security_id: Mapped[uuid.UUID] = mapped_column(
        GUID,
        ForeignKey("securities.id", ondelete="CASCADE"),
        nullable=False,
    )
    as_of_date: Mapped[date] = mapped_column(Date, nullable=False)
    quantity: Mapped[Decimal] = mapped_column(Numeric(20, 8), nullable=False)
    market_value: Mapped[Decimal] = mapped_column(Numeric(14, 4), nullable=False)

    account: Mapped[Account] = relationship(back_populates="holding_snapshots")
    security: Mapped[Security] = relationship(back_populates="holding_snapshots")


class InvestmentTransaction(Base):
    """Brokerage activity ledger entry (buys, sells, dividends, interest, fees, transfers)."""

    __tablename__ = "investment_transactions"
    __table_args__ = (
        Index("ix_investment_transactions_account_date", "account_id", "date"),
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
    security_id: Mapped[uuid.UUID | None] = mapped_column(
        GUID,
        ForeignKey("securities.id", ondelete="SET NULL"),
        nullable=True,
    )
    external_inv_tx_id: Mapped[str] = mapped_column(
        String(255),
        unique=True,
        nullable=False,
    )
    date: Mapped[date] = mapped_column(Date, nullable=False)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    inv_type: Mapped[str] = mapped_column(String(32), nullable=False)
    inv_subtype: Mapped[str | None] = mapped_column(String(64), nullable=True)
    quantity: Mapped[Decimal | None] = mapped_column(Numeric(20, 8), nullable=True)
    price: Mapped[Decimal | None] = mapped_column(Numeric(14, 4), nullable=True)
    fees: Mapped[Decimal | None] = mapped_column(Numeric(14, 4), nullable=True)

    # Normalized sign convention: +inflow, -outflow
    amount: Mapped[Decimal] = mapped_column(Numeric(14, 4), nullable=False)
    currency: Mapped[str] = mapped_column(
        String(3),
        nullable=False,
        default="USD",
        server_default="USD",
    )
    raw_payload: Mapped[dict[str, Any] | None] = mapped_column(
        JSONBVariant,
        nullable=True,
    )

    account: Mapped[Account] = relationship(back_populates="investment_transactions")
    security: Mapped[Security | None] = relationship(
        back_populates="investment_transactions"
    )
