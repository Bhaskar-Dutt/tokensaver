"""Acceptance: the official openai client against the gateway, with only base_url changed."""

import asyncio
import re
import socket
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime

import httpx
import openai
import pytest
import uvicorn
from openai.types.chat import ChatCompletion, ChatCompletionChunk

from tests.fakes import (
    FakeProvider,
    InMemoryPromptCacheStore,
    InMemoryTenantStore,
    InMemoryUsageStore,
    Reply,
    make_settings,
)
from tokensaver.gateway.app import create_app
from tokensaver.providers import Provider
from tokensaver.settings import Settings, get_settings

MESSAGES: list[openai.types.chat.ChatCompletionMessageParam] = [
    {"role": "user", "content": "Say hello in five words."}
]


@contextmanager
def serve(settings: Settings, provider: Provider | None) -> Iterator[tuple[str, str]]:
    """Run the gateway under uvicorn on a free 127.0.0.1 port. Yields (base_url, key)."""
    tenants = InMemoryTenantStore()
    _, key = asyncio.run(tenants.create("acme"))
    app = create_app(
        settings,
        provider=provider,
        tenant_store=tenants,
        health_checks={},
        usage_store=InMemoryUsageStore(),  # never the developer's database
        prompt_cache_store=InMemoryPromptCacheStore(),  # nor the developer's Redis
    )

    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(app, log_level="warning"))
    thread = threading.Thread(
        target=server.run, kwargs={"sockets": [sock]}, daemon=True
    )
    thread.start()
    try:
        deadline = time.monotonic() + 10
        while not server.started:
            if not thread.is_alive() or time.monotonic() > deadline:
                raise RuntimeError("gateway did not start")
            time.sleep(0.05)
        yield f"http://127.0.0.1:{port}/v1", key
    finally:
        server.should_exit = True
        thread.join(timeout=10)
        sock.close()


def test_official_openai_client_works_with_only_base_url_changed() -> None:
    provider = FakeProvider(Reply("Hello there", chunks=["Hello", " there"]))
    with serve(make_settings(), provider) as (base_url, key):
        client = openai.OpenAI(base_url=base_url, api_key=key)

        completion = client.chat.completions.create(
            model="gpt-4o-mini", messages=MESSAGES, stream=False
        )
        chunks = list(
            client.chat.completions.create(
                model="gpt-4o-mini", messages=MESSAGES, stream=True
            )
        )

    assert isinstance(completion, ChatCompletion)
    assert completion.choices[0].message.content == "Hello there"
    assert all(isinstance(c, ChatCompletionChunk) for c in chunks)
    assert "".join(c.choices[0].delta.content or "" for c in chunks) == "Hello there"


def test_official_openai_client_raises_its_own_error_types() -> None:
    with serve(make_settings(), FakeProvider()) as (base_url, _):
        client = openai.OpenAI(base_url=base_url, api_key="ts_wrong")

        with pytest.raises(openai.AuthenticationError) as info:
            client.chat.completions.create(model="x", messages=MESSAGES)

    assert info.value.code == "invalid_api_key"


@pytest.mark.ollama
def test_official_openai_client_works_against_the_local_ollama_model() -> None:
    settings = get_settings()
    with serve(settings, provider=None) as (base_url, key):
        client = openai.OpenAI(base_url=base_url, api_key=key)
        completion = client.chat.completions.create(model="any", messages=MESSAGES)
        answered = datetime.now(UTC)

    assert completion.choices[0].message.content
    assert completion.model == settings.large_model
    assert completion.usage is not None and completion.usage.total_tokens > 0
    # OLLAMA_KEEP_ALIVE reached Ollama: the model stays loaded that long after the call.
    ollama = settings.ollama_base_url.removesuffix("/").removesuffix("/v1")
    loaded = httpx.get(f"{ollama}/api/ps", timeout=5).json()["models"]
    (model,) = [m for m in loaded if m["name"] == settings.large_model]
    expires = _ollama_time(model["expires_at"])
    keep_alive = _seconds(settings.ollama_keep_alive)
    if keep_alive < 0:
        assert expires.year > answered.year + 100  # "forever"
    else:
        assert abs((expires - answered).total_seconds() - keep_alive) < 120


def _ollama_time(value: str) -> datetime:
    """Ollama's RFC 3339 time, with nanoseconds cut to the microseconds Python keeps."""
    return datetime.fromisoformat(re.sub(r"(\.\d{6})\d+", r"\1", value))


def _seconds(duration: str) -> float:
    """OLLAMA_KEEP_ALIVE in seconds: whole seconds, or a duration such as 30m or 1h30m."""
    if duration.lstrip("-").isdigit():
        return float(duration)
    units = {"h": 3600, "m": 60, "s": 1, "ms": 0.001}
    sign = -1 if duration.startswith("-") else 1
    parts = re.findall(r"(\d+(?:\.\d*)?)(ms|h|m|s)", duration)
    return sign * sum(float(n) * units[u] for n, u in parts)
