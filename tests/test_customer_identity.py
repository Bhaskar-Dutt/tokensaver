"""Scenarios from specs/customer-identity (add-live-account-context)."""

import base64
import io
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from typing import Any

import httpx
import pytest
from pydantic import ValidationError
from sqlalchemy import create_engine, text

from tests.fakes import (
    SIGNED_AT,
    SIGNING_KEY,
    Gateway,
    customer_headers,
    expected_customer_hash,
    give_signing_secret,
    make_settings,
    running_gateway,
    signing_clock,
    signing_settings,
)
from tokensaver import cli
from tokensaver.gateway import customer as customer_module
from tokensaver.identity import headers as identity_headers
from tokensaver.identity.headers import sign
from tokensaver.identity.secrets import SecretCipher, fingerprint, generate_secret
from tokensaver.settings import Settings

ENCRYPTION_KEY = bytes(range(32))
ENCRYPTION_KEY_TEXT = base64.urlsafe_b64encode(ENCRYPTION_KEY).decode()
SALT = "a-test-salt-that-is-32-chars-long"


# --- Signing secrets per tenant (CLI) ------------------------------------------------------


def _truncate(url: str) -> None:
    engine = create_engine(url)
    with engine.begin() as conn:
        conn.execute(text("TRUNCATE request_log, tenants RESTART IDENTITY"))
    engine.dispose()


def _tenant_row(url: str, name: str) -> dict[str, Any]:
    engine = create_engine(url)
    with engine.connect() as conn:
        row = (
            conn.execute(text("SELECT * FROM tenants WHERE name = :n"), {"n": name})
            .mappings()
            .one()
        )
    engine.dispose()
    return dict(row)


def _printed_secret(out: str) -> tuple[str, str]:
    """(secret, fingerprint) from the CLI's printout."""
    lines = out.strip().splitlines()
    return lines[-2], lines[-1].removeprefix("Fingerprint (SHA-256): ")


def _cli(url: str, *argv: str, key: str | None = ENCRYPTION_KEY_TEXT) -> int:
    settings = make_settings(database_url=url, customer_signing_key_encryption_key=key)
    return cli.run(list(argv), settings)


@pytest.mark.db
def test_a_signing_secret_is_printed_once_and_stored_encrypted(
    test_database_url: str, capsys: pytest.CaptureFixture[str]
) -> None:
    _truncate(test_database_url)
    assert _cli(test_database_url, "tenants", "create", "acme") == 0
    capsys.readouterr()

    assert _cli(test_database_url, "tenants", "create-signing-secret", "acme") == 0

    out = capsys.readouterr().out
    secret_text, digest = _printed_secret(out)
    secret = base64.urlsafe_b64decode(secret_text)
    assert len(secret) == 32
    assert out.count(secret_text) == 1 and out.count(digest) == 1
    row = _tenant_row(test_database_url, "acme")
    for column, value in row.items():
        raw = bytes(value) if isinstance(value, bytes | memoryview) else b""
        assert secret not in raw, column
        assert secret_text not in str(value), column
    assert row["signing_secret_fingerprint"] == digest
    stored = bytes(row["signing_secret_ciphertext"])
    assert SecretCipher(ENCRYPTION_KEY).decrypt(row["id"], stored) == secret
    with pytest.raises(Exception):  # noqa: B017 - any wrong key must fail
        SecretCipher(bytes(32)).decrypt(row["id"], stored)


@pytest.mark.db
def test_creating_a_second_signing_secret_fails(
    test_database_url: str, capsys: pytest.CaptureFixture[str]
) -> None:
    _truncate(test_database_url)
    _cli(test_database_url, "tenants", "create", "acme")
    _cli(test_database_url, "tenants", "create-signing-secret", "acme")
    capsys.readouterr()
    before = _tenant_row(test_database_url, "acme")

    assert _cli(test_database_url, "tenants", "create-signing-secret", "acme") == 1

    captured = capsys.readouterr()
    assert "rotate-signing-secret" in captured.err
    assert captured.out == ""
    assert _tenant_row(test_database_url, "acme") == before


@pytest.mark.db
def test_the_cli_refuses_to_store_a_secret_without_the_encryption_key(
    test_database_url: str, capsys: pytest.CaptureFixture[str]
) -> None:
    _truncate(test_database_url)
    _cli(test_database_url, "tenants", "create", "acme")
    capsys.readouterr()

    for action in ("create-signing-secret", "rotate-signing-secret"):
        assert _cli(test_database_url, "tenants", action, "acme", key=None) == 1
        captured = capsys.readouterr()
        assert "CUSTOMER_SIGNING_KEY_ENCRYPTION_KEY" in captured.err
        assert captured.out == ""
    row = _tenant_row(test_database_url, "acme")
    assert row["signing_secret_ciphertext"] is None
    assert row["signing_secret_fingerprint"] is None


# --- Signed customer headers in the gateway -------------------------------------------------

CHAT = {"messages": [{"role": "user", "content": "what is your refund policy"}]}


@asynccontextmanager
async def signing_gateway(
    settings: Settings | None = None, *, with_secret: bool = True
) -> AsyncIterator[tuple[Gateway, bytes]]:
    async with running_gateway(
        settings=settings or signing_settings(), clock=signing_clock()
    ) as gw:
        secret = await give_signing_secret(gw) if with_secret else b""
        yield gw, secret


async def post(gw: Gateway, headers: Mapping[str, str | bytes]) -> httpx.Response:
    """POST the chat as `gw`'s tenant. Header values may be raw bytes (non-ASCII ids)."""
    merged: dict[str, str | bytes] = {**gw.auth(), **headers}
    raw = [
        (k.encode(), v if isinstance(v, bytes) else v.encode())
        for k, v in merged.items()
    ]
    return await gw.client.post("/v1/chat/completions", json=CHAT, headers=raw)


def assert_rejected(response: httpx.Response) -> None:
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "invalid_customer_signature"
    assert response.json()["error"]["type"] == "invalid_request_error"


async def test_valid_signature() -> None:
    async with signing_gateway() as (gw, secret):
        response = await post(gw, customer_headers(secret, "C-0001", SIGNED_AT))

        assert response.status_code == 200
        assert len(gw.provider.calls) == 1
        (row,) = gw.usage.rows
        assert row.customer_hash == expected_customer_hash(1, "C-0001")


async def test_signatures_are_compared_in_constant_time(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[str, str]] = []

    def spy(expected: str, given: str) -> bool:
        calls.append((expected, given))
        return False  # the verdict must come from this call alone

    monkeypatch.setattr(identity_headers.hmac, "compare_digest", spy)
    async with signing_gateway() as (gw, secret):
        headers = customer_headers(secret, "C-0001")
        response = await post(gw, headers)

        assert_rejected(response)
        assert calls == [
            (headers["X-Customer-Signature"], headers["X-Customer-Signature"])
        ]
        assert gw.provider.calls == []


async def test_bad_signature() -> None:
    async with signing_gateway() as (gw, _):
        headers = customer_headers(b"another secret" * 3, "C-0001")
        response = await post(gw, headers)

        assert_rejected(response)
        assert gw.provider.calls == []
        assert headers["X-Customer-Signature"] not in response.text


async def test_expired_timestamp() -> None:
    async with signing_gateway() as (gw, secret):
        too_old = await post(gw, customer_headers(secret, "C-0001", SIGNED_AT - 301))
        too_new = await post(gw, customer_headers(secret, "C-0001", SIGNED_AT + 301))
        on_edge = await post(gw, customer_headers(secret, "C-0001", SIGNED_AT - 300))

        assert_rejected(too_old)
        assert_rejected(too_new)
        assert on_edge.status_code == 200
        assert len(gw.provider.calls) == 1


async def test_partial_customer_headers_are_rejected() -> None:
    async with signing_gateway() as (gw, secret):
        headers = customer_headers(secret, "C-0001")
        del headers["X-Customer-Signature"]
        response = await post(gw, headers)

        assert_rejected(response)
        assert gw.provider.calls == []


async def test_a_malformed_customer_id_is_rejected(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    checked: list[str] = []
    real = identity_headers.verify

    def counting_verify(*args: Any) -> None:
        checked.append("verify")
        real(*args)

    monkeypatch.setattr(customer_module, "verify", counting_verify)
    async with signing_gateway() as (gw, secret):
        for bad in ("C 0001", "C-0001.x", "Ç-0001", "A" * 65, ""):
            headers: dict[str, str | bytes] = dict(customer_headers(secret, "x"))
            headers["X-Customer-Id"] = bad.encode()
            headers["X-Customer-Signature"] = sign(
                secret, bad.encode().decode("latin-1"), SIGNED_AT
            )
            assert_rejected(await post(gw, headers))
        assert checked == []  # refused on format, before any signature check
        assert gw.provider.calls == []

        accepted = await post(gw, customer_headers(secret, "A" * 64))
        assert accepted.status_code == 200


async def test_a_static_request_with_a_bad_signature_is_rejected() -> None:
    async with signing_gateway() as (gw, secret):
        headers = customer_headers(secret, "C-0001")
        headers["X-Customer-Signature"] = "0" * 64
        response = await post(gw, headers)

        assert_rejected(response)
        assert gw.provider.calls == []


async def test_customer_headers_without_a_tenant_signing_secret_are_rejected() -> None:
    async with signing_gateway(with_secret=False) as (gw, _):
        response = await post(gw, customer_headers(b"guess" * 8, "C-0001"))

        assert_rejected(response)
        assert "no customer signing secret" in response.json()["error"]["message"]
        assert gw.provider.calls == []


async def test_customer_headers_while_signing_is_disabled_are_rejected() -> None:
    settings = make_settings(customer_signing_enabled=False)
    async with signing_gateway(settings, with_secret=False) as (gw, _):
        response = await post(gw, customer_headers(b"s" * 32, "C-0001"))

        assert_rejected(response)
        assert "not enabled" in response.json()["error"]["message"]
        assert gw.provider.calls == []


async def test_a_request_without_customer_headers_has_no_customer() -> None:
    async with signing_gateway() as (gw, _):
        response = await post(gw, {})

        assert response.status_code == 200
        assert len(gw.provider.calls) == 1
        (row,) = gw.usage.rows
        assert row.customer_hash is None
        assert row.route == "large"


async def test_a_rotated_signing_secret_stops_the_previous_one() -> None:
    async with signing_gateway() as (gw, first):
        out, err = io.StringIO(), io.StringIO()
        code = await cli.run_signing_secret(
            "rotate-signing-secret",
            "acme",
            gw.tenants,
            SecretCipher(SIGNING_KEY),
            out,
            err,
        )
        assert code == 0
        second_text, _ = _printed_secret(out.getvalue())
        second = base64.urlsafe_b64decode(second_text)

        old = await post(gw, customer_headers(first, "C-0001"))
        new = await post(gw, customer_headers(second, "C-0001"))

        assert_rejected(old)
        assert new.status_code == 200


# --- Signing secrets are never logged --------------------------------------------------------


def secret_forms(secret: bytes) -> list[str]:
    return [
        base64.urlsafe_b64encode(secret).decode(),
        base64.b64encode(secret).decode(),
        secret.hex(),
        repr(secret),
    ]


async def test_signing_secrets_never_appear_in_logs(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level("DEBUG")
    secrets: list[bytes] = []
    signatures: list[str] = []
    bodies: list[str] = []
    cli_err: list[str] = []

    async with signing_gateway() as (gw, acme_secret):
        secrets.append(acme_secret)
        await gw.tenants.create("beta")
        _, gamma_key = await gw.tenants.create("gamma")

        # CLI: create, a refused second create, a rotation, a rotation for an unknown tenant.
        cipher = SecretCipher(SIGNING_KEY)
        for action, name in (
            ("create-signing-secret", "beta"),
            ("create-signing-secret", "beta"),
            ("rotate-signing-secret", "acme"),
            ("rotate-signing-secret", "nobody"),
        ):
            out, err = io.StringIO(), io.StringIO()
            code = await cli.run_signing_secret(
                action, name, gw.tenants, cipher, out, err
            )
            cli_err.append(err.getvalue())
            if code == 0:
                printed, _ = _printed_secret(out.getvalue())
                secrets.append(base64.urlsafe_b64decode(printed))
        acme_now = secrets[-1]

        # gamma's secret is sealed with another key: decrypting it fails in the gateway.
        foreign = generate_secret()
        await gw.tenants.create_signing_secret(
            "gamma",
            lambda tid: SecretCipher(bytes(range(1, 33))).encrypt(tid, foreign),
            fingerprint(foreign),
        )
        secrets.append(foreign)

        sent = [
            customer_headers(acme_now, "C-0001"),  # valid
            customer_headers(secrets[0], "C-0001"),  # the rotated-out secret
            customer_headers(acme_now, "C-0001", SIGNED_AT - 3_600),  # expired
            {**customer_headers(acme_now, "C-0001"), "X-Customer-Id": "C-0002"},
            customer_headers(acme_now, "C 0001"),  # malformed id
        ]
        for headers in sent:
            signatures.append(headers["X-Customer-Signature"])
            bodies.append((await post(gw, headers)).text)
        gamma_headers = customer_headers(foreign, "C-0001")
        signatures.append(gamma_headers["X-Customer-Signature"])
        response = await gw.client.post(
            "/v1/chat/completions",
            json=CHAT,
            headers={**gw.auth(gamma_key), **gamma_headers},
        )
        bodies.append(response.text)
        rows = [repr(row) for row in gw.usage.rows]
        stored = [repr(t) for t in gw.tenants.signing_secrets.values()]

    assert len(secrets) == 4  # acme, beta, acme rotated, gamma
    assert '"invalid_customer_signature"' in bodies[-1]
    assert [
        r
        for r in caplog.records
        if r.levelname == "ERROR" and "decrypt" in r.getMessage()
    ]
    assert any("already has a signing secret" in e for e in cli_err)
    assert any("nobody" in e for e in cli_err)
    forbidden = [form for s in secrets for form in secret_forms(s)]
    forbidden += signatures
    forbidden += [base64.urlsafe_b64encode(SIGNING_KEY).decode(), SIGNING_KEY.hex()]
    lines = [r.getMessage() for r in caplog.records]
    lines += [str(r.exc_info) for r in caplog.records if r.exc_info]
    for value in forbidden:
        for where, texts in (
            ("log", lines),
            ("row", rows),
            ("body", bodies),
            ("cli stderr", cli_err),
            ("stored repr", stored),
        ):
            assert not [t for t in texts if value in t], (where, value)
    # A malformed encryption key or salt is not echoed by the startup error either.
    bad_key = base64.urlsafe_b64encode(b"k" * 31).decode()
    with pytest.raises(ValidationError) as refused:
        signing_settings(
            customer_signing_key_encryption_key=bad_key,
            customer_id_hash_salt="short-salt-value",
        )
    assert bad_key not in str(refused.value) and "short-salt-value" not in str(
        refused.value
    )
