"""Pydantic v2 schemas for Plaid institution connections, Link tokens, and sync SSE."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class InstitutionConnectionOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    institution_id: str | None = None
    institution_name: str
    status: str
    products_enabled: list[str] = Field(default_factory=list)
    initial_update_complete: bool
    historical_update_complete: bool
    error_code: str | None = None
    error_message: str | None = None
    last_successful_sync: datetime | None = None
    account_count: int = 0


class InstitutionListResponse(BaseModel):
    items: list[InstitutionConnectionOut]


class LinkTokenRequest(BaseModel):
    flow_type: Literal["banking", "investments"] = "banking"
    connection_id: uuid.UUID | None = None
    country_codes: list[str] | None = None


class LinkTokenResponse(BaseModel):
    link_token: str
    expiration: str
    mode: Literal["sandbox", "production", "mock"]


class ExchangeTokenRequest(BaseModel):
    public_token: str = Field(min_length=1)
    institution_id: str | None = None
    institution_name: str | None = None
    flow_type: Literal["banking", "investments"] | None = "banking"


class ExchangeTokenResponse(BaseModel):
    connection: InstitutionConnectionOut
    sync_job_id: str


class SyncTriggerResponse(BaseModel):
    sync_job_id: str
    status: str = "QUEUED"


class DisconnectResponse(BaseModel):
    status: str = "DISCONNECTED"
    connection_id: str


class SyncProgressEvent(BaseModel):
    connection_id: str
    stage: Literal[
        "CONNECTING",
        "INITIAL_SYNC",
        "HISTORICAL_BACKFILL",
        "ENRICHING",
        "COMPLETE",
        "ERROR",
    ]
    transactions_imported: int = 0
    oldest_date_fetched: str | None = None
    updated_at: str
    error_message: str | None = None
