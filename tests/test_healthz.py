"""Scenarios from specs/health-check."""

import asyncio
import time

import httpx
import pytest
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncEngine

from tests.fakes import make_settings, running_gateway
from tokensaver.gateway.health import (
    HealthCheck,
    ollama_check,
    postgres_check,
    redis_check,
)

MODEL = "llama3.2:3b"


async def ok() -> None:
    return None


def fake_ollama(*models: str) -> httpx.AsyncClient:
    listing = {"object": "list", "data": [{"id": m, "object": "model"} for m in models]}
    transport = httpx.MockTransport(lambda req: httpx.Response(200, json=listing))
    return httpx.AsyncClient(transport=transport)


@pytest.mark.db
async def test_all_dependencies_healthy_returns_200(pg_engine: AsyncEngine) -> None:
    redis = Redis.from_url(make_settings().redis_url)
    checks: dict[str, HealthCheck] = {
        "redis": redis_check(redis),
        "postgres": postgres_check(pg_engine),
        "ollama": ollama_check(fake_ollama(MODEL, "llama3.2:1b"), "http://o/v1", MODEL),
    }
    try:
        async with running_gateway(health_checks=checks) as gw:
            response = await gw.client.get("/healthz")  # no Authorization header
    finally:
        await redis.aclose()

    assert response.status_code == 200
    assert response.json() == {
        "status": "ok",
        "checks": {"redis": "ok", "postgres": "ok", "ollama": "ok"},
    }


async def test_a_failing_dependency_returns_503() -> None:
    refused = Redis.from_url("redis://127.0.0.1:6399/0")  # nothing listens there
    checks = {"redis": redis_check(refused), "postgres": ok, "ollama": ok}
    try:
        async with running_gateway(health_checks=checks) as gw:
            response = await gw.client.get("/healthz")
    finally:
        await refused.aclose()

    assert response.status_code == 503
    body = response.json()
    assert body["status"] == "degraded"
    assert body["checks"]["redis"].startswith("error:")
    assert body["checks"]["postgres"] == "ok" and body["checks"]["ollama"] == "ok"


async def test_ollama_without_the_large_model_is_unhealthy() -> None:
    checks = {
        "redis": ok,
        "postgres": ok,
        "ollama": ollama_check(fake_ollama("llama3.2:1b"), "http://o/v1", MODEL),
    }
    async with running_gateway(health_checks=checks) as gw:
        response = await gw.client.get("/healthz")

    assert response.status_code == 503
    assert response.json()["checks"]["ollama"] == f"error: model {MODEL} not pulled"


async def test_slow_dependency_is_reported_as_a_timeout() -> None:
    async def slow() -> None:
        await asyncio.sleep(5)

    checks = {"redis": ok, "postgres": slow, "ollama": ok}
    settings = make_settings(healthz_timeout_s=1)
    async with running_gateway(settings=settings, health_checks=checks) as gw:
        started = time.monotonic()
        response = await gw.client.get("/healthz")
        elapsed = time.monotonic() - started

    assert elapsed < 2
    assert response.status_code == 503
    assert response.json()["checks"]["postgres"] == "error: timeout"


async def test_health_error_without_a_message_reports_its_type() -> None:
    async def fails_silently() -> None:
        raise ConnectionError()  # str() is ""

    checks = {"redis": fails_silently, "postgres": ok, "ollama": ok}
    async with running_gateway(health_checks=checks) as gw:
        response = await gw.client.get("/healthz")

    assert response.json()["checks"]["redis"] == "error: ConnectionError"
