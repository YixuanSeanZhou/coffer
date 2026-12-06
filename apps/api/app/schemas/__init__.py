"""Pydantic v2 request and response schemas matching planning/05-api-contract.md."""

from app.schemas.account import (
    AccountListResponse,
    AccountOut,
    AccountSummary,
    AccountUpdateRequest,
)
from app.schemas.analytics import (
    CashFlowResponse,
    CashFlowTrendPoint,
    CategorySpendOut,
    EnrichmentResponse,
    NetWorthHistoryPoint,
    NetWorthResponse,
    SankeyData,
    SankeyLink,
    SankeyNode,
)
from app.schemas.assistant import (
    AssistantChatRequest,
    AssistantChatResponse,
    AssistantStatusResponse,
    ChatMessage,
    CompanionAction,
    PageContext,
)
from app.schemas.auth import (
    AuthResponse,
    HouseholdOut,
    LoginRequest,
    RegisterRequest,
    UserOut,
)
from app.schemas.category import (
    CategoryCreateRequest,
    CategoryListResponse,
    CategoryOut,
)
from app.schemas.institution import (
    DisconnectResponse,
    ExchangeTokenRequest,
    ExchangeTokenResponse,
    InstitutionConnectionOut,
    InstitutionListResponse,
    LinkTokenRequest,
    LinkTokenResponse,
    SyncProgressEvent,
    SyncTriggerResponse,
)
from app.schemas.transaction import (
    TransactionListResponse,
    TransactionOut,
    TransactionUpdateRequest,
)

__all__ = [
    "RegisterRequest",
    "LoginRequest",
    "UserOut",
    "HouseholdOut",
    "AuthResponse",
    "InstitutionConnectionOut",
    "InstitutionListResponse",
    "LinkTokenRequest",
    "LinkTokenResponse",
    "ExchangeTokenRequest",
    "ExchangeTokenResponse",
    "SyncTriggerResponse",
    "DisconnectResponse",
    "SyncProgressEvent",
    "AccountOut",
    "AccountSummary",
    "AccountListResponse",
    "AccountUpdateRequest",
    "CategoryOut",
    "CategoryListResponse",
    "CategoryCreateRequest",
    "TransactionOut",
    "TransactionListResponse",
    "TransactionUpdateRequest",
    "CategorySpendOut",
    "CashFlowTrendPoint",
    "SankeyNode",
    "SankeyLink",
    "SankeyData",
    "CashFlowResponse",
    "NetWorthHistoryPoint",
    "NetWorthResponse",
    "EnrichmentResponse",
    "AssistantStatusResponse",
    "ChatMessage",
    "PageContext",
    "AssistantChatRequest",
    "CompanionAction",
    "AssistantChatResponse",
]
