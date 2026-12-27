"""Unit tests of the signing-secret cipher (add-live-account-context, design decision 2)."""

import base64

import pytest

from tokensaver.identity.secrets import (
    SecretCipher,
    SecretDecryptError,
    encode_secret,
    fingerprint,
    generate_secret,
)

KEY = bytes(range(32))


def test_a_secret_round_trips_through_the_cipher() -> None:
    secret = generate_secret()
    stored = SecretCipher(KEY).encrypt(7, secret)

    assert len(secret) == 32
    assert secret not in stored
    assert SecretCipher(KEY).decrypt(7, stored) == secret


def test_each_encryption_uses_a_fresh_nonce() -> None:
    secret = generate_secret()
    cipher = SecretCipher(KEY)

    assert cipher.encrypt(7, secret) != cipher.encrypt(7, secret)


def test_a_ciphertext_copied_to_another_tenant_does_not_decrypt() -> None:
    stored = SecretCipher(KEY).encrypt(7, generate_secret())

    with pytest.raises(SecretDecryptError):
        SecretCipher(KEY).decrypt(8, stored)


def test_a_wrong_key_does_not_decrypt() -> None:
    stored = SecretCipher(KEY).encrypt(7, generate_secret())

    with pytest.raises(SecretDecryptError) as info:
        SecretCipher(bytes(32)).decrypt(7, stored)
    assert stored.hex() not in str(info.value)


def test_encoding_and_fingerprint() -> None:
    secret = generate_secret()

    assert base64.urlsafe_b64decode(encode_secret(secret)) == secret
    assert len(fingerprint(secret)) == 64
    assert "<key hidden>" in repr(SecretCipher(KEY))


def test_the_key_must_be_32_bytes() -> None:
    with pytest.raises(ValueError, match="32 bytes"):
        SecretCipher(b"short")
