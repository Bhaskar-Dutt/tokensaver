"""Test doubles: a scripted provider, an in-memory tenant store, and OpenAI payload builders."""

import asyncio
import base64
import contextlib
import json
from collections.abc import AsyncIterator, Callable, Mapping, MutableMapping
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Literal

import httpx
from fastapi import FastAPI
from openai.types.chat import ChatCompletion, ChatCompletionChunk
from starlette.requests import ClientDisconnect

from tokensaver.accounting.store import UsageRow
from tokensaver.accounts import AccountService
from tokensaver.cache import ResponseCache
from tokensaver.classifier.live_data import Classifier, LiveDecision
from tokensaver.embeddings import SharedEncoder
from tokensaver.evals.memory import (
    InMemoryPromptCacheStore,
    InMemoryTenantStore,
    InMemoryUsageStore,
)
from tokensaver.gateway.app import create_app
from tokensaver.gateway.health import HealthCheck
from tokensaver.gateway.services import Services, utc_now
from tokensaver.identity.headers import customer_hash, sign
from tokensaver.identity.secrets import SecretCipher, fingerprint, generate_secret
from tokensaver.prompting import PromptCacheStore
from tokensaver.providers import ChatCompletionRequest, Provider
from tokensaver.settings import Settings

REPO_ROOT = Path(__file__).resolve().parents[1]
PRICES_FILE = REPO_ROOT / "config" / "prices.yaml"
RECORDS_FILE = REPO_ROOT / "config" / "live_account_records.yaml"
STALL_S = 3600.0  # "never answers": long enough that only a timeout ends it
STREAM_USAGE = {"prompt_tokens": 7, "completion_tokens": 2, "total_tokens": 9}
CHAT_USAGE = {"prompt_tokens": 7, "completion_tokens": 3, "total_tokens": 10}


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
        "price_profile": "claude-list-2026-12",
        "prices_file": PRICES_FILE,
        "live_account_records_file": RECORDS_FILE,
        "usage_write_timeout_s": 2.0,
        # Never load the real embedding model in a test, whatever the shell exports.
        "embedding_model": None,
    }
    values.update(overrides)
    return Settings(_env_file=None, **values)


# --- OpenAI payloads ---------------------------------------------------------------------


def completion_dict(
    content: str,
    model: str = "llama3.2:3b",
    usage: dict[str, Any] | None = None,
) -> dict[str, Any]:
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
        "usage": usage if usage is not None else CHAT_USAGE,
    }


def chunk_dict(
    content: str | None,
    model: str = "llama3.2:3b",
    *,
    first: bool = False,
    finish_reason: str | None = None,
    usage: dict[str, Any] | None = None,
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
    usage:       the usage reported (chat body, or the stream's final usage-only chunk);
                 None means the defaults CHAT_USAGE / STREAM_USAGE
    fail:        stream only: raised after the chunks, instead of the usage chunk
    omit_usage:  chat only: the completion has no `usage` object
    hold:        wait for this event before answering (no sleeps for concurrency tests)
    """

    content: str = "Hello"
    chunks: list[str] | None = None
    delay_s: float = 0.0
    stall_after: int | None = None
    usage: dict[str, Any] | None = None
    fail: Exception | None = None
    omit_usage: bool = False
    hold: asyncio.Event | None = None


type Step = Reply | Exception  # an exception step is raised by the call
type PrefixStep = int | Exception  # a prefix-only call's token count, or its failure


class FakeProvider(Provider):
    """Plays back a script, one step per call; the last step repeats. Records every request.

    Prefix-only calls (`measure_prompt_tokens`, used to count a stable prefix) have their own
    script, `prefix_tokens`, and are recorded in `prefix_calls`, never in `calls`.
    """

    name = "fake"

    def __init__(
        self,
        *script: Step,
        prefix_tokens: PrefixStep | list[PrefixStep] = 600,
        prefix_delay_s: float = 0.0,
    ) -> None:
        self._script: list[Step] = list(script) or [Reply()]
        self.calls: list[ChatCompletionRequest] = []
        # One entry per stream() call: True once that stream's generator was closed.
        self.streams_closed: list[bool] = []
        self._prefix_script = (
            prefix_tokens if isinstance(prefix_tokens, list) else [prefix_tokens]
        )
        self._prefix_delay_s = prefix_delay_s
        self.prefix_calls: list[ChatCompletionRequest] = []

    async def measure_prompt_tokens(self, request: ChatCompletionRequest) -> int:
        self.prefix_calls.append(request.model_copy(deep=True))
        index = min(len(self.prefix_calls), len(self._prefix_script)) - 1
        await asyncio.sleep(self._prefix_delay_s)
        step = self._prefix_script[index]
        if isinstance(step, Exception):
            raise step
        return step

    def _next(self, request: ChatCompletionRequest) -> Reply:
        self.calls.append(request.model_copy(deep=True))
        step = self._script[min(len(self.calls), len(self._script)) - 1]
        if isinstance(step, Exception):
            raise step
        return step

    async def chat(self, request: ChatCompletionRequest) -> ChatCompletion:
        step = self._next(request)
        if step.hold is not None:
            await step.hold.wait()
        await asyncio.sleep(step.delay_s)
        if step.stall_after is not None:
            await asyncio.sleep(STALL_S)
        body = completion_dict(step.content, request.model or "fake", step.usage)
        if step.omit_usage:
            del body["usage"]
        return ChatCompletion.model_validate(body)

    async def stream(
        self, request: ChatCompletionRequest
    ) -> AsyncIterator[ChatCompletionChunk]:
        step = self._next(request)
        index = len(self.streams_closed)
        self.streams_closed.append(False)
        try:
            if step.hold is not None:
                await step.hold.wait()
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
            if step.fail is not None:
                raise step.fail
            # Like Ollama with include_usage: a final chunk with no choices, only usage.
            yield ChatCompletionChunk.model_validate(
                chunk_dict(None, model, usage=step.usage or STREAM_USAGE)
            )
        finally:
            self.streams_closed[index] = True


class PaidFakeProvider(FakeProvider):
    """A FakeProvider that costs money: the spend guard must stop it at MAX_SPEND_USD=0."""

    name = "paid-fake"
    paid = True


# --- Tenants -----------------------------------------------------------------------------


# --- Request log -------------------------------------------------------------------------


class FailingUsageStore(InMemoryUsageStore):
    """Every write raises."""

    async def insert(self, row: UsageRow) -> bool:
        self.insert_calls += 1
        raise RuntimeError("database is down")


class HangingUsageStore(InMemoryUsageStore):
    """Every write waits forever (until cancelled)."""

    async def insert(self, row: UsageRow) -> bool:
        self.insert_calls += 1
        await asyncio.sleep(STALL_S)
        return True


# --- Time and the prompt cache ----------------------------------------------------------


class FakeClock:
    """A clock that only moves when a test moves it."""

    def __init__(self, start: datetime | None = None) -> None:
        self.now = start or datetime(2026, 12, 18, 12, 0, tzinfo=UTC)

    def __call__(self) -> datetime:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += timedelta(seconds=seconds)


class HangingPromptCacheStore(InMemoryPromptCacheStore):
    """Every call waits forever (until cancelled): an unreachable Redis."""

    async def lookup(self, key: str, ttl_ms: int) -> bool:
        await asyncio.sleep(STALL_S)
        return False

    async def mark(self, key: str, ttl_ms: int) -> None:
        await asyncio.sleep(STALL_S)

    async def get_count(self, key: str) -> int | None:
        await asyncio.sleep(STALL_S)
        return None

    async def set_count(self, key: str, tokens: int) -> None:
        await asyncio.sleep(STALL_S)


# --- A gateway wired with fakes ----------------------------------------------------------


class FixedClassifier:
    """Every request gets the same live-data decision (static by default)."""

    def __init__(self, decision: LiveDecision | None = None) -> None:
        self.decision = decision or LiveDecision(
            live=False, score=0.0, reason="classified"
        )
        self.requests: list[ChatCompletionRequest] = []

    async def decide(self, request: ChatCompletionRequest) -> LiveDecision:
        self.requests.append(request)
        return self.decision


@dataclass
class Gateway:
    app: FastAPI
    client: httpx.AsyncClient
    provider: FakeProvider
    tenants: InMemoryTenantStore
    usage: InMemoryUsageStore
    key: str  # active key of tenant "acme"
    prompt_cache: PromptCacheStore

    @property
    def services(self) -> Services:
        return get_services_of(self.app)

    def auth(self, key: str | None = None) -> dict[str, str]:
        return {"Authorization": f"Bearer {key or self.key}"}


@asynccontextmanager
async def running_gateway(
    provider: FakeProvider | None = None,
    settings: Settings | None = None,
    health_checks: Mapping[str, HealthCheck] | None = None,
    usage: InMemoryUsageStore | None = None,
    clock: Callable[[], datetime] | None = None,
    prompt_cache: PromptCacheStore | None = None,
    encoder: SharedEncoder | None = None,
    live_data: Classifier | None = None,
    response_cache: ResponseCache | None = None,
    build_classifier: bool = False,
    account_service: AccountService | None = None,
) -> AsyncIterator[Gateway]:
    """The app wired with fakes only (never the developer's database or Redis), lifespan
    started, and an in-process client. The prompt cache runs on `clock` too."""
    provider = provider or FakeProvider()
    usage = usage if usage is not None else InMemoryUsageStore()
    cache = (
        prompt_cache
        if prompt_cache is not None
        else InMemoryPromptCacheStore(clock or utc_now)
    )
    tenants = InMemoryTenantStore()
    _, key = await tenants.create("acme")
    app = create_app(
        settings or make_settings(),
        provider=provider,
        tenant_store=tenants,
        health_checks=health_checks if health_checks is not None else {},
        usage_store=usage,
        clock=clock,
        prompt_cache_store=cache,
        encoder=encoder,
        # A fixed static decision unless the test passes a classifier, or asks the lifespan to
        # build the real one from `settings` (and `encoder`) with `build_classifier`.
        live_data=None if build_classifier else (live_data or FixedClassifier()),
        response_cache=response_cache,
        account_service=account_service,
    )
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport, base_url="http://gw"
        ) as client:
            yield Gateway(app, client, provider, tenants, usage, key, cache)


# --- Signed customers (add-live-account-context) -------------------------------------------

SIGNING_KEY = bytes(range(32))
SIGNING_KEY_TEXT = base64.urlsafe_b64encode(SIGNING_KEY).decode()
HASH_SALT = "a-test-salt-that-is-32-chars-long"
SIGNED_AT = 1_798_000_000  # the FakeClock of signing tests starts here


def signing_settings(**overrides: Any) -> Settings:
    """Test settings with customer signing enabled and both secrets set."""
    values: dict[str, Any] = {
        "customer_signing_enabled": True,
        "customer_signing_key_encryption_key": SIGNING_KEY_TEXT,
        "customer_id_hash_salt": HASH_SALT,
    }
    values.update(overrides)
    return make_settings(**values)


def signing_clock() -> FakeClock:
    return FakeClock(datetime.fromtimestamp(SIGNED_AT, tz=UTC))


async def give_signing_secret(gw: "Gateway", name: str = "acme") -> bytes:
    """Store a new signing secret for tenant `name`, as the CLI would, and return it."""
    secret = generate_secret()
    cipher = SecretCipher(SIGNING_KEY)
    await gw.tenants.create_signing_secret(
        name, lambda tid: cipher.encrypt(tid, secret), fingerprint(secret)
    )
    return secret


def customer_headers(
    secret: bytes, customer_id: str, timestamp: int = SIGNED_AT
) -> dict[str, str]:
    return {
        "X-Customer-Id": customer_id,
        "X-Customer-Timestamp": str(timestamp),
        "X-Customer-Signature": sign(secret, customer_id, timestamp),
    }


def expected_customer_hash(tenant_id: int, customer_id: str) -> str:
    return customer_hash(HASH_SALT.encode(), tenant_id, customer_id)


def get_services_of(app: FastAPI) -> Services:
    services = app.state.services
    assert isinstance(services, Services)
    return services


def sse_events(body: str) -> list[str]:
    """The data payloads of an SSE body, in order."""
    return [
        line[len("data: ") :] for line in body.splitlines() if line.startswith("data: ")
    ]


# --- Raw ASGI streaming client --------------------------------------------------------------
# httpx's ASGITransport buffers whole responses and cannot disconnect mid-stream, so these
# tests drive the ASGI app directly, on either of Starlette's disconnect paths.


@dataclass
class RawExchange:
    status: int | None = None
    headers: dict[str, str] = field(default_factory=dict)
    bodies: list[bytes] = field(default_factory=list)
    disconnected_at: float | None = None
    ended_at: float | None = None

    @property
    def seconds_after_disconnect(self) -> float:
        assert self.disconnected_at is not None and self.ended_at is not None
        return self.ended_at - self.disconnected_at


async def raw_stream(
    gw: Gateway,
    payload: dict[str, Any],
    *,
    spec_version: Literal["2.3", "2.4"],
    disconnect_after: int,
    timeout_s: float = 5.0,
) -> RawExchange:
    """POST `payload` and disconnect after `disconnect_after` non-empty body messages.

    ASGI 2.3: the client sends `http.disconnect` (Starlette cancels the stream's task group).
    ASGI 2.4: the next `send` raises OSError (Starlette raises ClientDisconnect and never
    closes the body generator).
    """
    loop = asyncio.get_running_loop()
    exchange = RawExchange()
    inbox: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
    body = json.dumps(payload).encode()
    await inbox.put({"type": "http.request", "body": body, "more_body": False})

    async def receive() -> dict[str, Any]:
        return await inbox.get()

    async def send(message: MutableMapping[str, Any]) -> None:
        if message["type"] == "http.response.start":
            exchange.status = message["status"]
            exchange.headers = {
                k.decode().lower(): v.decode() for k, v in message["headers"]
            }
            return
        if spec_version == "2.4" and len(exchange.bodies) >= disconnect_after:
            exchange.disconnected_at = loop.time()
            raise OSError("client went away")
        if message.get("body"):
            exchange.bodies.append(message["body"])
        if (
            spec_version == "2.3"
            and len(exchange.bodies) == disconnect_after
            and exchange.disconnected_at is None
        ):
            exchange.disconnected_at = loop.time()
            await inbox.put({"type": "http.disconnect"})

    with contextlib.suppress(ClientDisconnect):
        await asyncio.wait_for(
            gw.app(chat_scope(gw, spec_version), receive, send), timeout=timeout_s
        )
    exchange.ended_at = loop.time()
    return exchange


def chat_scope(gw: Gateway, spec_version: str = "2.3") -> dict[str, Any]:
    """An ASGI scope for an authenticated POST /v1/chat/completions."""
    return {
        "type": "http",
        "asgi": {"version": "3.0", "spec_version": spec_version},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "path": "/v1/chat/completions",
        "raw_path": b"/v1/chat/completions",
        "query_string": b"",
        "root_path": "",
        "headers": [
            (b"host", b"gw"),
            (b"content-type", b"application/json"),
            (b"authorization", f"Bearer {gw.key}".encode()),
        ],
        "client": ("127.0.0.1", 50000),
        "server": ("gw", 80),
    }
