"""Scenarios from specs/tenant-auth that need the real PostgreSQL."""

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from tests.fakes import make_settings
from tokensaver import cli
from tokensaver.tenants import PostgresTenantStore, hash_key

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
    assert _active_tenant(test_database_url, key) == "acme"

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

    assert _active_tenant(test_database_url, key) is None
    assert cli.run(["tenants", "revoke", "nobody"], settings) == 1


# The CLI runs its own event loop, so these helpers use a plain sync connection.


def _truncate(url: str) -> None:
    from sqlalchemy import create_engine

    engine = create_engine(url)
    with engine.begin() as conn:
        conn.execute(text("TRUNCATE request_log, tenants RESTART IDENTITY"))
    engine.dispose()


def _active_tenant(url: str, key: str) -> str | None:
    from sqlalchemy import create_engine

    engine = create_engine(url)
    with engine.connect() as conn:
        name = conn.execute(
            text("SELECT name FROM tenants WHERE key_hash = :h AND revoked_at IS NULL"),
            {"h": hash_key(key)},
        ).scalar()
    engine.dispose()
    return name
