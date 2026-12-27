"""Scenarios from specs/cost-accounting and specs/llm-providers (add-cost-accounting), in-process.

The request log is an in-memory store here; the PostgreSQL store is tested in
test_usage_store.py and the usage report in test_usage_report.py.
"""

import json
import logging
import time
import uuid
from dataclasses import asdict, fields
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any, Literal

import httpx
import httpx2
import pytest

from tests.fakes import (
    FailingUsageStore,
    FakeProvider,
    HangingUsageStore,
    InMemoryPromptCacheStore,
    InMemoryTenantStore,
    InMemoryUsageStore,
    PaidFakeProvider,
    Reply,
    completion_dict,
    customer_headers,
    expected_customer_hash,
    make_settings,
    raw_stream,
    running_gateway,
    sse_events,
)
from tests.test_live_account_context import account_gateway, ask
from tests.test_providers import ollama_with
from tokensaver.accounting.prices import PriceTable, UnpricedModelError
from tokensaver.accounting.recorder import (
    CacheProjection,
    UsageMetrics,
    UsageRecord,
    estimate_text_tokens,
    price_record,
    record_usage,
)
from tokensaver.accounting.store import UsageRow
from tokensaver.gateway.app import create_app
from tokensaver.providers import ProviderUpstreamError, build_provider

URL = "/v1/chat/completions"
PROFILE = "claude-list-2026-12"
SECRET_PROMPT = "my parcel 4711 is late, please help"
SECRET_ANSWER = "I am sorry to hear about parcel 4711"
SEVENTY_CHARS = "x" * 70  # -> 20 estimated input tokens
SEVEN = "abcdefg"  # 7 characters -> 2 estimated tokens alone, 5 of them -> 10


def chat(content: str = SECRET_PROMPT, **extra: Any) -> dict[str, Any]:
    return {"messages": [{"role": "user", "content": content}], **extra}


def cost(input_tokens: int, output_tokens: int) -> Decimal:
    """Projected cost of llama3.2:3b, priced as claude-sonnet-5-5 ($2 / $10 per MTok)."""
    return (Decimal(input_tokens) * 2 + Decimal(output_tokens) * 10) / 1_000_000


def a_record(**changes: Any) -> UsageRecord:
    values: dict[str, Any] = {
        "request_id": uuid.uuid4(),
        "tenant_id": 1,
        "model": "llama3.2:3b",
        "route": "large",
        "stream": False,
        "started_at": datetime.now(UTC),
        "started_monotonic": time.monotonic(),
        "status": "ok",
    }
    values.update(changes)
    return UsageRecord(**values)


@pytest.fixture
def prices() -> PriceTable:
    return PriceTable.load(make_settings().prices_file, PROFILE)


# --- Recording a non-streamed request ------------------------------------------------------


async def test_non_streamed_request_logs_a_complete_row() -> None:
    async with running_gateway(FakeProvider(Reply(SECRET_ANSWER))) as gw:
        response = await gw.client.post(URL, json=chat(), headers=gw.auth())

    assert response.status_code == 200
    (row,) = gw.usage.rows
    assert row.tenant_id == 1  # tenant "acme", the gateway's only tenant
    assert (row.model, row.stand_in_model, row.price_profile) == (
        "llama3.2:3b",
        "claude-sonnet-5-5",
        PROFILE,
    )
    assert (row.input_tokens, row.cached_input_tokens, row.output_tokens) == (7, 0, 3)
    assert row.cache_write_input_tokens == 0
    assert row.prefix_hash is None  # a user message alone has no stable prefix
    assert row.usage_estimated is False
    assert (row.route, row.cache_hit, row.stream) == ("large", False, False)
    assert (row.status, row.error_type) == ("ok", None)
    assert row.latency_ms >= 0
    assert row.projected_cost_usd == cost(7, 3)
    for value in asdict(row).values():
        assert "4711" not in str(value)


async def test_unauthenticated_request_is_not_logged() -> None:
    async with running_gateway() as gw:
        missing = await gw.client.post(URL, json=chat())
        unknown = await gw.client.post(URL, json=chat(), headers=gw.auth("ts_nope"))

    assert (missing.status_code, unknown.status_code) == (401, 401)
    assert gw.usage.rows == []
    assert gw.usage.insert_calls == 0


async def test_provider_error_is_logged_with_zero_cost() -> None:
    provider = FakeProvider(ProviderUpstreamError("boom", status=500))
    async with running_gateway(provider) as gw:
        response = await gw.client.post(URL, json=chat(), headers=gw.auth())

    assert response.status_code == 502
    (row,) = gw.usage.rows
    assert (row.status, row.error_type) == ("error", "provider_error")
    assert (row.input_tokens, row.cached_input_tokens, row.output_tokens) == (0, 0, 0)
    assert row.projected_cost_usd == 0


async def test_non_streamed_answer_without_usage_logs_an_estimated_row() -> None:
    # A provider that reports no usage: both sides are estimated from the text.
    provider = FakeProvider(Reply(SEVEN * 5, omit_usage=True))
    async with running_gateway(provider) as gw:
        response = await gw.client.post(
            URL, json=chat(SEVENTY_CHARS), headers=gw.auth()
        )

    assert response.status_code == 200
    (row,) = gw.usage.rows
    assert (row.status, row.error_type) == ("ok", None)
    assert row.usage_estimated is True
    assert (row.input_tokens, row.output_tokens) == (20, 10)
    assert row.projected_cost_usd == cost(20, 10)


# --- Request id ----------------------------------------------------------------------------


async def test_response_request_id_matches_the_log_row() -> None:
    async with running_gateway() as gw:
        plain = await gw.client.post(URL, json=chat(), headers=gw.auth())
        streamed = await gw.client.post(URL, json=chat(stream=True), headers=gw.auth())

    ids = [plain.headers["x-request-id"], streamed.headers["x-request-id"]]
    assert ids[0] != ids[1]
    assert [str(row.request_id) for row in gw.usage.rows] == ids
    assert [row.stream for row in gw.usage.rows] == [False, True]


async def test_client_supplied_request_id_is_replaced() -> None:
    async with running_gateway() as gw:
        response = await gw.client.post(
            URL, json=chat(), headers={**gw.auth(), "X-Request-ID": "client-123"}
        )

    request_id = response.headers["x-request-id"]
    assert request_id != "client-123"
    assert response.headers.get_list("x-request-id") == [request_id]
    (row,) = gw.usage.rows
    assert str(row.request_id) == request_id


async def test_unexpected_server_error_carries_the_request_id() -> None:
    provider = FakeProvider(RuntimeError("a bug, not a provider failure"))
    async with running_gateway(provider) as gw:
        transport = httpx.ASGITransport(app=gw.app, raise_app_exceptions=False)
        async with httpx.AsyncClient(
            transport=transport, base_url="http://gw"
        ) as client:
            response = await client.post(URL, json=chat(), headers=gw.auth())

    assert response.status_code == 500
    assert response.json()["error"]["type"] == "server_error"
    request_id = response.headers["x-request-id"]
    (row,) = gw.usage.rows
    assert str(row.request_id) == request_id
    assert (row.status, row.error_type) == ("error", "server_error")


# --- Writing the row ------------------------------------------------------------------------


async def test_log_write_failure_does_not_fail_the_request(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.ERROR, logger="tokensaver.accounting")
    usage = FailingUsageStore()
    async with running_gateway(FakeProvider(Reply("Hello")), usage=usage) as gw:
        response = await gw.client.post(URL, json=chat(), headers=gw.auth())

    assert response.status_code == 200
    assert response.json()["choices"][0]["message"]["content"] == "Hello"
    assert usage.insert_calls == 1
    request_id = response.headers["x-request-id"]
    (record,) = [r for r in caplog.records if r.name == "tokensaver.accounting"]
    assert record.levelno == logging.ERROR
    assert request_id in record.getMessage()


async def test_slow_log_write_is_abandoned_after_the_timeout(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.ERROR, logger="tokensaver.accounting")
    settings = make_settings(usage_write_timeout_s=0.2)
    usage = HangingUsageStore()
    async with running_gateway(settings=settings, usage=usage) as gw:
        before = gw.services.metrics.usage_write_timeouts_total
        started = time.monotonic()
        response = await gw.client.post(URL, json=chat(), headers=gw.auth())
        elapsed = time.monotonic() - started
        after = gw.services.metrics.usage_write_timeouts_total

    assert response.status_code == 200
    assert elapsed < 1.0
    assert after == before + 1
    (record,) = [r for r in caplog.records if r.name == "tokensaver.accounting"]
    assert record.levelno == logging.ERROR
    message = record.getMessage()
    assert response.headers["x-request-id"] in message
    for field_text in (
        "tenant_id=1",
        "model=llama3.2:3b",
        "route=large",
        "status=ok",
        "input_tokens=7",
        "cached_input_tokens=0",
        "output_tokens=3",
        "usage_estimated=False",
        f"projected_cost_usd={cost(7, 3)}",
    ):
        assert field_text in message
    assert "4711" not in message


# --- Pricing --------------------------------------------------------------------------------


async def test_recording_an_unpriced_model_fails(prices: PriceTable) -> None:
    record = a_record(model="mistral:7b", input_tokens=10, output_tokens=5)

    with pytest.raises(UnpricedModelError, match="mistral:7b"):
        price_record(prices, record)

    store = InMemoryUsageStore()
    written = await record_usage(store, prices, UsageMetrics(), record, timeout_s=2.0)
    assert written is False
    assert store.rows == []


async def test_cache_hit_costs_zero(prices: PriceTable) -> None:
    store = InMemoryUsageStore()
    record = a_record(route="cache", input_tokens=1000, output_tokens=500)

    assert await record_usage(store, prices, UsageMetrics(), record, timeout_s=2.0)

    (row,) = store.rows
    assert (row.route, row.cache_hit) == ("cache", True)
    assert row.projected_cost_usd == 0
    assert (row.input_tokens, row.output_tokens) == (1000, 500)


async def test_a_fixed_record_is_priced_at_zero(prices: PriceTable) -> None:
    store = InMemoryUsageStore()
    record = a_record(route="fixed", account_outcome="sign_in")

    assert await record_usage(store, prices, UsageMetrics(), record, timeout_s=2.0)

    (row,) = store.rows
    assert (row.route, row.cache_hit) == ("fixed", False)
    assert row.projected_cost_usd == 0
    assert row.account_outcome == "sign_in"


def test_local_model_without_a_stand_in_is_rejected() -> None:
    with pytest.raises(UnpricedModelError) as error:
        create_app(make_settings(large_model="llama3.1:8b"))

    assert "llama3.1:8b" in str(error.value)
    assert PROFILE in str(error.value)


def test_unknown_price_profile_is_rejected() -> None:
    with pytest.raises(ValueError, match="no-such-profile"):
        create_app(make_settings(price_profile="no-such-profile"))


# --- Streaming ------------------------------------------------------------------------------


@pytest.mark.parametrize("chars", [(0, 0), (7, 2), (35, 10), (70, 20)])
def test_text_token_estimate_is_ceil_of_chars_over_3_5(chars: tuple[int, int]) -> None:
    assert estimate_text_tokens(chars[0]) == chars[1]


async def test_streamed_request_logs_correct_tokens_and_cost() -> None:
    async with running_gateway() as gw:
        response = await gw.client.post(
            URL,
            json=chat(stream=True, stream_options={"include_usage": True}),
            headers=gw.auth(),
        )

    assert sse_events(response.text)[-1] == "[DONE]"
    (row,) = gw.usage.rows
    assert (row.input_tokens, row.output_tokens) == (7, 2)
    assert (row.usage_estimated, row.stream, row.status) == (False, True, "ok")
    assert row.projected_cost_usd == Decimal("0.000034")


async def test_streamed_usage_is_logged_when_the_client_did_not_ask_for_it() -> None:
    async with running_gateway() as gw:
        response = await gw.client.post(URL, json=chat(stream=True), headers=gw.auth())

    events = sse_events(response.text)
    assert events[-1] == "[DONE]"
    assert all(json.loads(e)["choices"] for e in events[:-1])  # no usage-only chunk
    (row,) = gw.usage.rows
    assert (row.input_tokens, row.output_tokens, row.usage_estimated) == (7, 2, False)


async def test_non_streamed_and_streamed_requests_produce_the_same_log_fields() -> None:
    same_usage = {"prompt_tokens": 7, "completion_tokens": 3, "total_tokens": 10}
    provider = FakeProvider(
        Reply("Hi there", chunks=["Hi", " there"], usage=same_usage)
    )
    async with running_gateway(provider) as gw:
        await gw.client.post(URL, json=chat(), headers=gw.auth())
        await gw.client.post(URL, json=chat(stream=True), headers=gw.auth())

    plain, streamed = (asdict(row) for row in gw.usage.rows)
    filled = {name for name, value in plain.items() if value is not None}
    assert filled == {name for name, value in streamed.items() if value is not None}
    differing = {f.name for f in fields(UsageRow) if plain[f.name] != streamed[f.name]}
    assert differing <= {"request_id", "stream", "latency_ms", "created_at"}
    assert {"request_id", "stream"} <= differing


@pytest.mark.parametrize("spec_version", ["2.3", "2.4"])
async def test_disconnected_stream_logs_an_estimated_row(spec_version: str) -> None:
    provider = FakeProvider(Reply(chunks=[SEVEN] * 10, stall_after=5))
    if spec_version == "2.4":  # `send` itself fails, so the provider must keep sending
        provider = FakeProvider(Reply(chunks=[SEVEN] * 10))
    async with running_gateway(provider) as gw:
        exchange = await raw_stream(
            gw,
            chat(SEVENTY_CHARS, stream=True),
            spec_version=spec_version,  # type: ignore[arg-type]
            disconnect_after=5,
        )

    assert len(exchange.bodies) == 5
    (row,) = gw.usage.rows
    assert str(row.request_id) == exchange.headers["x-request-id"]
    assert (row.status, row.usage_estimated) == ("cancelled", True)
    assert (row.input_tokens, row.output_tokens) == (20, 10)
    assert row.projected_cost_usd == cost(20, 10)
    assert provider.streams_closed == [True]
    assert gw.usage.insert_calls == 1


async def test_stream_failing_midway_logs_an_estimated_row() -> None:
    failure = ProviderUpstreamError("upstream fell over", status=500)
    provider = FakeProvider(Reply(chunks=[SEVEN], fail=failure))
    async with running_gateway(provider) as gw:
        response = await gw.client.post(
            URL, json=chat(SEVENTY_CHARS, stream=True), headers=gw.auth()
        )

    last = json.loads(sse_events(response.text)[-1])
    assert last["error"]["type"] == "provider_error"
    (row,) = gw.usage.rows
    assert (row.status, row.error_type) == ("error", "provider_error")
    assert row.usage_estimated is True
    assert (row.input_tokens, row.output_tokens) == (20, 2)


async def test_stream_failing_with_an_unexpected_error_logs_a_server_error_row(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.ERROR, logger="tokensaver.gateway.proxy")
    provider = FakeProvider(Reply(chunks=[SEVEN], fail=RuntimeError("a bug")))
    async with running_gateway(provider) as gw:
        response = await gw.client.post(
            URL, json=chat(SEVENTY_CHARS, stream=True), headers=gw.auth()
        )

    events = sse_events(response.text)
    assert json.loads(events[-1])["error"]["type"] == "server_error"
    assert "[DONE]" not in events
    (row,) = gw.usage.rows
    assert (row.status, row.error_type) == ("error", "server_error")
    assert row.usage_estimated is True
    assert (row.input_tokens, row.output_tokens) == (20, 2)
    (record,) = [r for r in caplog.records if r.name == "tokensaver.gateway.proxy"]
    assert response.headers["x-request-id"] in record.getMessage()
    assert record.exc_info is not None


async def test_stream_timing_out_midway_logs_an_estimated_row() -> None:
    provider = FakeProvider(Reply(chunks=[SEVEN] * 3, stall_after=1))
    settings = make_settings(request_timeout_s=0.3)
    async with running_gateway(provider, settings=settings) as gw:
        response = await gw.client.post(
            URL, json=chat(SEVENTY_CHARS, stream=True), headers=gw.auth()
        )

    assert response.status_code == 200  # the stream had started
    assert json.loads(sse_events(response.text)[-1])["error"]["type"] == "timeout"
    (row,) = gw.usage.rows
    assert (row.status, row.error_type) == ("error", "timeout")
    assert row.usage_estimated is True
    assert (row.input_tokens, row.output_tokens) == (20, 2)
    assert provider.streams_closed == [True]


async def test_stream_timing_out_before_its_first_chunk_is_logged_with_zero_cost() -> (
    None
):
    provider = FakeProvider(Reply(chunks=[SEVEN], stall_after=0))
    settings = make_settings(request_timeout_s=0.2)
    async with running_gateway(provider, settings=settings) as gw:
        response = await gw.client.post(URL, json=chat(stream=True), headers=gw.auth())

    assert response.status_code == 504
    (row,) = gw.usage.rows
    assert (row.status, row.error_type, row.stream) == ("error", "timeout", True)
    assert (row.input_tokens, row.output_tokens) == (0, 0)
    assert row.projected_cost_usd == 0


async def test_completed_stream_closed_by_the_client_is_recorded_once() -> None:
    provider = FakeProvider(Reply(chunks=["Hel", "lo"]))
    async with running_gateway(provider) as gw:
        # Two content events and [DONE] arrive; the client then fails the final send, so
        # the generator's own cleanup and the response's close step both run.
        exchange = await raw_stream(
            gw, chat(stream=True), spec_version="2.4", disconnect_after=3
        )

    assert exchange.bodies[-1] == b"data: [DONE]\n\n"
    (row,) = gw.usage.rows
    assert str(row.request_id) == exchange.headers["x-request-id"]
    assert (row.input_tokens, row.output_tokens, row.status) == (7, 2, "ok")
    assert row.usage_estimated is False
    assert gw.usage.insert_calls == 1


@pytest.mark.parametrize("spec_version", ["2.3", "2.4"])
async def test_slow_usage_write_after_a_disconnect_ends_the_request(
    spec_version: str, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.ERROR, logger="tokensaver.accounting")
    provider = FakeProvider(Reply(chunks=[SEVEN] * 3, stall_after=1))
    if spec_version == "2.4":
        provider = FakeProvider(Reply(chunks=[SEVEN] * 3))
    settings = make_settings(usage_write_timeout_s=0.2)
    usage = HangingUsageStore()
    async with running_gateway(provider, settings=settings, usage=usage) as gw:
        before = gw.services.metrics.usage_write_timeouts_total
        exchange = await raw_stream(
            gw,
            chat(SEVENTY_CHARS, stream=True),
            spec_version=spec_version,  # type: ignore[arg-type]
            disconnect_after=1,
        )
        after = gw.services.metrics.usage_write_timeouts_total

    assert exchange.seconds_after_disconnect < 1.0
    assert after == before + 1
    assert usage.insert_calls == 1
    (record,) = [r for r in caplog.records if r.name == "tokensaver.accounting"]
    assert record.levelno == logging.ERROR
    message = record.getMessage()
    assert exchange.headers["x-request-id"] in message
    for field_text in ("status=cancelled", "input_tokens=20", "output_tokens=2"):
        assert field_text in message
    assert "usage_estimated=True" in message
    assert provider.streams_closed == [True]


async def test_client_disconnect_mid_stream_is_logged_at_debug_level(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    provider = FakeProvider(Reply(chunks=[SEVEN] * 3))
    async with running_gateway(provider) as gw:
        # ASGI 2.4: `send` fails, and Starlette raises ClientDisconnect mid-stream.
        exchange = await raw_stream(
            gw, chat(stream=True), spec_version="2.4", disconnect_after=1
        )

    request_id = exchange.headers["x-request-id"]
    debug = [r for r in caplog.records if "client disconnected mid-stream" in r.message]
    assert [r.levelno for r in debug] == [logging.DEBUG]
    assert request_id in debug[0].getMessage()
    assert [r for r in caplog.records if r.levelno >= logging.WARNING] == []
    (row,) = gw.usage.rows
    assert row.status == "cancelled"


# --- Spend guard (llm-providers) -------------------------------------------------------------


async def test_spend_guard_blocks_a_paid_call() -> None:
    provider = PaidFakeProvider()
    async with running_gateway(provider) as gw:
        response = await gw.client.post(URL, json=chat(), headers=gw.auth())

    assert response.status_code == 503
    assert response.json()["error"]["type"] == "provider_disabled"
    assert provider.calls == []
    (row,) = gw.usage.rows
    assert (row.status, row.error_type) == ("refused", "provider_disabled")
    assert (row.input_tokens, row.output_tokens) == (0, 0)
    assert row.projected_cost_usd == 0


async def test_spend_guard_blocks_a_paid_stream() -> None:
    provider = PaidFakeProvider()
    async with running_gateway(provider) as gw:
        response = await gw.client.post(URL, json=chat(stream=True), headers=gw.auth())

    assert response.status_code == 503
    assert response.headers["content-type"].startswith("application/json")
    assert response.json()["error"]["type"] == "provider_disabled"
    assert provider.calls == []
    (row,) = gw.usage.rows
    assert (row.status, row.stream) == ("refused", True)


async def test_local_provider_is_not_blocked_at_zero_spend() -> None:
    def answer(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(200, json=completion_dict("Hi from Ollama"))

    provider, seen = ollama_with(answer)
    assert provider.paid is False
    tenants = InMemoryTenantStore()
    _, key = await tenants.create("acme")
    app = create_app(
        make_settings(max_spend_usd=0.0),
        provider=provider,
        tenant_store=tenants,
        health_checks={},
        usage_store=InMemoryUsageStore(),
        prompt_cache_store=InMemoryPromptCacheStore(),
    )
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://gw"
        ) as client,
    ):
        response = await client.post(
            URL, json=chat(), headers={"Authorization": f"Bearer {key}"}
        )

    assert response.status_code == 200
    assert len(seen) == 1
    await provider.aclose()


# --- add-prompt-caching: pricing the projected prompt cache --------------------------------


@pytest.mark.parametrize(("ttl", "expected"), [("5m", "0.0073"), ("1h", "0.0082")])
def test_cache_write_tokens_are_priced_at_the_cache_write_rate_for_the_ttl(
    prices: PriceTable, ttl: Literal["5m", "1h"], expected: str
) -> None:
    # claude-sonnet-5-5: 2.00 input, 2.50 5-minute write, 4.00 1-hour write, 10.00 output.
    record = a_record(
        input_tokens=1_000,
        output_tokens=500,
        cache=CacheProjection("p" * 64, write_tokens=600),
    )

    row = price_record(prices, record, ttl=ttl)

    assert (row.input_tokens, row.cache_write_input_tokens) == (1_000, 600)
    assert row.cached_input_tokens == 0
    assert row.projected_cost_usd == Decimal(expected)


async def test_the_providers_cached_token_report_is_not_used_for_cost() -> None:
    usage = {
        "prompt_tokens": 632,
        "completion_tokens": 10,
        "total_tokens": 642,
        "prompt_tokens_details": {"cached_tokens": 621},
    }
    async with running_gateway(FakeProvider(Reply(usage=usage))) as gw:
        response = await gw.client.post(URL, json=chat(), headers=gw.auth())

    assert response.status_code == 200
    (row,) = gw.usage.rows
    assert row.prefix_hash is None
    assert (row.cached_input_tokens, row.cache_write_input_tokens) == (0, 0)
    assert row.projected_cost_usd == cost(632, 10)


@pytest.mark.parametrize(
    ("input_tokens", "cache", "expected"),
    [
        (100, CacheProjection("h", cached_tokens=600), (100, 0)),
        (100, CacheProjection("h", write_tokens=600), (0, 100)),
        (0, CacheProjection("h", write_tokens=600), (0, 0)),
        (700, CacheProjection("h", cached_tokens=600), (600, 0)),
    ],
)
def test_projected_cache_tokens_are_clamped_to_the_input(
    prices: PriceTable,
    input_tokens: int,
    cache: CacheProjection,
    expected: tuple[int, int],
) -> None:
    row = price_record(prices, a_record(input_tokens=input_tokens, cache=cache))

    assert (row.cached_input_tokens, row.cache_write_input_tokens) == expected
    assert row.prefix_hash == "h"


async def test_client_keep_alive_is_replaced_by_the_gateway_setting() -> None:
    def answer(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(200, json=completion_dict("Hi"))

    seen: list[httpx2.Request] = []

    def record(request: httpx2.Request) -> httpx2.Response:
        seen.append(request)
        return answer(request)

    settings = make_settings(ollama_keep_alive="30m")
    provider = build_provider(
        settings, http_client=httpx2.AsyncClient(transport=httpx2.MockTransport(record))
    )
    tenants = InMemoryTenantStore()
    _, key = await tenants.create("dev")
    app = create_app(
        settings,
        provider=provider,
        tenant_store=tenants,
        health_checks={},
        usage_store=InMemoryUsageStore(),
        prompt_cache_store=InMemoryPromptCacheStore(),
    )
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://gw"
        ) as client,
    ):
        response = await client.post(
            URL,
            json=chat(keep_alive=-1),
            headers={"Authorization": f"Bearer {key}"},
        )

    assert response.status_code == 200
    (upstream,) = seen
    assert json.loads(upstream.content)["keep_alive"] == "30m"
    await provider.aclose()


# --- add-live-account-context ------------------------------------------------------------


async def test_a_fixed_answer_is_logged_at_zero_cost() -> None:
    async with account_gateway() as (gw, _, _):
        await ask(gw, "where is my order O-000012")  # an id, no customer: sign-in

        (row,) = gw.usage.rows
        assert (row.route, row.cache_hit, row.status) == ("fixed", False, "ok")
        assert (row.model, row.stand_in_model) == ("llama3.2:3b", "claude-sonnet-5-5")
        assert (
            row.input_tokens,
            row.cached_input_tokens,
            row.cache_write_input_tokens,
            row.output_tokens,
        ) == (0, 0, 0, 0)
        assert row.prefix_hash is None
        assert row.projected_cost_usd == 0


async def test_a_customer_signature_rejection_is_logged_at_zero_cost() -> None:
    async with account_gateway() as (gw, secret, _):
        headers = {**gw.auth(), **customer_headers(secret, "C-0001")}
        headers["X-Customer-Signature"] = "0" * 64
        response = await gw.client.post(
            "/v1/chat/completions", json=chat("where is my order"), headers=headers
        )

        assert response.status_code == 401
        (row,) = gw.usage.rows
        assert (row.route, row.status, row.error_type) == (
            "fixed",
            "refused",
            "invalid_customer_signature",
        )
        assert (row.input_tokens, row.output_tokens, row.projected_cost_usd) == (
            0,
            0,
            0,
        )
        assert row.account_outcome is None


async def test_a_signed_live_answer_logs_its_outcome_and_customer_hash() -> None:
    async with account_gateway() as (gw, secret, _):
        await ask(gw, "where is my order", secret, "C-0001")

        (row,) = gw.usage.rows
        assert (row.route, row.account_outcome) == ("large", "answered")
        assert row.customer_hash == expected_customer_hash(1, "C-0001")
        assert all("C-0001" not in str(v) for v in asdict(row).values())


async def test_a_static_request_logs_no_outcome() -> None:
    async with running_gateway() as gw:
        await gw.client.post(
            "/v1/chat/completions",
            json=chat("what is your refund policy"),
            headers=gw.auth(),
        )

        (row,) = gw.usage.rows
        assert (row.account_outcome, row.customer_hash) == (None, None)
        assert (row.account_sections, row.account_selection) == (None, None)
