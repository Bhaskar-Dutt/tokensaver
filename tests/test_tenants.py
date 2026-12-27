"""Scenarios from specs/tenant-auth that need the real PostgreSQL."""

import asyncio
import logging
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from tests.fakes import make_settings
from tokensaver import cli
from tokensaver.db import make_engine, make_sessionmaker
from tokensaver.identity.secrets import (
    SecretCipher,
    encode_secret,
    fingerprint,
    generate_secret,
)
from tokensaver.tenants import (
    PostgresTenantStore,
    SigningSecretExistsError,
    SigningSecretMissingError,
    Tenant,
    TenantNotFoundError,
    hash_key,
)

pytestmark = pytest.mark.db


async def test_created_key_is_stored_only_as_a_hash(
    pg_store: PostgresTenantStore, pg_engine: AsyncEngine
) -> None:
    tenant, key = await pg_store.create("acme")

    async with pg_engine.connect() as conn:
        result = await conn.execute(text("SELECT * FROM tenants WHERE name = 'acme'"))
        row = result.mappings().one()

    assert row["key_hash"] == hash_key(key)
    assert all(key not in str(value) for value in row.values())
    assert await pg_store.get_active(hash_key(key)) == tenant


def test_creating_a_tenant_prints_its_key_once(
    test_database_url: str, capsys: pytest.CaptureFixture[str]
) -> None:
    settings = make_settings(database_url=test_database_url)
    _truncate(test_database_url)

    assert cli.run(["tenants", "create", "acme"], settings) == 0
    out = capsys.readouterr().out
    key = out.strip().splitlines()[-1]
    assert (
        key.startswith("ts_") and len(key) >= 3 + 43
    )  # 32 bytes -> 43 base64url chars
    assert out.count(key) == 1
    assert _authenticated_tenant(test_database_url, key) == Tenant(id=1, name="acme")

    assert cli.run(["tenants", "create", "acme"], settings) == 1
    assert "tenant already exists" in capsys.readouterr().err


def test_revoking_a_tenant_disables_its_key(
    test_database_url: str, capsys: pytest.CaptureFixture[str]
) -> None:
    settings = make_settings(database_url=test_database_url)
    _truncate(test_database_url)
    cli.run(["tenants", "create", "acme"], settings)
    key = capsys.readouterr().out.strip().splitlines()[-1]

    assert cli.run(["tenants", "revoke", "acme"], settings) == 0

    assert _authenticated_tenant(test_database_url, key) is None
    assert cli.run(["tenants", "revoke", "nobody"], settings) == 1


SLACK = timedelta(seconds=1)  # the Mac's clock against the PostgreSQL container's


async def _tenant_row(engine: AsyncEngine, name: str) -> dict[str, Any]:
    async with engine.connect() as conn:
        result = await conn.execute(
            text("SELECT * FROM tenants WHERE name = :name"), {"name": name}
        )
        return dict(result.mappings().one())


async def test_creating_and_rotating_a_key_records_when_it_was_issued(
    pg_store: PostgresTenantStore, pg_engine: AsyncEngine
) -> None:
    await pg_store.create("acme")
    created = await _tenant_row(pg_engine, "acme")
    assert created["key_rotated_at"] == created["created_at"]

    before = datetime.now(UTC)
    await pg_store.rotate("acme")
    after = datetime.now(UTC)
    rotated = await _tenant_row(pg_engine, "acme")
    issued = rotated["key_rotated_at"]
    # TIMESTAMPTZ: an instant, timezone-aware, compared against UTC bounds.
    assert issued.tzinfo is not None
    assert before - SLACK <= issued <= after + SLACK
    assert issued > created["created_at"]
    assert rotated["created_at"] == created["created_at"]

    await pg_store.revoke("acme")
    assert (await _tenant_row(pg_engine, "acme"))["key_rotated_at"] == issued


def _create(url: str, capsys: pytest.CaptureFixture[str], name: str = "acme") -> str:
    settings = make_settings(database_url=url)
    assert cli.run(["tenants", "create", name], settings) == 0
    return capsys.readouterr().out.strip().splitlines()[-1]


def _rotate(
    url: str, capsys: pytest.CaptureFixture[str], *args: str
) -> tuple[int, str, str]:
    code = cli.run(["tenants", "rotate", *args], make_settings(database_url=url))
    out, err = capsys.readouterr()
    return code, out, err


def test_rotating_after_revoke_gives_a_working_key(
    test_database_url: str, capsys: pytest.CaptureFixture[str]
) -> None:
    _truncate(test_database_url)
    old_key = _create(test_database_url, capsys)
    tenant_id = _rows(test_database_url)[0]["id"]
    cli.run(
        ["tenants", "revoke", "acme"], make_settings(database_url=test_database_url)
    )
    capsys.readouterr()

    code, out, _ = _rotate(test_database_url, capsys, "acme", "--reactivate")

    assert code == 0
    key = out.strip().splitlines()[-1]
    assert key.startswith("ts_") and key != old_key
    assert out.count(key) == 1
    acme = Tenant(id=tenant_id, name="acme")
    assert _authenticated_tenant(test_database_url, key) == acme
    assert _authenticated_tenant(test_database_url, old_key) is None
    (row,) = _rows(test_database_url)
    assert row["key_hash"] == hash_key(key)
    assert all(key not in str(value) for value in row.values())


def test_rotate_of_a_revoked_tenant_without_reactivate_is_refused(
    test_database_url: str, capsys: pytest.CaptureFixture[str]
) -> None:
    _truncate(test_database_url)
    _create(test_database_url, capsys)
    cli.run(
        ["tenants", "revoke", "acme"], make_settings(database_url=test_database_url)
    )
    capsys.readouterr()
    before = _rows(test_database_url)

    code, out, err = _rotate(test_database_url, capsys, "acme")

    assert code == 1
    assert out == ""
    assert "acme" in err and "revoked" in err and "--reactivate" in err
    assert _rows(test_database_url) == before


def test_rotating_an_unknown_tenant_changes_nothing(
    test_database_url: str, capsys: pytest.CaptureFixture[str]
) -> None:
    _truncate(test_database_url)
    key = _create(test_database_url, capsys)
    before = _rows(test_database_url)

    code, out, err = _rotate(test_database_url, capsys, "nobody")

    assert code == 1
    assert out == ""
    assert err.strip() == "error: no such tenant: nobody"
    assert _rows(test_database_url) == before
    assert _authenticated_tenant(test_database_url, key) == Tenant(id=1, name="acme")


def test_the_rotated_key_is_never_written_to_logs(
    test_database_url: str,
    capsys: pytest.CaptureFixture[str],
    caplog: pytest.LogCaptureFixture,
) -> None:
    _truncate(test_database_url)
    _create(test_database_url, capsys)
    caplog.set_level(logging.DEBUG)
    # SQLAlchemy's statement log, with parameters, as echo=True would show it.
    caplog.set_level(logging.DEBUG, logger="sqlalchemy.engine")

    code, out, err = _rotate(test_database_url, capsys, "acme")

    assert code == 0
    key = out.strip().splitlines()[-1]
    assert out.count(key) == 1
    assert key not in err
    messages = [record.getMessage() for record in caplog.records]
    assert not [m for m in messages if key in m]
    # Control: the statement log ran and saw the digest, so the check above is not vacuous.
    assert [m for m in messages if hash_key(key) in m]


# The CLI runs its own event loop, so these helpers use a plain sync connection.


def _truncate(url: str) -> None:
    from sqlalchemy import create_engine

    engine = create_engine(url)
    with engine.begin() as conn:
        conn.execute(text("TRUNCATE request_log, tenants RESTART IDENTITY"))
    engine.dispose()


def _rows(url: str) -> list[dict[str, Any]]:
    """Every column of every tenant row, in id order."""
    from sqlalchemy import create_engine

    engine = create_engine(url)
    with engine.connect() as conn:
        rows = conn.execute(text("SELECT * FROM tenants ORDER BY id")).mappings().all()
    engine.dispose()
    return [dict(r) for r in rows]


def _authenticated_tenant(url: str, key: str) -> Tenant | None:
    """The tenant this key authenticates as, by the store lookup the gateway uses."""

    async def lookup() -> Tenant | None:
        engine = make_engine(url)
        try:
            return await PostgresTenantStore(make_sessionmaker(engine)).get_active(
                hash_key(key)
            )
        finally:
            await engine.dispose()

    return asyncio.run(lookup())


# --- add-live-account-context: signing secrets --------------------------------------------

KEY = bytes(range(32))


async def test_the_store_keeps_signing_secrets_only_encrypted(
    pg_store: PostgresTenantStore, pg_engine: AsyncEngine
) -> None:
    tenant, _ = await pg_store.create("acme")
    cipher = SecretCipher(KEY)
    secret = generate_secret()

    await pg_store.create_signing_secret(
        "acme", lambda tid: cipher.encrypt(tid, secret), fingerprint(secret)
    )

    row = await _tenant_row(pg_engine, "acme")
    for value in row.values():
        assert secret not in (
            bytes(value) if isinstance(value, bytes | memoryview) else b""
        )
        assert encode_secret(secret) not in str(value)
    assert row["signing_secret_fingerprint"] == fingerprint(secret)
    assert row["signing_secret_rotated_at"] is not None
    stored = await pg_store.signing_secret_ciphertext(tenant.id)
    assert stored is not None and cipher.decrypt(tenant.id, stored) == secret


async def test_the_store_refuses_a_second_secret_and_a_rotation_without_one(
    pg_store: PostgresTenantStore,
) -> None:
    tenant, _ = await pg_store.create("acme")
    cipher = SecretCipher(KEY)
    first, second = generate_secret(), generate_secret()

    with pytest.raises(SigningSecretMissingError):
        await pg_store.rotate_signing_secret(
            "acme", lambda tid: cipher.encrypt(tid, first), fingerprint(first)
        )
    assert await pg_store.signing_secret_ciphertext(tenant.id) is None

    await pg_store.create_signing_secret(
        "acme", lambda tid: cipher.encrypt(tid, first), fingerprint(first)
    )
    with pytest.raises(SigningSecretExistsError):
        await pg_store.create_signing_secret(
            "acme", lambda tid: cipher.encrypt(tid, second), fingerprint(second)
        )
    stored = await pg_store.signing_secret_ciphertext(tenant.id)
    assert stored is not None and cipher.decrypt(tenant.id, stored) == first

    await pg_store.rotate_signing_secret(
        "acme", lambda tid: cipher.encrypt(tid, second), fingerprint(second)
    )
    stored = await pg_store.signing_secret_ciphertext(tenant.id)
    assert stored is not None and cipher.decrypt(tenant.id, stored) == second

    with pytest.raises(TenantNotFoundError):
        await pg_store.create_signing_secret("nobody", lambda tid: b"", "0" * 64)
