"""InstitutionConnection ORM model storing encrypted Plaid Item credentials and sync state."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import TYPE_CHECKING

from sqlalchemy import Boolean, DateTime, ForeignKey, Integer, String, Text, false, func
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import GUID, Base, JSONBVariant, utcnow
from app.models.enums import ConnectionStatus

if TYPE_CHECKING:
    from app.models.account import Account
    from app.models.household import Household, User
    from app.models.sync_job import SyncJob


class InstitutionConnection(Base):
    """Plaid Item connection owned by a household with envelope-encrypted access token."""

    __tablename__ = "institution_connections"

    id: Mapped[uuid.UUID] = mapped_column(
        GUID,
        primary_key=True,
        default=uuid.uuid4,
    )
    household_id: Mapped[uuid.UUID] = mapped_column(
        GUID,
        ForeignKey("households.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    created_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        GUID,
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )
    external_item_id: Mapped[str] = mapped_column(
        String(255),
        unique=True,
        nullable=False,
    )
    institution_id: Mapped[str | None] = mapped_column(String(255), nullable=True)
    institution_name: Mapped[str] = mapped_column(String(255), nullable=False)
    products_enabled: Mapped[list[str]] = mapped_column(
        JSONBVariant,
        nullable=False,
        default=list,
        server_default="[]",
    )

    # AES-256-GCM encrypted Plaid access token (bound with AAD = str(id))
    encrypted_access_token: Mapped[str | None] = mapped_column(Text, nullable=True)
    encrypted_dek: Mapped[str | None] = mapped_column(Text, nullable=True)
    iv: Mapped[str | None] = mapped_column(String(64), nullable=True)
    auth_tag: Mapped[str | None] = mapped_column(String(64), nullable=True)
    key_version: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=1,
        server_default="1",
    )

    status: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default=ConnectionStatus.PENDING_INITIAL_SYNC.value,
        server_default=ConnectionStatus.PENDING_INITIAL_SYNC.value,
    )
    sync_cursor: Mapped[str | None] = mapped_column(Text, nullable=True)
    initial_update_complete: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        server_default=false(),
    )
    historical_update_complete: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        server_default=false(),
    )
    consent_expiration_time: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    error_code: Mapped[str | None] = mapped_column(String(128), nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    last_successful_sync: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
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

    household: Mapped[Household] = relationship(back_populates="connections")
    created_by_user: Mapped[User | None] = relationship()
    accounts: Mapped[list[Account]] = relationship(back_populates="connection")
    sync_jobs: Mapped[list[SyncJob]] = relationship(
        back_populates="connection",
        cascade="all, delete-orphan",
    )
