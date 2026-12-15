"""Test doubles: a scripted provider, an in-memory tenant store, and OpenAI payload builders."""

import asyncio
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any

import httpx
from fastapi import FastAPI
from openai.types.chat import ChatCompletion, ChatCompletionChunk

from tokensaver.gateway.app import create_app
from tokensaver.gateway.health import HealthCheck
from tokensaver.providers import ChatCompletionRequest, Provider, ProviderError
from tokensaver.settings import Settings
from tokensaver.tenants import (
    Tenant,
    TenantExistsError,
    TenantNotFoundError,
    generate_key,
    hash_key,
)

STALL_S = 3600.0  # "never answers": long enough that only a timeout ends it
STREAM_USAGE = {"prompt_tokens": 7, "completion_tokens": 2, "total_tokens": 9}


def make_settings(**overrides: Any) -> Settings:
    """Settings for tests, independent of the developer's .env."""
    values: dict[str, Any] = {
        "database_url": "postgresql+psycopg://tokensaver:tokensaver@localhost:5432/tokensaver",
        "redis_url": "redis://localhost:6379/0",
        "provider": "ollama",
        "ollama_base_url": "http://ollama.test/v1",
        "large_model": "llama3.2:3b",
        "max_output_tokens": 256,
        "max_spend_usd": 0.0,
        "request_timeout_s": 5.0,
        "model_loading_retry_delay_s": 0.0,
        "healthz_timeout_s": 1.0,
    }
    values.update(overrides)
    return Settings(_env_file=None, **values)


# --- OpenAI payloads ---------------------------------------------------------------------


def completion_dict(content: str, model: str = "llama3.2:3b") -> dict[str, Any]:
    return {
        "id": "chatcmpl-fake",
        "object": "chat.completion",
        "created": 1_700_000_000,
        "model": model,
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": content},
                "finish_reason": "stop",
            }
        ],
        "usage": {"prompt_tokens": 7, "completion_tokens": 3, "total_tokens": 10},
    }


def chunk_dict(
    content: str | None,
    model: str = "llama3.2:3b",
    *,
    first: bool = False,
    finish_reason: str | None = None,
    usage: dict[str, int] | None = None,
) -> dict[str, Any]:
    delta: dict[str, Any] = {}
    if first:
        delta["role"] = "assistant"
    if content is not None:
        delta["content"] = content
    choices = (
        []
        if usage is not None
        else [{"index": 0, "delta": delta, "finish_reason": finish_reason}]
    )
    chunk: dict[str, Any] = {
        "id": "chatcmpl-fake",
        "object": "chat.completion.chunk",
        "created": 1_700_000_000,
        "model": model,
        "choices": choices,
    }
    if usage is not None:
        chunk["usage"] = usage
    return chunk


# --- Scripted provider -------------------------------------------------------------------


@dataclass
class Reply:
    """One scripted answer.

    content:     the whole answer (chat), or the single chunk when `chunks` is unset (stream)
    chunks:      stream pieces, in order
    delay_s:     wait before answering / before the first chunk
    stall_after: chat stalls when set; stream stalls after this many chunks
    """

    content: str = "Hello"
    chunks: list[str] | None = None
    delay_s: float = 0.0
    stall_after: int | None = None


type Step = Reply | ProviderError


class FakeProvider(Provider):
    """Plays back a script, one step per call; the last step repeats. Records every request."""

    name = "fake"

    def __init__(self, *script: Step) -> None:
        self._script: list[Step] = list(script) or [Reply()]
        self.calls: list[ChatCompletionRequest] = []
        # One entry per stream() call: True once that stream's generator was closed.
        self.streams_closed: list[bool] = []

    def _next(self, request: ChatCompletionRequest) -> Reply:
        self.calls.append(request.model_copy(deep=True))
        step = self._script[min(len(self.calls), len(self._script)) - 1]
        if isinstance(step, ProviderError):
            raise step
        return step

    async def chat(self, request: ChatCompletionRequest) -> ChatCompletion:
        step = self._next(request)
        await asyncio.sleep(step.delay_s)
        if step.stall_after is not None:
            await asyncio.sleep(STALL_S)
        return ChatCompletion.model_validate(
            completion_dict(step.content, request.model or "fake")
        )

    async def stream(
        self, request: ChatCompletionRequest
    ) -> AsyncIterator[ChatCompletionChunk]:
        step = self._next(request)
        index = len(self.streams_closed)
        self.streams_closed.append(False)
        try:
            await asyncio.sleep(step.delay_s)
            pieces = step.chunks if step.chunks is not None else [step.content]
            model = request.model or "fake"
            for i, piece in enumerate(pieces):
                if step.stall_after is not None and i >= step.stall_after:
                    await asyncio.sleep(STALL_S)
                last = i == len(pieces) - 1
                yield ChatCompletionChunk.model_validate(
                    chunk_dict(
                        piece,
                        model,
                        first=i == 0,
                        finish_reason="stop" if last else None,
                    )
                )
            if step.stall_after is not None and step.stall_after >= len(pieces):
                await asyncio.sleep(STALL_S)
            # Like Ollama with include_usage: a final chunk with no choices, only usage.
            yield ChatCompletionChunk.model_validate(
                chunk_dict(None, model, usage=STREAM_USAGE)
            )
        finally:
            self.streams_closed[index] = True


# --- Tenants -----------------------------------------------------------------------------


class InMemoryTenantStore:
    """TenantStore kept in a dict: name -> (id, key_hash, revoked)."""

    def __init__(self) -> None:
        self._rows: dict[str, tuple[int, str, bool]] = {}

    async def get_active(self, key_hash: str) -> Tenant | None:
        for name, (tid, digest, revoked) in self._rows.items():
            if digest == key_hash and not revoked:
                return Tenant(id=tid, name=name)
        return None

    async def create(self, name: str) -> tuple[Tenant, str]:
        if name in self._rows:
            raise TenantExistsError(f"tenant already exists: {name}")
        key = generate_key()
        tid = len(self._rows) + 1
        self._rows[name] = (tid, hash_key(key), False)
        return Tenant(id=tid, name=name), key

    async def revoke(self, name: str) -> None:
        if name not in self._rows:
            raise TenantNotFoundError(f"no such tenant: {name}")
        tid, digest, _ = self._rows[name]
        self._rows[name] = (tid, digest, True)


# --- A gateway wired with fakes ----------------------------------------------------------


@dataclass
class Gateway:
    app: FastAPI
    client: httpx.AsyncClient
    provider: FakeProvider
    tenants: InMemoryTenantStore
    key: str  # active key of tenant "acme"

    def auth(self, key: str | None = None) -> dict[str, str]:
        return {"Authorization": f"Bearer {key or self.key}"}


@asynccontextmanager
async def running_gateway(
    provider: FakeProvider | None = None,
    settings: Settings | None = None,
    health_checks: Mapping[str, HealthCheck] | None = None,
) -> AsyncIterator[Gateway]:
    """The app with a fake provider and tenant store, lifespan started, in-process client."""
    provider = provider or FakeProvider()
    tenants = InMemoryTenantStore()
    _, key = await tenants.create("acme")
    app = create_app(
        settings or make_settings(),
        provider=provider,
        tenant_store=tenants,
        health_checks=health_checks if health_checks is not None else {},
    )
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport, base_url="http://gw"
        ) as client:
            yield Gateway(app, client, provider, tenants, key)


def sse_events(body: str) -> list[str]:
    """The data payloads of an SSE body, in order."""
    return [
        line[len("data: ") :] for line in body.splitlines() if line.startswith("data: ")
    ]
