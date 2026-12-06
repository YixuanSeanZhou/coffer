"""Idempotent seed data for default system categories (household_id = NULL)."""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.category import Category
from app.models.enums import CategoryGroupType


@dataclass(frozen=True)
class SystemCategorySpec:
    """Definition for a built-in system category."""

    name: str
    group_type: CategoryGroupType
    icon: str
    color: str


SYSTEM_CATEGORIES: tuple[SystemCategorySpec, ...] = (
    # INCOME (Emerald / Green palette)
    SystemCategorySpec(
        name="Salary & Payroll",
        group_type=CategoryGroupType.INCOME,
        icon="briefcase",
        color="#10b981",
    ),
    SystemCategorySpec(
        name="Freelance & Consulting",
        group_type=CategoryGroupType.INCOME,
        icon="laptop",
        color="#059669",
    ),
    SystemCategorySpec(
        name="Dividends & Interest",
        group_type=CategoryGroupType.INCOME,
        icon="trending-up",
        color="#14b8a6",
    ),
    SystemCategorySpec(
        name="Refunds & Reimbursements",
        group_type=CategoryGroupType.INCOME,
        icon="rotate-ccw",
        color="#22c55e",
    ),
    SystemCategorySpec(
        name="Transfers & Wires In",
        group_type=CategoryGroupType.INCOME,
        icon="arrow-down-left",
        color="#059669",
    ),
    SystemCategorySpec(
        name="Other Income",
        group_type=CategoryGroupType.INCOME,
        icon="plus-circle",
        color="#34d399",
    ),
    # FIXED (Indigo / Blue / Violet palette)
    SystemCategorySpec(
        name="Housing & Rent",
        group_type=CategoryGroupType.FIXED,
        icon="home",
        color="#4f46e5",
    ),
    SystemCategorySpec(
        name="Utilities & Internet",
        group_type=CategoryGroupType.FIXED,
        icon="zap",
        color="#2563eb",
    ),
    SystemCategorySpec(
        name="Insurance",
        group_type=CategoryGroupType.FIXED,
        icon="shield",
        color="#3b82f6",
    ),
    SystemCategorySpec(
        name="Phone & Subscriptions",
        group_type=CategoryGroupType.FIXED,
        icon="smartphone",
        color="#6366f1",
    ),
    SystemCategorySpec(
        name="Cloud, Dev & AI Tools",
        group_type=CategoryGroupType.FIXED,
        icon="terminal",
        color="#0284c7",
    ),
    SystemCategorySpec(
        name="Debt & Loan Payments",
        group_type=CategoryGroupType.FIXED,
        icon="landmark",
        color="#7c3aed",
    ),
    SystemCategorySpec(
        name="Childcare & Education",
        group_type=CategoryGroupType.FIXED,
        icon="graduation-cap",
        color="#8b5cf6",
    ),
    # VARIABLE (Amber / Rose / Orange / Pink palette)
    SystemCategorySpec(
        name="Groceries",
        group_type=CategoryGroupType.VARIABLE,
        icon="shopping-cart",
        color="#f59e0b",
    ),
    SystemCategorySpec(
        name="Dining & Coffee",
        group_type=CategoryGroupType.VARIABLE,
        icon="utensils",
        color="#f97316",
    ),
    SystemCategorySpec(
        name="Transportation & Gas",
        group_type=CategoryGroupType.VARIABLE,
        icon="car",
        color="#ea580c",
    ),
    SystemCategorySpec(
        name="Travel & Flights",
        group_type=CategoryGroupType.VARIABLE,
        icon="plane",
        color="#0ea5e9",
    ),
    SystemCategorySpec(
        name="Shopping & Retail",
        group_type=CategoryGroupType.VARIABLE,
        icon="shopping-bag",
        color="#ec4899",
    ),
    SystemCategorySpec(
        name="Entertainment & Media",
        group_type=CategoryGroupType.VARIABLE,
        icon="film",
        color="#a855f7",
    ),
    SystemCategorySpec(
        name="Health & Fitness",
        group_type=CategoryGroupType.VARIABLE,
        icon="heart-pulse",
        color="#ef4444",
    ),
    SystemCategorySpec(
        name="Personal Care",
        group_type=CategoryGroupType.VARIABLE,
        icon="sparkles",
        color="#f43f5e",
    ),
    SystemCategorySpec(
        name="Work & Business",
        group_type=CategoryGroupType.VARIABLE,
        icon="briefcase",
        color="#14b8a6",
    ),
    SystemCategorySpec(
        name="Transfers & Wires Out",
        group_type=CategoryGroupType.VARIABLE,
        icon="arrow-up-right",
        color="#0ea5e9",
    ),
    SystemCategorySpec(
        name="Uncategorized",
        group_type=CategoryGroupType.VARIABLE,
        icon="help-circle",
        color="#64748b",
    ),
    # TRANSFER (Slate / Cool Gray palette)
    SystemCategorySpec(
        name="Internal Transfer",
        group_type=CategoryGroupType.TRANSFER,
        icon="arrow-left-right",
        color="#475569",
    ),
    SystemCategorySpec(
        name="Credit Card Payment",
        group_type=CategoryGroupType.TRANSFER,
        icon="credit-card",
        color="#64748b",
    ),
    SystemCategorySpec(
        name="Investment Transfer",
        group_type=CategoryGroupType.TRANSFER,
        icon="repeat",
        color="#94a3b8",
    ),
    # SAVINGS (Cyan / Teal palette)
    SystemCategorySpec(
        name="Emergency Fund",
        group_type=CategoryGroupType.SAVINGS,
        icon="piggy-bank",
        color="#06b6d4",
    ),
    SystemCategorySpec(
        name="Retirement Contribution",
        group_type=CategoryGroupType.SAVINGS,
        icon="shield-check",
        color="#0891b2",
    ),
    SystemCategorySpec(
        name="Brokerage Contribution",
        group_type=CategoryGroupType.SAVINGS,
        icon="bar-chart-3",
        color="#0284c7",
    ),
)


async def seed_system_categories(session: AsyncSession) -> list[Category]:
    """Idempotently upsert all default system categories (household_id IS NULL)."""
    result = await session.execute(
        select(Category).where(Category.household_id.is_(None))
    )
    existing_by_name: dict[str, Category] = {
        cat.name: cat for cat in result.scalars().all()
    }

    categories: list[Category] = []
    for spec in SYSTEM_CATEGORIES:
        existing = existing_by_name.get(spec.name)
        if existing is None:
            category = Category(
                household_id=None,
                parent_id=None,
                name=spec.name,
                group_type=spec.group_type.value,
                icon=spec.icon,
                color=spec.color,
            )
            session.add(category)
            categories.append(category)
        else:
            existing.group_type = spec.group_type.value
            existing.icon = spec.icon
            existing.color = spec.color
            categories.append(existing)

    await session.flush()
    return categories
