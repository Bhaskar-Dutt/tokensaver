"""Scenarios from specs/usage-reporting: GET /v1/usage against PostgreSQL (needs `make up`)."""

from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

import httpx
import pytest

from tests.fakes import FakeProvider, make_settings
from tests.test_usage_store import a_row
from tokensaver.accounting.store import PostgresUsageStore
from tokensaver.gateway.app import create_app
from tokensaver.tenants import PostgresTenantStore

pytestmark = pytest.mark.db

URL = "/v1/usage"
NOW = datetime(2026, 12, 16, 15, 30, tzinfo=UTC)


@dataclass
class Reporting:
    client: httpx.AsyncClient
    usage: PostgresUsageStore
    ids: dict[str, int]
    keys: dict[str, str]

    def auth(self, tenant: str = "dev") -> dict[str, str]:
        return {"Authorization": f"Bearer {self.keys[tenant]}"}

    async def log(self, tenant: str, created_at: datetime, **changes: Any) -> None:
        await self.usage.insert(
            a_row(self.ids[tenant], created_at=created_at, **changes)
        )


@pytest.fixture
def reporting(
    pg_store: PostgresTenantStore, pg_usage: PostgresUsageStore
) -> Callable[[], Any]:
    @asynccontextmanager
    async def start() -> AsyncIterator[Reporting]:
        ids: dict[str, int] = {}
        keys: dict[str, str] = {}
        for name in ("dev", "other"):
            tenant, key = await pg_store.create(name)
            ids[name], keys[name] = tenant.id, key
        app = create_app(
            make_settings(),
            provider=FakeProvider(),
            tenant_store=pg_store,
            health_checks={},
            usage_store=pg_usage,
            clock=lambda: NOW,
        )
        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://gw"
            ) as client,
        ):
            yield Reporting(client, pg_usage, ids, keys)

    return start


def at(day: str, clock: str = "12:00:00+00:00") -> datetime:
    return datetime.fromisoformat(f"{day}T{clock}")


async def test_daily_totals_for_the_calling_tenant(reporting: Any) -> None:
    async with reporting() as r:
        await r.log(
            "dev",
            at("2026-12-14"),
            input_tokens=7,
            output_tokens=2,
            projected_cost_usd=Decimal("0.000034"),
        )
        await r.log(
            "dev",
            at("2026-12-14", "13:00:00+00:00"),
            input_tokens=3,
            output_tokens=1,
            projected_cost_usd=Decimal("0.000016"),
        )
        await r.log(
            "dev",
            at("2026-12-15"),
            input_tokens=10,
            output_tokens=5,
            usage_estimated=True,
            projected_cost_usd=Decimal("0.00007"),
        )
        await r.log(
            "other",
            at("2026-12-14"),
            input_tokens=999,
            output_tokens=999,
            projected_cost_usd=Decimal("0.5"),
        )
        response = await r.client.get(
            URL, params={"from": "2026-12-14", "to": "2026-12-15"}, headers=r.auth()
        )

    assert response.status_code == 200
    body = response.json()
    assert {k: body[k] for k in ("object", "tenant", "from", "to", "timezone")} == {
        "object": "usage_report",
        "tenant": "dev",
        "from": "2026-12-14",
        "to": "2026-12-15",
        "timezone": "UTC",
    }
    assert body["days"] == [
        {
            "date": "2026-12-14",
            "requests": 2,
            "estimated_requests": 0,
            "input_tokens": 10,
            "cached_input_tokens": 0,
            "cache_write_input_tokens": 0,
            "output_tokens": 3,
            "projected_cost_usd": pytest.approx(0.00005),
        },
        {
            "date": "2026-12-15",
            "requests": 1,
            "estimated_requests": 1,
            "input_tokens": 10,
            "cached_input_tokens": 0,
            "cache_write_input_tokens": 0,
            "output_tokens": 5,
            "projected_cost_usd": pytest.approx(0.00007),
        },
    ]
    assert body["total"] == {
        "requests": 3,
        "estimated_requests": 1,
        "input_tokens": 20,
        "cached_input_tokens": 0,
        "cache_write_input_tokens": 0,
        "output_tokens": 8,
        "projected_cost_usd": pytest.approx(0.00012),
    }


async def test_days_without_requests_are_reported_as_zeros(reporting: Any) -> None:
    async with reporting() as r:
        await r.log("dev", at("2026-12-01"))
        await r.log("dev", at("2026-12-03"))
        response = await r.client.get(
            URL, params={"from": "2026-12-01", "to": "2026-12-03"}, headers=r.auth()
        )

    days = response.json()["days"]
    assert [d["date"] for d in days] == ["2026-12-01", "2026-12-02", "2026-12-03"]
    assert {k: v for k, v in days[1].items() if k != "date"} == {
        "requests": 0,
        "estimated_requests": 0,
        "input_tokens": 0,
        "cached_input_tokens": 0,
        "cache_write_input_tokens": 0,
        "output_tokens": 0,
        "projected_cost_usd": 0,
    }


async def test_rows_are_grouped_by_utc_day(reporting: Any) -> None:
    async with reporting() as r:
        # 23:30 in New York on the 14th is 04:30 UTC on the 15th.
        await r.log("dev", datetime.fromisoformat("2026-12-14T23:30:00-05:00"))
        response = await r.client.get(
            URL, params={"from": "2026-12-14", "to": "2026-12-15"}, headers=r.auth()
        )

    days = {d["date"]: d["requests"] for d in response.json()["days"]}
    assert days == {"2026-12-14": 0, "2026-12-15": 1}


async def test_report_is_labelled_as_projected_even_when_empty(reporting: Any) -> None:
    async with reporting() as r:
        response = await r.client.get(
            URL, params={"from": "2026-12-01", "to": "2026-12-02"}, headers=r.auth()
        )

    body = response.json()
    assert body["cost_basis"] == "projected at Claude list prices"
    assert body["currency"] == "USD"
    assert (body["total"]["requests"], body["total"]["projected_cost_usd"]) == (0, 0)


async def test_usage_of_another_tenant_is_forbidden(reporting: Any) -> None:
    async with reporting() as r:
        await r.log("dev", at("2026-12-14"))
        await r.log("other", at("2026-12-14"))
        response = await r.client.get(URL, params={"tenant": "other"}, headers=r.auth())

    assert response.status_code == 403
    assert response.json()["error"]["type"] == "permission_error"
    assert set(response.json()) == {"error"}


async def test_naming_the_calling_tenant_is_allowed(reporting: Any) -> None:
    async with reporting() as r:
        await r.log("dev", at("2026-12-14"))
        response = await r.client.get(
            URL,
            params={"tenant": "dev", "from": "2026-12-14", "to": "2026-12-15"},
            headers=r.auth(),
        )

    assert response.status_code == 200
    assert response.json()["tenant"] == "dev"


async def test_usage_without_an_api_key_is_rejected(reporting: Any) -> None:
    async with reporting() as r:
        response = await r.client.get(URL)

    assert response.status_code == 401
    assert response.json()["error"]["code"] == "invalid_api_key"


async def test_default_range_is_the_current_month(reporting: Any) -> None:
    async with reporting() as r:  # the clock says 2026-12-16
        response = await r.client.get(URL, headers=r.auth())

    body = response.json()
    assert (body["from"], body["to"]) == ("2026-12-01", "2026-12-16")
    assert len(body["days"]) == 16


async def test_empty_query_values_are_treated_as_absent(reporting: Any) -> None:
    async with reporting() as r:  # the clock says 2026-12-16
        response = await r.client.get(f"{URL}?tenant=&from=&to=", headers=r.auth())

    assert response.status_code == 200
    body = response.json()
    assert (body["tenant"], body["from"], body["to"]) == (
        "dev",
        "2026-12-01",
        "2026-12-16",
    )


@pytest.mark.parametrize(
    ("params", "param"),
    [
        ({"from": "2026-12-15", "to": "2026-12-01"}, "from"),
        ({"from": "2026-13-01"}, "from"),
        ({"to": "16.12.2026"}, "to"),
        ({"from": "2025-01-01", "to": "2026-12-31"}, "from"),
    ],
)
async def test_invalid_date_range_is_rejected(
    reporting: Any, params: dict[str, str], param: str
) -> None:
    async with reporting() as r:
        response = await r.client.get(URL, params=params, headers=r.auth())

    assert response.status_code == 400
    error = response.json()["error"]
    assert (error["type"], error["param"]) == ("invalid_request_error", param)


async def test_cache_write_tokens_are_reported_per_day(reporting: Any) -> None:
    async with reporting() as r:
        await r.log(
            "dev",
            at("2026-12-14"),
            input_tokens=632,
            cache_write_input_tokens=600,
            prefix_hash="a" * 64,
        )
        await r.log(
            "dev",
            at("2026-12-14", "12:01:00+00:00"),
            input_tokens=632,
            cached_input_tokens=600,
            prefix_hash="a" * 64,
        )
        response = await r.client.get(
            URL, params={"from": "2026-12-14", "to": "2026-12-14"}, headers=r.auth()
        )

    assert response.status_code == 200
    body = response.json()
    (day,) = body["days"]
    for totals in (day, body["total"]):
        assert totals["cache_write_input_tokens"] == 600
        assert totals["cached_input_tokens"] == 600
