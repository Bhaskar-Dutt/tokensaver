"""POST /v1/chat/completions: forward to the large model, non-streaming or as SSE."""

import asyncio
from collections.abc import AsyncIterator

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse
from openai.types.chat import ChatCompletion, ChatCompletionChunk
from starlette.datastructures import State

from tokensaver.gateway.auth import require_tenant
from tokensaver.gateway.errors import from_provider_error, timeout_error
from tokensaver.gateway.services import get_services
from tokensaver.providers import (
    ChatCompletionRequest,
    ModelLoading,
    Provider,
    ProviderError,
    ProviderTimeout,
)
from tokensaver.settings import Settings
from tokensaver.tenants import Tenant

router = APIRouter()

SSE_HEADERS = {"Cache-Control": "no-cache", "X-Accel-Buffering": "no"}


@router.post("/v1/chat/completions", response_model=None)
async def chat_completions(
    body: ChatCompletionRequest,
    request: Request,
    tenant: Tenant = Depends(require_tenant),  # noqa: B008 - FastAPI dependency
) -> Response:
    services = get_services(request)
    upstream = prepare(body, services.settings)
    if upstream.stream:
        return await stream_response(
            services.provider,
            upstream,
            services.settings,
            state=request.state,
            forward_usage=wants_usage(body),
        )
    completion = await complete(services.provider, upstream, services.settings)
    request.state.usage = completion.usage
    return JSONResponse(completion.model_dump(mode="json", exclude_unset=True))


def wants_usage(body: ChatCompletionRequest) -> bool:
    """Did the client ask for the stream's usage chunk (`stream_options.include_usage`)?"""
    options = (body.model_extra or {}).get("stream_options")
    return isinstance(options, dict) and options.get("include_usage") is True


def prepare(body: ChatCompletionRequest, settings: Settings) -> ChatCompletionRequest:
    """Point the request at LARGE_MODEL and cap its output at MAX_OUTPUT_TOKENS."""
    cap = settings.max_output_tokens
    requested = body.max_completion_tokens or body.max_tokens or cap
    return body.model_copy(
        update={
            "model": settings.large_model,
            "max_tokens": min(requested, cap),
            "max_completion_tokens": None,
        }
    )


# --- Non-streaming ------------------------------------------------------------------------


async def complete(
    provider: Provider, request: ChatCompletionRequest, settings: Settings
) -> ChatCompletion:
    """One completion within REQUEST_TIMEOUT_S, retrying once while the model loads."""
    try:
        async with asyncio.timeout(settings.request_timeout_s):
            try:
                return await provider.chat(request)
            except ModelLoading:
                await asyncio.sleep(settings.model_loading_retry_delay_s)
                return await provider.chat(request)
    except TimeoutError as exc:
        raise ProviderTimeout("the model did not answer in time") from exc


# --- Streaming ----------------------------------------------------------------------------


async def stream_response(
    provider: Provider,
    request: ChatCompletionRequest,
    settings: Settings,
    *,
    state: State,
    forward_usage: bool,
) -> StreamingResponse:
    """Wait for the first chunk before answering, so early failures keep a real status."""
    deadline = asyncio.get_running_loop().time() + settings.request_timeout_s
    first, rest = await _first_chunk(provider, request, settings, deadline)
    return StreamingResponse(
        _sse(first, rest, deadline, state=state, forward_usage=forward_usage),
        media_type="text/event-stream",
        headers=SSE_HEADERS,
    )


async def _first_chunk(
    provider: Provider,
    request: ChatCompletionRequest,
    settings: Settings,
    deadline: float,
) -> tuple[ChatCompletionChunk | None, AsyncIterator[ChatCompletionChunk]]:
    retried = False
    while True:
        chunks = aiter(provider.stream(request))
        try:
            async with asyncio.timeout_at(deadline):
                return await anext(chunks), chunks
        except StopAsyncIteration:
            return None, chunks
        except ModelLoading:
            await _close(chunks)
            if retried:
                raise
            retried = True
            try:
                async with asyncio.timeout_at(deadline):
                    await asyncio.sleep(settings.model_loading_retry_delay_s)
            except TimeoutError as exc:
                raise ProviderTimeout("the model did not answer in time") from exc
        except TimeoutError as exc:
            await _close(chunks)
            raise ProviderTimeout("the model did not answer in time") from exc
        except BaseException:
            await _close(chunks)
            raise


async def _sse(
    first: ChatCompletionChunk | None,
    rest: AsyncIterator[ChatCompletionChunk],
    deadline: float,
    *,
    state: State,
    forward_usage: bool,
) -> AsyncIterator[str]:
    """SSE body. After the first byte a failure can only be reported as a final event.

    A usage-only chunk (no choices) is always recorded on `state.usage`, but reaches the
    client only if it asked for it, as OpenAI does: unasked, it breaks `chunk.choices[0]`.
    """

    def relay(chunk: ChatCompletionChunk) -> str | None:
        if chunk.usage is not None:
            state.usage = chunk.usage
        if not chunk.choices and not forward_usage:
            return None
        return _event(chunk)

    try:
        if first is not None and (event := relay(first)) is not None:
            yield event
        while True:
            try:
                async with asyncio.timeout_at(deadline):
                    chunk = await anext(rest)
            except StopAsyncIteration:
                break
            if (event := relay(chunk)) is not None:
                yield event
        yield "data: [DONE]\n\n"
    except TimeoutError:
        yield timeout_error().sse_event()
    except ProviderError as exc:
        yield from_provider_error(exc).sse_event()
    finally:
        # Also runs when the client disconnects: stop the upstream generation.
        await _close(rest)


def _event(chunk: ChatCompletionChunk) -> str:
    return f"data: {chunk.model_dump_json(exclude_unset=True)}\n\n"


async def _close(chunks: AsyncIterator[ChatCompletionChunk]) -> None:
    aclose = getattr(chunks, "aclose", None)
    if aclose is not None:
        await aclose()
