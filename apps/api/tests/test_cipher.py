"""Unit tests for AES-256-GCM token encryption, AAD binding, and tamper rejection."""

from __future__ import annotations

import base64
import os
import uuid
from typing import Any

import pytest
from cryptography.exceptions import InvalidTag

from app.core.cipher import (
    AES_GCM_IV_BYTES,
    AES_GCM_TAG_BYTES,
    AwsKmsEnvelopeCipher,
    EncryptedPayload,
    LocalAesGcmCipher,
)


def _flip_first_byte_b64(encoded: str) -> str:
    """Decode base64, flip the least-significant bit of byte 0, and re-encode."""
    raw = bytearray(base64.b64decode(encoded))
    assert len(raw) > 0
    raw[0] ^= 0x01
    return base64.b64encode(bytes(raw)).decode("ascii")


class TestLocalAesGcmCipher:
    """Verify AES-256-GCM confidentiality, integrity, and AAD binding."""

    def test_encrypt_decrypt_roundtrip(self, test_cipher: LocalAesGcmCipher) -> None:
        connection_id = str(uuid.uuid4())
        plaintext = "access-production-9f8e7d6c-5b4a-3210-fedc-ba9876543210"

        payload = test_cipher.encrypt(plaintext, aad=connection_id)

        assert payload.ciphertext != plaintext
        assert payload.encrypted_dek is None
        assert payload.key_version == 1
        assert len(base64.b64decode(payload.iv)) == AES_GCM_IV_BYTES
        assert len(base64.b64decode(payload.auth_tag)) == AES_GCM_TAG_BYTES

        decrypted = test_cipher.decrypt(payload, aad=connection_id)
        assert decrypted == plaintext

    def test_fresh_random_iv_per_encryption(
        self, test_cipher: LocalAesGcmCipher
    ) -> None:
        connection_id = str(uuid.uuid4())
        plaintext = "access-sandbox-identical-secret"

        p1 = test_cipher.encrypt(plaintext, aad=connection_id)
        p2 = test_cipher.encrypt(plaintext, aad=connection_id)

        assert p1.iv != p2.iv
        assert p1.ciphertext != p2.ciphertext
        assert test_cipher.decrypt(p1, aad=connection_id) == plaintext
        assert test_cipher.decrypt(p2, aad=connection_id) == plaintext

    def test_tampered_aad_raises_invalid_tag(
        self, test_cipher: LocalAesGcmCipher
    ) -> None:
        connection_a = str(uuid.uuid4())
        connection_b = str(uuid.uuid4())
        payload = test_cipher.encrypt("access-sandbox-token-aad", aad=connection_a)

        with pytest.raises(InvalidTag):
            test_cipher.decrypt(payload, aad=connection_b)

    def test_tampered_ciphertext_raises_invalid_tag(
        self, test_cipher: LocalAesGcmCipher
    ) -> None:
        connection_id = str(uuid.uuid4())
        payload = test_cipher.encrypt("access-sandbox-token-ct", aad=connection_id)

        tampered = EncryptedPayload(
            ciphertext=_flip_first_byte_b64(payload.ciphertext),
            encrypted_dek=payload.encrypted_dek,
            iv=payload.iv,
            auth_tag=payload.auth_tag,
            key_version=payload.key_version,
        )

        with pytest.raises(InvalidTag):
            test_cipher.decrypt(tampered, aad=connection_id)

    def test_tampered_iv_raises_invalid_tag(
        self, test_cipher: LocalAesGcmCipher
    ) -> None:
        connection_id = str(uuid.uuid4())
        payload = test_cipher.encrypt("access-sandbox-token-iv", aad=connection_id)

        tampered = EncryptedPayload(
            ciphertext=payload.ciphertext,
            encrypted_dek=payload.encrypted_dek,
            iv=_flip_first_byte_b64(payload.iv),
            auth_tag=payload.auth_tag,
            key_version=payload.key_version,
        )

        with pytest.raises(InvalidTag):
            test_cipher.decrypt(tampered, aad=connection_id)

    def test_tampered_auth_tag_raises_invalid_tag(
        self, test_cipher: LocalAesGcmCipher
    ) -> None:
        connection_id = str(uuid.uuid4())
        payload = test_cipher.encrypt("access-sandbox-token-tag", aad=connection_id)

        tampered = EncryptedPayload(
            ciphertext=payload.ciphertext,
            encrypted_dek=payload.encrypted_dek,
            iv=payload.iv,
            auth_tag=_flip_first_byte_b64(payload.auth_tag),
            key_version=payload.key_version,
        )

        with pytest.raises(InvalidTag):
            test_cipher.decrypt(tampered, aad=connection_id)

    def test_invalid_iv_or_tag_length_rejected(
        self, test_cipher: LocalAesGcmCipher
    ) -> None:
        connection_id = str(uuid.uuid4())
        payload = test_cipher.encrypt("access-sandbox-token-len", aad=connection_id)

        short_iv = EncryptedPayload(
            ciphertext=payload.ciphertext,
            encrypted_dek=None,
            iv=base64.b64encode(b"short").decode("ascii"),
            auth_tag=payload.auth_tag,
        )
        with pytest.raises(ValueError, match="Invalid AES-GCM IV length"):
            test_cipher.decrypt(short_iv, aad=connection_id)

        short_tag = EncryptedPayload(
            ciphertext=payload.ciphertext,
            encrypted_dek=None,
            iv=payload.iv,
            auth_tag=base64.b64encode(b"shorttag").decode("ascii"),
        )
        with pytest.raises(ValueError, match="Invalid AES-GCM auth tag length"):
            test_cipher.decrypt(short_tag, aad=connection_id)

    def test_wrong_key_raises_invalid_tag(self) -> None:
        cipher_1 = LocalAesGcmCipher(key=os.urandom(32))
        cipher_2 = LocalAesGcmCipher(key=os.urandom(32))
        aad = str(uuid.uuid4())

        payload = cipher_1.encrypt("access-sandbox-secret", aad=aad)
        with pytest.raises(InvalidTag):
            cipher_2.decrypt(payload, aad=aad)

    def test_key_formats_and_empty_key_validation(self) -> None:
        raw_key = os.urandom(32)
        b64_key = base64.b64encode(raw_key).decode("ascii")
        hex_key = raw_key.hex()
        aad = str(uuid.uuid4())

        c_raw = LocalAesGcmCipher(key=raw_key)
        c_b64 = LocalAesGcmCipher(key=b64_key)
        c_hex = LocalAesGcmCipher(key=hex_key)

        payload = c_raw.encrypt("cross-format-token", aad=aad)
        assert c_b64.decrypt(payload, aad=aad) == "cross-format-token"
        assert c_hex.decrypt(payload, aad=aad) == "cross-format-token"

        with pytest.raises(ValueError, match="must not be empty"):
            LocalAesGcmCipher(key="   ")


class _InMemoryKmsStub:
    """Minimal in-memory KMS stub verifying EncryptionContext binding."""

    def __init__(self) -> None:
        self._store: dict[bytes, tuple[bytes, dict[str, str]]] = {}

    def generate_data_key(
        self,
        *,
        KeyId: str,
        KeySpec: str,
        EncryptionContext: dict[str, str],
    ) -> dict[str, Any]:
        assert KeySpec == "AES_256"
        dek = os.urandom(32)
        blob = f"{KeyId}:".encode("utf-8") + os.urandom(24)
        self._store[blob] = (dek, dict(EncryptionContext))
        return {"Plaintext": dek, "CiphertextBlob": blob}

    def decrypt(
        self,
        *,
        CiphertextBlob: bytes,
        EncryptionContext: dict[str, str],
    ) -> dict[str, Any]:
        dek, expected_ctx = self._store[CiphertextBlob]
        if expected_ctx != EncryptionContext:
            raise ValueError("KMS EncryptionContext mismatch")
        return {"Plaintext": dek}


def test_aws_kms_envelope_cipher_roundtrip_and_aad_binding() -> None:
    kms = _InMemoryKmsStub()
    cipher = AwsKmsEnvelopeCipher(kms_key_id="alias/ledger-test", kms_client=kms)
    conn_a = str(uuid.uuid4())
    conn_b = str(uuid.uuid4())

    payload = cipher.encrypt("access-prod-envelope-secret", aad=conn_a)
    assert payload.encrypted_dek is not None
    assert cipher.decrypt(payload, aad=conn_a) == "access-prod-envelope-secret"

    with pytest.raises(ValueError, match="EncryptionContext mismatch"):
        cipher.decrypt(payload, aad=conn_b)
