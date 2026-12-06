"""Pydantic v2 schemas for household cash flow, Sankey DAG, and net worth analytics."""

from __future__ import annotations

from pydantic import BaseModel, Field


class CategorySpendOut(BaseModel):
    category_id: str | None = None
    name: str
    group_type: str
    color: str
    amount: str
    percent: float
    tx_count: int


class CashFlowTrendPoint(BaseModel):
    period: str
    inflows: str
    outflows: str
    net: str
    savings_rate: float


class SankeyNode(BaseModel):
    id: str
    name: str
    group: str
    color: str


class SankeyLink(BaseModel):
    source: int
    target: int
    value: float


class SankeyData(BaseModel):
    nodes: list[SankeyNode]
    links: list[SankeyLink]


class CashFlowResponse(BaseModel):
    currency: str = "USD"
    available_currencies: list[str] = Field(default_factory=lambda: ["USD"])
    start_date: str
    end_date: str
    total_inflows: str
    total_outflows: str
    fixed_expenses: str
    variable_expenses: str
    investment_outflows: str = "0.00"
    net_cash_flow: str
    savings_rate: float
    monthly_burn_rate: str
    liquid_cash: str
    runway_months: float | None = None
    by_category: list[CategorySpendOut]
    trend: list[CashFlowTrendPoint]
    sankey: SankeyData


class NetWorthHistoryPoint(BaseModel):
    date: str
    assets: str
    liabilities: str
    net_worth: str


class NetWorthResponse(BaseModel):
    currency: str = "USD"
    available_currencies: list[str] = Field(default_factory=lambda: ["USD"])
    current_net_worth: str
    total_assets: str
    total_liabilities: str
    change_amount: str
    change_percent: float
    history: list[NetWorthHistoryPoint]


class EnrichmentResponse(BaseModel):
    transfers_paired: int
    transactions_categorized: int


class SankeyNodeTransactionOut(BaseModel):
    id: str
    source: str  # "BANKING" | "INVESTMENT"
    editable: bool
    account_id: str
    account_name: str
    institution_name: str | None = None
    posted_date: str
    merchant_name: str | None = None
    raw_description: str
    amount: str
    currency: str
    is_pending: bool = False
    effective_category_id: str | None = None
    effective_category_name: str | None = None
    effective_category_group: str | None = None
    effective_category_color: str | None = None
    category_source: str = "PLAID"
    cash_flow_type: str
    is_excluded: bool = False


class SankeyDerivedSummary(BaseModel):
    total_inflows: str
    total_outflows: str
    fixed_expenses: str
    variable_expenses: str
    investment_outflows: str = "0.00"
    net_cash_flow: str


class SankeyNodeTransactionsResponse(BaseModel):
    node_id: str
    node_name: str
    node_group: str
    node_color: str
    currency: str = "USD"
    start_date: str
    end_date: str
    total_amount: str
    percent_of_inflows: float | None = None
    tx_count: int
    is_derived: bool = False
    derived_summary: SankeyDerivedSummary | None = None
    filter_category_id: str | None = None
    filter_cash_flow_type: str | None = None
    items: list[SankeyNodeTransactionOut]
