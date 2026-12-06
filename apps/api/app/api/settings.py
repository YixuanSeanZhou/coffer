"""Per-household self-hosted setup & encrypted integration settings API (/api/v1/settings)."""

from __future__ import annotations

from fastapi import APIRouter, Depends, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.security import AuthContext, get_auth_context
from app.schemas.settings import (
    IntegrationSettingsOut,
    IntegrationSettingsUpdate,
    IntegrationTestResult,
)
from app.services.integration_config_service import (
    get_integration_settings_view,
    test_gemini_credentials,
    test_plaid_credentials,
    update_integration_settings,
)

router = APIRouter(prefix="/settings", tags=["settings"])


@router.get(
    "/integrations",
    response_model=IntegrationSettingsOut,
    status_code=status.HTTP_200_OK,
)
async def get_integrations(
    auth: AuthContext = Depends(get_auth_context),
    db: AsyncSession = Depends(get_db),
) -> IntegrationSettingsOut:
    """Return active household Plaid & Gemini integration status (secrets masked)."""
    return await get_integration_settings_view(db, auth.household.id)


@router.put(
    "/integrations",
    response_model=IntegrationSettingsOut,
    status_code=status.HTTP_200_OK,
)
async def save_integrations(
    body: IntegrationSettingsUpdate,
    auth: AuthContext = Depends(get_auth_context),
    db: AsyncSession = Depends(get_db),
) -> IntegrationSettingsOut:
    """Save encrypted Plaid & Gemini credentials into Postgres for the active household."""
    return await update_integration_settings(db, auth.household.id, body)


@router.post(
    "/integrations/test-plaid",
    response_model=IntegrationTestResult,
    status_code=status.HTTP_200_OK,
)
async def test_plaid_integration(
    auth: AuthContext = Depends(get_auth_context),
    db: AsyncSession = Depends(get_db),
) -> IntegrationTestResult:
    """Live-test the active household's Plaid credentials."""
    return await test_plaid_credentials(db, auth.household.id, auth.user.id)


@router.post(
    "/integrations/test-gemini",
    response_model=IntegrationTestResult,
    status_code=status.HTTP_200_OK,
)
async def test_gemini_integration(
    auth: AuthContext = Depends(get_auth_context),
    db: AsyncSession = Depends(get_db),
) -> IntegrationTestResult:
    """Live-test the active household's Google Gemini API key."""
    return await test_gemini_credentials(db, auth.household.id)
