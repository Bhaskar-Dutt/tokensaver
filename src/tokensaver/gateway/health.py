"""Dependency checks behind GET /healthz.

Each check is an async callable that returns on success and raises on failure.
"""

import asyncio
from collections.abc import Awaitable, Callable, Mapping

import httpx
from redis.asyncio import Redis
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

type HealthCheck = Callable[[], Awaitable[None]]


class HealthError(Exception):
    """A dependency answered, but not with what the gateway needs."""


def redis_check(client: Redis) -> HealthCheck:
    async def check() -> None:
        await client.ping()

    return check


def postgres_check(engine: AsyncEngine) -> HealthCheck:
    async def check() -> None:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))

    return check


def ollama_check(http: httpx.AsyncClient, base_url: str, model: str) -> HealthCheck:
    """Lists pulled models. Unlike a chat call, this never loads a model into memory."""

    async def check() -> None:
        response = await http.get(f"{base_url.rstrip('/')}/models")
        response.raise_for_status()
        listed = {m.get("id") for m in response.json().get("data", [])}
        if model not in listed:
            raise HealthError(f"model {model} not pulled")

    return check


async def run_checks(
    checks: Mapping[str, HealthCheck], timeout_s: float
) -> dict[str, str]:
    """Run every check concurrently; each gets `timeout_s` seconds."""

    async def one(check: HealthCheck) -> str:
        try:
            await asyncio.wait_for(check(), timeout_s)
        except TimeoutError:
            return "error: timeout"
        except Exception as exc:  # noqa: BLE001 - report every failure, never raise
            return f"error: {str(exc) or type(exc).__name__}"
        return "ok"

    results = await asyncio.gather(*(one(check) for check in checks.values()))
    return dict(zip(checks, results, strict=True))
