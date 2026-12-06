"""Pydantic v2 schemas for Plaid Investments portfolio analytics, holdings, transactions, and sync."""

from __future__ import annotations

import uuid
from datetime import date

from pydantic import BaseModel, ConfigDict, Field


class AssetAllocationOut(BaseModel):
    asset_class: str
    label: str
    market_value: str
    weight_pct: float
    holding_count: int
    color: str


class InvestmentAccountSummaryOut(BaseModel):
    account_id: uuid.UUID
    account_name: str
    institution_name: str | None = None
    subtype: str | None = None
    mask: str | None = None
    is_retirement: bool = False
    market_value: str
    cost_basis: str | None = None
    unrealized_gain: str | None = None
    unrealized_gain_pct: float | None = None
    trailing_12m_dividends: str = "0.00"
    holding_count: int


class HoldingOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    account_id: uuid.UUID
    account_name: str
    institution_name: str | None = None
    is_retirement: bool = False
    security_id: uuid.UUID
    ticker_symbol: str | None = None
    security_name: str
    asset_class: str
    allocation_bucket: str | None = None
    quantity: str
    institution_price: str
    market_value: str
    cost_basis: str | None = None
    unrealized_gain: str | None = None
    unrealized_gain_pct: float | None = None
    weight_pct: float
    currency: str


class InvestmentPortfolioOut(BaseModel):
    currency: str = "USD"
    available_currencies: list[str] = Field(default_factory=lambda: ["USD"])
    total_market_value: str
    total_cost_basis: str | None = None
    total_unrealized_gain: str | None = None
    total_unrealized_gain_pct: float | None = None
    holdings_missing_cost_basis: int
    trailing_12m_dividends: str
    by_asset_class: list[AssetAllocationOut]
    by_account: list[InvestmentAccountSummaryOut]
    holdings: list[HoldingOut]


class InvestmentTransactionOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    account_id: uuid.UUID
    account_name: str
    institution_name: str | None = None
    is_retirement: bool = False
    security_id: uuid.UUID | None = None
    ticker_symbol: str | None = None
    security_name: str | None = None
    asset_class: str | None = None
    date: date
    name: str
    inv_type: str
    inv_subtype: str | None = None
    quantity: str | None = None
    price: str | None = None
    fees: str | None = None
    amount: str
    currency: str


class InvestmentTransactionListResponse(BaseModel):
    items: list[InvestmentTransactionOut]
    total: int
    page: int
    page_size: int


class InvestmentSyncRequest(BaseModel):
    connection_id: uuid.UUID | None = None
    backfill_days: int = Field(default=365, ge=1, le=730)


class InvestmentSyncResponse(BaseModel):
    connections_synced: int
    holdings_synced: int
    transactions_synced: int
