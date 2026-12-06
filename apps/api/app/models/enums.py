"""Canonical string enums shared across ORM models, services, workers, and API schemas."""

from __future__ import annotations

from enum import Enum


class HouseholdRole(str, Enum):
    OWNER = "OWNER"
    MEMBER = "MEMBER"
    VIEWER = "VIEWER"


class ConnectionStatus(str, Enum):
    PENDING_INITIAL_SYNC = "PENDING_INITIAL_SYNC"
    ACTIVE = "ACTIVE"
    REQUIRES_REAUTH = "REQUIRES_REAUTH"
    ERROR = "ERROR"
    DISCONNECTED = "DISCONNECTED"


class AccountType(str, Enum):
    DEPOSITORY = "DEPOSITORY"
    CREDIT = "CREDIT"
    INVESTMENT = "INVESTMENT"
    LOAN = "LOAN"


class CategoryGroupType(str, Enum):
    INCOME = "INCOME"
    FIXED = "FIXED"
    VARIABLE = "VARIABLE"
    TRANSFER = "TRANSFER"
    SAVINGS = "SAVINGS"


class CategorySource(str, Enum):
    PLAID = "PLAID"
    RULE = "RULE"
    AI = "AI"
    USER = "USER"


class CashFlowType(str, Enum):
    INCOME = "INCOME"
    EXPENSE = "EXPENSE"
    TRANSFER = "TRANSFER"
    INVESTMENT = "INVESTMENT"


class SecurityAssetClass(str, Enum):
    EQUITY = "EQUITY"
    ETF = "ETF"
    MUTUAL_FUND = "MUTUAL_FUND"
    CRYPTO = "CRYPTO"
    CASH = "CASH"
    DERIVATIVE = "DERIVATIVE"


class InvestmentTxType(str, Enum):
    BUY = "BUY"
    SELL = "SELL"
    CASH = "CASH"
    FEE = "FEE"
    TRANSFER = "TRANSFER"
    CANCEL = "CANCEL"


class SyncJobType(str, Enum):
    INITIAL_BACKFILL = "INITIAL_BACKFILL"
    DELTA_SYNC = "DELTA_SYNC"
    INVESTMENTS_SYNC = "INVESTMENTS_SYNC"
    MANUAL_REFRESH = "MANUAL_REFRESH"
    PERIODIC_SYNC = "PERIODIC_SYNC"


class SyncJobStatus(str, Enum):
    QUEUED = "QUEUED"
    PROCESSING = "PROCESSING"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"


class SyncProgressStage(str, Enum):
    CONNECTING = "CONNECTING"
    INITIAL_SYNC = "INITIAL_SYNC"
    HISTORICAL_BACKFILL = "HISTORICAL_BACKFILL"
    ENRICHING = "ENRICHING"
    COMPLETE = "COMPLETE"
    ERROR = "ERROR"
