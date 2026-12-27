"""POST /v1/chat/completions: forward to the large model, non-streaming or as SSE.

Every request that passes authentication is recorded once in the request log, with the
same fields whether it streamed or not (see `tokensaver.accounting.recorder`). The prompt is
sent as a stable prefix followed by the variable part, and the projected Claude prompt cache
decides whether that prefix is read or written (see `tokensaver.prompting`).

Before anything else the request is classified live or static (`tokensaver.classifier`). Only a
static, non-streaming request may be answered from, or stored in, the response cache; the
`CacheGate` refuses live ones, so no response cache can ever serve one customer's own data.
"""

import asyncio
import logging
import uuid
from collections.abc import AsyncGenerator, AsyncIterator
from dataclasses import replace

import anyio
from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse
from openai.types.chat import ChatCompletion, ChatCompletionChunk
from starlette.datastructures import State
from starlette.requests import ClientDisconnect
from starlette.types import Receive, Scope, Send

from tokensaver.accounting.recorder import (
    StreamAccounting,
    UsageRecord,
    estimate_text_tokens,
    with_usage,
)
from tokensaver.accounts.context import FixedAnswer, plan_live_answer
from tokensaver.gateway.auth import require_tenant
from tokensaver.gateway.customer import verify_customer
from tokensaver.gateway.errors import OpenAIError, from_provider_error, timeout_error
from tokensaver.gateway.request_context import request_context
from tokensaver.gateway.services import Services, get_services
from tokensaver.prompting import PromptLayout, PromptProjection, build_layout
from tokensaver.providers import (
    ChatCompletionRequest,
    ModelLoading,
    PaidProviderDisabled,
    Provider,
    ProviderError,
    ProviderTimeout,
    ensure_spend_allowed,
)
from tokensaver.settings import Settings
from tokensaver.tenants import Tenant

log = logging.getLogger(__name__)

router = APIRouter()

SSE_HEADERS = {"Cache-Control": "no-cache", "X-Accel-Buffering": "no"}


@router.post("/v1/chat/completions", response_model=None)
async def chat_completions(
    body: ChatCompletionRequest,
    request: Request,
    tenant: Tenant = Depends(require_tenant),  # noqa: B008 - FastAPI dependency
) -> Response:
    services = get_services(request)
    settings = services.settings
    # One deadline for everything this request asks of the provider, prefix count included.
    deadline = asyncio.get_running_loop().time() + settings.request_timeout_s
    context = request_context(request)
    base = UsageRecord(
        request_id=context.request_id,
        tenant_id=tenant.id,
        model=settings.large_model,
        route="large",
        stream=bool(body.stream),
        started_at=context.started_at,
        started_monotonic=context.started_monotonic,
        status="ok",
    )
    # The customer comes only from the tenant-signed headers, checked before anything else.
    identity = await verify_customer(services, request, tenant, base)
    decision = await services.decide(body)
    base = replace(
        base,
        live_data=decision.live,
        live_score=decision.score,
        live_reason=decision.reason,
        customer_hash=identity.customer_hash if identity is not None else None,
    )
    plan = await plan_live_answer(
        decision,
        identity,
        body,
        services.accounts,
        services.record_keywords,
        services.account_metrics,
        settings.account_lookup_timeout_s,
    )
    if isinstance(plan, FixedAnswer):
        # No provider call, no prompt-cache projection, no response cache: zero cost.
        fixed = replace(
            base,
            route="fixed",
            status="error" if plan.error_type else "ok",
            error_type=plan.error_type,
            account_outcome=plan.outcome,
            account_sections=plan.sections,
            account_selection=plan.selection,
        )
        return await fixed_answer(services, request, fixed, body, plan.text)
    if plan is not None:
        base = replace(
            base,
            account_outcome=plan.outcome,
            account_sections=plan.sections,
            account_selection=plan.selection,
        )
    # Customer data (or the no-account-facts instruction) goes just before the last user
    # message, after the cacheable prefix. The OKF context block arrives in add-grounded-answers.
    layout = build_layout(
        prepare(body, settings), customer_block=plan.block if plan else None
    )
    upstream = layout.request
    if not upstream.stream:
        cached = await services.response_cache.lookup(upstream, decision)
        if cached is not None:
            # No prompt-cache projection and no provider call: Claude is never asked.
            return await answer(
                services, request, replace(base, route="cache"), upstream, cached
            )
    try:
        projection = await services.prompt_cache.project(
            request_id=context.request_id,
            tenant_id=tenant.id,
            model=settings.large_model,
            prefix=layout.prefix,
            count_prefix=lambda: count_prefix_tokens(services, layout, deadline),
        )
        base = replace(base, cache=projection.cache)
        if upstream.stream:
            return await stream_response(
                services,
                upstream,
                base,
                projection=projection,
                deadline=deadline,
                state=request.state,
                forward_usage=wants_usage(body),
            )
        completion = await complete(services.provider, upstream, settings, deadline)
    except Exception as exc:
        # Nothing reached the client: zero tokens, zero cost (design decision 9). The prefix
        # is not made readable: Claude caches nothing for a request that never answered.
        await services.record(failed(base, exc))
        raise
    await projection.response_started()
    await services.response_cache.store(upstream, completion, decision)
    return await answer(services, request, base, upstream, completion)


async def answer(
    services: Services,
    request: Request,
    base: UsageRecord,
    upstream: ChatCompletionRequest,
    completion: ChatCompletion,
) -> JSONResponse:
    """Record a non-streaming answer (with its usage, or an estimate) and send it."""
    request.state.usage = completion.usage
    if completion.usage is not None:
        await services.record(with_usage(base, completion.usage))
    else:
        await services.record(estimated(base, upstream, completion))
    return JSONResponse(completion.model_dump(mode="json", exclude_unset=True))


# --- Fixed answers (add-live-account-context) ----------------------------------------------

# The response `model` of a fixed answer: no model answered. The row keeps LARGE_MODEL.
FIXED_ANSWER_MODEL = "tokensaver-fixed-answer"
ZERO_USAGE = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}


async def fixed_answer(
    services: Services,
    request: Request,
    record: UsageRecord,
    body: ChatCompletionRequest,
    text: str,
) -> Response:
    """Send a fixed text as a chat completion, or as SSE when the request streams.

    Recorded once, before the response, with zero tokens: nothing can fail later.
    """
    await services.record(record)
    completion_id = f"chatcmpl-{uuid.uuid4().hex}"
    created = int(services.clock().timestamp())
    common = {"id": completion_id, "created": created, "model": FIXED_ANSWER_MODEL}
    if not body.stream:
        return JSONResponse(
            {
                **common,
                "object": "chat.completion",
                "choices": [
                    {
                        "index": 0,
                        "message": {"role": "assistant", "content": text},
                        "finish_reason": "stop",
                    }
                ],
                "usage": ZERO_USAGE,
            }
        )
    chunks: list[dict[str, object]] = [
        {
            "index": 0,
            "delta": {"role": "assistant", "content": text},
            "finish_reason": None,
        },
        {"index": 0, "delta": {}, "finish_reason": "stop"},
    ]
    events = [
        _event(
            ChatCompletionChunk.model_validate(
                {**common, "object": "chat.completion.chunk", "choices": [choice]}
            )
        )
        for choice in chunks
    ]
    if wants_usage(body):
        events.append(
            _event(
                ChatCompletionChunk.model_validate(
                    {
                        **common,
                        "object": "chat.completion.chunk",
                        "choices": [],
                        "usage": ZERO_USAGE,
                    }
                )
            )
        )
    events.append("data: [DONE]\n\n")

    async def body_events() -> AsyncGenerator[str, None]:
        for event in events:
            yield event

    return StreamingResponse(
        body_events(), media_type="text/event-stream", headers=SSE_HEADERS
    )


def failed(base: UsageRecord, exc: Exception) -> UsageRecord:
    """The record of a request that failed before any output reached the client."""
    if isinstance(exc, PaidProviderDisabled):
        return replace(base, status="refused", error_type="provider_disabled")
    if isinstance(exc, ProviderError):
        return replace(base, status="error", error_type=from_provider_error(exc).type)
    return replace(base, status="error", error_type="server_error")


def estimated(
    base: UsageRecord, request: ChatCompletionRequest, completion: ChatCompletion
) -> UsageRecord:
    """A provider that reported no usage: estimate both sides from the text."""
    output_chars = sum(len(c.message.content or "") for c in completion.choices)
    return replace(
        base,
        input_tokens=estimate_text_tokens(message_chars(request)),
        output_tokens=estimate_text_tokens(output_chars),
        usage_estimated=True,
    )


def message_chars(request: ChatCompletionRequest) -> int:
    return sum(m.text_length() for m in request.messages)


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


async def count_prefix_tokens(
    services: Services, layout: PromptLayout, deadline: float
) -> int:
    """The exact tokens of the stable prefix sent alone, within the request's deadline.

    Never logged as a request of its own: Claude would not see this call.
    """
    provider = services.provider
    ensure_spend_allowed(provider, services.settings)
    try:
        async with asyncio.timeout_at(deadline):
            return await provider.measure_prompt_tokens(layout.prefix_request())
    except TimeoutError as exc:
        raise ProviderTimeout("the model did not answer in time") from exc


# --- Non-streaming ------------------------------------------------------------------------


async def complete(
    provider: Provider,
    request: ChatCompletionRequest,
    settings: Settings,
    deadline: float,
) -> ChatCompletion:
    """One completion by `deadline` (loop time), retrying once while the model loads."""
    try:
        async with asyncio.timeout_at(deadline):
            try:
                ensure_spend_allowed(provider, settings)
                return await provider.chat(request)
            except ModelLoading:
                await asyncio.sleep(settings.model_loading_retry_delay_s)
                ensure_spend_allowed(provider, settings)
                return await provider.chat(request)
    except TimeoutError as exc:
        raise ProviderTimeout("the model did not answer in time") from exc


# --- Streaming ----------------------------------------------------------------------------


class AccountedStreamingResponse(StreamingResponse):
    """A StreamingResponse that always closes its body and records the stream's usage.

    ASGI < 2.4 (uvicorn 0.57 reports 2.3): Starlette 1.10 cancels the stream's task group on
    disconnect, so cleanup is shielded; ASGI >= 2.4: `send` raises OSError (ClientDisconnect)
    and Starlette never closes the generator, so this class closes it.
    """

    def __init__(
        self,
        body: AsyncGenerator[str, None],
        accounting: StreamAccounting,
        cleanup_timeout_s: float,
    ) -> None:
        super().__init__(body, media_type="text/event-stream", headers=SSE_HEADERS)
        self._body = body
        self._accounting = accounting
        self._cleanup_timeout_s = cleanup_timeout_s

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        try:
            await super().__call__(scope, receive, send)
        except ClientDisconnect:
            # ASGI >= 2.4 only. The client is gone, so there is nobody to answer and nothing
            # went wrong: the row records it as `cancelled`.
            log.debug(
                "client disconnected mid-stream: request_id=%s",
                self._accounting.request_id,
            )
        finally:
            # Shielded so a cancelled request still records; bounded so a hung upstream or
            # database cannot keep it alive. Both calls do nothing the second time.
            with anyio.move_on_after(self._cleanup_timeout_s, shield=True):
                await self._body.aclose()
                await self._accounting.finish()


async def stream_response(
    services: Services,
    request: ChatCompletionRequest,
    base: UsageRecord,
    *,
    projection: PromptProjection,
    deadline: float,
    state: State,
    forward_usage: bool,
) -> StreamingResponse:
    """Wait for the first chunk before answering, so early failures keep a real status."""
    settings = services.settings
    first, rest = await _first_chunk(services.provider, request, settings, deadline)
    if first is not None:
        # The response has started: Claude would have written the prefix by now, even if
        # the stream fails later.
        await projection.response_started()
    accounting = StreamAccounting(base, message_chars(request), services.record)
    body = _sse(
        first,
        rest,
        deadline,
        accounting=accounting,
        cleanup_timeout_s=settings.usage_write_timeout_s,
        state=state,
        forward_usage=forward_usage,
    )
    return AccountedStreamingResponse(body, accounting, settings.usage_write_timeout_s)


async def _first_chunk(
    provider: Provider,
    request: ChatCompletionRequest,
    settings: Settings,
    deadline: float,
) -> tuple[ChatCompletionChunk | None, AsyncIterator[ChatCompletionChunk]]:
    retried = False
    while True:
        ensure_spend_allowed(provider, settings)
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
    accounting: StreamAccounting,
    cleanup_timeout_s: float,
    state: State,
    forward_usage: bool,
) -> AsyncGenerator[str, None]:
    """SSE body. After the first byte a failure can only be reported as a final event.

    A usage-only chunk (no choices) is always recorded, but reaches the client only if it
    asked for it, as OpenAI does: unasked, it breaks `chunk.choices[0]`. Output characters
    are counted after each `yield` returns, so only text the client received is estimated.
    """

    def relay(chunk: ChatCompletionChunk) -> str | None:
        if chunk.usage is not None:
            state.usage = chunk.usage
            accounting.usage = chunk.usage
        if not chunk.choices and not forward_usage:
            return None
        return _event(chunk)

    try:
        chunk = first
        while True:
            if chunk is not None and (event := relay(chunk)) is not None:
                yield event
                accounting.streamed_chars += _content_chars(chunk)
            try:
                async with asyncio.timeout_at(deadline):
                    chunk = await anext(rest)
            except StopAsyncIteration:
                break
        accounting.completed = True
        yield "data: [DONE]\n\n"
    except TimeoutError:
        error = timeout_error()
        accounting.error_type = error.type
        yield error.sse_event()
    except ProviderError as exc:
        error = from_provider_error(exc)
        accounting.error_type = error.type
        yield error.sse_event()
    except Exception:
        # A bug, not a provider failure: same final event shape as a 500 (design decision 9).
        log.exception("stream failed: request_id=%s", accounting.request_id)
        error = OpenAIError(500, "internal gateway error", "server_error")
        accounting.error_type = error.type
        yield error.sse_event()
    finally:
        # Also runs when the client disconnects: stop the upstream generation, then record.
        with anyio.move_on_after(cleanup_timeout_s, shield=True):
            await _close(rest)
            await accounting.finish()


def _content_chars(chunk: ChatCompletionChunk) -> int:
    return sum(len(choice.delta.content or "") for choice in chunk.choices)


def _event(chunk: ChatCompletionChunk) -> str:
    return f"data: {chunk.model_dump_json(exclude_unset=True)}\n\n"


async def _close(chunks: AsyncIterator[ChatCompletionChunk]) -> None:
    aclose = getattr(chunks, "aclose", None)
    if aclose is not None:
        await aclose()
