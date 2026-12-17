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
    PriceTable,
    PriceTableError,
    projected_cost,
)
from tokensaver.accounting.store import UsageRow, UsageStore

log = logging.getLogger("tokensaver.accounting")

type Route = Literal["large", "small", "cache"]
type Status = Literal["ok", "error", "cancelled", "refused"]


@dataclass
class UsageMetrics:
    """Counters for accounting. `add-observability` exports them under the same names."""

    usage_write_timeouts_total: int = 0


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
    cached_input_tokens: int = 0
    output_tokens: int = 0
    usage_estimated: bool = False


def estimate_text_tokens(chars: int) -> int:
    """ceil(chars / 3.5) in integer arithmetic. No safety margin: this is a best guess."""
    return (2 * chars + 6) // 7


def with_usage(record: UsageRecord, usage: CompletionUsage) -> UsageRecord:
    """`record` with the exact input, cached-prefix and output tokens from `usage`."""
    details = usage.prompt_tokens_details
    cached = (details.cached_tokens or 0) if details is not None else 0
    return replace(
        record,
        input_tokens=usage.prompt_tokens,
        cached_input_tokens=min(cached, usage.prompt_tokens),
        output_tokens=usage.completion_tokens,
    )


def price_record(
    prices: PriceTable, record: UsageRecord, now: float | None = None
) -> UsageRow:
    """Price `record` into a log row. Raises `UnpricedModelError` for an unknown model."""
    price = prices.price_for(record.model)
    cache_hit = record.route == "cache"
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
        cached_input_tokens=record.cached_input_tokens,
        output_tokens=record.output_tokens,
        usage_estimated=record.usage_estimated,
        projected_cost_usd=projected_cost(
            price,
            record.input_tokens,
            record.cached_input_tokens,
            record.output_tokens,
            cache_hit=cache_hit,
        ),
        latency_ms=max(0, round(elapsed * 1000)),
        status=record.status,
        error_type=record.error_type,
    )


async def record_usage(
    store: UsageStore,
    prices: PriceTable,
    metrics: UsageMetrics,
    record: UsageRecord,
    timeout_s: float,
) -> bool:
    """Price and store one request's row. Never raises; True if a new row was written.

    The write runs in a shielded scope with its own deadline: shielded so a cancelled
    request (client disconnect) still records its usage, and bounded because a shielded
    scope ignores outside cancellation, so a hung database would otherwise keep the
    cancelled request alive forever.
    """
    try:
        row = price_record(prices, record)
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
            "output_tokens=%d usage_estimated=%s projected_cost_usd=%s",
            timeout_s,
            row.request_id,
            row.tenant_id,
            row.model,
            row.route,
            row.status,
            row.input_tokens,
            row.cached_input_tokens,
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
