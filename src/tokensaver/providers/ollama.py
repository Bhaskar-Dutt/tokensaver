"""Ollama adapter: Ollama's OpenAI-compatible API through the official openai SDK."""

from collections.abc import AsyncIterator
from typing import Any, cast

import httpx2
import openai
from openai.types.chat import (
    ChatCompletion,
    ChatCompletionChunk,
    ChatCompletionMessageParam,
)

from tokensaver.providers.base import (
    ChatCompletionRequest,
    ModelLoading,
    Provider,
    ProviderBadRequest,
    ProviderError,
    ProviderTimeout,
    ProviderUpstreamError,
)


class OllamaProvider(Provider):
    name = "ollama"

    def __init__(
        self,
        base_url: str,
        timeout_s: float,
        http_client: httpx2.AsyncClient | None = None,
        keep_alive: str = "30m",
    ) -> None:
        # Sent on every call, so the model stays loaded between requests (no cold start).
        self._keep_alive: int | str = (
            int(keep_alive) if keep_alive.lstrip("-").isdigit() else keep_alive
        )
        # max_retries=0: the gateway owns the single "model loading" retry. The SDK's own
        # default of 2 retries would hide it and triple the wait on a timeout.
        self._client = openai.AsyncOpenAI(
            base_url=base_url,
            api_key="ollama",  # Ollama ignores the key, but the SDK requires one.
            max_retries=0,
            timeout=timeout_s,
            http_client=http_client,
        )

    def _split(
        self, request: ChatCompletionRequest
    ) -> tuple[str, list[ChatCompletionMessageParam], dict[str, Any]]:
        model, messages, extra = _split(request)
        # The gateway's setting wins over a keep_alive the client sent.
        return model, messages, {**extra, "keep_alive": self._keep_alive}

    async def chat(self, request: ChatCompletionRequest) -> ChatCompletion:
        model, messages, extra = self._split(request)
        try:
            return await self._client.chat.completions.create(
                model=model, messages=messages, stream=False, extra_body=extra
            )
        except (openai.APIError, httpx2.HTTPError) as exc:
            raise map_error(exc) from exc

    async def stream(
        self, request: ChatCompletionRequest
    ) -> AsyncIterator[ChatCompletionChunk]:
        model, messages, extra = self._split(request)
        try:
            upstream = await self._client.chat.completions.create(
                model=model,
                messages=messages,
                stream=True,
                stream_options={"include_usage": True},
                extra_body=extra,
            )
        except (openai.APIError, httpx2.HTTPError) as exc:
            raise map_error(exc) from exc
        try:
            async for chunk in upstream:
                yield chunk
        except (openai.APIError, httpx2.HTTPError) as exc:
            raise map_error(exc) from exc
        finally:
            # Closing the response tells Ollama to stop generating (e.g. client went away).
            await upstream.close()

    async def aclose(self) -> None:
        await self._client.close()


def _split(
    request: ChatCompletionRequest,
) -> tuple[str, list[ChatCompletionMessageParam], dict[str, Any]]:
    if request.model is None:
        raise ProviderBadRequest(
            "model must be set before calling the provider", param="model"
        )
    messages = cast(list[ChatCompletionMessageParam], request.message_dicts())
    return request.model, messages, request.extra_params()


def map_error(exc: Exception) -> ProviderError:
    """Translate an openai SDK / httpx2 failure into a provider error."""
    # APITimeoutError subclasses APIConnectionError, so it must be checked first.
    if isinstance(exc, openai.APITimeoutError | httpx2.TimeoutException):
        return ProviderTimeout("the model did not answer in time")
    if isinstance(exc, openai.APIConnectionError):
        return ModelLoading(f"could not reach the model server: {exc}")
    if isinstance(exc, openai.APIStatusError):
        message, param = _error_detail(exc)
        if exc.status_code == 503:
            return ModelLoading(message)
        if exc.status_code in (400, 422):
            return ProviderBadRequest(message, param=param)
        return ProviderUpstreamError(message, status=exc.status_code)
    return ProviderUpstreamError(f"upstream failure: {exc}")


def _error_detail(exc: openai.APIStatusError) -> tuple[str, str | None]:
    body = exc.body
    if isinstance(body, dict):
        err = body.get("error", body)
        if isinstance(err, dict) and isinstance(err.get("message"), str):
            param = err.get("param")
            return err["message"], param if isinstance(param, str) else None
        if isinstance(err, str):
            return err, None
    return exc.message, None
