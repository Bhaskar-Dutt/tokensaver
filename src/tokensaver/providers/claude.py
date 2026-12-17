"""Claude adapter stub.

It exists so the zero-spend guard is in place before any paid adapter is written. It imports
no paid SDK and opens no connection: while MAX_SPEND_USD is 0 it refuses to be created and
refuses every call.
"""

from collections.abc import AsyncIterator

from openai.types.chat import ChatCompletion, ChatCompletionChunk

from tokensaver.providers.base import ChatCompletionRequest, Provider
from tokensaver.providers.guard import ensure_spend_allowed
from tokensaver.settings import Settings


class ClaudeProvider(Provider):
    name = "claude"
    paid = True

    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self._refuse_if_disabled()

    def _refuse_if_disabled(self) -> None:
        # Read the setting on every call, so lowering it to 0 at runtime takes effect at once.
        ensure_spend_allowed(self, self._settings)

    async def chat(self, request: ChatCompletionRequest) -> ChatCompletion:
        self._refuse_if_disabled()
        raise NotImplementedError("the Claude adapter is a stub")

    async def stream(
        self, request: ChatCompletionRequest
    ) -> AsyncIterator[ChatCompletionChunk]:
        self._refuse_if_disabled()
        raise NotImplementedError("the Claude adapter is a stub")
        yield  # pragma: no cover - makes this an async generator
