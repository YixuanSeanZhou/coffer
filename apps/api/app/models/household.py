"""Household, User, and HouseholdMember ORM models."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import TYPE_CHECKING

from sqlalchemy import DateTime, ForeignKey, String, func
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import GUID, Base, utcnow
from app.models.enums import HouseholdRole

if TYPE_CHECKING:
    from app.models.account import Account
    from app.models.category import Category
    from app.models.institution import InstitutionConnection


class Household(Base):
    """Top-level tenant boundary isolating family/individual financial data."""

    __tablename__ = "households"

    id: Mapped[uuid.UUID] = mapped_column(
        GUID,
        primary_key=True,
        default=uuid.uuid4,
    )
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    base_currency: Mapped[str] = mapped_column(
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

    members: Mapped[list[HouseholdMember]] = relationship(
        back_populates="household",
        cascade="all, delete-orphan",
    )
    connections: Mapped[list[InstitutionConnection]] = relationship(
        back_populates="household",
        cascade="all, delete-orphan",
    )
    accounts: Mapped[list[Account]] = relationship(
        back_populates="household",
        cascade="all, delete-orphan",
    )
    categories: Mapped[list[Category]] = relationship(
        back_populates="household",
        cascade="all, delete-orphan",
    )


class User(Base):
    """Authenticated user account with Argon2id password hash."""

    __tablename__ = "users"

    id: Mapped[uuid.UUID] = mapped_column(
        GUID,
        primary_key=True,
        default=uuid.uuid4,
    )
    email: Mapped[str] = mapped_column(
        String(320),
        unique=True,
        index=True,
        nullable=False,
    )
    password_hash: Mapped[str | None] = mapped_column(String(255), nullable=True)
    google_sub: Mapped[str | None] = mapped_column(
        String(255),
        unique=True,
        index=True,
        nullable=True,
    )
    avatar_url: Mapped[str | None] = mapped_column(String(1024), nullable=True)
    display_name: Mapped[str] = mapped_column(String(255), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=utcnow,
        server_default=func.now(),
    )

    memberships: Mapped[list[HouseholdMember]] = relationship(
        back_populates="user",
        cascade="all, delete-orphan",
    )


class HouseholdMember(Base):
    """Join table linking Users to Households with role-based permissions."""

    __tablename__ = "household_members"

    household_id: Mapped[uuid.UUID] = mapped_column(
        GUID,
        ForeignKey("households.id", ondelete="CASCADE"),
        primary_key=True,
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        GUID,
        ForeignKey("users.id", ondelete="CASCADE"),
        primary_key=True,
    )
    role: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default=HouseholdRole.OWNER.value,
        server_default=HouseholdRole.OWNER.value,
    )
    joined_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=utcnow,
        server_default=func.now(),
    )

    household: Mapped[Household] = relationship(back_populates="members")
    user: Mapped[User] = relationship(back_populates="memberships")
