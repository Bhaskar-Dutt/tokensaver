"""Scenarios from specs/llm-providers that need no app (the startup ones live in test_app.py)."""

import json
from collections.abc import Callable

import httpx2
import pytest

from tests.fakes import chunk_dict, completion_dict, make_settings
from tokensaver.providers import (
    ChatCompletionRequest,
    ChatMessage,
    ClaudeProvider,
    ModelLoading,
    OllamaProvider,
    PaidProviderDisabled,
    ProviderBadRequest,
    ProviderTimeout,
    ProviderUpstreamError,
    build_provider,
    estimate_tokens,
)

BASE_URL = "http://ollama.test/v1"
Handler = Callable[[httpx2.Request], httpx2.Response]


def ollama_with(handler: Handler) -> tuple[OllamaProvider, list[httpx2.Request]]:
    seen: list[httpx2.Request] = []

    def record(request: httpx2.Request) -> httpx2.Response:
        seen.append(request)
        return handler(request)

    client = httpx2.AsyncClient(transport=httpx2.MockTransport(record))
    return OllamaProvider(BASE_URL, timeout_s=5, http_client=client), seen


def request(**extra: object) -> ChatCompletionRequest:
    return ChatCompletionRequest.model_validate(
        {
            "model": "llama3.2:3b",
            "messages": [{"role": "user", "content": "Hi"}],
            **extra,
        }
    )


def sse(*events: dict[str, object]) -> bytes:
    body = "".join(f"data: {json.dumps(e)}\n\n" for e in events) + "data: [DONE]\n\n"
    return body.encode()


def error_response(status: int, message: str) -> httpx2.Response:
    body = {"error": {"message": message, "type": "x", "param": None, "code": None}}
    return httpx2.Response(status, json=body)


# --- Ollama adapter ---------------------------------------------------------------------


async def test_ollama_adapter_sends_chat_to_ollama_base_url() -> None:
    provider, seen = ollama_with(
        lambda req: httpx2.Response(200, json=completion_dict("Hello"))
    )

    result = await provider.chat(request(temperature=0.2, max_tokens=50))

    assert len(seen) == 1
    assert str(seen[0].url) == f"{BASE_URL}/chat/completions"
    body = json.loads(seen[0].content)
    assert body["model"] == "llama3.2:3b"
    assert body["temperature"] == 0.2 and body["max_tokens"] == 50
    assert result.choices[0].message.content == "Hello"
    assert result.usage is not None and result.usage.total_tokens == 10


async def test_ollama_adapter_streams_chunks_with_usage() -> None:
    usage = {"prompt_tokens": 7, "completion_tokens": 2, "total_tokens": 9}
    events = sse(
        chunk_dict("Hel", first=True),
        chunk_dict("lo", finish_reason="stop"),
        chunk_dict(None, usage=usage),
    )
    provider, seen = ollama_with(
        lambda req: httpx2.Response(
            200, headers={"content-type": "text/event-stream"}, content=events
        )
    )

    chunks = [c async for c in provider.stream(request(stream=True))]

    assert [c.choices[0].delta.content for c in chunks[:2]] == ["Hel", "lo"]
    assert chunks[2].choices == [] and chunks[2].usage is not None
    assert chunks[2].usage.total_tokens == 9
    body = json.loads(seen[0].content)
    assert body["stream"] is True
    assert body["stream_options"] == {"include_usage": True}


async def test_ollama_adapter_maps_upstream_503_to_model_loading() -> None:
    provider, seen = ollama_with(lambda req: error_response(503, "server busy"))

    with pytest.raises(ModelLoading):
        await provider.chat(request())

    assert len(seen) == 1  # the SDK's own retries are off


async def test_ollama_adapter_maps_a_slow_upstream_to_a_provider_timeout() -> None:
    def slow(req: httpx2.Request) -> httpx2.Response:
        raise httpx2.ReadTimeout("no answer in time", request=req)

    provider, seen = ollama_with(slow)

    with pytest.raises(ProviderTimeout):
        await provider.chat(request())

    assert len(seen) == 1


@pytest.mark.parametrize(
    ("status", "expected"),
    [
        (400, ProviderBadRequest),
        (422, ProviderBadRequest),
        (500, ProviderUpstreamError),
    ],
)
async def test_ollama_adapter_maps_other_statuses(
    status: int, expected: type[Exception]
) -> None:
    provider, _ = ollama_with(lambda req: error_response(status, "upstream said no"))

    with pytest.raises(expected) as info:
        await provider.chat(request())

    assert str(info.value) == "upstream said no"
    if isinstance(info.value, ProviderUpstreamError):
        assert info.value.status == status


# --- Token estimate ---------------------------------------------------------------------


def test_token_estimate_uses_characters_over_3_5_plus_20_percent() -> None:
    messages = [
        ChatMessage(role="system", content="s" * 150),
        ChatMessage(role="user", content="u" * 200),
    ]

    assert estimate_tokens(messages) == 120  # ceil(ceil(350 / 3.5) * 1.2)


@pytest.mark.parametrize(
    ("chars", "tokens"),
    [
        (0, 0),  # nothing to send
        (1, 2),  # ceil(1 / 3.5) = 1, ceil(1 * 1.2) = 2
        (7, 3),  # 7 / 3.5 = 2 exactly, ceil(2 * 1.2) = 3
        (36, 14),  # ceil(10.29) = 11, ceil(13.2) = 14
    ],
)
def test_token_estimate_rounds_up(chars: int, tokens: int) -> None:
    assert estimate_tokens([ChatMessage(role="user", content="x" * chars)]) == tokens


# --- Paid provider guard ----------------------------------------------------------------


@pytest.mark.usefixtures("no_network")
async def test_paid_provider_refuses_calls_at_zero_spend() -> None:
    settings = make_settings(provider="claude", max_spend_usd=1.0)
    provider = ClaudeProvider(settings)
    settings.max_spend_usd = 0.0  # spending switched off while the adapter exists

    with pytest.raises(PaidProviderDisabled, match="MAX_SPEND_USD=0"):
        await provider.chat(request())
    with pytest.raises(PaidProviderDisabled, match="MAX_SPEND_USD=0"):
        [c async for c in provider.stream(request(stream=True))]


# --- Ollama keep-alive (add-prompt-caching) -------------------------------------------------


def ollama_answering(
    keep_alive: str,
) -> tuple[OllamaProvider, list[httpx2.Request]]:
    """An adapter built from settings, answering chat with JSON and streams with SSE."""
    seen: list[httpx2.Request] = []
    events = sse(chunk_dict("Hi", first=True, finish_reason="stop"))

    def answer(req: httpx2.Request) -> httpx2.Response:
        seen.append(req)
        if json.loads(req.content).get("stream"):
            return httpx2.Response(
                200, headers={"content-type": "text/event-stream"}, content=events
            )
        return httpx2.Response(200, json=completion_dict("Hi"))

    client = httpx2.AsyncClient(transport=httpx2.MockTransport(answer))
    settings = make_settings(ollama_keep_alive=keep_alive)
    provider = build_provider(settings, http_client=client)
    assert isinstance(provider, OllamaProvider)
    return provider, seen


async def test_ollama_calls_keep_the_model_loaded() -> None:
    provider, seen = ollama_answering("30m")

    await provider.chat(request())
    _ = [c async for c in provider.stream(request(stream=True))]
    await provider.measure_prompt_tokens(request())  # a prefix-only counting call

    bodies = [json.loads(r.content) for r in seen]
    assert [b["keep_alive"] for b in bodies] == ["30m", "30m", "30m"]
    assert bodies[2]["max_tokens"] == 1


async def test_whole_seconds_keep_alive_is_sent_as_a_number() -> None:
    provider, seen = ollama_answering("-1")

    await provider.chat(request())

    assert json.loads(seen[0].content)["keep_alive"] == -1
