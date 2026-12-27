"""Migration 0007 (add-live-account-context): upgrade from 0006, round trip, and a guarded downgrade.

Runs on its own scratch database so the shared test database stays at head.
"""

import uuid
from collections.abc import Iterator

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.engine import Engine, make_url
from sqlalchemy.exc import OperationalError

from tests.conftest import REPO_ROOT
from tokensaver.settings import get_settings

pytestmark = pytest.mark.db

SCRATCH_DB = "tokensaver_migration_test"


@pytest.fixture
def scratch() -> Iterator[tuple[Config, Engine]]:
    base = make_url(get_settings().database_url)
    admin = create_engine(base.set(database="postgres"), isolation_level="AUTOCOMMIT")
    try:
        with admin.connect() as conn:
            conn.execute(text(f"DROP DATABASE IF EXISTS {SCRATCH_DB} WITH (FORCE)"))
            conn.execute(text(f"CREATE DATABASE {SCRATCH_DB}"))
    except OperationalError:
        admin.dispose()
        pytest.fail("PostgreSQL not reachable: run `make up`", pytrace=False)
    url = base.set(database=SCRATCH_DB).render_as_string(hide_password=False)
    config = Config(str(REPO_ROOT / "alembic.ini"))
    config.set_main_option("sqlalchemy.url", url)
    engine = create_engine(url)
    try:
        yield config, engine
    finally:
        engine.dispose()
        with admin.connect() as conn:
            conn.execute(text(f"DROP DATABASE IF EXISTS {SCRATCH_DB} WITH (FORCE)"))
        admin.dispose()


def columns(engine: Engine, table: str) -> set[str]:
    return {c["name"] for c in inspect(engine).get_columns(table)}


def insert_fixed_row(engine: Engine) -> None:
    with engine.begin() as conn:
        tenant = conn.execute(
            text("INSERT INTO tenants (name, key_hash) VALUES ('t', :h) RETURNING id"),
            {"h": "0" * 64},
        ).scalar_one()
        conn.execute(
            text(
                "INSERT INTO request_log (request_id, tenant_id, created_at, route, "
                "cache_hit, stream, model, stand_in_model, price_profile, input_tokens, "
                "cached_input_tokens, output_tokens, usage_estimated, projected_cost_usd, "
                "latency_ms, status, account_outcome) VALUES (:rid, :tid, now(), 'fixed', "
                "false, false, 'm', 'm', 'p', 0, 0, 0, false, 0, 1, 'ok', 'sign_in')"
            ),
            {"rid": uuid.uuid4(), "tid": tenant},
        )


def test_migration_0007_upgrades_a_database_at_0006(
    scratch: tuple[Config, Engine],
) -> None:
    config, engine = scratch
    command.upgrade(config, "0006")
    assert "account_outcome" not in columns(engine, "request_log")

    command.upgrade(config, "head")

    assert {
        "account_outcome",
        "account_sections",
        "account_selection",
        "customer_hash",
    } <= columns(engine, "request_log")
    assert {
        "signing_secret_ciphertext",
        "signing_secret_fingerprint",
        "signing_secret_rotated_at",
    } <= columns(engine, "tenants")
    insert_fixed_row(engine)  # route `fixed` is now allowed


def test_migration_0007_round_trips_on_an_empty_log(
    scratch: tuple[Config, Engine],
) -> None:
    config, engine = scratch
    command.upgrade(config, "head")
    command.downgrade(config, "0006")
    assert "customer_hash" not in columns(engine, "request_log")
    assert "signing_secret_ciphertext" not in columns(engine, "tenants")

    command.upgrade(config, "head")
    assert "customer_hash" in columns(engine, "request_log")


def test_migration_0007_downgrade_refuses_while_fixed_rows_exist(
    scratch: tuple[Config, Engine],
) -> None:
    config, engine = scratch
    command.upgrade(config, "head")
    insert_fixed_row(engine)

    with pytest.raises(RuntimeError, match="route 'fixed'"):
        command.downgrade(config, "0006")
    assert "customer_hash" in columns(engine, "request_log")


def test_a_fixed_row_with_a_cost_is_refused(scratch: tuple[Config, Engine]) -> None:
    config, engine = scratch
    command.upgrade(config, "head")
    insert_fixed_row(engine)

    with pytest.raises(Exception, match="fixed_costs_zero"), engine.begin() as conn:
        conn.execute(text("UPDATE request_log SET projected_cost_usd = 0.01"))
