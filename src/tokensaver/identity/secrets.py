"""Tenant signing secrets: generation, fingerprint and encryption at rest (add-live-account-context).

Verifying an HMAC needs the secret itself, so it cannot be stored as a one-way hash. It is stored
encrypted with AES-256-GCM under CUSTOMER_SIGNING_KEY_ENCRYPTION_KEY: a 12-byte random nonce, then
the ciphertext and tag. The associated data `tenant:<id>` binds a ciphertext to its tenant row, so a
ciphertext copied to another tenant fails to decrypt.

Nothing here logs, and no exception message holds a secret, a key or a ciphertext.
"""

import base64
import hashlib
import secrets

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

SECRET_BYTES = 32
NONCE_BYTES = 12


class SecretDecryptError(Exception):
    """A stored signing secret does not decrypt with this key for this tenant."""


def generate_secret() -> bytes:
    """A new signing secret: 32 random bytes (256 bits)."""
    return secrets.token_bytes(SECRET_BYTES)


def encode_secret(secret: bytes) -> str:
    """The form a tenant receives: URL-safe base64. Its server decodes it to the raw HMAC key."""
    return base64.urlsafe_b64encode(secret).decode("ascii")


def fingerprint(secret: bytes) -> str:
    """SHA-256 hex digest of the secret, safe to show: the secret is 256 random bits."""
    return hashlib.sha256(secret).hexdigest()


def _aad(tenant_id: int) -> bytes:
    return f"tenant:{tenant_id}".encode()


class SecretCipher:
    def __init__(self, key: bytes) -> None:
        if len(key) != 32:
            raise ValueError("the encryption key must be exactly 32 bytes")
        self._aead = AESGCM(key)

    def __repr__(self) -> str:
        return "SecretCipher(<key hidden>)"

    def encrypt(self, tenant_id: int, secret: bytes) -> bytes:
        nonce = secrets.token_bytes(NONCE_BYTES)
        return nonce + self._aead.encrypt(nonce, secret, _aad(tenant_id))

    def decrypt(self, tenant_id: int, stored: bytes) -> bytes:
        nonce, sealed = stored[:NONCE_BYTES], stored[NONCE_BYTES:]
        try:
            return self._aead.decrypt(nonce, sealed, _aad(tenant_id))
        except (InvalidTag, ValueError) as exc:
            raise SecretDecryptError(
                f"the signing secret of tenant {tenant_id} does not decrypt with the "
                "configured CUSTOMER_SIGNING_KEY_ENCRYPTION_KEY"
            ) from exc
