"""Authentication API routes (/api/v1/auth) with Argon2id + Google OAuth 2.0 (PKCE) + HttpOnly JWT sessions."""

from __future__ import annotations

import base64
import hashlib
import hmac
import logging
import secrets
from datetime import datetime, timedelta, timezone
from urllib.parse import urlencode, urlparse

import httpx
import jwt
from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from fastapi.responses import RedirectResponse
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.database import get_db
from app.core.security import (
    AuthContext,
    clear_session_cookie,
    create_session_token,
    get_auth_context,
    hash_password,
    set_session_cookie,
    verify_password,
)
from app.models.enums import HouseholdRole
from app.models.household import Household, HouseholdMember, User
from app.schemas.auth import (
    AuthProvidersOut,
    AuthResponse,
    HouseholdOut,
    LoginRequest,
    RegisterRequest,
    UserOut,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/auth", tags=["auth"])

GOOGLE_AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
GOOGLE_TOKEN_URL = "https://oauth2.googleapis.com/token"
GOOGLE_USERINFO_URL = "https://openidconnect.googleapis.com/v1/userinfo"
GOOGLE_STATE_COOKIE_NAME = "google_oauth_state"


def _is_google_enabled() -> bool:
    return bool(
        settings.enable_google_auth
        and settings.google_client_id.strip()
        and settings.google_client_secret.strip()
    )


def _resolve_public_origin(request: Request) -> str:
    """Resolve the browser-facing origin even when proxied behind Next.js BFF or Cloudflare."""
    fwd_host = request.headers.get("x-forwarded-host")
    fwd_proto = request.headers.get("x-forwarded-proto")
    if fwd_host:
        host = fwd_host.split(",")[0].strip()
        proto = (fwd_proto.split(",")[0].strip() if fwd_proto else "https")
        if host.startswith("localhost") or host.startswith("127.0.0.1"):
            proto = fwd_proto.split(",")[0].strip() if fwd_proto else "http"
        return f"{proto}://{host}"

    referer = request.headers.get("referer")
    if referer:
        parsed = urlparse(referer)
        if parsed.scheme and parsed.netloc:
            return f"{parsed.scheme}://{parsed.netloc}"

    host = request.headers.get("host", "localhost:3000")
    if host.startswith("api:"):
        return "http://localhost:3000"
    scheme = request.url.scheme or "http"
    return f"{scheme}://{host}"


def _resolve_google_redirect_uri(request: Request) -> str:
    if settings.google_redirect_uri.strip():
        return settings.google_redirect_uri.strip()
    origin = _resolve_public_origin(request)
    return f"{origin}{settings.api_v1_prefix}/auth/google/callback"


def _build_pkce_pair() -> tuple[str, str]:
    verifier = secrets.token_urlsafe(48)
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
    return verifier, challenge


def _encode_oauth_state_cookie(state: str, code_verifier: str, redirect_uri: str) -> str:
    now = datetime.now(timezone.utc)
    payload = {
        "state": state,
        "code_verifier": code_verifier,
        "redirect_uri": redirect_uri,
        "iat": int(now.timestamp()),
        "exp": int((now + timedelta(minutes=10)).timestamp()),
    }
    return jwt.encode(payload, settings.session_secret, algorithm="HS256")


def _decode_oauth_state_cookie(token: str) -> dict[str, str]:
    return jwt.decode(token, settings.session_secret, algorithms=["HS256"])


def _error_redirect(reason: str) -> RedirectResponse:
    return RedirectResponse(
        url=f"/login?{urlencode({'error': reason})}",
        status_code=status.HTTP_302_FOUND,
    )


async def _find_or_create_default_household(
    db: AsyncSession,
    user: User,
) -> Household:
    hh_result = await db.execute(
        select(Household)
        .join(HouseholdMember, HouseholdMember.household_id == Household.id)
        .where(HouseholdMember.user_id == user.id)
        .order_by(HouseholdMember.joined_at.asc())
        .limit(1)
    )
    household = hh_result.scalar_one_or_none()
    if household is not None:
        return household

    household = Household(name=f"{user.display_name}'s Household", base_currency="USD")
    db.add(household)
    await db.flush()
    db.add(
        HouseholdMember(
            household_id=household.id,
            user_id=user.id,
            role=HouseholdRole.OWNER.value,
        )
    )
    return household


@router.get("/providers", response_model=AuthProvidersOut, status_code=status.HTTP_200_OK)
async def get_auth_providers() -> AuthProvidersOut:
    """Return enabled sign-in providers for the login/register UI."""
    return AuthProvidersOut(google_enabled=_is_google_enabled())


@router.get("/google/login")
async def google_login(request: Request) -> RedirectResponse:
    """Start Google OAuth 2.0 Authorization Code + PKCE flow."""
    if not _is_google_enabled():
        return _error_redirect(
            "Google Sign-In is not configured yet. Add GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET to .env."
        )

    state = secrets.token_urlsafe(32)
    code_verifier, code_challenge = _build_pkce_pair()
    redirect_uri = _resolve_google_redirect_uri(request)

    params = {
        "client_id": settings.google_client_id.strip(),
        "redirect_uri": redirect_uri,
        "response_type": "code",
        "scope": "openid email profile",
        "state": state,
        "code_challenge": code_challenge,
        "code_challenge_method": "S256",
        "prompt": "select_account",
    }
    google_url = f"{GOOGLE_AUTH_URL}?{urlencode(params)}"

    redirect = RedirectResponse(url=google_url, status_code=status.HTTP_302_FOUND)
    state_jwt = _encode_oauth_state_cookie(state, code_verifier, redirect_uri)
    redirect.set_cookie(
        key=GOOGLE_STATE_COOKIE_NAME,
        value=state_jwt,
        httponly=True,
        samesite="lax",
        secure=settings.cookie_secure,
        path="/",
        max_age=600,
    )
    return redirect


@router.get("/google/callback")
async def google_callback(
    request: Request,
    code: str | None = None,
    state: str | None = None,
    error: str | None = None,
    db: AsyncSession = Depends(get_db),
) -> RedirectResponse:
    """Complete Google OAuth 2.0 callback, link/provision user & household, and issue ledger_session cookie."""
    if error:
        resp = _error_redirect(f"Google sign-in was cancelled or denied ({error}).")
        resp.delete_cookie(key=GOOGLE_STATE_COOKIE_NAME, path="/")
        return resp

    if not _is_google_enabled():
        return _error_redirect("Google Sign-In is not configured on the server.")

    raw_cookie = request.cookies.get(GOOGLE_STATE_COOKIE_NAME)
    if not raw_cookie or not code or not state:
        resp = _error_redirect("Invalid or expired Google OAuth session. Please try again.")
        resp.delete_cookie(key=GOOGLE_STATE_COOKIE_NAME, path="/")
        return resp

    try:
        saved = _decode_oauth_state_cookie(raw_cookie)
    except jwt.PyJWTError:
        resp = _error_redirect("Google OAuth state expired. Please sign in again.")
        resp.delete_cookie(key=GOOGLE_STATE_COOKIE_NAME, path="/")
        return resp

    expected_state = saved.get("state", "")
    code_verifier = saved.get("code_verifier", "")
    redirect_uri = saved.get("redirect_uri", "")
    if not expected_state or not hmac.compare_digest(expected_state, state):
        resp = _error_redirect("OAuth CSRF state mismatch. Please try again.")
        resp.delete_cookie(key=GOOGLE_STATE_COOKIE_NAME, path="/")
        return resp

    # Exchange authorization code + PKCE verifier with Google server-to-server
    try:
        async with httpx.AsyncClient(timeout=15.0) as client:
            token_resp = await client.post(
                GOOGLE_TOKEN_URL,
                data={
                    "client_id": settings.google_client_id.strip(),
                    "client_secret": settings.google_client_secret.strip(),
                    "code": code,
                    "code_verifier": code_verifier,
                    "grant_type": "authorization_code",
                    "redirect_uri": redirect_uri,
                },
                headers={"Accept": "application/json"},
            )
            if token_resp.status_code != 200:
                logger.warning(
                    "Google token exchange failed (%s): %s",
                    token_resp.status_code,
                    token_resp.text,
                )
                resp = _error_redirect("Failed to verify authorization code with Google.")
                resp.delete_cookie(key=GOOGLE_STATE_COOKIE_NAME, path="/")
                return resp

            token_data = token_resp.json()
            google_access_token = token_data.get("access_token")
            if not google_access_token:
                resp = _error_redirect("Google did not return an access token.")
                resp.delete_cookie(key=GOOGLE_STATE_COOKIE_NAME, path="/")
                return resp

            userinfo_resp = await client.get(
                GOOGLE_USERINFO_URL,
                headers={"Authorization": f"Bearer {google_access_token}"},
            )
            if userinfo_resp.status_code != 200:
                logger.warning(
                    "Google userinfo fetch failed (%s): %s",
                    userinfo_resp.status_code,
                    userinfo_resp.text,
                )
                resp = _error_redirect("Could not fetch your Google profile.")
                resp.delete_cookie(key=GOOGLE_STATE_COOKIE_NAME, path="/")
                return resp

            profile = userinfo_resp.json()
    except httpx.HTTPError as exc:
        logger.warning("Network error during Google OAuth callback: %s", exc)
        resp = _error_redirect("Network error communicating with Google. Please try again.")
        resp.delete_cookie(key=GOOGLE_STATE_COOKIE_NAME, path="/")
        return resp

    google_sub = str(profile.get("sub") or "").strip()
    email = str(profile.get("email") or "").strip().lower()
    email_verified = bool(profile.get("email_verified"))
    display_name = (
        str(profile.get("name") or "").strip()
        or (email.split("@")[0] if "@" in email else "Member")
    )
    avatar_url = str(profile.get("picture") or "").strip() or None

    if not google_sub or not email or not email_verified:
        resp = _error_redirect("Your Google account must have a verified email address.")
        resp.delete_cookie(key=GOOGLE_STATE_COOKIE_NAME, path="/")
        return resp

    # 1. Look up existing user by google_sub
    user_res = await db.execute(select(User).where(User.google_sub == google_sub))
    user = user_res.scalar_one_or_none()

    # 2. If not found, link to existing account with matching verified email
    if user is None:
        email_res = await db.execute(select(User).where(User.email == email))
        user = email_res.scalar_one_or_none()
        if user is not None:
            user.google_sub = google_sub
            if avatar_url and not user.avatar_url:
                user.avatar_url = avatar_url

    # 3. Otherwise provision a new Google-authenticated user + default Household
    if user is None:
        user = User(
            email=email,
            password_hash=None,
            google_sub=google_sub,
            avatar_url=avatar_url,
            display_name=display_name,
        )
        db.add(user)
        await db.flush()
    elif avatar_url and user.avatar_url != avatar_url:
        user.avatar_url = avatar_url

    household = await _find_or_create_default_household(db, user)
    await db.commit()
    await db.refresh(user)
    await db.refresh(household)

    session_token = create_session_token(user.id, household.id)
    redirect = RedirectResponse(url="/", status_code=status.HTTP_302_FOUND)
    redirect.delete_cookie(key=GOOGLE_STATE_COOKIE_NAME, path="/")
    set_session_cookie(redirect, session_token)
    return redirect


@router.post(
    "/register",
    response_model=AuthResponse,
    status_code=status.HTTP_201_CREATED,
)
async def register(
    body: RegisterRequest,
    response: Response,
    db: AsyncSession = Depends(get_db),
) -> AuthResponse:
    """Register a new user, provision their default household, and set session cookie."""
    normalized_email = body.email.strip().lower()
    display_name = body.display_name.strip()
    if not display_name:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Display name must not be blank",
        )

    existing = await db.execute(select(User).where(User.email == normalized_email))
    if existing.scalar_one_or_none() is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="An account with this email already exists",
        )

    user = User(
        email=normalized_email,
        password_hash=hash_password(body.password),
        display_name=display_name,
    )
    household_name = (
        body.household_name.strip()
        if body.household_name and body.household_name.strip()
        else f"{display_name}'s Household"
    )
    household = Household(name=household_name, base_currency="USD")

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
    await db.refresh(user)
    await db.refresh(household)

    token = create_session_token(user.id, household.id)
    set_session_cookie(response, token)

    return AuthResponse(
        user=UserOut.model_validate(user),
        household=HouseholdOut.model_validate(household),
    )


@router.post(
    "/login",
    response_model=AuthResponse,
    status_code=status.HTTP_200_OK,
)
async def login(
    body: LoginRequest,
    response: Response,
    db: AsyncSession = Depends(get_db),
) -> AuthResponse:
    """Authenticate an existing user by email/password and set HttpOnly session cookie."""
    normalized_email = body.email.strip().lower()
    result = await db.execute(select(User).where(User.email == normalized_email))
    user = result.scalar_one_or_none()

    if user is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid email or password",
        )

    if not user.password_hash:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="This account uses Google Sign-In. Please continue with Google.",
        )

    if not verify_password(body.password, user.password_hash):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid email or password",
        )

    household = await _find_or_create_default_household(db, user)
    await db.commit()

    token = create_session_token(user.id, household.id)
    set_session_cookie(response, token)

    return AuthResponse(
        user=UserOut.model_validate(user),
        household=HouseholdOut.model_validate(household),
    )


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
async def logout(response: Response) -> None:
    """Clear the HttpOnly ledger_session cookie."""
    clear_session_cookie(response)
    return None


@router.get("/me", response_model=AuthResponse, status_code=status.HTTP_200_OK)
async def get_me(auth: AuthContext = Depends(get_auth_context)) -> AuthResponse:
    """Return the authenticated user and active household context."""
    return AuthResponse(
        user=UserOut.model_validate(auth.user),
        household=HouseholdOut.model_validate(auth.household),
    )
