"""Pydantic v2 schemas for normalized household ledger transactions."""

from __future__ import annotations

import uuid
from datetime import date
from typing import Literal

from pydantic import BaseModel, ConfigDict


class TransactionOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    account_id: uuid.UUID
    account_name: str
    institution_name: str | None = None
    authorized_date: date | None = None
    posted_date: date
    merchant_name: str | None = None
    raw_description: str
    amount: str
    currency: str
    is_pending: bool
    effective_category_id: uuid.UUID | None = None
    effective_category_name: str | None = None
    effective_category_group: str | None = None
    effective_category_color: str | None = None
    auto_category_id: uuid.UUID | None = None
    user_category_id: uuid.UUID | None = None
    category_source: str | None = None
    cash_flow_type: str
    transfer_pair_id: uuid.UUID | None = None
    is_excluded: bool
    notes: str | None = None
    plaid_pfc_primary: str | None = None


class TransactionListResponse(BaseModel):
    items: list[TransactionOut]
    total: int
    page: int
    page_size: int


class TransactionUpdateRequest(BaseModel):
    user_category_id: uuid.UUID | None = None
    cash_flow_type: Literal["INCOME", "EXPENSE", "TRANSFER", "INVESTMENT"] | None = None
    is_excluded: bool | None = None
    notes: str | None = None
