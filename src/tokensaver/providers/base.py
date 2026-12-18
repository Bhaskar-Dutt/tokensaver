"""The provider interface every LLM backend implements, plus its request model and errors."""

from abc import ABC, abstractmethod
from collections.abc import AsyncIterator, Sequence
from typing import Any, ClassVar, Literal

from openai.types.chat import ChatCompletion, ChatCompletionChunk
from pydantic import BaseModel, ConfigDict, Field


class ChatMessage(BaseModel):
    """One OpenAI chat message. Unknown fields (name, tool_calls, ...) pass through."""

    model_config = ConfigDict(extra="allow")

    role: Literal["system", "developer", "user", "assistant", "tool"]
    content: str | list[dict[str, Any]] | None = None

    def text_length(self) -> int:
        if isinstance(self.content, str):
            return len(self.content)
        if isinstance(self.content, list):
            return sum(len(str(part.get("text", ""))) for part in self.content)
        return 0


class ChatCompletionRequest(BaseModel):
    """An OpenAI chat completions request.

    Only the fields the gateway acts on are typed; every other OpenAI parameter
    (temperature, stop, top_p, ...) is kept as an extra field and forwarded unchanged.
    """

    model_config = ConfigDict(extra="allow")

    model: str | None = None
    messages: list[ChatMessage] = Field(min_length=1)
    stream: bool = False
    max_tokens: int | None = Field(default=None, gt=0)
    max_completion_tokens: int | None = Field(default=None, gt=0)

    def extra_params(self) -> dict[str, Any]:
        """Parameters other than model, messages and stream, ready to send upstream."""
        params = self.model_dump(
            exclude_none=True, exclude={"model", "messages", "stream"}
        )
        params.pop("stream_options", None)
        return params

    def message_dicts(self) -> list[dict[str, Any]]:
        return [m.model_dump(exclude_none=True) for m in self.messages]


# --- Errors -------------------------------------------------------------------------------


class ProviderError(Exception):
    """Base class for every failure a provider reports to the gateway."""

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


class ProviderTimeout(ProviderError):
    """The provider did not answer in time."""


class ModelLoading(ProviderError):
    """The model is still loading (or the server is restarting); a retry may succeed."""


class ProviderBadRequest(ProviderError):
    """The provider rejected the request itself (upstream 400/422)."""

    def __init__(self, message: str, param: str | None = None) -> None:
        super().__init__(message)
        self.param = param


class ProviderUpstreamError(ProviderError):
    """Any other upstream failure. `status` is None when no HTTP status was received."""

    def __init__(self, message: str, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


class PaidProviderDisabled(ProviderError):
    """A paid provider was used while MAX_SPEND_USD is 0."""


# --- Token estimate ------------------------------------------------------------------------


def estimate_tokens(messages: Sequence[ChatMessage]) -> int:
    """Pre-call estimate for budget reservations: ceil(ceil(chars / 3.5) * 1.2).

    Integer arithmetic only: ceil(c / 3.5) == ceil(2c / 7) and ceil(n * 1.2) == ceil(6n / 5).
    Never used for projected cost, which always uses the provider's exact usage counts.
    """
    chars = sum(m.text_length() for m in messages)
    base = (2 * chars + 6) // 7
    return (6 * base + 4) // 5


# --- Interface -----------------------------------------------------------------------------


class Provider(ABC):
    """One LLM backend. The gateway only ever talks to this interface."""

    name: str
    # Whether calls cost money. Every call to a paid provider passes the spend guard first.
    paid: ClassVar[bool] = False

    @abstractmethod
    async def chat(self, request: ChatCompletionRequest) -> ChatCompletion:
        """Send one request and return the whole completion."""

    @abstractmethod
    def stream(
        self, request: ChatCompletionRequest
    ) -> AsyncIterator[ChatCompletionChunk]:
        """Send one request and yield completion chunks as they arrive."""

    def count_tokens(self, messages: Sequence[ChatMessage]) -> int:
        """Estimate the prompt tokens of `messages` before a call."""
        return estimate_tokens(messages)

    async def measure_prompt_tokens(self, request: ChatCompletionRequest) -> int:
        """The exact prompt tokens of `request`, measured by sending it with max_tokens=1.

        Used once per stable prompt prefix: Ollama has no tokenize endpoint.
        """
        probe = request.model_copy(
            update={"max_tokens": 1, "max_completion_tokens": None, "stream": False}
        )
        completion = await self.chat(probe)
        if completion.usage is None:
            raise ProviderUpstreamError("the provider reported no usage for a prompt")
        return completion.usage.prompt_tokens

    async def aclose(self) -> None:
        """Release connections. Called when the app shuts down."""
