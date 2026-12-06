"""Pydantic v2 request and response schemas for the Guided CSV Statement Importer (/api/v1/imports)."""

from __future__ import annotations

import uuid
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, Field, field_validator, model_validator


class CsvBankPresetOut(BaseModel):
    """Bank CSV export walkthrough and parser metadata."""

    id: str
    name: str
    account_type: Literal["DEPOSITORY", "CREDIT", "INVESTMENT", "LOAN"]
    export_steps: list[str]
    notes: str
    sample_headers: list[str]
    default_invert_signs: bool = False


class CsvPresetsResponse(BaseModel):
    """Response for GET /api/v1/imports/presets."""

    presets: list[CsvBankPresetOut]


class CsvPreviewRequest(BaseModel):
    """Dry-run CSV preview payload sent to POST /api/v1/imports/csv/preview."""

    csv_text: str = Field(..., min_length=1, max_length=10_000_000)
    preset: str | None = None
    invert_signs: bool | None = None
    account_id: uuid.UUID | None = None


class CsvDateRange(BaseModel):
    """Inclusive min/max posted date range parsed from a CSV statement."""

    min_date: str | None = None
    max_date: str | None = None


class CsvPreviewRowOut(BaseModel):
    """Normalized preview row returned in CsvPreviewResponse.sample_rows."""

    posted_date: str
    authorized_date: str | None = None
    merchant_name: str | None = None
    raw_description: str
    amount: str
    category_hint: str | None = None
    type_hint: str | None = None
    is_duplicate: bool = False


class CsvPreviewHoldingOut(BaseModel):
    """Normalized investment holding row extracted from a brokerage/401(k) CSV."""

    account_number: str | None = None
    plan_name: str | None = None
    security_name: str
    ticker_symbol: str | None = None
    shares: str
    price: str
    total_value: str
    cost_basis: str | None = None
    asset_class: str


class CsvPreviewResponse(BaseModel):
    """Structured dry-run parse summary for a CSV statement."""

    detected_preset: str
    preset_name: str
    invert_signs_applied: bool
    column_mapping: dict[str, str | None]
    total_rows: int
    valid_rows: int
    skipped_rows: int
    duplicate_rows: int = 0
    warnings: list[str]
    date_range: CsvDateRange
    total_inflows: str
    total_outflows: str
    sample_rows: list[CsvPreviewRowOut]
    holdings: list[CsvPreviewHoldingOut] = Field(default_factory=list)
    total_holdings_value: str = "0.00"
    suggested_account_name: str | None = None
    suggested_account_subtype: str | None = None


class NewManualAccountInput(BaseModel):
    """Inline manual account creation payload for POST /api/v1/imports/csv/commit."""

    name: str = Field(..., min_length=1, max_length=255)
    type: Literal["DEPOSITORY", "CREDIT", "INVESTMENT", "LOAN"]
    subtype: str | None = Field(default=None, max_length=64)
    mask: str | None = Field(default=None, max_length=16)
    currency: str = Field(default="USD", min_length=3, max_length=3)
    current_balance: Decimal | None = Field(default=None)

    @field_validator("currency")
    @classmethod
    def _normalize_currency(cls, value: str) -> str:
        cleaned = value.strip().upper()
        if len(cleaned) != 3 or not cleaned.isascii() or not cleaned.isalpha():
            raise ValueError("Currency must be a valid 3-letter ISO-4217 code.")
        return cleaned


class CsvCommitRequest(BaseModel):
    """Commit payload sent to POST /api/v1/imports/csv/commit."""

    csv_text: str = Field(..., min_length=1, max_length=10_000_000)
    preset: str | None = None
    invert_signs: bool | None = None
    account_id: uuid.UUID | None = None
    new_account: NewManualAccountInput | None = None

    @model_validator(mode="after")
    def _validate_account_target(self) -> CsvCommitRequest:
        if self.account_id is None and self.new_account is None:
            raise ValueError("Either account_id or new_account must be provided.")
        if self.account_id is not None and self.new_account is not None:
            raise ValueError("Provide either account_id or new_account, not both.")
        return self


class CsvCommitResponse(BaseModel):
    """Atomic import and enrichment summary returned by POST /api/v1/imports/csv/commit."""

    account_id: uuid.UUID
    account_name: str
    preset_used: str
    rows_imported: int
    duplicates_skipped: int
    invalid_rows_skipped: int
    transfers_paired: int
    transactions_categorized: int
    holdings_imported: int = 0
    total_holdings_value: str = "0.00"
