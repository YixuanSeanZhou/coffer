"""SQLAlchemy 2.0 ORM models and canonical enums for Personal Ledger."""

from app.models.account import Account, AccountBalanceSnapshot
from app.models.base import GUID, Base, JSONBVariant, utcnow
from app.models.category import Category
from app.models.enums import (
    AccountType,
    CashFlowType,
    CategoryGroupType,
    CategorySource,
    ConnectionStatus,
    HouseholdRole,
    InvestmentTxType,
    SecurityAssetClass,
    SyncJobStatus,
    SyncJobType,
    SyncProgressStage,
)
from app.models.household import Household, HouseholdMember, User
from app.models.institution import InstitutionConnection
from app.models.integration_config import HouseholdIntegrationConfig
from app.models.investment import (
    Holding,
    HoldingSnapshot,
    InvestmentTransaction,
    Security,
)
from app.models.sync_job import SyncJob
from app.models.transaction import Transaction

__all__ = [
    # Base & portable types
    "Base",
    "GUID",
    "JSONBVariant",
    "utcnow",
    # Enums
    "HouseholdRole",
    "ConnectionStatus",
    "AccountType",
    "CategoryGroupType",
    "CategorySource",
    "CashFlowType",
    "SecurityAssetClass",
    "InvestmentTxType",
    "SyncJobType",
    "SyncJobStatus",
    "SyncProgressStage",
    # ORM Models (14 tables)
    "Household",
    "User",
    "HouseholdMember",
    "HouseholdIntegrationConfig",
    "InstitutionConnection",
    "Account",
    "AccountBalanceSnapshot",
    "Category",
    "Transaction",
    "Security",
    "Holding",
    "HoldingSnapshot",
    "InvestmentTransaction",
    "SyncJob",
]
