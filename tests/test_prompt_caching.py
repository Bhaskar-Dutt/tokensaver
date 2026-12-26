"""Scenarios from specs/prompt-caching (add-prompt-caching), in-process.

The prompt cache runs on an in-memory store and a fake clock: time moves only when a test
moves it, and no test sleeps to wait for a TTL.
"""

import asyncio
import logging
import time
from decimal import Decimal
from typing import Any, Literal

import pytest

from tests.fakes import (
    FakeClock,
    FakeProvider,
    Gateway,
    HangingPromptCacheStore,
    InMemoryPromptCacheStore,
    PaidFakeProvider,
    Reply,
    make_settings,
    raw_stream,
    running_gateway,
)
from tokensaver.accounts import MockAccountService, render_customer_block
from tokensaver.prompting import build_layout
from tokensaver.providers import ChatCompletionRequest, ProviderUpstreamError

URL = "/v1/chat/completions"
# Over 512 bytes, so the byte check never skips it; FakeProvider counts it as 600 tokens.
SUPPORT_PROMPT = (
    "You are the support assistant of an online shop. Answer politely and briefly. "
    "Never promise refunds; explain the returns policy instead. "
) * 6
OTHER_PROMPT = SUPPORT_PROMPT.replace("politely", "kindly")
USAGE = {"prompt_tokens": 632, "completion_tokens": 10, "total_tokens": 642}


def ask(question: str, system: str = SUPPORT_PROMPT, **extra: Any) -> dict[str, Any]:
    return {
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": question},
        ],
        **extra,
    }


def provider(*script: Reply | Exception, **kwargs: Any) -> FakeProvider:
    return FakeProvider(*(script or (Reply(usage=USAGE),)), **kwargs)


def cache_counts(gw: Gateway) -> list[tuple[int, int]]:
    """(cached-prefix, cache-write) tokens of every log row, in order."""
    return [(r.cached_input_tokens, r.cache_write_input_tokens) for r in gw.usage.rows]


async def send(gw: Gateway, body: dict[str, Any], key: str | None = None) -> int:
    response = await gw.client.post(URL, json=body, headers=gw.auth(key))
    return response.status_code


# --- Stable prefix layout -------------------------------------------------------------------


def a_request(*messages: tuple[str, str], **extra: Any) -> ChatCompletionRequest:
    return ChatCompletionRequest.model_validate(
        {"messages": [{"role": r, "content": c} for r, c in messages], **extra}
    )


def test_context_block_is_placed_between_the_system_prompt_and_the_conversation() -> (
    None
):
    layout = build_layout(a_request(("system", "S"), ("user", "U")), context_block="C")

    sent = [(m.role, m.content) for m in layout.request.messages]
    assert sent == [("system", "S"), ("system", "C"), ("user", "U")]
    assert layout.prefix is not None
    assert [(m.role, m.content) for m in layout.prefix.messages] == sent[:2]


def test_client_messages_are_never_reordered() -> None:
    messages = [("system", "A"), ("user", "U1"), ("system", "B"), ("user", "U2")]

    layout = build_layout(a_request(*messages))

    assert [(m.role, m.content) for m in layout.request.messages] == messages
    assert layout.prefix is not None
    assert [(m.role, m.content) for m in layout.prefix.messages] == [("system", "A")]


def test_customer_data_does_not_change_the_prefix_hash() -> None:
    records = MockAccountService(7).records("C-0001")
    assert records is not None
    block = render_customer_block(records)
    request = a_request(
        ("system", "S"), ("user", "U1"), ("assistant", "A1"), ("user", "U2")
    )

    without = build_layout(request)
    with_data = build_layout(request, customer_block=block)

    assert without.prefix is not None and with_data.prefix is not None
    assert with_data.prefix.hash == without.prefix.hash
    assert [(m.role, m.content) for m in with_data.request.messages] == [
        ("system", "S"),
        ("user", "U1"),
        ("assistant", "A1"),
        ("system", block),
        ("user", "U2"),
    ]
    # With a context block too, the customer data still stays out of the prefix.
    both = build_layout(request, context_block="C", customer_block=block)
    assert both.prefix is not None
    assert both.prefix.hash == build_layout(request, context_block="C").prefix.hash  # type: ignore[union-attr]
    assert block not in both.prefix.canonical.decode()


def test_developer_messages_and_tools_belong_to_the_stable_prefix() -> None:
    tool = {"type": "function", "function": {"name": "track_order"}}
    layout = build_layout(
        a_request(("developer", "D"), ("system", "S"), ("user", "U"), tools=[tool])
    )

    assert layout.prefix is not None
    assert list(layout.prefix.tools) == [tool]
    assert [m.role for m in layout.prefix.messages] == ["developer", "system"]
    assert layout.prefix_request().messages == list(layout.prefix.messages)


# --- Prefix hash ----------------------------------------------------------------------------


async def test_a_changed_prefix_gets_a_new_prefix_hash() -> None:
    changed = SUPPORT_PROMPT[:-1] + "!"  # one character changed
    async with running_gateway(provider()) as gw:
        for body in (
            ask("Where is my order?"),
            ask("Can I return shoes?"),
            ask("Hi", changed),
        ):
            assert await send(gw, body) == 200

    first, second, third = (row.prefix_hash for row in gw.usage.rows)
    assert first is not None and len(first) == 64
    assert first == second
    assert third != first

    # A changed tool or a changed context block changes the hash too.
    base = a_request(("system", "S"), ("user", "U"))
    hashes = {
        _hash(build_layout(base, "C1")),
        _hash(build_layout(base, "C2")),
        _hash(
            build_layout(a_request(("system", "S"), ("user", "U"), tools=[{"a": 1}]))
        ),
        _hash(
            build_layout(a_request(("system", "S"), ("user", "U"), tools=[{"a": 2}]))
        ),
    }
    assert len(hashes) == 4


def _hash(layout: Any) -> str:
    assert layout.prefix is not None
    return str(layout.prefix.hash)


def test_the_canonical_form_ignores_key_order_but_not_message_order() -> None:
    a = build_layout(
        a_request(("system", "S"), ("user", "x"), tools=[{"a": 1, "b": 2}])
    )
    b = build_layout(
        a_request(("system", "S"), ("user", "y"), tools=[{"b": 2, "a": 1}])
    )
    c = build_layout(a_request(("system", "S2"), ("system", "S"), ("user", "x")))
    d = build_layout(a_request(("system", "S"), ("system", "S2"), ("user", "x")))

    assert _hash(a) == _hash(b)
    assert _hash(c) != _hash(d)


async def test_a_request_without_a_stable_prefix_has_no_prefix_hash() -> None:
    async with running_gateway(provider()) as gw:
        body = {"messages": [{"role": "user", "content": "Where is my order?"}]}
        assert await send(gw, body) == 200

    (row,) = gw.usage.rows
    assert row.prefix_hash is None
    assert cache_counts(gw) == [(0, 0)]
    assert gw.provider.prefix_calls == []


# --- Projected prompt cache -----------------------------------------------------------------


async def test_two_requests_with_the_same_prefix_report_the_same_prefix_hash_and_cached_prefix_tokens_on_the_second() -> (
    None
):
    clock = FakeClock()
    async with running_gateway(provider(), clock=clock) as gw:
        assert await send(gw, ask("Where is my order?")) == 200
        clock.advance(60)
        assert await send(gw, ask("Can I return shoes?")) == 200

    first, second = gw.usage.rows
    assert first.prefix_hash == second.prefix_hash
    assert cache_counts(gw) == [(0, 600), (600, 0)]


async def test_projected_cost_uses_cache_read_for_cached_prefix_tokens() -> None:
    clock = FakeClock()
    async with running_gateway(provider(), clock=clock) as gw:
        await send(gw, ask("Where is my order?"))
        clock.advance(60)
        await send(gw, ask("Can I return shoes?"))

    first, second = gw.usage.rows
    # claude-sonnet-5-5: 2.00 input, 2.50 cache write, 0.10 cache read, 10.00 output.
    assert first.projected_cost_usd == Decimal("0.001664")  # 32 in, 600 write, 10 out
    assert second.projected_cost_usd == Decimal("0.000224")  # 32 in, 600 read, 10 out
    without_caching = (Decimal(632) * 2 + Decimal(10) * 10) / 1_000_000
    assert without_caching == Decimal("0.001364")


async def test_cache_read_refreshes_ttl() -> None:
    clock = FakeClock()
    async with running_gateway(provider(), clock=clock) as gw:
        await send(gw, ask("t0"))
        clock.advance(4 * 60)
        await send(gw, ask("t0 + 4 min"))  # a read: the lifetime restarts here
        clock.advance(4 * 60)
        await send(gw, ask("t0 + 8 min"))  # 8 min after the write, 4 after the read

    assert cache_counts(gw) == [(0, 600), (600, 0), (600, 0)]


async def test_cache_entry_expires_after_ttl_from_request_start() -> None:
    clock = FakeClock()
    async with running_gateway(provider(), clock=clock) as gw:
        await send(gw, ask("written at t0"))
        clock.advance(5 * 60 + 1)
        await send(gw, ask("starts at t0 + TTL + 1 s"))

    assert cache_counts(gw) == [(0, 600), (0, 600)]


class SlowPrefixCount(FakeProvider):
    """A provider whose prefix-only call takes `seconds` on the fake clock."""

    def __init__(self, clock: FakeClock, seconds: float) -> None:
        super().__init__(Reply(usage=USAGE))
        self._clock = clock
        self._seconds = seconds

    async def measure_prompt_tokens(self, request: ChatCompletionRequest) -> int:
        self._clock.advance(self._seconds)
        return await super().measure_prompt_tokens(request)


def epoch_ms(clock: FakeClock) -> int:
    return int(clock().timestamp() * 1000)


async def test_a_slow_prefix_count_reads_the_entry_as_it_was_at_request_start() -> None:
    clock = FakeClock()
    store = InMemoryPromptCacheStore(clock)
    slow = SlowPrefixCount(clock, seconds=5)
    async with running_gateway(slow, clock=clock, prompt_cache=store) as gw:
        await send(gw, ask("t0"))  # a write: the entry lives until t0 + 5 min
        store.counts.clear()  # the stored count is lost: the next request counts again
        clock.advance(5 * 60 - 5 - 1)
        started = epoch_ms(clock)
        # Starts 1 s before the entry expires; its 5 s count ends after the expiry.
        await send(gw, ask("t0 + 4 min 59 s"))
        (expiry,) = store.entries.values()
        clock.advance(5 * 60 - 5 + 1)
        await send(gw, ask("1 s after the refreshed entry expires"))

    assert cache_counts(gw) == [(0, 600), (600, 0), (0, 600)]
    # The read restarted the lifetime from its request's start, not from the count's end.
    assert expiry == started + 5 * 60 * 1000
    assert len(slow.prefix_calls) == 2


async def test_a_one_hour_ttl_keeps_the_entry_past_five_minutes() -> None:
    clock = FakeClock()
    settings = make_settings(prompt_cache_ttl="1h")
    async with running_gateway(provider(), settings=settings, clock=clock) as gw:
        await send(gw, ask("t0"))
        clock.advance(59 * 60)
        await send(gw, ask("t0 + 59 min"))

    assert cache_counts(gw) == [(0, 600), (600, 0)]
    # The write is priced at the 1-hour rate (4.00): 32 in, 600 write, 10 out.
    assert gw.usage.rows[0].projected_cost_usd == Decimal("0.002564")


async def test_a_prefix_below_the_minimum_is_never_cached() -> None:
    clock = FakeClock()
    async with running_gateway(provider(prefix_tokens=400), clock=clock) as gw:
        await send(gw, ask("Where is my order?"))
        clock.advance(60)
        await send(gw, ask("Can I return shoes?"))

    first, second = gw.usage.rows
    assert first.prefix_hash is not None and first.prefix_hash == second.prefix_hash
    assert cache_counts(gw) == [(0, 0), (0, 0)]
    assert gw.prompt_cache.entries == {}  # type: ignore[attr-defined]


async def test_a_prefix_too_short_to_reach_the_minimum_is_not_counted() -> None:
    async with running_gateway(provider()) as gw:
        await send(gw, ask("Hi", system="Be brief."))

    (row,) = gw.usage.rows
    assert row.prefix_hash is not None
    assert cache_counts(gw) == [(0, 0)]
    assert gw.provider.prefix_calls == []  # a few bytes cannot be 512 tokens


# --- Entries become readable when the response starts ---------------------------------------


async def test_two_simultaneous_first_requests_are_both_projected_as_cache_writes() -> (
    None
):
    release = asyncio.Event()
    held = Reply(usage=USAGE, hold=release)
    fake = provider(held, held, Reply(usage=USAGE))
    async with running_gateway(fake) as gw:

        async def release_when_both_started() -> None:
            while len(fake.calls) < 2:
                await asyncio.sleep(0)
            release.set()

        statuses = await asyncio.gather(
            send(gw, ask("first")), send(gw, ask("second")), release_when_both_started()
        )
        assert statuses[:2] == [200, 200]
        assert await send(gw, ask("third, after both responses started")) == 200

    assert cache_counts(gw) == [(0, 600), (0, 600), (600, 0)]


async def test_a_failed_request_does_not_make_its_prefix_cached() -> None:
    fake = provider(
        ProviderUpstreamError("upstream broke", status=500), Reply(usage=USAGE)
    )
    async with running_gateway(fake) as gw:
        assert await send(gw, ask("first")) == 502
        assert await send(gw, ask("second")) == 200

    first, second = gw.usage.rows
    assert first.status == "error"
    assert first.prefix_hash is not None
    assert (first.input_tokens, first.cached_input_tokens) == (0, 0)
    assert first.cache_write_input_tokens == 0
    assert (second.cached_input_tokens, second.cache_write_input_tokens) == (0, 600)


async def test_stream_failing_after_first_chunk_still_marks_prefix() -> None:
    clock = FakeClock()
    failing = Reply(
        chunks=["Hel", "lo"], fail=ProviderUpstreamError("broke", status=500)
    )
    async with running_gateway(
        provider(failing, Reply(usage=USAGE)), clock=clock
    ) as gw:
        response = await gw.client.post(
            URL, json=ask("first", stream=True), headers=gw.auth()
        )
        assert response.status_code == 200
        assert "provider_error" in response.text
        clock.advance(60)
        assert await send(gw, ask("second")) == 200

    first, second = gw.usage.rows
    assert first.status == "error"
    assert (second.cached_input_tokens, second.cache_write_input_tokens) == (600, 0)


async def test_streamed_request_marks_its_prefix_and_is_read_next_time() -> None:
    clock = FakeClock()
    async with running_gateway(provider(), clock=clock) as gw:
        await gw.client.post(URL, json=ask("first", stream=True), headers=gw.auth())
        clock.advance(60)
        await gw.client.post(URL, json=ask("second", stream=True), headers=gw.auth())

    # Marked when the first chunk arrived, so the second stream reads it.
    assert cache_counts(gw) == [(0, 600), (600, 0)]


@pytest.mark.parametrize("spec_version", ["2.3", "2.4"])
async def test_interrupted_stream_keeps_its_projection_clamped(
    spec_version: Literal["2.3", "2.4"],
) -> None:
    reply = Reply(chunks=["a" * 7] * 5, stall_after=1)
    if spec_version == "2.4":  # `send` itself fails, so the provider must keep sending
        reply = Reply(chunks=["a" * 7] * 5)
    async with running_gateway(provider(reply)) as gw:
        exchange = await raw_stream(
            gw, ask("q", stream=True), spec_version=spec_version, disconnect_after=1
        )

    assert exchange.status == 200
    (row,) = gw.usage.rows
    assert row.usage_estimated is True
    assert row.prefix_hash is not None
    # Estimated input is ceil(chars / 3.5) of the messages; the write fits inside it.
    assert row.cache_write_input_tokens == min(600, row.input_tokens)
    assert row.cached_input_tokens == 0


# --- Scope ----------------------------------------------------------------------------------


async def test_workspace_scope_shares_cached_prefixes_across_tenants() -> None:
    clock = FakeClock()
    settings = make_settings(prompt_cache_scope="workspace")
    async with running_gateway(provider(), settings=settings, clock=clock) as gw:
        _, other_key = await gw.tenants.create("other")
        await send(gw, ask("from acme"))
        clock.advance(60)
        await send(gw, ask("from other"), key=other_key)

    assert cache_counts(gw) == [(0, 600), (600, 0)]


async def test_tenant_scope_keeps_cached_prefixes_apart() -> None:
    clock = FakeClock()
    settings = make_settings(prompt_cache_scope="tenant")
    async with running_gateway(provider(), settings=settings, clock=clock) as gw:
        _, other_key = await gw.tenants.create("other")
        await send(gw, ask("from acme"))
        clock.advance(60)
        await send(gw, ask("from other"), key=other_key)
        clock.advance(60)
        await send(gw, ask("from other again"), key=other_key)

    assert cache_counts(gw) == [(0, 600), (0, 600), (600, 0)]
    assert len(gw.provider.prefix_calls) == 1  # token counts are shared by every scope


# --- Exact prefix token counts --------------------------------------------------------------


async def test_prefix_tokens_are_counted_once_per_prefix() -> None:
    async with running_gateway(provider()) as gw:
        for question in ("one", "two", "three"):
            await send(gw, ask(question))

    (prefix_call,) = gw.provider.prefix_calls
    assert [(m.role, m.content) for m in prefix_call.messages] == [
        ("system", SUPPORT_PROMPT)
    ]
    assert prefix_call.max_tokens == 256  # the gateway's cap; the probe itself sets 1
    assert len(gw.usage.rows) == 3


async def test_the_prefix_count_is_sent_with_max_tokens_1() -> None:
    seen: list[ChatCompletionRequest] = []

    class Probe(FakeProvider):
        async def chat(self, request: ChatCompletionRequest) -> Any:
            seen.append(request)
            return await super().chat(request)

    probe = Probe(Reply(usage=USAGE))
    # The base implementation of measure_prompt_tokens, not FakeProvider's override.
    tokens = await FakeProvider.__mro__[1].measure_prompt_tokens(  # type: ignore[attr-defined]
        probe, a_request(("system", "S"), model="m", max_tokens=200, stream=True)
    )

    assert tokens == 632
    (sent,) = seen
    assert (sent.max_tokens, sent.stream) == (1, False)


async def test_a_failed_prefix_count_leaves_the_request_uncached(
    caplog: pytest.LogCaptureFixture,
) -> None:
    fake = provider(
        prefix_tokens=[ProviderUpstreamError("count broke", status=500), 600]
    )
    async with running_gateway(fake) as gw:
        with caplog.at_level(logging.WARNING, logger="tokensaver.prompting"):
            response = await gw.client.post(URL, json=ask("first"), headers=gw.auth())
        metrics = gw.services.prompt_cache_metrics
        failures = metrics.prompt_cache_projection_failures_total
        await send(gw, ask("second"))

    assert response.status_code == 200
    first, second = gw.usage.rows
    assert first.prefix_hash is not None
    assert (first.cached_input_tokens, first.cache_write_input_tokens) == (0, 0)
    (warning,) = [r for r in caplog.records if r.name == "tokensaver.prompting"]
    assert warning.levelno == logging.WARNING
    assert response.headers["x-request-id"] in warning.getMessage()
    assert failures == 1
    assert len(fake.prefix_calls) == 2  # the next request counted again
    assert second.cache_write_input_tokens == 600


async def test_spend_guard_refuses_the_prefix_count_without_a_cache_warning(
    caplog: pytest.LogCaptureFixture,
) -> None:
    async with running_gateway(PaidFakeProvider(Reply(usage=USAGE))) as gw:
        with caplog.at_level(logging.WARNING, logger="tokensaver.prompting"):
            status = await send(gw, ask("q"))
        failures = (
            gw.services.prompt_cache_metrics.prompt_cache_projection_failures_total
        )

    assert status == 503
    (row,) = gw.usage.rows
    assert (row.status, row.error_type) == ("refused", "provider_disabled")
    assert gw.provider.prefix_calls == []
    assert failures == 0
    assert not [r for r in caplog.records if r.name == "tokensaver.prompting"]


async def test_a_slow_prefix_count_and_a_slow_reply_share_the_request_deadline() -> (
    None
):
    settings = make_settings(request_timeout_s=0.5)
    fake = provider(Reply(usage=USAGE, delay_s=0.4), prefix_delay_s=0.3)
    async with running_gateway(fake, settings=settings) as gw:
        started = time.monotonic()
        status = await send(gw, ask("q"))
        elapsed = time.monotonic() - started

    assert status == 504
    assert elapsed < 0.65  # one 0.5 s deadline, not 0.3 s + a fresh 0.5 s


# --- Failures never fail a request ----------------------------------------------------------


async def test_unreachable_prompt_cache_store_leaves_the_request_uncached(
    caplog: pytest.LogCaptureFixture,
) -> None:
    settings = make_settings(prompt_cache_timeout_s=0.2)
    async with running_gateway(
        provider(), settings=settings, prompt_cache=HangingPromptCacheStore()
    ) as gw:
        with caplog.at_level(logging.WARNING, logger="tokensaver.prompting"):
            started = time.monotonic()
            response = await gw.client.post(URL, json=ask("q"), headers=gw.auth())
            elapsed = time.monotonic() - started
        failures = (
            gw.services.prompt_cache_metrics.prompt_cache_projection_failures_total
        )

    assert response.status_code == 200
    assert elapsed < 1.0
    (row,) = gw.usage.rows
    assert row.prefix_hash is not None
    assert cache_counts(gw) == [(0, 0)]
    (warning,) = [r for r in caplog.records if r.name == "tokensaver.prompting"]
    assert warning.levelno == logging.WARNING
    assert response.headers["x-request-id"] in warning.getMessage()
    assert failures == 1


async def test_a_failed_mark_leaves_the_row_unchanged_and_is_counted(
    caplog: pytest.LogCaptureFixture,
) -> None:
    class MarkFails(HangingPromptCacheStore):
        async def lookup(self, key: str, ttl_ms: int) -> bool:
            return False

        async def get_count(self, key: str) -> int | None:
            return 600

    settings = make_settings(prompt_cache_timeout_s=0.1)
    async with running_gateway(
        provider(), settings=settings, prompt_cache=MarkFails()
    ) as gw:
        with caplog.at_level(logging.WARNING, logger="tokensaver.prompting"):
            assert await send(gw, ask("q")) == 200
        failures = (
            gw.services.prompt_cache_metrics.prompt_cache_projection_failures_total
        )

    assert cache_counts(gw) == [(0, 600)]
    assert failures == 1
    assert "mark" in caplog.records[-1].getMessage()


async def test_a_response_starting_after_the_ttl_leaves_nothing_cached() -> None:
    clock = FakeClock()
    release = asyncio.Event()
    fake = provider(Reply(usage=USAGE, hold=release), Reply(usage=USAGE))
    async with running_gateway(fake, clock=clock) as gw:

        async def answer_after_the_ttl() -> None:
            while not fake.calls:
                await asyncio.sleep(0)
            clock.advance(
                5 * 60 + 1
            )  # the response starts after the entry would expire
            release.set()

        await asyncio.gather(send(gw, ask("slow")), answer_after_the_ttl())
        assert gw.prompt_cache.entries == {}  # type: ignore[attr-defined]
        await send(gw, ask("next"))

    assert cache_counts(gw) == [(0, 600), (0, 600)]


async def test_a_prefix_without_messages_is_not_counted(
    caplog: pytest.LogCaptureFixture,
) -> None:
    # Tools long enough to pass the byte check, so only the missing messages skip the count.
    tools = [
        {
            "type": "function",
            "function": {"name": f"tool_{i}", "description": SUPPORT_PROMPT[:200]},
        }
        for i in range(5)
    ]
    body = {"messages": [{"role": "user", "content": "Track my order"}], "tools": tools}
    async with running_gateway(provider()) as gw:
        with caplog.at_level(logging.DEBUG, logger="tokensaver.prompting"):
            assert await send(gw, body) == 200
        failures = (
            gw.services.prompt_cache_metrics.prompt_cache_projection_failures_total
        )

    assert gw.provider.prefix_calls == []
    (row,) = gw.usage.rows
    assert row.prefix_hash is not None
    assert cache_counts(gw) == [(0, 0)]
    assert not [r for r in caplog.records if r.levelno >= logging.WARNING]
    assert failures == 0
