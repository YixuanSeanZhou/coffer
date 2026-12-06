"""System and household-custom categories API routes (/api/v1/categories)."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.security import AuthContext, get_auth_context
from app.core.seed import seed_system_categories
from app.models.category import Category
from app.schemas.category import (
    CategoryCreateRequest,
    CategoryListResponse,
    CategoryOut,
)

router = APIRouter(prefix="/categories", tags=["categories"])


@router.get("", response_model=CategoryListResponse, status_code=status.HTTP_200_OK)
async def list_categories(
    auth: AuthContext = Depends(get_auth_context),
    db: AsyncSession = Depends(get_db),
) -> CategoryListResponse:
    """List built-in system categories plus custom categories for the active household."""
    stmt = (
        select(Category)
        .where(
            or_(
                Category.household_id.is_(None),
                Category.household_id == auth.household.id,
            )
        )
        .order_by(Category.group_type.asc(), Category.name.asc())
    )
    categories = list((await db.execute(stmt)).scalars().all())
    if not any(c.household_id is None for c in categories):
        await seed_system_categories(db)
        await db.commit()
        categories = list((await db.execute(stmt)).scalars().all())

    return CategoryListResponse(
        categories=[CategoryOut.model_validate(cat) for cat in categories]
    )


@router.post("", response_model=CategoryOut, status_code=status.HTTP_201_CREATED)
async def create_category(
    body: CategoryCreateRequest,
    auth: AuthContext = Depends(get_auth_context),
    db: AsyncSession = Depends(get_db),
) -> CategoryOut:
    """Create a custom category scoped strictly to the authenticated household."""
    name = body.name.strip()
    if not name:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Category name must not be blank",
        )

    if body.parent_id is not None:
        parent_result = await db.execute(
            select(Category).where(
                Category.id == body.parent_id,
                or_(
                    Category.household_id.is_(None),
                    Category.household_id == auth.household.id,
                ),
            )
        )
        if parent_result.scalar_one_or_none() is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Parent category not found",
            )

    dup_result = await db.execute(
        select(Category).where(
            Category.household_id == auth.household.id,
            func.lower(Category.name) == name.lower(),
        )
    )
    if dup_result.scalar_one_or_none() is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="A category with this name already exists in your household",
        )

    category = Category(
        household_id=auth.household.id,
        parent_id=body.parent_id,
        name=name,
        group_type=body.group_type,
        icon=body.icon,
        color=body.color,
    )
    db.add(category)
    await db.commit()
    await db.refresh(category)
    return CategoryOut.model_validate(category)
