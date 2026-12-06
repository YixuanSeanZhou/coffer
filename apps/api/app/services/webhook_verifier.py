"""Cryptographic ES256 JWT / JWKS + SHA-256 body verifier for Plaid webhooks."""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import time
from typing import Any

import jwt

from app.services.plaid_client import BasePlaidClient, PlaidClientError

logger = logging.getLogger(__name__)

JWK_CACHE_PREFIX = "plaid_jwk:"
JWK_CACHE_TTL_SECONDS = 86400  # 24 hours
MAX_WEBHOOK_AGE_SECONDS = 300  # 5-minute replay window

# Process-local fallback JWK cache: kid -> (jwk_dict, expires_at_epoch)
_JWK_MEMORY_CACHE: dict[str, tuple[dict[str, Any], float]] = {}


class WebhookVerificationError(Exception):
    """Raised when a Plaid webhook fails ES256 signature, replay, or SHA-256 verification."""


def clear_jwk_memory_cache() -> None:
    """Clear the in-memory JWK cache (useful for isolated unit tests)."""
    _JWK_MEMORY_CACHE.clear()


async def _get_jwk_for_kid(
    kid: str,
    plaid_client: BasePlaidClient,
    redis_client: Any = None,
) -> dict[str, Any]:
    """Fetch a Plaid webhook JWK from Redis (24h TTL), memory cache, or Plaid API."""
    cache_key = f"{JWK_CACHE_PREFIX}{kid}"
    now = time.time()

    # 1. Try Redis cache first
    if redis_client is not None:
        try:
            cached = await redis_client.get(cache_key)
            if cached:
                raw_str = cached.decode("utf-8") if isinstance(cached, bytes) else str(cached)
                parsed = json.loads(raw_str)
                if isinstance(parsed, dict):
                    return parsed
        except Exception as exc:
            logger.warning("Redis JWK cache lookup failed for kid=%s: %s", kid, exc)

    # 2. Try in-memory TTL fallback cache
    mem_entry = _JWK_MEMORY_CACHE.get(kid)
    if mem_entry is not None:
        cached_jwk, expires_at = mem_entry
        if expires_at > now:
            return cached_jwk
        _JWK_MEMORY_CACHE.pop(kid, None)

    # 3. Cache miss: fetch from Plaid /webhook_verification_key/get
    try:
        jwk_dict = await plaid_client.get_webhook_verification_key(kid)
    except PlaidClientError as exc:
        raise WebhookVerificationError(
            f"Unable to fetch Plaid webhook verification key for kid={kid!r}: {exc}"
        ) from exc

    if not isinstance(jwk_dict, dict):
        raise WebhookVerificationError(f"Invalid JWK payload returned for kid={kid!r}")

    # Populate caches
    _JWK_MEMORY_CACHE[kid] = (jwk_dict, now + JWK_CACHE_TTL_SECONDS)
    if redis_client is not None:
        try:
            await redis_client.set(
                cache_key,
                json.dumps(jwk_dict),
                ex=JWK_CACHE_TTL_SECONDS,
            )
        except Exception as exc:
            logger.warning("Redis JWK cache write failed for kid=%s: %s", kid, exc)

    return jwk_dict


async def verify_plaid_webhook(
    raw_body: bytes,
    plaid_verification_header: str | None,
    plaid_client: BasePlaidClient,
    redis_client: Any = None,
) -> dict[str, Any]:
    """Verify Plaid's ES256 JWT header, 5-minute iat replay window, and raw body SHA-256.

    Args:
        raw_body: Unparsed raw HTTP request body bytes (`await request.body()`).
        plaid_verification_header: Value of the `Plaid-Verification` HTTP header.
        plaid_client: Plaid client used to fetch JWKs on cache miss.
        redis_client: Optional async Redis client for shared 24h JWK caching.

    Returns:
        Verified JWT claims dictionary.

    Raises:
        WebhookVerificationError: If any verification step fails.
    """
    if not plaid_verification_header or not plaid_verification_header.strip():
        raise WebhookVerificationError("Missing Plaid-Verification header")

    token = plaid_verification_header.strip()

    try:
        unverified_header = jwt.get_unverified_header(token)
    except jwt.InvalidTokenError as exc:
        raise WebhookVerificationError(f"Malformed Plaid-Verification JWT header: {exc}") from exc

    alg = unverified_header.get("alg")
    if alg != "ES256":
        raise WebhookVerificationError(
            f"Unsupported webhook JWT algorithm: expected 'ES256', got {alg!r}"
        )

    kid = unverified_header.get("kid")
    if not kid or not isinstance(kid, str):
        raise WebhookVerificationError("Missing 'kid' in Plaid-Verification JWT header")

    jwk_dict = await _get_jwk_for_kid(kid, plaid_client, redis_client=redis_client)

    try:
        public_key = jwt.algorithms.ECAlgorithm.from_jwk(jwk_dict)
    except Exception as exc:
        raise WebhookVerificationError(f"Invalid EC JWK for kid={kid!r}: {exc}") from exc

    try:
        payload: dict[str, Any] = jwt.decode(
            token,
            public_key,
            algorithms=["ES256"],
            options={
                "verify_exp": False,
                "verify_iat": False,
                "require": ["iat", "request_body_sha256"],
            },
        )
    except jwt.InvalidTokenError as exc:
        raise WebhookVerificationError(
            f"Plaid webhook ES256 signature verification failed: {exc}"
        ) from exc

    # 5-minute replay protection window
    iat = payload.get("iat")
    if not isinstance(iat, (int, float)):
        raise WebhookVerificationError("Invalid 'iat' claim in Plaid webhook JWT")

    if abs(time.time() - float(iat)) > MAX_WEBHOOK_AGE_SECONDS:
        raise WebhookVerificationError(
            "Plaid webhook timestamp outside 5-minute replay protection window"
        )

    # Constant-time SHA-256 verification against exact raw request bytes
    expected_sha256 = payload.get("request_body_sha256")
    if not isinstance(expected_sha256, str):
        raise WebhookVerificationError("Missing 'request_body_sha256' claim in Plaid webhook JWT")

    computed_sha256 = hashlib.sha256(raw_body).hexdigest()
    if not hmac.compare_digest(computed_sha256, expected_sha256):
        raise WebhookVerificationError("Plaid webhook request body SHA-256 mismatch")

    return payload
