"""Pydantic v2 schemas for financial accounts and household balance summaries."""

from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal

from pydantic import BaseModel, ConfigDict, Field


class AccountOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    connection_id: uuid.UUID | None = None
    institution_name: str | None = None
    name: str
    official_name: str | None = None
    mask: str | None = None
    type: str
    subtype: str | None = None
    currency: str
    current_balance: str
    available_balance: str | None = None
    credit_limit: str | None = None
    is_hidden: bool
    updated_at: datetime


class AccountSummary(BaseModel):
    total_assets: str
    total_liabilities: str
    net_worth: str


class AccountListResponse(BaseModel):
    accounts: list[AccountOut]
    summary: AccountSummary
    available_currencies: list[str] = Field(default_factory=lambda: ["USD"])
    active_currency: str | None = None
    summary_by_currency: dict[str, AccountSummary] = Field(default_factory=dict)


class AccountUpdateRequest(BaseModel):
    is_hidden: bool | None = None
    name: str | None = Field(default=None, min_length=1, max_length=255)
    current_balance: Decimal | None = None
