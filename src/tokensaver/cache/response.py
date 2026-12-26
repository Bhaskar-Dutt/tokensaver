"""Response caches and the gate every one of them sits behind (add-live-data-bypass).

The gateway holds only a `CacheGate`. For a live decision the gate never calls the cache inside
it, so no response cache, now or later, can read or write a live request. Cache failures are
logged and treated as a miss: they never fail a request.
"""

import logging
from typing import Protocol

from openai.types.chat import ChatCompletion

from tokensaver.classifier.live_data import LiveDecision
from tokensaver.providers import ChatCompletionRequest

log = logging.getLogger("tokensaver.cache")


class ResponseCache(Protocol):
    async def lookup(self, request: ChatCompletionRequest) -> ChatCompletion | None: ...

    async def store(
        self, request: ChatCompletionRequest, completion: ChatCompletion
    ) -> None: ...


class NullResponseCache:
    """No response cache yet (`add-semantic-cache` brings one): never hits, stores nothing."""

    async def lookup(self, request: ChatCompletionRequest) -> ChatCompletion | None:
        return None

    async def store(
        self, request: ChatCompletionRequest, completion: ChatCompletion
    ) -> None:
        return None


class CacheGate:
    def __init__(self, inner: ResponseCache | None = None) -> None:
        self.inner: ResponseCache = inner if inner is not None else NullResponseCache()

    async def lookup(
        self, request: ChatCompletionRequest, decision: LiveDecision
    ) -> ChatCompletion | None:
        if decision.live:
            return None
        try:
            return await self.inner.lookup(request)
        except Exception:
            log.warning(
                "response-cache lookup failed; treated as a miss", exc_info=True
            )
            return None

    async def store(
        self,
        request: ChatCompletionRequest,
        completion: ChatCompletion,
        decision: LiveDecision,
    ) -> None:
        if decision.live:
            return
        try:
            await self.inner.store(request, completion)
        except Exception:
            log.warning(
                "response-cache store failed; the answer is not cached", exc_info=True
            )
