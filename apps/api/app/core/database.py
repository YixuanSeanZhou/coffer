"""Async SQLAlchemy 2.0 database engine, session maker, and lifecycle helpers."""

from __future__ import annotations

from collections.abc import AsyncGenerator
from typing import Any

from sqlalchemy import event
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from app.core.config import settings


def create_engine_from_url(database_url: str, *, echo: bool = False) -> AsyncEngine:
    """Create an AsyncEngine configured cleanly for PostgreSQL or SQLite."""
    is_sqlite = database_url.startswith("sqlite")
    kwargs: dict[str, Any] = {
        "echo": echo,
        "pool_pre_ping": not is_sqlite,
    }
    if not is_sqlite:
        kwargs["pool_size"] = 10
        kwargs["max_overflow"] = 20

    async_engine = create_async_engine(database_url, **kwargs)

    if is_sqlite:
        @event.listens_for(async_engine.sync_engine, "connect")
        def _set_sqlite_pragma(dbapi_connection: Any, _connection_record: Any) -> None:
            cursor = dbapi_connection.cursor()
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.close()

    return async_engine


engine: AsyncEngine = create_engine_from_url(
    settings.database_url,
    echo=settings.sql_echo,
)

async_session_maker: async_sessionmaker[AsyncSession] = async_sessionmaker(
    bind=engine,
    class_=AsyncSession,
    expire_on_commit=False,
    autoflush=False,
)


async def get_db() -> AsyncGenerator[AsyncSession, None]:
    """FastAPI dependency yielding an AsyncSession per request."""
    async with async_session_maker() as session:
        try:
            yield session
        except Exception:
            await session.rollback()
            raise


async def init_db(
    target_engine: AsyncEngine | None = None,
    *,
    seed: bool = True,
) -> None:
    """Create all tables (for local/test bootstrap) and seed default system categories."""
    import app.models  # noqa: F401 - register all ORM tables on Base.metadata
    from app.core.seed import seed_system_categories
    from app.models.base import Base

    bound_engine = target_engine or engine
    async with bound_engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    if seed:
        session_factory = (
            async_session_maker
            if target_engine is None
            else async_sessionmaker(
                bind=bound_engine,
                class_=AsyncSession,
                expire_on_commit=False,
                autoflush=False,
            )
        )
        async with session_factory() as session:
            await seed_system_categories(session)
            await session.commit()
