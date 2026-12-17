"""Pure ASGI middleware: a request id and start time for every HTTP request.

Pure ASGI, not `BaseHTTPMiddleware`: that one wraps streaming bodies in its own task and
changes how a client disconnect cancels the stream, which stream accounting relies on.
"""

import time
import uuid
from collections.abc import MutableMapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from fastapi import Request
from starlette.types import ASGIApp, Receive, Scope, Send

HEADER = b"x-request-id"


@dataclass(frozen=True)
class RequestContext:
    request_id: uuid.UUID
    started_at: datetime
    started_monotonic: float


class RequestContextMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        context = RequestContext(
            request_id=uuid.uuid4(),  # a client's X-Request-ID is never used
            started_at=datetime.now(UTC),
            started_monotonic=time.monotonic(),
        )
        scope.setdefault("state", {})["request_context"] = context
        header_value = str(context.request_id).encode()

        async def send_with_id(message: MutableMapping[str, Any]) -> None:
            if message["type"] == "http.response.start":
                headers = [
                    (name, value)
                    for name, value in message.get("headers", [])
                    if name.lower() != HEADER
                ]
                headers.append((HEADER, header_value))
                message = {**message, "headers": headers}
            await send(message)

        await self.app(scope, receive, send_with_id)


def request_id_header(request: Request) -> dict[str, str]:
    """The X-Request-ID header for a response sent outside this middleware (an unexpected
    500 from Starlette's outermost error layer), or {} if the request never reached it."""
    context = getattr(request.state, "request_context", None)
    if not isinstance(context, RequestContext):
        return {}
    return {"X-Request-ID": str(context.request_id)}


def request_context(request: Request) -> RequestContext:
    context = request.state.request_context
    assert isinstance(context, RequestContext), (
        "RequestContextMiddleware is not installed"
    )
    return context
