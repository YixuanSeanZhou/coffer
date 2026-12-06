"""SQLAlchemy 2.0 declarative base and portable PostgreSQL/SQLite column types."""

from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import JSON, MetaData, Uuid
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase

NAMING_CONVENTION: dict[str, str] = {
    "ix": "ix_%(column_0_label)s",
    "uq": "uq_%(table_name)s_%(column_0_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}

# Portable UUID type: native PostgreSQL UUID, CHAR(32) on SQLite (with uuid.UUID Python values)
GUID = Uuid(as_uuid=True)

# Portable JSONB type: native PostgreSQL JSONB, JSON on SQLite for fast in-memory pytest runs
JSONBVariant = JSONB().with_variant(JSON(), "sqlite")


def utcnow() -> datetime:
    """Return current timezone-aware UTC timestamp."""
    return datetime.now(timezone.utc)


class Base(DeclarativeBase):
    """Base class for all Personal Ledger SQLAlchemy 2.0 ORM models."""

    metadata = MetaData(naming_convention=NAMING_CONVENTION)
