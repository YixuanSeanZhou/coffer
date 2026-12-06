"""Authentication, Argon2id password hashing, HS256 JWT sessions, and FastAPI auth dependencies."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError
from fastapi import Depends, HTTPException, Request, Response, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.database import get_db
from app.models.household import Household, HouseholdMember, User

SESSION_COOKIE_NAME = "ledger_session"
SESSION_MAX_AGE_SECONDS = 7 * 86400  # 7 days
JWT_ALGORITHM = "HS256"

_password_hasher = PasswordHasher()


def hash_password(password: str) -> str:
    """Hash a plaintext password using Argon2id."""
    return _password_hasher.hash(password)


def verify_password(password: str, password_hash: str) -> bool:
    """Verify a plaintext password against a stored Argon2id hash."""
    if not password or not password_hash:
        return False
    try:
        return bool(_password_hasher.verify(password_hash, password))
    except (VerifyMismatchError, InvalidHashError, VerificationError):
        return False


def create_session_token(user_id: uuid.UUID, household_id: uuid.UUID) -> str:
    """Create a signed HS256 JWT session token valid for 7 days."""
    now = datetime.now(timezone.utc)
    expire_delta = timedelta(hours=settings.session_expire_hours)
    payload: dict[str, Any] = {
        "sub": str(user_id),
        "user_id": str(user_id),
        "household_id": str(household_id),
        "iat": int(now.timestamp()),
        "exp": int((now + expire_delta).timestamp()),
    }
    token = jwt.encode(payload, settings.session_secret, algorithm=JWT_ALGORITHM)
    return token if isinstance(token, str) else token.decode("utf-8")


def decode_session_token(token: str) -> dict[str, Any]:
    """Decode and verify an HS256 JWT session token."""
    return jwt.decode(
        token,
        settings.session_secret,
        algorithms=[JWT_ALGORITHM],
        options={"require": ["sub", "household_id", "exp"]},
    )


def set_session_cookie(response: Response, token: str) -> None:
    """Attach the HttpOnly SameSite=Lax session cookie to an HTTP response."""
    response.set_cookie(
        key=SESSION_COOKIE_NAME,
        value=token,
        httponly=True,
        samesite="lax",
        secure=settings.cookie_secure,
        path="/",
        max_age=SESSION_MAX_AGE_SECONDS,
    )


def clear_session_cookie(response: Response) -> None:
    """Clear the session cookie on logout."""
    response.delete_cookie(
        key=SESSION_COOKIE_NAME,
        path="/",
        httponly=True,
        samesite="lax",
        secure=settings.cookie_secure,
    )


@dataclass(frozen=True)
class AuthContext:
    """Authenticated user, active household tenant, and membership role."""

    user: User
    household: Household
    role: str


async def get_auth_context(
    request: Request,
    db: AsyncSession = Depends(get_db),
) -> AuthContext:
    """Validate the ledger_session HttpOnly cookie and load User + Household context."""
    unauthorized = HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Authentication required",
    )

    token = request.cookies.get(SESSION_COOKIE_NAME)
    if not token:
        raise unauthorized

    try:
        payload = decode_session_token(token)
        user_id = uuid.UUID(str(payload["sub"]))
        household_id = uuid.UUID(str(payload["household_id"]))
    except (jwt.InvalidTokenError, KeyError, ValueError, TypeError) as exc:
        raise unauthorized from exc

    stmt = (
        select(User, Household, HouseholdMember)
        .join(HouseholdMember, HouseholdMember.user_id == User.id)
        .join(Household, Household.id == HouseholdMember.household_id)
        .where(
            User.id == user_id,
            Household.id == household_id,
        )
    )
    result = await db.execute(stmt)
    row = result.first()
    if row is None:
        raise unauthorized

    user, household, membership = row
    return AuthContext(user=user, household=household, role=membership.role)
