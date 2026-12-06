"""Muse-style AI Financial Companion API routes (/api/v1/assistant)."""

from __future__ import annotations

from fastapi import APIRouter, Depends, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.security import AuthContext, get_auth_context
from app.schemas.assistant import (
    AssistantChatRequest,
    AssistantChatResponse,
    AssistantStatusResponse,
)
from app.services.companion_service import (
    chat_with_companion,
    get_assistant_status,
)

router = APIRouter(prefix="/assistant", tags=["assistant"])


@router.get(
    "/status",
    response_model=AssistantStatusResponse,
    status_code=status.HTTP_200_OK,
)
async def assistant_status(
    auth: AuthContext = Depends(get_auth_context),
    db: AsyncSession = Depends(get_db),
) -> AssistantStatusResponse:
    """Return whether the Gemini AI companion is configured along with active model and privacy notice."""
    return await get_assistant_status(db=db, household_id=auth.household.id)


@router.post(
    "/chat",
    response_model=AssistantChatResponse,
    status_code=status.HTTP_200_OK,
)
async def assistant_chat(
    body: AssistantChatRequest,
    auth: AuthContext = Depends(get_auth_context),
    db: AsyncSession = Depends(get_db),
) -> AssistantChatResponse:
    """Handle a multi-turn conversation grounded strictly in the active household's live ledger."""
    return await chat_with_companion(
        db=db,
        household_id=auth.household.id,
        messages=body.messages,
        page_context=body.page_context,
    )
