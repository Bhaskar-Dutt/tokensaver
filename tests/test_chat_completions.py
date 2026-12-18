"""Scenarios from specs/chat-completions-api and specs/tenant-auth, run in-process."""

import asyncio
import json
from collections.abc import MutableMapping
from typing import Any

from fastapi import Request, Response
from starlette.middleware.base import RequestResponseEndpoint

from tests.fakes import FakeProvider, Reply, make_settings, running_gateway, sse_events
from tokensaver.providers import ModelLoading, ProviderBadRequest, ProviderUpstreamError

URL = "/v1/chat/completions"
HI: dict[str, Any] = {"messages": [{"role": "user", "content": "Hi"}]}


# --- tenant-auth ------------------------------------------------------------------------


async def test_valid_key_is_accepted() -> None:
    seen: dict[str, Any] = {}
    async with running_gateway() as gw:

        @gw.app.middleware("http")
        async def capture(
            request: Request, call_next: RequestResponseEndpoint
        ) -> Response:
            response = await call_next(request)
            seen["tenant"] = getattr(request.state, "tenant", None)
            return response

        response = await gw.client.post(URL, json=HI, headers=gw.auth())

    assert response.status_code == 200
    assert len(gw.provider.calls) == 1
    assert seen["tenant"].name == "acme"


async def test_unknown_key_is_rejected_with_401() -> None:
    async with running_gateway() as gw:
        response = await gw.client.post(URL, json=HI, headers=gw.auth("ts_unknown"))

    assert response.status_code == 401
    assert response.json()["error"]["code"] == "invalid_api_key"
    assert response.json()["error"]["type"] == "invalid_request_error"
    assert "ts_unknown" not in response.text
    assert gw.provider.calls == []


async def test_missing_authorization_header_is_rejected_with_401() -> None:
    async with running_gateway() as gw:
        response = await gw.client.post(URL, json=HI)

    assert response.status_code == 401
    assert response.json()["error"]["code"] == "invalid_api_key"
    assert gw.provider.calls == []


async def test_revoked_key_is_rejected_with_401() -> None:
    async with running_gateway() as gw:
        await gw.tenants.revoke("acme")
        response = await gw.client.post(URL, json=HI, headers=gw.auth())

    assert response.status_code == 401
    assert response.json()["error"]["code"] == "invalid_api_key"
    assert gw.provider.calls == []


async def test_the_old_key_is_rejected_after_rotate() -> None:
    async with running_gateway(FakeProvider(Reply("Hello"))) as gw:
        old_key = gw.key
        tenant, new_key, _ = await gw.tenants.rotate("acme")
        rejected = await gw.client.post(URL, json=HI, headers=gw.auth(old_key))
        calls_after_rejection = len(gw.provider.calls)
        accepted = await gw.client.post(URL, json=HI, headers=gw.auth(new_key))

    assert rejected.status_code == 401
    assert rejected.json()["error"]["code"] == "invalid_api_key"
    assert calls_after_rejection == 0
    assert accepted.status_code == 200
    (row,) = gw.usage.rows
    assert row.tenant_id == tenant.id


# --- chat-completions-api: requests and responses -----------------------------------------


async def test_valid_key_gets_a_completion() -> None:
    async with running_gateway(FakeProvider(Reply("Hello"))) as gw:
        response = await gw.client.post(URL, json=HI, headers=gw.auth())

    assert response.status_code == 200
    body = response.json()
    assert body["object"] == "chat.completion"
    assert body["choices"][0]["message"]["content"] == "Hello"
    assert set(body["usage"]) >= {"prompt_tokens", "completion_tokens", "total_tokens"}


async def test_client_model_name_is_replaced_by_the_large_model() -> None:
    async with running_gateway() as gw:
        response = await gw.client.post(
            URL, json={**HI, "model": "gpt-4o"}, headers=gw.auth()
        )

    assert gw.provider.calls[0].model == "llama3.2:3b"
    assert response.json()["model"] == "llama3.2:3b"


async def test_max_tokens_above_the_cap_is_lowered() -> None:
    async with running_gateway(settings=make_settings(max_output_tokens=256)) as gw:
        await gw.client.post(URL, json={**HI, "max_tokens": 4000}, headers=gw.auth())

    assert gw.provider.calls[0].max_tokens == 256


async def test_missing_max_tokens_defaults_to_the_cap() -> None:
    async with running_gateway(settings=make_settings(max_output_tokens=256)) as gw:
        await gw.client.post(URL, json=HI, headers=gw.auth())

    assert gw.provider.calls[0].max_tokens == 256
    assert gw.provider.calls[0].max_completion_tokens is None


async def test_extra_openai_parameters_are_forwarded() -> None:
    async with running_gateway() as gw:
        await gw.client.post(
            URL, json={**HI, "temperature": 0.3, "stop": ["\n"]}, headers=gw.auth()
        )

    assert gw.provider.calls[0].extra_params()["temperature"] == 0.3
    assert gw.provider.calls[0].extra_params()["stop"] == ["\n"]


# --- chat-completions-api: errors ---------------------------------------------------------


async def test_provider_error_is_mapped_to_an_openai_style_error_body() -> None:
    failure = ProviderUpstreamError("llama runner process has terminated", status=500)
    async with running_gateway(FakeProvider(failure)) as gw:
        response = await gw.client.post(URL, json=HI, headers=gw.auth())

    assert response.status_code == 502
    assert response.json() == {
        "error": {
            "message": "llama runner process has terminated",
            "type": "provider_error",
            "param": None,
            "code": "upstream_500",
        }
    }


async def test_upstream_bad_request_is_passed_through_as_400() -> None:
    async with running_gateway(
        FakeProvider(ProviderBadRequest("invalid temperature"))
    ) as gw:
        response = await gw.client.post(URL, json=HI, headers=gw.auth())

    assert response.status_code == 400
    assert response.json()["error"]["type"] == "invalid_request_error"
    assert response.json()["error"]["message"] == "invalid temperature"


async def test_invalid_request_body_is_rejected_in_openai_format() -> None:
    async with running_gateway() as gw:
        response = await gw.client.post(URL, json={"messages": []}, headers=gw.auth())

    assert response.status_code == 400
    error = response.json()["error"]
    assert error["type"] == "invalid_request_error"
    assert error["param"] == "messages"
    assert gw.provider.calls == []


async def test_request_timeout_returns_504() -> None:
    stalls = FakeProvider(Reply(stall_after=0))
    async with running_gateway(
        stalls, settings=make_settings(request_timeout_s=1)
    ) as gw:
        response = await gw.client.post(URL, json=HI, headers=gw.auth())

    assert response.status_code == 504
    assert response.json()["error"]["type"] == "timeout"


async def test_model_still_loading_is_retried_once_and_succeeds() -> None:
    provider = FakeProvider(ModelLoading("loading model"), Reply("Hello"))
    async with running_gateway(provider) as gw:
        response = await gw.client.post(URL, json=HI, headers=gw.auth())

    assert response.status_code == 200
    assert response.json()["choices"][0]["message"]["content"] == "Hello"
    assert len(provider.calls) == 2


async def test_model_still_loading_after_the_retry_returns_503() -> None:
    provider = FakeProvider(ModelLoading("loading model"))
    async with running_gateway(provider) as gw:
        response = await gw.client.post(URL, json=HI, headers=gw.auth())

    assert response.status_code == 503
    assert response.json()["error"]["type"] == "model_loading"
    assert len(provider.calls) == 2


# --- chat-completions-api: streaming ------------------------------------------------------


async def test_streaming_response_is_relayed_as_sse_chunks() -> None:
    provider = FakeProvider(Reply(chunks=["Hel", "lo"]))
    async with running_gateway(provider) as gw:
        response = await gw.client.post(
            URL, json={**HI, "stream": True}, headers=gw.auth()
        )

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    events = sse_events(response.text)
    assert len(events) == 3
    chunks = [json.loads(e) for e in events[:2]]
    assert [c["object"] for c in chunks] == ["chat.completion.chunk"] * 2
    assert [c["choices"][0]["delta"]["content"] for c in chunks] == ["Hel", "lo"]
    assert events[2] == "[DONE]"


async def test_timeout_during_a_stream_ends_it_with_an_error_event() -> None:
    provider = FakeProvider(Reply(chunks=["Hel", "lo"], stall_after=1))
    settings = make_settings(request_timeout_s=1)
    async with running_gateway(provider, settings=settings) as gw:
        response = await gw.client.post(
            URL, json={**HI, "stream": True}, headers=gw.auth()
        )

    events = sse_events(response.text)
    assert json.loads(events[0])["choices"][0]["delta"]["content"] == "Hel"
    assert json.loads(events[1])["error"]["type"] == "timeout"
    assert "[DONE]" not in events


async def test_streaming_retries_model_loading_before_the_first_chunk() -> None:
    provider = FakeProvider(ModelLoading("loading model"), Reply(chunks=["Hi"]))
    async with running_gateway(provider) as gw:
        response = await gw.client.post(
            URL, json={**HI, "stream": True}, headers=gw.auth()
        )

    assert response.status_code == 200
    assert sse_events(response.text)[-1] == "[DONE]"
    assert len(provider.calls) == 2


async def test_streaming_failure_before_the_first_chunk_keeps_its_status() -> None:
    provider = FakeProvider(ProviderUpstreamError("boom", status=500))
    async with running_gateway(provider) as gw:
        response = await gw.client.post(
            URL, json={**HI, "stream": True}, headers=gw.auth()
        )

    assert response.status_code == 502
    assert response.json()["error"]["code"] == "upstream_500"


# --- usage chunks (verify finding W1) ------------------------------------------------------


async def test_usage_chunk_is_withheld_when_the_client_did_not_ask_for_it() -> None:
    seen: dict[str, Any] = {}
    provider = FakeProvider(Reply(chunks=["Hel", "lo"]))  # ends with a usage-only chunk
    async with running_gateway(provider) as gw:

        @gw.app.middleware("http")
        async def capture(
            request: Request, call_next: RequestResponseEndpoint
        ) -> Response:
            seen["state"] = request.state
            return await call_next(request)

        response = await gw.client.post(
            URL, json={**HI, "stream": True}, headers=gw.auth()
        )

    events = sse_events(response.text)
    assert events[-1] == "[DONE]"
    assert all(json.loads(e)["choices"] for e in events[:-1])
    usage = seen["state"].usage
    assert (usage.prompt_tokens, usage.completion_tokens) == (7, 2)


async def test_usage_chunk_is_forwarded_when_the_client_asks_for_it() -> None:
    provider = FakeProvider(Reply(chunks=["Hel", "lo"]))
    body = {**HI, "stream": True, "stream_options": {"include_usage": True}}
    async with running_gateway(provider) as gw:
        response = await gw.client.post(URL, json=body, headers=gw.auth())

    events = sse_events(response.text)
    assert events[-1] == "[DONE]"
    usage_chunk = json.loads(events[-2])
    assert usage_chunk["choices"] == []
    assert usage_chunk["usage"]["prompt_tokens"] == 7
    assert usage_chunk["usage"]["completion_tokens"] == 2


async def test_non_streaming_usage_is_recorded() -> None:
    seen: dict[str, Any] = {}
    async with running_gateway() as gw:

        @gw.app.middleware("http")
        async def capture(
            request: Request, call_next: RequestResponseEndpoint
        ) -> Response:
            seen["state"] = request.state
            return await call_next(request)

        await gw.client.post(URL, json=HI, headers=gw.auth())

    assert seen["state"].usage.total_tokens == 10


# --- client disconnect (verify finding S3) -------------------------------------------------


async def test_cancelled_stream_closes_the_provider_stream() -> None:
    # httpx's ASGITransport buffers whole responses, so drive the ASGI app directly.
    provider = FakeProvider(Reply(chunks=["Hel", "lo"], stall_after=1))
    async with running_gateway(provider) as gw:
        inbox: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        body = json.dumps({**HI, "stream": True}).encode()
        await inbox.put({"type": "http.request", "body": body, "more_body": False})
        first_body = asyncio.Event()

        async def receive() -> dict[str, Any]:
            return await inbox.get()

        async def send(message: MutableMapping[str, Any]) -> None:
            if message["type"] == "http.response.body" and message.get("body"):
                first_body.set()

        scope = {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": "POST",
            "scheme": "http",
            "path": URL,
            "raw_path": URL.encode(),
            "query_string": b"",
            "root_path": "",
            "headers": [
                (b"host", b"gw"),
                (b"content-type", b"application/json"),
                (b"authorization", f"Bearer {gw.key}".encode()),
            ],
            "client": ("127.0.0.1", 50000),
            "server": ("gw", 80),
        }
        app_task = asyncio.create_task(gw.app(scope, receive, send))
        await asyncio.wait_for(
            first_body.wait(), timeout=5
        )  # "Hel" arrived, then it stalls
        assert provider.streams_closed == [False]

        await inbox.put({"type": "http.disconnect"})  # the client goes away
        await asyncio.wait_for(app_task, timeout=5)

    assert provider.streams_closed == [True]
