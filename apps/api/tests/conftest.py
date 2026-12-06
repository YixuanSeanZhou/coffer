"""Shared pytest fixtures: in-memory async SQLite, seeded categories, ASGI client, and factories."""

from __future__ import annotations

import uuid
from collections.abc import AsyncGenerator, Callable, Coroutine
from datetime import date
from decimal import Decimal
from typing import Any

import httpx
import pytest
import pytest_asyncio
from httpx import ASGITransport
from sqlalchemy import event, select
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.pool import StaticPool

import app.api.institutions as institutions_api
import app.api.webhooks as webhooks_api
import app.core.database as database_module
import app.models  # noqa: F401 - ensure all ORM tables are registered on Base.metadata
from app.core.cipher import LocalAesGcmCipher
from app.core.config import settings
from app.core.database import get_db
from app.core.security import hash_password
from app.core.seed import seed_system_categories
from app.main import app
from app.models.account import Account, AccountBalanceSnapshot
from app.models.base import Base
from app.models.category import Category
from app.models.enums import (
    AccountType,
    CashFlowType,
    ConnectionStatus,
    HouseholdRole,
)
from app.models.household import Household, HouseholdMember, User
from app.models.institution import InstitutionConnection
from app.models.transaction import Transaction

# Deterministic 32-byte (64-hex-char) AES-256-GCM test key
TEST_ENCRYPTION_KEY_HEX = (
    "0f1e2d3c4b5a69788796a5b4c3d2e1f00f1e2d3c4b5a69788796a5b4c3d2e1f0"
)


@pytest.fixture(autouse=True)
def configure_test_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    """Force deterministic mock Plaid mode, local AES-256-GCM cipher, and no external LLM."""
    monkeypatch.setattr(settings, "plaid_mode", "mock")
    monkeypatch.setattr(settings, "token_cipher_backend", "local")
    monkeypatch.setattr(settings, "token_encryption_key", TEST_ENCRYPTION_KEY_HEX)
    monkeypatch.setattr(settings, "llm_provider", "none")
    monkeypatch.setattr(settings, "llm_api_key", "")
    monkeypatch.setattr(settings, "gemini_api_key", "")
    monkeypatch.setattr(settings, "gemini_model", "gemini-3.5-flash-lite")
    monkeypatch.setattr(settings, "cookie_secure", False)


@pytest.fixture
def test_cipher() -> LocalAesGcmCipher:
    """Return a deterministic LocalAesGcmCipher bound to TEST_ENCRYPTION_KEY_HEX."""
    return LocalAesGcmCipher(key=TEST_ENCRYPTION_KEY_HEX, key_version=1)


@pytest_asyncio.fixture
async def db_engine() -> AsyncGenerator[AsyncEngine, None]:
    """Create a fresh isolated in-memory SQLite async engine per test with FK enforcement."""
    engine = create_async_engine(
        "sqlite+aiosqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
        echo=False,
    )

    @event.listens_for(engine.sync_engine, "connect")
    def _enable_sqlite_fks(dbapi_connection: Any, _connection_record: Any) -> None:
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    # Seed all default system categories (household_id IS NULL)
    bootstrap_maker = async_sessionmaker(
        bind=engine,
        class_=AsyncSession,
        expire_on_commit=False,
        autoflush=False,
    )
    async with bootstrap_maker() as seed_session:
        await seed_system_categories(seed_session)
        await seed_session.commit()

    try:
        yield engine
    finally:
        await engine.dispose()


@pytest.fixture
def session_factory(db_engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    """Return an async_sessionmaker bound to the test SQLite engine."""
    return async_sessionmaker(
        bind=db_engine,
        class_=AsyncSession,
        expire_on_commit=False,
        autoflush=False,
    )


@pytest_asyncio.fixture
async def db_session(
    session_factory: async_sessionmaker[AsyncSession],
) -> AsyncGenerator[AsyncSession, None]:
    """Yield a per-test AsyncSession backed by the isolated in-memory SQLite engine."""
    async with session_factory() as session:
        try:
            yield session
        finally:
            await session.rollback()


@pytest_asyncio.fixture
async def system_categories(db_session: AsyncSession) -> dict[str, Category]:
    """Return all seeded system categories indexed by exact name."""
    result = await db_session.execute(
        select(Category).where(Category.household_id.is_(None))
    )
    return {cat.name: cat for cat in result.scalars().all()}


@pytest_asyncio.fixture
async def api_client_factory(
    session_factory: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> AsyncGenerator[Callable[[], httpx.AsyncClient], None]:
    """Configure FastAPI overrides for test SQLite DB and yield an AsyncClient factory.

    Disables external Redis/ARQ so inline FastAPI BackgroundTasks execute deterministically
    against the shared in-memory SQLite test database.
    """

    async def _override_get_db() -> AsyncGenerator[AsyncSession, None]:
        async with session_factory() as session:
            try:
                yield session
            except Exception:
                await session.rollback()
                raise

    async def _no_redis() -> None:
        return None

    async def _no_arq(*_args: Any, **_kwargs: Any) -> bool:
        return False

    app.dependency_overrides[get_db] = _override_get_db
    monkeypatch.setattr(database_module, "async_session_maker", session_factory)
    monkeypatch.setattr(institutions_api, "async_session_maker", session_factory)
    monkeypatch.setattr(institutions_api, "_try_get_redis", _no_redis)
    monkeypatch.setattr(institutions_api, "enqueue_sync_job", _no_arq)
    monkeypatch.setattr(webhooks_api, "_try_get_redis", _no_redis)
    monkeypatch.setattr(webhooks_api, "enqueue_sync_job", _no_arq)

    created_clients: list[httpx.AsyncClient] = []

    def _make_client() -> httpx.AsyncClient:
        client = httpx.AsyncClient(
            transport=ASGITransport(app=app),
            base_url="http://testserver",
        )
        created_clients.append(client)
        return client

    try:
        yield _make_client
    finally:
        for client in created_clients:
            await client.aclose()
        app.dependency_overrides.pop(get_db, None)


@pytest_asyncio.fixture
async def api_client(
    api_client_factory: Callable[[], httpx.AsyncClient],
) -> AsyncGenerator[httpx.AsyncClient, None]:
    """Default FastAPI httpx.AsyncClient bound to the per-test SQLite DB."""
    client = api_client_factory()
    yield client


# ---------------------------------------------------------------------------
# Domain entity factory helpers
# ---------------------------------------------------------------------------


async def create_household_with_user(
    db: AsyncSession,
    *,
    email: str,
    display_name: str,
    household_name: str,
    password: str = "SuperSecret123!",
) -> tuple[User, Household]:
    """Persist a User, Household, and OWNER HouseholdMember."""
    user = User(
        id=uuid.uuid4(),
        email=email,
        password_hash=hash_password(password),
        display_name=display_name,
    )
    household = Household(
        id=uuid.uuid4(),
        name=household_name,
        base_currency="USD",
    )
    db.add(user)
    db.add(household)
    await db.flush()

    membership = HouseholdMember(
        household_id=household.id,
        user_id=user.id,
        role=HouseholdRole.OWNER.value,
    )
    db.add(membership)
    await db.commit()
    return user, household


@pytest_asyncio.fixture
async def household_a(db_session: AsyncSession) -> tuple[User, Household]:
    """Primary test household & owner user."""
    return await create_household_with_user(
        db_session,
        email="alice@example.com",
        display_name="Alice",
        household_name="Alice's Household",
    )


@pytest_asyncio.fixture
async def household_b(db_session: AsyncSession) -> tuple[User, Household]:
    """Secondary isolated test household & owner user for multi-tenant tests."""
    return await create_household_with_user(
        db_session,
        email="bob@example.com",
        display_name="Bob",
        household_name="Bob's Household",
    )


@pytest.fixture
def make_connection(
    db_session: AsyncSession,
    test_cipher: LocalAesGcmCipher,
) -> Callable[..., Coroutine[Any, Any, InstitutionConnection]]:
    """Factory fixture to create an encrypted InstitutionConnection."""

    async def _factory(
        household_id: uuid.UUID,
        user_id: uuid.UUID | None = None,
        *,
        access_token: str = "access-mock-chase-test123456",
        external_item_id: str | None = None,
        institution_id: str = "ins_56",
        institution_name: str = "Chase",
        status: str = ConnectionStatus.ACTIVE.value,
        sync_cursor: str | None = None,
    ) -> InstitutionConnection:
        conn_id = uuid.uuid4()
        encrypted = test_cipher.encrypt(access_token, aad=str(conn_id))
        conn = InstitutionConnection(
            id=conn_id,
            household_id=household_id,
            created_by_user_id=user_id,
            external_item_id=external_item_id or f"item-test-{conn_id.hex[:10]}",
            institution_id=institution_id,
            institution_name=institution_name,
            products_enabled=["transactions"],
            encrypted_access_token=encrypted.ciphertext,
            encrypted_dek=encrypted.encrypted_dek,
            iv=encrypted.iv,
            auth_tag=encrypted.auth_tag,
            key_version=encrypted.key_version,
            status=status,
            sync_cursor=sync_cursor,
        )
        db_session.add(conn)
        await db_session.commit()
        return conn

    return _factory


@pytest.fixture
def make_account(
    db_session: AsyncSession,
) -> Callable[..., Coroutine[Any, Any, Account]]:
    """Factory fixture to create an Account for a household."""

    async def _factory(
        household_id: uuid.UUID,
        *,
        name: str = "Chase Checking",
        account_type: str = AccountType.DEPOSITORY.value,
        subtype: str | None = "checking",
        current_balance: Decimal = Decimal("10000.0000"),
        available_balance: Decimal | None = None,
        credit_limit: Decimal | None = None,
        connection_id: uuid.UUID | None = None,
        external_account_id: str | None = None,
        is_hidden: bool = False,
        currency: str = "USD",
    ) -> Account:
        acc = Account(
            id=uuid.uuid4(),
            connection_id=connection_id,
            household_id=household_id,
            external_account_id=external_account_id or f"ext-acc-{uuid.uuid4().hex[:10]}",
            name=name,
            official_name=name,
            mask="1234",
            type=account_type,
            subtype=subtype,
            currency=currency,
            current_balance=current_balance,
            available_balance=available_balance,
            credit_limit=credit_limit,
            is_hidden=is_hidden,
        )
        db_session.add(acc)
        await db_session.commit()
        return acc

    return _factory


@pytest.fixture
def make_transaction(
    db_session: AsyncSession,
) -> Callable[..., Coroutine[Any, Any, Transaction]]:
    """Factory fixture to create a normalized Transaction row."""

    async def _factory(
        account_id: uuid.UUID,
        *,
        posted_date: date,
        amount: Decimal,
        raw_description: str = "TEST MERCHANT",
        merchant_name: str | None = None,
        external_tx_id: str | None = None,
        pending_transaction_id: str | None = None,
        is_pending: bool = False,
        auto_category_id: uuid.UUID | None = None,
        user_category_id: uuid.UUID | None = None,
        category_source: str | None = None,
        cash_flow_type: str | None = None,
        is_excluded: bool = False,
        notes: str | None = None,
        plaid_pfc_primary: str | None = None,
        plaid_pfc_detailed: str | None = None,
        deleted_at: Any = None,
        currency: str = "USD",
    ) -> Transaction:
        resolved_cf = cash_flow_type or (
            CashFlowType.INCOME.value if amount > 0 else CashFlowType.EXPENSE.value
        )
        tx = Transaction(
            id=uuid.uuid4(),
            account_id=account_id,
            external_tx_id=external_tx_id or f"ext-tx-{uuid.uuid4().hex[:12]}",
            pending_transaction_id=pending_transaction_id,
            authorized_date=posted_date,
            posted_date=posted_date,
            merchant_name=merchant_name,
            raw_description=raw_description,
            amount=amount,
            currency=currency,
            is_pending=is_pending,
            auto_category_id=auto_category_id,
            user_category_id=user_category_id,
            category_source=category_source,
            cash_flow_type=resolved_cf,
            is_excluded=is_excluded,
            notes=notes,
            plaid_pfc_primary=plaid_pfc_primary,
            plaid_pfc_detailed=plaid_pfc_detailed,
            deleted_at=deleted_at,
        )
        db_session.add(tx)
        await db_session.commit()
        return tx

    return _factory


@pytest.fixture
def make_balance_snapshot(
    db_session: AsyncSession,
) -> Callable[..., Coroutine[Any, Any, AccountBalanceSnapshot]]:
    """Factory fixture to create an AccountBalanceSnapshot row."""

    async def _factory(
        account_id: uuid.UUID,
        *,
        as_of_date: date,
        current_balance: Decimal,
        available_balance: Decimal | None = None,
        currency: str = "USD",
    ) -> AccountBalanceSnapshot:
        snap = AccountBalanceSnapshot(
            id=uuid.uuid4(),
            account_id=account_id,
            as_of_date=as_of_date,
            current_balance=current_balance,
            available_balance=available_balance,
            currency=currency,
        )
        db_session.add(snap)
        await db_session.commit()
        return snap

    return _factory
