"""Household investment portfolio, brokerage activity, and manual sync routes (/api/v1/investments)."""

from __future__ import annotations

import uuid
from datetime import date

from fastapi import APIRouter, Body, Depends, HTTPException, Query, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.cipher import get_token_cipher
from app.core.database import get_db
from app.core.security import AuthContext, get_auth_context
from app.domain.investments import (
    compute_investment_portfolio,
    list_investment_transactions,
)
from app.models.account import Account
from app.models.enums import (
    AccountType,
    ConnectionStatus,
    SyncJobStatus,
    SyncJobType,
)
from app.models.institution import InstitutionConnection
from app.models.sync_job import SyncJob
from app.schemas.investment import (
    InvestmentPortfolioOut,
    InvestmentSyncRequest,
    InvestmentSyncResponse,
    InvestmentTransactionListResponse,
)
from app.services.integration_config_service import resolve_plaid_client_for_household
from app.services.investment_sync_service import InvestmentSyncService
from app.services.plaid_client import PlaidClientError, get_plaid_client

router = APIRouter(prefix="/investments", tags=["investments"])


@router.get(
    "/portfolio",
    response_model=InvestmentPortfolioOut,
    status_code=status.HTTP_200_OK,
)
async def get_investment_portfolio(
    currency: str | None = Query(default=None),
    auth: AuthContext = Depends(get_auth_context),
    db: AsyncSession = Depends(get_db),
) -> InvestmentPortfolioOut:
    """Return exact Decimal portfolio KPIs, asset allocation, account rollups, and holdings."""
    data = await compute_investment_portfolio(db, auth.household.id, currency=currency)
    return InvestmentPortfolioOut(**data)


@router.get(
    "/transactions",
    response_model=InvestmentTransactionListResponse,
    status_code=status.HTTP_200_OK,
)
async def get_investment_transactions(
    account_id: uuid.UUID | None = Query(default=None),
    inv_type: str | None = Query(default=None),
    asset_class: str | None = Query(default=None),
    start_date: date | None = Query(default=None),
    end_date: date | None = Query(default=None),
    search: str | None = Query(default=None),
    currency: str | None = Query(default=None),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=50, ge=1, le=200),
    auth: AuthContext = Depends(get_auth_context),
    db: AsyncSession = Depends(get_db),
) -> InvestmentTransactionListResponse:
    """Return paginated, filtered brokerage investment transactions for the active household."""
    data = await list_investment_transactions(
        db=db,
        household_id=auth.household.id,
        account_id=account_id,
        inv_type=inv_type,
        asset_class=asset_class,
        start_date=start_date,
        end_date=end_date,
        search=search,
        currency=currency,
        page=page,
        page_size=page_size,
    )
    return InvestmentTransactionListResponse(**data)


@router.post(
    "/sync",
    response_model=InvestmentSyncResponse,
    status_code=status.HTTP_200_OK,
)
async def sync_investments(
    body: InvestmentSyncRequest | None = Body(default=None),
    auth: AuthContext = Depends(get_auth_context),
    db: AsyncSession = Depends(get_db),
) -> InvestmentSyncResponse:
    """Trigger an immediate Plaid Investments holdings + transactions sync for household connections."""
    req = body or InvestmentSyncRequest()
    backfill_days = req.backfill_days

    target_connections: list[InstitutionConnection] = []
    if req.connection_id is not None:
        conn_res = await db.execute(
            select(InstitutionConnection).where(
                InstitutionConnection.id == req.connection_id,
                InstitutionConnection.household_id == auth.household.id,
            )
        )
        connection = conn_res.scalar_one_or_none()
        if connection is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Institution connection not found",
            )
        if (
            connection.status == ConnectionStatus.DISCONNECTED.value
            or not connection.encrypted_access_token
        ):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Cannot sync investments for a disconnected institution",
            )
        target_connections = [connection]
    else:
        conn_res = await db.execute(
            select(InstitutionConnection).where(
                InstitutionConnection.household_id == auth.household.id,
                InstitutionConnection.status == ConnectionStatus.ACTIVE.value,
            )
        )
        active_conns = list(conn_res.scalars().all())

        inv_acc_res = await db.execute(
            select(Account.connection_id)
            .where(
                Account.household_id == auth.household.id,
                Account.type == AccountType.INVESTMENT.value,
                Account.connection_id.is_not(None),
            )
            .distinct()
        )
        inv_conn_ids = {cid for cid in inv_acc_res.scalars().all() if cid is not None}

        for conn in active_conns:
            products = [str(p).lower() for p in (conn.products_enabled or [])]
            if "investments" in products or conn.id in inv_conn_ids:
                target_connections.append(conn)

    plaid_client, _ = await resolve_plaid_client_for_household(db, auth.household.id)
    sync_service = InvestmentSyncService(
        plaid_client=plaid_client,
        cipher=get_token_cipher(),
    )

    connections_synced = 0
    holdings_synced = 0
    transactions_synced = 0

    try:
        for conn in target_connections:
            sync_job = SyncJob(
                id=uuid.uuid4(),
                connection_id=conn.id,
                job_type=SyncJobType.INVESTMENTS_SYNC.value,
                status=SyncJobStatus.QUEUED.value,
            )
            db.add(sync_job)
            await db.commit()

            try:
                result = await sync_service.sync_connection_investments(
                    db=db,
                    connection_id=conn.id,
                    backfill_days=backfill_days,
                    sync_job_id=sync_job.id,
                )
            except PlaidClientError as exc:
                raise HTTPException(
                    status_code=status.HTTP_502_BAD_GATEWAY,
                    detail=f"Plaid investments sync failed: {exc}",
                ) from exc

            if not result.get("skipped"):
                connections_synced += 1
                holdings_synced += int(result.get("holdings_synced", 0))
                transactions_synced += int(result.get("transactions_synced", 0))
    finally:
        if hasattr(plaid_client, "aclose"):
            await plaid_client.aclose()

    return InvestmentSyncResponse(
        connections_synced=connections_synced,
        holdings_synced=holdings_synced,
        transactions_synced=transactions_synced,
    )
