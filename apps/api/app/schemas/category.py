"""Pydantic v2 schemas for system and household-custom categories."""

from __future__ import annotations

import uuid
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class CategoryOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    household_id: uuid.UUID | None = None
    parent_id: uuid.UUID | None = None
    name: str
    group_type: str
    icon: str | None = None
    color: str | None = None


class CategoryListResponse(BaseModel):
    categories: list[CategoryOut]


class CategoryCreateRequest(BaseModel):
    name: str = Field(min_length=1, max_length=128)
    group_type: Literal["INCOME", "FIXED", "VARIABLE", "TRANSFER", "SAVINGS"]
    parent_id: uuid.UUID | None = None
    icon: str | None = Field(default=None, max_length=64)
    color: str | None = Field(default=None, max_length=32)
