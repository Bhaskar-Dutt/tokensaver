"""One way to record a request: `record_usage`, used by streaming and non-streaming paths."""

import logging
import time
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Literal

import anyio
from openai.types import CompletionUsage

from tokensaver.accounting.prices import (
    CacheTTL,
    PriceTable,
    PriceTableError,
    projected_cost,
)
from tokensaver.accounting.store import UsageRow, UsageStore

log = logging.getLogger("tokensaver.accounting")

# `fixed`: the gateway answered or refused with no provider call (add-live-account-context).
type Route = Literal["large", "small", "cache", "fixed"]
type Status = Literal["ok", "error", "cancelled", "refused"]


@dataclass
class UsageMetrics:
    """Counters for accounting. `add-observability` exports them under the same names."""

    usage_write_timeouts_total: int = 0


@dataclass(frozen=True)
class CacheProjection:
    """What the projected Claude prompt cache decided for one request's stable prefix.

    `cached_tokens` (a read) and `write_tokens` (a write) are the prefix's exact token
    count, or 0 when the prefix is not cached. Pricing clamps both to the request's input
    tokens, which matters for estimated rows.
    """

    prefix_hash: str
    cached_tokens: int = 0
    write_tokens: int = 0


@dataclass(frozen=True)
class UsageRecord:
    """What happened to one request, before pricing. Never holds message text."""

    request_id: uuid.UUID
    tenant_id: int
    model: str
    route: Route
    stream: bool
    started_at: datetime
    started_monotonic: float
    status: Status
    error_type: str | None = None
    input_tokens: int = 0
    output_tokens: int = 0
    usage_estimated: bool = False
    # The projected prompt cache's decision; None when the request had no stable prefix.
    cache: CacheProjection | None = None
    # The live-data decision (add-live-data-bypass); the score is None when it failed safe.
    live_data: bool | None = None
    live_score: float | None = None
    live_reason: str | None = None
    # The live account context (add-live-account-context); never account data or a customer id.
    account_outcome: str | None = None
    account_sections: str | None = None
    account_selection: str | None = None
    customer_hash: str | None = None


def estimate_text_tokens(chars: int) -> int:
    """ceil(chars / 3.5) in integer arithmetic. No safety margin: this is a best guess."""
    return (2 * chars + 6) // 7


def with_usage(record: UsageRecord, usage: CompletionUsage) -> UsageRecord:
    """`record` with the exact input and output tokens from `usage`.

    The provider's own cached-token report (`prompt_tokens_details.cached_tokens`) is
    ignored: cached-prefix and cache-write tokens come from the projected Claude cache.
    """
    return replace(
        record,
        input_tokens=usage.prompt_tokens,
        output_tokens=usage.completion_tokens,
    )


def cache_tokens(record: UsageRecord) -> tuple[int, int]:
    """(cached-prefix, cache-write) tokens, clamped so together they fit in the input."""
    if record.cache is None:
        return 0, 0
    cached = min(record.cache.cached_tokens, record.input_tokens)
    written = min(record.cache.write_tokens, record.input_tokens - cached)
    return cached, written


def price_record(
    prices: PriceTable,
    record: UsageRecord,
    now: float | None = None,
    *,
    ttl: CacheTTL = "5m",
) -> UsageRow:
    """Price `record` into a log row. Raises `UnpricedModelError` for an unknown model.

    Cache writes are priced at the rate for the prompt-cache `ttl`. A `fixed` row (no provider
    call) is priced at exactly 0, like a cache hit, but is not one.
    """
    price = prices.price_for(record.model)
    cache_hit = record.route == "cache"
    free = cache_hit or record.route == "fixed"
    cached, written = cache_tokens(record)
    elapsed = (time.monotonic() if now is None else now) - record.started_monotonic
    return UsageRow(
        request_id=record.request_id,
        tenant_id=record.tenant_id,
        created_at=record.started_at,
        route=record.route,
        cache_hit=cache_hit,
        stream=record.stream,
        model=record.model,
        stand_in_model=price.model,
        price_profile=prices.profile,
        input_tokens=record.input_tokens,
        cached_input_tokens=cached,
        output_tokens=record.output_tokens,
        usage_estimated=record.usage_estimated,
        projected_cost_usd=projected_cost(
            price,
            record.input_tokens,
            cached,
            record.output_tokens,
            cache_write_input_tokens=written,
            ttl=ttl,
            cache_hit=free,
        ),
        latency_ms=max(0, round(elapsed * 1000)),
        status=record.status,
        error_type=record.error_type,
        cache_write_input_tokens=written,
        prefix_hash=record.cache.prefix_hash if record.cache is not None else None,
        live_data=record.live_data,
        live_score=record.live_score,
        live_reason=record.live_reason,
        account_outcome=record.account_outcome,
        account_sections=record.account_sections,
        account_selection=record.account_selection,
        customer_hash=record.customer_hash,
    )


async def record_usage(
    store: UsageStore,
    prices: PriceTable,
    metrics: UsageMetrics,
    record: UsageRecord,
    timeout_s: float,
    *,
    ttl: CacheTTL = "5m",
) -> bool:
    """Price and store one request's row. Never raises; True if a new row was written.

    The write runs in a shielded scope with its own deadline: shielded so a cancelled
    request (client disconnect) still records its usage, and bounded because a shielded
    scope ignores outside cancellation, so a hung database would otherwise keep the
    cancelled request alive forever.
    """
    try:
        row = price_record(prices, record, ttl=ttl)
    except (PriceTableError, ValueError):
        log.exception("usage not recorded: request_id=%s", record.request_id)
        return False

    written = False
    with anyio.move_on_after(timeout_s, shield=True) as scope:
        try:
            written = await store.insert(row)
        except Exception:
            log.exception("usage write failed: request_id=%s", record.request_id)
            return False

    if scope.cancelled_caught:
        metrics.usage_write_timeouts_total += 1
        # ERROR, not WARNING: this cost data is lost. The fields let it be recovered.
        log.error(
            "usage write timed out after %ss, usage lost: request_id=%s tenant_id=%s "
            "model=%s route=%s status=%s input_tokens=%d cached_input_tokens=%d "
            "cache_write_input_tokens=%d prefix_hash=%s output_tokens=%d "
            "usage_estimated=%s projected_cost_usd=%s",
            timeout_s,
            row.request_id,
            row.tenant_id,
            row.model,
            row.route,
            row.status,
            row.input_tokens,
            row.cached_input_tokens,
            row.cache_write_input_tokens,
            row.prefix_hash,
            row.output_tokens,
            row.usage_estimated,
            row.projected_cost_usd,
        )
        return False
    if not written:
        log.debug("usage already recorded: request_id=%s", record.request_id)
    return written


type Recorder = Callable[[UsageRecord], Awaitable[object]]


class StreamAccounting:
    """What one streamed request has used so far; recorded once when the stream ends."""

    def __init__(
        self, base: UsageRecord, message_chars: int, recorder: Recorder
    ) -> None:
        self._base = base
        self._message_chars = message_chars
        self._recorder = recorder
        self._done = False
        self.usage: CompletionUsage | None = None
        self.streamed_chars = 0
        self.completed = False
        self.error_type: str | None = None

    @property
    def done(self) -> bool:
        return self._done

    @property
    def request_id(self) -> uuid.UUID:
        return self._base.request_id

    def record(self) -> UsageRecord:
        """The record for how the stream ended, with exact or estimated counts."""
        if self.error_type is not None:
            status: Status = "error"
        elif self.completed or self.usage is not None:
            # The usage chunk is the provider's last: the generation finished.
            status = "ok"
        else:
            status = "cancelled"
        if self.usage is not None:
            return with_usage(
                replace(self._base, status=status, error_type=self.error_type),
                self.usage,
            )
        return replace(
            self._base,
            status=status,
            error_type=self.error_type,
            input_tokens=estimate_text_tokens(self._message_chars),
            output_tokens=estimate_text_tokens(self.streamed_chars),
            usage_estimated=True,
        )

    async def finish(self) -> None:
        """Record the stream once. The flag is set first, so a second caller returns at
        once and a write that timed out is never retried."""
        if self._done:
            return
        self._done = True
        await self._recorder(self.record())
