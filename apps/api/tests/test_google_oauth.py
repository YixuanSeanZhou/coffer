"""Unit and integration tests for Google OAuth 2.0 (PKCE) sign-in flow."""

from __future__ import annotations

from urllib.parse import parse_qs, urlparse

import httpx
import pytest
import respx

from app.api.auth import GOOGLE_AUTH_URL, GOOGLE_STATE_COOKIE_NAME, GOOGLE_TOKEN_URL, GOOGLE_USERINFO_URL
from app.core.config import settings


@pytest.mark.asyncio
async def test_auth_providers_reflects_google_config(
    api_client: httpx.AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "enable_google_auth", False)
    monkeypatch.setattr(settings, "google_client_id", "test-google-client-id.apps.googleusercontent.com")
    monkeypatch.setattr(settings, "google_client_secret", "test-google-client-secret")
    resp = await api_client.get("/api/v1/auth/providers")
    assert resp.status_code == 200
    assert resp.json() == {"google_enabled": False}

    monkeypatch.setattr(settings, "enable_google_auth", True)
    resp2 = await api_client.get("/api/v1/auth/providers")
    assert resp2.status_code == 200
    assert resp2.json() == {"google_enabled": True}


@pytest.mark.asyncio
async def test_google_login_redirects_with_pkce_and_state_cookie(
    api_client: httpx.AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "enable_google_auth", True)
    monkeypatch.setattr(settings, "google_client_id", "test-google-client-id")
    monkeypatch.setattr(settings, "google_client_secret", "test-google-client-secret")
    monkeypatch.setattr(settings, "google_redirect_uri", "http://localhost:3000/api/v1/auth/google/callback")

    resp = await api_client.get("/api/v1/auth/google/login", follow_redirects=False)
    assert resp.status_code == 302
    assert GOOGLE_STATE_COOKIE_NAME in resp.cookies

    location = resp.headers["location"]
    assert location.startswith(GOOGLE_AUTH_URL)
    query = parse_qs(urlparse(location).query)
    assert query["client_id"] == ["test-google-client-id"]
    assert query["redirect_uri"] == ["http://localhost:3000/api/v1/auth/google/callback"]
    assert query["response_type"] == ["code"]
    assert query["code_challenge_method"] == ["S256"]
    assert len(query["code_challenge"][0]) >= 40
    assert len(query["state"][0]) >= 30


@pytest.mark.asyncio
async def test_google_callback_rejects_csrf_state_mismatch(
    api_client: httpx.AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "enable_google_auth", True)
    monkeypatch.setattr(settings, "google_client_id", "test-google-client-id")
    monkeypatch.setattr(settings, "google_client_secret", "test-google-client-secret")
    monkeypatch.setattr(settings, "google_redirect_uri", "http://localhost:3000/api/v1/auth/google/callback")

    login_resp = await api_client.get("/api/v1/auth/google/login", follow_redirects=False)
    assert login_resp.status_code == 302

    cb_resp = await api_client.get(
        "/api/v1/auth/google/callback",
        params={"code": "fake-code", "state": "wrong-csrf-state"},
        follow_redirects=False,
    )
    assert cb_resp.status_code == 302
    assert "/login?error=" in cb_resp.headers["location"]
    assert "ledger_session" not in cb_resp.cookies


@pytest.mark.asyncio
async def test_google_oauth_full_provision_relogin_and_password_guard(
    api_client: httpx.AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "enable_google_auth", True)
    monkeypatch.setattr(settings, "google_client_id", "test-google-client-id")
    monkeypatch.setattr(settings, "google_client_secret", "test-google-client-secret")
    monkeypatch.setattr(settings, "google_redirect_uri", "http://localhost:3000/api/v1/auth/google/callback")

    login_resp = await api_client.get("/api/v1/auth/google/login", follow_redirects=False)
    assert login_resp.status_code == 302
    state = parse_qs(urlparse(login_resp.headers["location"]).query)["state"][0]

    with respx.mock(assert_all_called=True) as mock_google:
        mock_google.post(GOOGLE_TOKEN_URL).mock(
            return_value=httpx.Response(200, json={"access_token": "google-access-tok-123"})
        )
        mock_google.get(GOOGLE_USERINFO_URL).mock(
            return_value=httpx.Response(
                200,
                json={
                    "sub": "google-sub-999001",
                    "email": "alex.rivera@example.com",
                    "email_verified": True,
                    "name": "Alex Rivera",
                    "picture": "https://lh3.googleusercontent.com/avatar.png",
                },
            )
        )

        cb_resp = await api_client.get(
            "/api/v1/auth/google/callback",
            params={"code": "valid-auth-code", "state": state},
            follow_redirects=False,
        )
        assert cb_resp.status_code == 302
        assert cb_resp.headers["location"] == "/"
        assert "ledger_session" in cb_resp.cookies

    # Verify /auth/me works with the newly provisioned Google user + household
    me_resp = await api_client.get("/api/v1/auth/me")
    assert me_resp.status_code == 200
    me_data = me_resp.json()
    assert me_data["user"]["email"] == "alex.rivera@example.com"
    assert me_data["user"]["display_name"] == "Alex Rivera"
    assert me_data["user"]["avatar_url"] == "https://lh3.googleusercontent.com/avatar.png"
    assert me_data["household"]["name"] == "Alex Rivera's Household"
    first_user_id = me_data["user"]["id"]
    first_hh_id = me_data["household"]["id"]

    # Password login against a Google-only account returns clean 401 (no Argon2 crash)
    pw_resp = await api_client.post(
        "/api/v1/auth/login",
        json={"email": "alex.rivera@example.com", "password": "SomePassword123!"},
    )
    assert pw_resp.status_code == 401
    assert "Google Sign-In" in pw_resp.json()["detail"]

    # Re-authenticating with Google reuses the exact same User and Household
    login_resp2 = await api_client.get("/api/v1/auth/google/login", follow_redirects=False)
    state2 = parse_qs(urlparse(login_resp2.headers["location"]).query)["state"][0]
    with respx.mock(assert_all_called=True) as mock_google:
        mock_google.post(GOOGLE_TOKEN_URL).mock(
            return_value=httpx.Response(200, json={"access_token": "google-access-tok-456"})
        )
        mock_google.get(GOOGLE_USERINFO_URL).mock(
            return_value=httpx.Response(
                200,
                json={
                    "sub": "google-sub-999001",
                    "email": "alex.rivera@example.com",
                    "email_verified": True,
                    "name": "Alex Rivera",
                    "picture": "https://lh3.googleusercontent.com/avatar-v2.png",
                },
            )
        )
        cb_resp2 = await api_client.get(
            "/api/v1/auth/google/callback",
            params={"code": "valid-auth-code-2", "state": state2},
            follow_redirects=False,
        )
        assert cb_resp2.status_code == 302
        assert cb_resp2.headers["location"] == "/"

    me_resp2 = await api_client.get("/api/v1/auth/me")
    assert me_resp2.status_code == 200
    assert me_resp2.json()["user"]["id"] == first_user_id
    assert me_resp2.json()["household"]["id"] == first_hh_id
    assert me_resp2.json()["user"]["avatar_url"] == "https://lh3.googleusercontent.com/avatar-v2.png"


@pytest.mark.asyncio
async def test_google_oauth_links_to_existing_email_password_user(
    api_client: httpx.AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "enable_google_auth", True)
    monkeypatch.setattr(settings, "google_client_id", "test-google-client-id")
    monkeypatch.setattr(settings, "google_client_secret", "test-google-client-secret")
    monkeypatch.setattr(settings, "google_redirect_uri", "http://localhost:3000/api/v1/auth/google/callback")

    reg = await api_client.post(
        "/api/v1/auth/register",
        json={
            "email": "existing@gmail.com",
            "password": "StrongPassword123!",
            "display_name": "Existing User",
            "household_name": "Existing Family",
        },
    )
    assert reg.status_code == 201
    existing_user_id = reg.json()["user"]["id"]
    existing_hh_id = reg.json()["household"]["id"]

    await api_client.post("/api/v1/auth/logout")

    login_resp = await api_client.get("/api/v1/auth/google/login", follow_redirects=False)
    state = parse_qs(urlparse(login_resp.headers["location"]).query)["state"][0]
    with respx.mock(assert_all_called=True) as mock_google:
        mock_google.post(GOOGLE_TOKEN_URL).mock(
            return_value=httpx.Response(200, json={"access_token": "google-access-tok-link"})
        )
        mock_google.get(GOOGLE_USERINFO_URL).mock(
            return_value=httpx.Response(
                200,
                json={
                    "sub": "google-sub-linked-777",
                    "email": "existing@gmail.com",
                    "email_verified": True,
                    "name": "Existing User",
                },
            )
        )
        cb_resp = await api_client.get(
            "/api/v1/auth/google/callback",
            params={"code": "link-code", "state": state},
            follow_redirects=False,
        )
        assert cb_resp.status_code == 302
        assert cb_resp.headers["location"] == "/"

    me_resp = await api_client.get("/api/v1/auth/me")
    assert me_resp.status_code == 200
    assert me_resp.json()["user"]["id"] == existing_user_id
    assert me_resp.json()["household"]["id"] == existing_hh_id
