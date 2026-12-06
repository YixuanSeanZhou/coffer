"""Guided CSV Statement Importer API routes (/api/v1/imports)."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.security import AuthContext, get_auth_context
from app.domain.csv_importer import (
    _fmt_money,
    _fmt_shares,
    build_csv_external_tx_id,
    commit_csv_import,
    find_existing_csv_external_ids,
    list_csv_presets,
    parse_csv_rows,
)
from app.models.account import Account
from app.schemas.imports import (
    CsvBankPresetOut,
    CsvCommitRequest,
    CsvCommitResponse,
    CsvDateRange,
    CsvPresetsResponse,
    CsvPreviewHoldingOut,
    CsvPreviewRequest,
    CsvPreviewResponse,
    CsvPreviewRowOut,
)

router = APIRouter(prefix="/imports", tags=["imports"])


@router.get(
    "/presets",
    response_model=CsvPresetsResponse,
    status_code=status.HTTP_200_OK,
)
async def get_csv_presets(
    _auth: AuthContext = Depends(get_auth_context),
) -> CsvPresetsResponse:
    """Return guided bank CSV export walkthroughs and parser presets."""
    presets = [CsvBankPresetOut.model_validate(item) for item in list_csv_presets()]
    return CsvPresetsResponse(presets=presets)


@router.post(
    "/csv/preview",
    response_model=CsvPreviewResponse,
    status_code=status.HTTP_200_OK,
)
async def preview_csv_import(
    body: CsvPreviewRequest,
    auth: AuthContext = Depends(get_auth_context),
    db: AsyncSession = Depends(get_db),
) -> CsvPreviewResponse:
    """Dry-run parse a CSV statement, optionally checking duplicate count against an existing account."""
    if body.account_id is not None:
        acc = (
            await db.execute(
                select(Account).where(
                    Account.id == body.account_id,
                    Account.household_id == auth.household.id,
                )
            )
        ).scalar_one_or_none()
        if acc is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Account not found",
            )

    try:
        parsed = parse_csv_rows(
            csv_text=body.csv_text,
            preset_hint=body.preset,
            invert_signs=body.invert_signs,
        )
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc

    existing_ext_ids: set[str] = set()
    duplicate_rows = 0
    if body.account_id is not None and parsed.rows:
        existing_ext_ids = await find_existing_csv_external_ids(
            db=db,
            account_id=body.account_id,
            row_hashes=[r.row_hash for r in parsed.rows],
        )
        duplicate_rows = sum(
            1
            for r in parsed.rows
            if build_csv_external_tx_id(body.account_id, r.row_hash) in existing_ext_ids
        )

    sample_rows: list[CsvPreviewRowOut] = []
    for r in parsed.rows[:20]:
        is_dup = (
            body.account_id is not None
            and build_csv_external_tx_id(body.account_id, r.row_hash) in existing_ext_ids
        )
        sample_rows.append(
            CsvPreviewRowOut(
                posted_date=r.posted_date.isoformat(),
                authorized_date=r.authorized_date.isoformat() if r.authorized_date else None,
                merchant_name=r.merchant_name,
                raw_description=r.raw_description,
                amount=_fmt_money(r.amount),
                category_hint=r.category_hint,
                type_hint=r.type_hint,
                is_duplicate=is_dup,
            )
        )

    holdings_out = [
        CsvPreviewHoldingOut(
            account_number=h.account_number,
            plan_name=h.plan_name,
            security_name=h.security_name,
            ticker_symbol=h.ticker_symbol,
            shares=_fmt_shares(h.shares),
            price=_fmt_money(h.price),
            total_value=_fmt_money(h.total_value),
            cost_basis=_fmt_money(h.cost_basis) if h.cost_basis is not None else None,
            asset_class=h.asset_class,
        )
        for h in parsed.holdings
    ]

    return CsvPreviewResponse(
        detected_preset=parsed.detected_preset,
        preset_name=parsed.preset_name,
        invert_signs_applied=parsed.invert_signs_applied,
        column_mapping=parsed.column_mapping,
        total_rows=len(parsed.rows) + parsed.skipped_rows,
        valid_rows=len(parsed.rows),
        skipped_rows=parsed.skipped_rows,
        duplicate_rows=duplicate_rows,
        warnings=parsed.warnings,
        date_range=CsvDateRange(
            min_date=parsed.min_date.isoformat() if parsed.min_date else None,
            max_date=parsed.max_date.isoformat() if parsed.max_date else None,
        ),
        total_inflows=_fmt_money(parsed.total_inflows),
        total_outflows=_fmt_money(parsed.total_outflows),
        sample_rows=sample_rows,
        holdings=holdings_out,
        total_holdings_value=_fmt_money(parsed.total_holdings_value),
        suggested_account_name=parsed.suggested_account_name,
        suggested_account_subtype=parsed.suggested_account_subtype,
    )


@router.post(
    "/csv/commit",
    response_model=CsvCommitResponse,
    status_code=status.HTTP_200_OK,
)
async def commit_csv_statement(
    body: CsvCommitRequest,
    auth: AuthContext = Depends(get_auth_context),
    db: AsyncSession = Depends(get_db),
) -> CsvCommitResponse:
    """Atomically import a CSV statement into an existing or new manual household account."""
    try:
        result = await commit_csv_import(
            db=db,
            household_id=auth.household.id,
            csv_text=body.csv_text,
            account_id=body.account_id,
            new_account=body.new_account.model_dump() if body.new_account else None,
            preset=body.preset,
            invert_signs=body.invert_signs,
        )
    except LookupError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc),
        ) from exc
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc

    return CsvCommitResponse.model_validate(result)
