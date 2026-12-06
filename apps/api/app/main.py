"""FastAPI application entrypoint, lifespan category seeding, CORS, and health check."""

from __future__ import annotations

import logging
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from urllib.parse import urlparse

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api import api_router
from app.core.config import settings
from app.core.database import async_session_maker
from app.core.seed import seed_system_categories

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncGenerator[None, None]:
    """Seed built-in system categories idempotently on API startup."""
    try:
        async with async_session_maker() as session:
            await seed_system_categories(session)
            await session.commit()
    except Exception as exc:
        logger.warning(
            "Startup system category seeding skipped (database may not be initialized yet): %s",
            exc,
        )
    yield


app = FastAPI(
    title=settings.app_name,
    version="0.1.0",
    lifespan=lifespan,
)

def _build_cors_origins() -> list[str]:
    origins = list(settings.cors_origins)
    if settings.plaid_redirect_uri:
        parsed = urlparse(settings.plaid_redirect_uri)
        if parsed.scheme and parsed.netloc:
            origin = f"{parsed.scheme}://{parsed.netloc}"
            if origin not in origins:
                origins.append(origin)
    return origins


app.add_middleware(
    CORSMiddleware,
    allow_origins=_build_cors_origins(),
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(api_router, prefix=settings.api_v1_prefix)


@app.get("/health", tags=["health"])
async def health_check() -> dict[str, str]:
    """Liveness health check endpoint."""
    return {
        "status": "ok",
        "env": settings.app_env,
        "plaid_mode": settings.plaid_mode,
    }
