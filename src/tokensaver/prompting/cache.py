"""The projected Claude prompt cache, kept in Redis.

For each stand-in model, prefix hash and scope, it applies Claude's caching rules:
- a request whose prefix has no readable entry writes it (its prefix tokens are cache-write
  tokens), and the entry becomes readable only once that request's response starts;
- a request whose prefix has a readable entry reads it (cached-prefix tokens), and the read
  restarts the entry's lifetime, `PROMPT_CACHE_TTL` from the start of the request;
- a prefix shorter than the stand-in's `min_cache_tokens` is never cached.

The prefix's exact token count is measured once per model and prefix (a prefix-only provider
call) and kept in Redis. Nothing here ever fails a request: a store or count failure leaves
the request uncached, logs a WARNING and counts `prompt_cache_projection_failures_total`.
"""

import asyncio
import logging
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime
from typing import NoReturn, Protocol

from redis.asyncio import Redis

from tokensaver.accounting.prices import CacheTTL, PriceTable
from tokensaver.accounting.recorder import CacheProjection
from tokensaver.prompting.prefix import StablePrefix
from tokensaver.providers import PaidProviderDisabled
from tokensaver.settings import PromptCacheScope

log = logging.getLogger("tokensaver.prompting")

KEY_PREFIX = "tokensaver:prompt-cache"
TTL_MS: dict[CacheTTL, int] = {"5m": 5 * 60 * 1000, "1h": 60 * 60 * 1000}
# Prefix token counts expire a week after their last use, so ever-changing prompts cannot
# grow Redis without limit.
COUNT_TTL_MS = 7 * 24 * 60 * 60 * 1000


class PromptCacheStore(Protocol):
    async def lookup(self, key: str, ttl_ms: int) -> bool:
        """True (a read) if `key` holds a readable entry, whose lifetime then restarts at
        `ttl_ms`; False (a write) otherwise, storing nothing."""
        ...

    async def mark(self, key: str, ttl_ms: int) -> None:
        """Make `key` readable for `ttl_ms`, unless it already holds an entry."""
        ...

    async def get_count(self, key: str) -> int | None:
        """A stored prefix token count, refreshing its expiry; None if there is none."""
        ...

    async def set_count(self, key: str, tokens: int) -> None: ...


class RedisPromptCacheStore:
    def __init__(self, redis: Redis) -> None:
        self._redis = redis

    async def lookup(self, key: str, ttl_ms: int) -> bool:
        # XX: only an existing entry changes; GET returns its old value (None if absent).
        previous = await self._redis.set(key, 1, xx=True, px=ttl_ms, get=True)
        return previous is not None

    async def mark(self, key: str, ttl_ms: int) -> None:
        # NX: an entry a later request has already read (and refreshed) keeps its lifetime.
        await self._redis.set(key, 1, nx=True, px=ttl_ms)

    async def get_count(self, key: str) -> int | None:
        value = await self._redis.getex(key, px=COUNT_TTL_MS)
        return int(value) if value is not None else None

    async def set_count(self, key: str, tokens: int) -> None:
        await self._redis.set(key, tokens, px=COUNT_TTL_MS)


@dataclass
class PromptCacheMetrics:
    """Counters for the prompt cache. `add-observability` exports them under these names."""

    prompt_cache_projection_failures_total: int = 0


class PromptProjection:
    """The projection of one request, and the step still due when its response starts."""

    def __init__(
        self,
        cache: CacheProjection | None,
        mark: Callable[[], Awaitable[None]] | None = None,
    ) -> None:
        self.cache = cache
        self._mark = mark

    async def response_started(self) -> None:
        """Make a written prefix readable (once). Call when a non-streamed reply arrives or
        a stream's first chunk does; never after a failure before that."""
        mark, self._mark = self._mark, None
        if mark is not None:
            await mark()


NO_PROJECTION = PromptProjection(None)


class _Failed(Exception):
    """A prompt-cache step failed; already logged and counted."""


class PromptCacheProjector:
    def __init__(
        self,
        store: PromptCacheStore,
        prices: PriceTable,
        metrics: PromptCacheMetrics,
        clock: Callable[[], datetime],
        *,
        ttl: CacheTTL,
        scope: PromptCacheScope,
        timeout_s: float,
    ) -> None:
        self._store = store
        self._prices = prices
        self._metrics = metrics
        self._clock = clock
        self._ttl_ms = TTL_MS[ttl]
        self._scope = scope
        self._timeout_s = timeout_s

    async def project(
        self,
        *,
        request_id: uuid.UUID,
        tenant_id: int,
        model: str,
        prefix: StablePrefix | None,
        count_prefix: Callable[[], Awaitable[int]],
    ) -> PromptProjection:
        """Decide, as the request starts, whether its prefix is read or written.

        `count_prefix` measures the prefix's exact tokens with the provider. A refusal from
        the spend guard propagates, as it would for any other provider call.
        """
        if prefix is None:
            return NO_PROJECTION
        started = self._now_ms()
        price = self._prices.price_for(model)
        uncached = PromptProjection(CacheProjection(prefix.hash))
        # A token covers at least one byte, so a shorter prefix cannot reach the minimum.
        if len(prefix.canonical) < price.min_cache_tokens:
            return uncached
        # Tools alone cannot be counted: the provider needs at least one message. This is
        # expected, not a failure, so nothing is logged or counted.
        if not prefix.messages:
            return uncached
        key = self._entry_key(tenant_id, price.model, prefix.hash)
        try:
            # Look up before counting: a first count can take seconds, and what Claude would
            # see is the entry as it was when the request started. Only prefixes at or above
            # the minimum are ever marked, so a smaller one finds nothing here and changes
            # nothing. A read restarts the lifetime from the request's start.
            read = await self._call(
                "lookup",
                request_id,
                self._store.lookup(key, self._remaining_ms(started)),
            )
            tokens = await self._prefix_tokens(request_id, model, prefix, count_prefix)
        except _Failed:
            return uncached
        if tokens < price.min_cache_tokens:
            return uncached
        if read:
            return PromptProjection(CacheProjection(prefix.hash, cached_tokens=tokens))

        async def mark() -> None:
            # The entry lives TTL from the start of the writing request.
            remaining = self._remaining_ms(started)
            if remaining <= 0:
                return  # expired before the response started: the next request writes
            try:
                await self._call("mark", request_id, self._store.mark(key, remaining))
            except _Failed:
                pass

        return PromptProjection(CacheProjection(prefix.hash, write_tokens=tokens), mark)

    async def _prefix_tokens(
        self,
        request_id: uuid.UUID,
        model: str,
        prefix: StablePrefix,
        count_prefix: Callable[[], Awaitable[int]],
    ) -> int:
        key = f"{KEY_PREFIX}:tokens:{model}:{prefix.hash}"
        stored = await self._call(
            "count lookup", request_id, self._store.get_count(key)
        )
        if stored is not None:
            return stored
        try:
            tokens = await count_prefix()
        except PaidProviderDisabled:
            raise
        except Exception as exc:  # noqa: BLE001 - a cache failure must not fail the request
            self._fail("prefix count", request_id, exc)
        try:
            await self._call(
                "count store", request_id, self._store.set_count(key, tokens)
            )
        except _Failed:
            pass  # the count is still right for this request; the next one measures again
        return tokens

    async def _call[T](self, step: str, request_id: uuid.UUID, call: Awaitable[T]) -> T:
        try:
            async with asyncio.timeout(self._timeout_s):
                return await call
        except Exception as exc:  # noqa: BLE001 - a cache failure must not fail the request
            self._fail(step, request_id, exc)

    def _fail(self, step: str, request_id: uuid.UUID, exc: Exception) -> NoReturn:
        self._metrics.prompt_cache_projection_failures_total += 1
        reason = "timed out" if isinstance(exc, TimeoutError) else repr(exc)
        log.warning(
            "prompt cache %s failed, request served uncached: request_id=%s error=%s",
            step,
            request_id,
            reason,
        )
        raise _Failed from exc

    def _entry_key(self, tenant_id: int, stand_in: str, prefix_hash: str) -> str:
        scope = "workspace" if self._scope == "workspace" else f"tenant:{tenant_id}"
        return f"{KEY_PREFIX}:entry:{scope}:{stand_in}:{prefix_hash}"

    def _remaining_ms(self, started: int) -> int:
        """What is left of a lifetime of `PROMPT_CACHE_TTL` from `started`."""
        return started + self._ttl_ms - self._now_ms()

    def _now_ms(self) -> int:
        return int(self._clock().timestamp() * 1000)
