"""The request-log table and its PostgreSQL store (needs `make up`)."""

import uuid
from dataclasses import replace
from datetime import UTC, datetime
from decimal import Decimal

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine

from tokensaver.accounting.store import PostgresUsageStore, UsageRow
from tokensaver.tenants import PostgresTenantStore

pytestmark = pytest.mark.db


def a_row(tenant_id: int, **changes: object) -> UsageRow:
    row = UsageRow(
        request_id=uuid.uuid4(),
        tenant_id=tenant_id,
        created_at=datetime(2026, 12, 14, 12, 0, tzinfo=UTC),
        route="large",
        cache_hit=False,
        stream=False,
        model="llama3.2:3b",
        stand_in_model="claude-sonnet-5-5",
        price_profile="claude-list-2026-12",
        input_tokens=7,
        cached_input_tokens=0,
        output_tokens=2,
        usage_estimated=False,
        projected_cost_usd=Decimal("0.000034"),
        latency_ms=12,
        status="ok",
        error_type=None,
    )
    return replace(row, **changes)  # type: ignore[arg-type]


async def stored(engine: AsyncEngine) -> list[dict[str, object]]:
    async with engine.connect() as conn:
        result = await conn.execute(text("SELECT * FROM request_log ORDER BY id"))
        return [dict(r) for r in result.mappings()]


async def test_a_row_round_trips(
    pg_store: PostgresTenantStore, pg_usage: PostgresUsageStore, pg_engine: AsyncEngine
) -> None:
    tenant, _ = await pg_store.create("dev")
    row = a_row(tenant.id)

    assert await pg_usage.insert(row) is True

    (saved,) = await stored(pg_engine)
    assert {k: v for k, v in saved.items() if k != "id"} == {
        **row.__dict__,
        "projected_cost_usd": Decimal("0.000034000000"),
    }


async def test_second_insert_with_the_same_request_id_keeps_the_first_row(
    pg_store: PostgresTenantStore, pg_usage: PostgresUsageStore, pg_engine: AsyncEngine
) -> None:
    tenant, _ = await pg_store.create("dev")
    first = a_row(tenant.id)
    again = replace(first, input_tokens=20, output_tokens=10, usage_estimated=True)

    assert await pg_usage.insert(first) is True
    assert await pg_usage.insert(again) is False

    (saved,) = await stored(pg_engine)
    assert (saved["input_tokens"], saved["output_tokens"]) == (7, 2)
    assert saved["usage_estimated"] is False


@pytest.mark.parametrize(
    "changes",
    [
        {"route": "cache", "cache_hit": True},  # cache hit with a non-zero cost
        {"route": "cache", "cache_hit": False, "projected_cost_usd": Decimal(0)},
        {"route": "large", "cache_hit": True, "projected_cost_usd": Decimal(0)},
        {"cached_input_tokens": 8},  # more cached than input
        {"cached_input_tokens": 4, "cache_write_input_tokens": 4},  # 8 > 7 input
        {"cache_write_input_tokens": -1},
        {"status": "done"},
    ],
)
async def test_the_database_rejects_inconsistent_rows(
    pg_store: PostgresTenantStore,
    pg_usage: PostgresUsageStore,
    changes: dict[str, object],
) -> None:
    tenant, _ = await pg_store.create("dev")

    with pytest.raises(IntegrityError):
        await pg_usage.insert(a_row(tenant.id, **changes))


async def test_a_row_with_prompt_cache_fields_round_trips(
    pg_store: PostgresTenantStore, pg_usage: PostgresUsageStore, pg_engine: AsyncEngine
) -> None:
    tenant, _ = await pg_store.create("dev")
    row = a_row(
        tenant.id,
        input_tokens=632,
        cache_write_input_tokens=600,
        prefix_hash="f" * 64,
    )

    assert await pg_usage.insert(row) is True

    (saved,) = await stored(pg_engine)
    assert (saved["cache_write_input_tokens"], saved["prefix_hash"]) == (600, "f" * 64)
