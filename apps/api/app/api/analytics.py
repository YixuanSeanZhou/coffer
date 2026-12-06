"""Cash flow, Sankey DAG, net worth, and enrichment API routes (/api/v1/analytics)."""

from __future__ import annotations

from datetime import date, timedelta
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.security import AuthContext, get_auth_context
from app.domain.cash_flow import (
    compute_cash_flow,
    compute_net_worth,
    compute_sankey_node_transactions,
)
from app.domain.categorizer import categorize_household_transactions
from app.domain.transfer_pairing import pair_internal_transfers
from app.schemas.analytics import (
    CashFlowResponse,
    EnrichmentResponse,
    NetWorthResponse,
    SankeyNodeTransactionsResponse,
)

router = APIRouter(prefix="/analytics", tags=["analytics"])


@router.get(
    "/cash-flow",
    response_model=CashFlowResponse,
    status_code=status.HTTP_200_OK,
)
async def get_cash_flow(
    start_date: date | None = Query(default=None),
    end_date: date | None = Query(default=None),
    granularity: Literal["month", "week"] = Query(default="month"),
    currency: str | None = Query(default=None),
    auth: AuthContext = Depends(get_auth_context),
    db: AsyncSession = Depends(get_db),
) -> CashFlowResponse:
    """Compute household cash flow metrics, category breakdown, trend, and Sankey DAG."""
    effective_end = end_date or date.today()
    effective_start = start_date or (effective_end - timedelta(days=29))
    if effective_start > effective_end:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="start_date must be on or before end_date",
        )

    payload = await compute_cash_flow(
        db=db,
        household_id=auth.household.id,
        start_date=effective_start,
        end_date=effective_end,
        granularity=granularity,
        currency=currency,
    )
    return CashFlowResponse.model_validate(payload)


@router.get(
    "/cash-flow/sankey-node",
    response_model=SankeyNodeTransactionsResponse,
    status_code=status.HTTP_200_OK,
)
async def get_sankey_node_transactions(
    node_id: str = Query(..., min_length=1, max_length=128),
    start_date: date | None = Query(default=None),
    end_date: date | None = Query(default=None),
    currency: str | None = Query(default=None),
    auth: AuthContext = Depends(get_auth_context),
    db: AsyncSession = Depends(get_db),
) -> SankeyNodeTransactionsResponse:
    """Return the exact contributing transactions (or derived summary) for a Sankey node."""
    effective_end = end_date or date.today()
    effective_start = start_date or (effective_end - timedelta(days=29))
    if effective_start > effective_end:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="start_date must be on or before end_date",
        )

    try:
        payload = await compute_sankey_node_transactions(
            db=db,
            household_id=auth.household.id,
            node_id=node_id,
            start_date=effective_start,
            end_date=effective_end,
            currency=currency,
        )
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc

    return SankeyNodeTransactionsResponse.model_validate(payload)


@router.get(
    "/net-worth",
    response_model=NetWorthResponse,
    status_code=status.HTTP_200_OK,
)
async def get_net_worth(
    start_date: date | None = Query(default=None),
    end_date: date | None = Query(default=None),
    currency: str | None = Query(default=None),
    auth: AuthContext = Depends(get_auth_context),
    db: AsyncSession = Depends(get_db),
) -> NetWorthResponse:
    """Compute current net worth and carry-forward historical net worth series."""
    effective_end = end_date or date.today()
    effective_start = start_date or (effective_end - timedelta(days=180))
    if effective_start > effective_end:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="start_date must be on or before end_date",
        )

    payload = await compute_net_worth(
        db=db,
        household_id=auth.household.id,
        start_date=effective_start,
        end_date=effective_end,
        currency=currency,
    )
    return NetWorthResponse.model_validate(payload)


@router.post(
    "/run-enrichment",
    response_model=EnrichmentResponse,
    status_code=status.HTTP_200_OK,
)
async def run_enrichment(
    auth: AuthContext = Depends(get_auth_context),
    db: AsyncSession = Depends(get_db),
) -> EnrichmentResponse:
    """Trigger transfer pairing and Tier-1/Tier-2 categorization for the active household."""
    transfers_paired = await pair_internal_transfers(db, auth.household.id)
    transactions_categorized = await categorize_household_transactions(
        db, auth.household.id
    )
    await db.commit()
    return EnrichmentResponse(
        transfers_paired=transfers_paired,
        transactions_categorized=transactions_categorized,
    )
