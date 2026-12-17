import socket
from collections.abc import AsyncIterator, Iterator
from pathlib import Path
from typing import Any

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import AsyncEngine

from tokensaver.accounting.store import PostgresUsageStore
from tokensaver.db import make_engine, make_sessionmaker
from tokensaver.settings import get_settings
from tokensaver.tenants import PostgresTenantStore

REPO_ROOT = Path(__file__).resolve().parents[1]
TEST_DB = "tokensaver_test"


@pytest.fixture
def no_network(monkeypatch: pytest.MonkeyPatch) -> None:
    """Fail the test if anything tries to open a network connection."""

    def refuse(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("a network connection was attempted")

    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(socket.socket, "connect_ex", refuse)
    monkeypatch.setattr(socket, "create_connection", refuse)


# --- PostgreSQL (tests marked `db`) ------------------------------------------------------


@pytest.fixture(scope="session")
def test_database_url() -> Iterator[str]:
    """Create `tokensaver_test`, migrate it to head, and drop it after the session."""
    base = make_url(get_settings().database_url)
    admin = create_engine(base.set(database="postgres"), isolation_level="AUTOCOMMIT")
    try:
        with admin.connect() as conn:
            conn.execute(text(f"DROP DATABASE IF EXISTS {TEST_DB} WITH (FORCE)"))
            conn.execute(text(f"CREATE DATABASE {TEST_DB}"))
    except OperationalError:
        admin.dispose()
        pytest.fail("PostgreSQL not reachable: run `make up`", pytrace=False)

    url = base.set(database=TEST_DB).render_as_string(hide_password=False)
    config = Config(str(REPO_ROOT / "alembic.ini"))
    config.set_main_option("sqlalchemy.url", url)
    command.upgrade(config, "head")
    try:
        yield url
    finally:
        with admin.connect() as conn:
            conn.execute(text(f"DROP DATABASE IF EXISTS {TEST_DB} WITH (FORCE)"))
        admin.dispose()


@pytest.fixture
async def pg_engine(test_database_url: str) -> AsyncIterator[AsyncEngine]:
    engine = make_engine(test_database_url)
    async with engine.begin() as conn:
        await conn.execute(text("TRUNCATE request_log, tenants RESTART IDENTITY"))
    yield engine
    await engine.dispose()


@pytest.fixture
def pg_store(pg_engine: AsyncEngine) -> PostgresTenantStore:
    return PostgresTenantStore(make_sessionmaker(pg_engine))


@pytest.fixture
def pg_usage(pg_engine: AsyncEngine) -> PostgresUsageStore:
    return PostgresUsageStore(make_sessionmaker(pg_engine))
