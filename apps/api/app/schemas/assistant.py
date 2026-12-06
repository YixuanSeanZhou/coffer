"""Pydantic v2 request and response schemas for the Muse-style AI Financial Companion."""

from __future__ import annotations

from datetime import date
from typing import Literal

from pydantic import BaseModel, Field


class AssistantStatusResponse(BaseModel):
    """Configuration status and privacy metadata for the Gemini companion."""

    configured: bool
    provider: Literal["gemini"] = "gemini"
    model: str
    free_tier_privacy_notice: str


class ChatMessage(BaseModel):
    """Single conversation turn between user and assistant."""

    role: Literal["user", "assistant"]
    content: str = Field(..., min_length=1, max_length=8000)


class PageContext(BaseModel):
    """Active frontend view and date window context for grounded answers."""

    route: str = "/"
    start_date: date | None = None
    end_date: date | None = None
    chart_focus: str | None = None
    currency: str | None = None


class AssistantChatRequest(BaseModel):
    """Multi-turn chat payload sent to POST /api/v1/assistant/chat."""

    messages: list[ChatMessage] = Field(..., min_length=1, max_length=20)
    page_context: PageContext | None = None


class CompanionAction(BaseModel):
    """Contextual in-app action card returned alongside the companion reply."""

    type: Literal["OPEN_PLAID_LINK", "OPEN_CSV_IMPORT", "NAVIGATE", "RUN_ENRICHMENT"]
    label: str
    href: str | None = None
    flow_type: Literal["banking", "investments"] | None = None
    preset: str | None = None


class AssistantChatResponse(BaseModel):
    """Structured companion reply with tool provenance, actions, and follow-up prompts."""

    reply: str
    model_used: str
    tools_used: list[str]
    actions: list[CompanionAction]
    suggested_prompts: list[str]
