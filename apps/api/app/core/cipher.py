"""Pluggable AES-256-GCM and AWS KMS envelope encryption for Plaid access tokens."""

from __future__ import annotations

import base64
import binascii
import hashlib
import os
from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Any

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from app.core.config import settings

AES_GCM_IV_BYTES = 12
AES_GCM_TAG_BYTES = 16
AES_256_KEY_BYTES = 32


@dataclass(frozen=True)
class EncryptedPayload:
    """Structured encrypted token components bound to a connection via AAD."""

    ciphertext: str
    encrypted_dek: str | None
    iv: str
    auth_tag: str
    key_version: int = 1


class TokenCipher(ABC):
    """Abstract interface for encrypting and decrypting sensitive Plaid access tokens."""

    @abstractmethod
    def encrypt(self, plaintext: str, aad: str) -> EncryptedPayload:
        """Encrypt plaintext bound to associated authenticated data (AAD)."""

    @abstractmethod
    def decrypt(self, payload: EncryptedPayload, aad: str) -> str:
        """Decrypt payload and authenticate against AAD."""


def _decode_aes256_key(raw_key: str | bytes) -> bytes:
    """Decode a 32-byte AES-256 key from raw bytes, hex, base64, or SHA-256 dev fallback."""
    if isinstance(raw_key, bytes):
        if len(raw_key) == AES_256_KEY_BYTES:
            return raw_key
        return hashlib.sha256(raw_key).digest()

    stripped = raw_key.strip()
    if not stripped:
        raise ValueError("Token encryption key must not be empty")

    # 1. Try 64-character hex string -> 32 bytes
    if len(stripped) == AES_256_KEY_BYTES * 2:
        try:
            decoded_hex = bytes.fromhex(stripped)
            if len(decoded_hex) == AES_256_KEY_BYTES:
                return decoded_hex
        except ValueError:
            pass

    # 2. Try standard or URL-safe base64 -> 32 bytes
    for decoder in (base64.b64decode, base64.urlsafe_b64decode):
        try:
            decoded_b64 = decoder(stripped)
            if len(decoded_b64) == AES_256_KEY_BYTES:
                return decoded_b64
        except (binascii.Error, ValueError):
            continue

    # 3. Deterministic SHA-256 key derivation fallback for local development
    return hashlib.sha256(stripped.encode("utf-8")).digest()


def _aesgcm_encrypt_parts(
    key: bytes,
    plaintext: str,
    aad: str,
) -> tuple[str, str, str]:
    """Encrypt UTF-8 plaintext with AES-256-GCM and return base64 (ciphertext, iv, auth_tag)."""
    iv = os.urandom(AES_GCM_IV_BYTES)
    aesgcm = AESGCM(key)
    ct_and_tag = aesgcm.encrypt(iv, plaintext.encode("utf-8"), aad.encode("utf-8"))
    ciphertext_bytes = ct_and_tag[:-AES_GCM_TAG_BYTES]
    tag_bytes = ct_and_tag[-AES_GCM_TAG_BYTES:]
    return (
        base64.b64encode(ciphertext_bytes).decode("ascii"),
        base64.b64encode(iv).decode("ascii"),
        base64.b64encode(tag_bytes).decode("ascii"),
    )


def _aesgcm_decrypt_parts(
    key: bytes,
    ciphertext_b64: str,
    iv_b64: str,
    auth_tag_b64: str,
    aad: str,
) -> str:
    """Decrypt base64 (ciphertext, iv, auth_tag) with AES-256-GCM and verify AAD."""
    ciphertext_bytes = base64.b64decode(ciphertext_b64)
    iv = base64.b64decode(iv_b64)
    tag_bytes = base64.b64decode(auth_tag_b64)

    if len(iv) != AES_GCM_IV_BYTES:
        raise ValueError(f"Invalid AES-GCM IV length: expected {AES_GCM_IV_BYTES} bytes")
    if len(tag_bytes) != AES_GCM_TAG_BYTES:
        raise ValueError(
            f"Invalid AES-GCM auth tag length: expected {AES_GCM_TAG_BYTES} bytes"
        )

    aesgcm = AESGCM(key)
    plaintext_bytes = aesgcm.decrypt(
        iv,
        ciphertext_bytes + tag_bytes,
        aad.encode("utf-8"),
    )
    return plaintext_bytes.decode("utf-8")


class LocalAesGcmCipher(TokenCipher):
    """Local AES-256-GCM cipher backed by a 32-byte key from environment configuration."""

    def __init__(
        self,
        key: str | bytes | None = None,
        *,
        key_version: int = 1,
    ) -> None:
        raw_key = settings.token_encryption_key if key is None else key
        self._key = _decode_aes256_key(raw_key)
        self._key_version = key_version

    def encrypt(self, plaintext: str, aad: str) -> EncryptedPayload:
        ciphertext_b64, iv_b64, tag_b64 = _aesgcm_encrypt_parts(
            self._key,
            plaintext,
            aad,
        )
        return EncryptedPayload(
            ciphertext=ciphertext_b64,
            encrypted_dek=None,
            iv=iv_b64,
            auth_tag=tag_b64,
            key_version=self._key_version,
        )

    def decrypt(self, payload: EncryptedPayload, aad: str) -> str:
        return _aesgcm_decrypt_parts(
            self._key,
            payload.ciphertext,
            payload.iv,
            payload.auth_tag,
            aad,
        )


class AwsKmsEnvelopeCipher(TokenCipher):
    """Production envelope encryption using AWS KMS GenerateDataKey/Decrypt + AES-256-GCM."""

    def __init__(
        self,
        kms_key_id: str | None = None,
        *,
        kms_client: Any = None,
        key_version: int = 1,
    ) -> None:
        self._kms_key_id = kms_key_id or settings.aws_kms_key_id
        self._kms_client = kms_client
        self._key_version = key_version

    def _get_kms_client(self) -> Any:
        if self._kms_client is not None:
            return self._kms_client
        try:
            import boto3  # type: ignore[import-untyped]
        except ImportError as exc:
            raise RuntimeError(
                "boto3 is required when token_cipher_backend='aws_kms'"
            ) from exc
        self._kms_client = boto3.client("kms")
        return self._kms_client

    def encrypt(self, plaintext: str, aad: str) -> EncryptedPayload:
        if not self._kms_key_id:
            raise ValueError("AWS_KMS_KEY_ID must be configured for AwsKmsEnvelopeCipher")

        kms = self._get_kms_client()
        response = kms.generate_data_key(
            KeyId=self._kms_key_id,
            KeySpec="AES_256",
            EncryptionContext={"connection_id": aad},
        )
        plaintext_dek: bytes = response["Plaintext"]
        encrypted_dek_bytes: bytes = response["CiphertextBlob"]
        try:
            ciphertext_b64, iv_b64, tag_b64 = _aesgcm_encrypt_parts(
                plaintext_dek,
                plaintext,
                aad,
            )
        finally:
            del plaintext_dek

        return EncryptedPayload(
            ciphertext=ciphertext_b64,
            encrypted_dek=base64.b64encode(encrypted_dek_bytes).decode("ascii"),
            iv=iv_b64,
            auth_tag=tag_b64,
            key_version=self._key_version,
        )

    def decrypt(self, payload: EncryptedPayload, aad: str) -> str:
        if not payload.encrypted_dek:
            raise ValueError("Missing encrypted_dek for AwsKmsEnvelopeCipher payload")

        kms = self._get_kms_client()
        encrypted_dek_bytes = base64.b64decode(payload.encrypted_dek)
        response = kms.decrypt(
            CiphertextBlob=encrypted_dek_bytes,
            EncryptionContext={"connection_id": aad},
        )
        plaintext_dek: bytes = response["Plaintext"]
        try:
            return _aesgcm_decrypt_parts(
                plaintext_dek,
                payload.ciphertext,
                payload.iv,
                payload.auth_tag,
                aad,
            )
        finally:
            del plaintext_dek


def get_token_cipher() -> TokenCipher:
    """Return the configured TokenCipher implementation."""
    if settings.token_cipher_backend == "aws_kms":
        return AwsKmsEnvelopeCipher(kms_key_id=settings.aws_kms_key_id)
    return LocalAesGcmCipher(key=settings.token_encryption_key)
