"""Unit tests for Plaid ES256 JWT / JWKS + SHA-256 raw-body webhook verification."""

from __future__ import annotations

import hashlib
import json
import time
from typing import Any

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import ec, rsa

from app.services.plaid_client import BasePlaidClient, PlaidClientError
from app.services.webhook_verifier import (
    MAX_WEBHOOK_AGE_SECONDS,
    WebhookVerificationError,
    clear_jwk_memory_cache,
    verify_plaid_webhook,
)


def _generate_es256_keypair(kid: str = "plaid-test-kid-1") -> tuple[Any, dict[str, Any]]:
    """Generate a real P-256 EC keypair and export its public JWK dictionary."""
    private_key = ec.generate_private_key(ec.SECP256R1())
    jwk_dict = jwt.algorithms.ECAlgorithm.to_jwk(
        private_key.public_key(),
        as_dict=True,
    )
    jwk_dict["kid"] = kid
    jwk_dict["alg"] = "ES256"
    jwk_dict["use"] = "sig"
    return private_key, jwk_dict


def _sign_webhook_jwt(
    private_key: Any,
    raw_body: bytes,
    *,
    kid: str = "plaid-test-kid-1",
    iat: int | None = None,
    algorithm: str = "ES256",
    include_kid: bool = True,
) -> str:
    claims: dict[str, Any] = {
        "iat": int(time.time()) if iat is None else iat,
        "request_body_sha256": hashlib.sha256(raw_body).hexdigest(),
    }
    headers: dict[str, Any] = {"alg": algorithm, "typ": "JWT"}
    if include_kid:
        headers["kid"] = kid
    token = jwt.encode(claims, private_key, algorithm=algorithm, headers=headers)
    return token if isinstance(token, str) else token.decode("utf-8")


class _StubWebhookPlaidClient(BasePlaidClient):
    """Minimal BasePlaidClient stub serving configured webhook verification JWKs."""

    def __init__(self, jwks: dict[str, dict[str, Any]]) -> None:
        self._jwks = dict(jwks)
        self.jwk_fetch_count = 0

    async def create_link_token(
        self,
        user_id: str,
        flow_type: str = "banking",
        access_token: str | None = None,
        webhook_url: str | None = None,
    ) -> dict[str, Any]:
        raise NotImplementedError

    async def exchange_public_token(self, public_token: str) -> dict[str, Any]:
        raise NotImplementedError

    async def get_accounts(self, access_token: str) -> list[dict[str, Any]]:
        raise NotImplementedError

    async def transactions_sync(
        self,
        access_token: str,
        cursor: str = "",
        count: int = 500,
    ) -> dict[str, Any]:
        raise NotImplementedError

    async def remove_item(self, access_token: str) -> dict[str, Any]:
        raise NotImplementedError

    async def get_webhook_verification_key(self, key_id: str) -> dict[str, Any]:
        self.jwk_fetch_count += 1
        if key_id not in self._jwks:
            raise PlaidClientError(
                f"Unknown webhook key id: {key_id}",
                error_code="INVALID_WEBHOOK_VERIFICATION_KEY_ID",
            )
        return self._jwks[key_id]


@pytest.fixture(autouse=True)
def _reset_jwk_cache() -> Any:
    clear_jwk_memory_cache()
    yield
    clear_jwk_memory_cache()


@pytest.mark.asyncio
async def test_valid_es256_webhook_passes_and_caches_jwk() -> None:
    kid = "plaid-kid-valid"
    private_key, public_jwk = _generate_es256_keypair(kid=kid)
    plaid_stub = _StubWebhookPlaidClient({kid: public_jwk})

    raw_body = json.dumps(
        {
            "webhook_type": "TRANSACTIONS",
            "webhook_code": "SYNC_UPDATES_AVAILABLE",
            "item_id": "item-abc-123",
            "initial_update_complete": True,
            "historical_update_complete": True,
        },
        separators=(",", ":"),
    ).encode("utf-8")
    now = int(time.time())
    token = _sign_webhook_jwt(private_key, raw_body, kid=kid, iat=now)

    claims = await verify_plaid_webhook(
        raw_body=raw_body,
        plaid_verification_header=token,
        plaid_client=plaid_stub,
    )
    assert claims["iat"] == now
    assert claims["request_body_sha256"] == hashlib.sha256(raw_body).hexdigest()
    assert plaid_stub.jwk_fetch_count == 1

    # Second call with same kid should hit process-local JWK cache
    claims_2 = await verify_plaid_webhook(
        raw_body=raw_body,
        plaid_verification_header=token,
        plaid_client=plaid_stub,
    )
    assert claims_2["request_body_sha256"] == claims["request_body_sha256"]
    assert plaid_stub.jwk_fetch_count == 1


@pytest.mark.asyncio
async def test_tampered_body_bytes_fail() -> None:
    kid = "plaid-kid-tamper"
    private_key, public_jwk = _generate_es256_keypair(kid=kid)
    plaid_stub = _StubWebhookPlaidClient({kid: public_jwk})

    original_body = b'{"webhook_type":"TRANSACTIONS","webhook_code":"SYNC_UPDATES_AVAILABLE","item_id":"item-1"}'
    tampered_body = b'{"webhook_type":"TRANSACTIONS","webhook_code":"SYNC_UPDATES_AVAILABLE","item_id":"item-2"}'
    token = _sign_webhook_jwt(private_key, original_body, kid=kid)

    with pytest.raises(WebhookVerificationError, match="SHA-256 mismatch"):
        await verify_plaid_webhook(
            raw_body=tampered_body,
            plaid_verification_header=token,
            plaid_client=plaid_stub,
        )


@pytest.mark.asyncio
async def test_expired_iat_fails() -> None:
    kid = "plaid-kid-expired"
    private_key, public_jwk = _generate_es256_keypair(kid=kid)
    plaid_stub = _StubWebhookPlaidClient({kid: public_jwk})

    raw_body = b'{"webhook_type":"ITEM","webhook_code":"ERROR","item_id":"item-1"}'
    stale_iat = int(time.time()) - (MAX_WEBHOOK_AGE_SECONDS + 15)
    token = _sign_webhook_jwt(private_key, raw_body, kid=kid, iat=stale_iat)

    with pytest.raises(WebhookVerificationError, match="replay protection window"):
        await verify_plaid_webhook(
            raw_body=raw_body,
            plaid_verification_header=token,
            plaid_client=plaid_stub,
        )


@pytest.mark.asyncio
async def test_future_iat_outside_window_fails() -> None:
    kid = "plaid-kid-future"
    private_key, public_jwk = _generate_es256_keypair(kid=kid)
    plaid_stub = _StubWebhookPlaidClient({kid: public_jwk})

    raw_body = b'{"webhook_type":"ITEM","webhook_code":"ERROR","item_id":"item-1"}'
    future_iat = int(time.time()) + (MAX_WEBHOOK_AGE_SECONDS + 15)
    token = _sign_webhook_jwt(private_key, raw_body, kid=kid, iat=future_iat)

    with pytest.raises(
        WebhookVerificationError,
        match=r"(replay protection window|not yet valid)",
    ):
        await verify_plaid_webhook(
            raw_body=raw_body,
            plaid_verification_header=token,
            plaid_client=plaid_stub,
        )


@pytest.mark.asyncio
async def test_wrong_algorithm_hs256_and_rs256_fail() -> None:
    kid = "plaid-kid-alg"
    _, public_jwk = _generate_es256_keypair(kid=kid)
    plaid_stub = _StubWebhookPlaidClient({kid: public_jwk})
    raw_body = b'{"webhook_type":"TRANSACTIONS","webhook_code":"DEFAULT_UPDATE"}'

    # 1. Symmetric HS256 downgrade attempt
    hs256_token = _sign_webhook_jwt(
        "symmetric-secret-key-for-downgrade-test",
        raw_body,
        kid=kid,
        algorithm="HS256",
    )
    with pytest.raises(WebhookVerificationError, match="Unsupported webhook JWT algorithm"):
        await verify_plaid_webhook(
            raw_body=raw_body,
            plaid_verification_header=hs256_token,
            plaid_client=plaid_stub,
        )

    # 2. Asymmetric RS256 wrong-algorithm attempt
    rsa_private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    rs256_token = _sign_webhook_jwt(
        rsa_private_key,
        raw_body,
        kid=kid,
        algorithm="RS256",
    )
    with pytest.raises(WebhookVerificationError, match="Unsupported webhook JWT algorithm"):
        await verify_plaid_webhook(
            raw_body=raw_body,
            plaid_verification_header=rs256_token,
            plaid_client=plaid_stub,
        )


@pytest.mark.asyncio
@pytest.mark.parametrize("header_value", [None, "", "   "])
async def test_missing_or_blank_header_fails(header_value: str | None) -> None:
    plaid_stub = _StubWebhookPlaidClient({})
    raw_body = b'{"webhook_type":"TRANSACTIONS"}'

    with pytest.raises(WebhookVerificationError, match="Missing Plaid-Verification header"):
        await verify_plaid_webhook(
            raw_body=raw_body,
            plaid_verification_header=header_value,
            plaid_client=plaid_stub,
        )


@pytest.mark.asyncio
async def test_missing_kid_and_wrong_signing_key_fail() -> None:
    kid = "plaid-kid-sig"
    private_key_good, public_jwk_good = _generate_es256_keypair(kid=kid)
    private_key_evil, _ = _generate_es256_keypair(kid=kid)
    plaid_stub = _StubWebhookPlaidClient({kid: public_jwk_good})
    raw_body = b'{"webhook_type":"TRANSACTIONS","webhook_code":"SYNC_UPDATES_AVAILABLE"}'

    # Missing kid header
    no_kid_token = _sign_webhook_jwt(private_key_good, raw_body, include_kid=False)
    with pytest.raises(WebhookVerificationError, match="Missing 'kid'"):
        await verify_plaid_webhook(
            raw_body=raw_body,
            plaid_verification_header=no_kid_token,
            plaid_client=plaid_stub,
        )

    # Signed with a different P-256 key than the published JWK
    forged_token = _sign_webhook_jwt(private_key_evil, raw_body, kid=kid)
    with pytest.raises(WebhookVerificationError, match="signature verification failed"):
        await verify_plaid_webhook(
            raw_body=raw_body,
            plaid_verification_header=forged_token,
            plaid_client=plaid_stub,
        )
