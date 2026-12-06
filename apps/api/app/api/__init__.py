"""FastAPI v1 router registry mounting all domain API modules."""

from fastapi import APIRouter

from app.api.accounts import router as accounts_router
from app.api.analytics import router as analytics_router
from app.api.assistant import router as assistant_router
from app.api.auth import router as auth_router
from app.api.categories import router as categories_router
from app.api.imports import router as imports_router
from app.api.institutions import router as institutions_router
from app.api.investments import router as investments_router
from app.api.settings import router as settings_router
from app.api.transactions import router as transactions_router
from app.api.webhooks import router as webhooks_router

api_router = APIRouter()
api_router.include_router(auth_router)
api_router.include_router(institutions_router)
api_router.include_router(webhooks_router)
api_router.include_router(accounts_router)
api_router.include_router(categories_router)
api_router.include_router(transactions_router)
api_router.include_router(analytics_router)
api_router.include_router(assistant_router)
api_router.include_router(investments_router)
api_router.include_router(imports_router)
api_router.include_router(settings_router)

__all__ = ["api_router"]
