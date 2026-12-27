"""OpenAI-style error bodies: {"error": {"message", "type", "param", "code"}}."""

import json
import logging
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from tokensaver.gateway.request_context import request_id_header
from tokensaver.providers import (
    ModelLoading,
    PaidProviderDisabled,
    ProviderBadRequest,
    ProviderError,
    ProviderTimeout,
    ProviderUpstreamError,
)

log = logging.getLogger(__name__)


class OpenAIError(Exception):
    """An error the gateway returns to the client in OpenAI format."""

    def __init__(
        self,
        status: int,
        message: str,
        type_: str,
        param: str | None = None,
        code: str | None = None,
    ) -> None:
        super().__init__(message)
        self.status = status
        self.message = message
        self.type = type_
        self.param = param
        self.code = code

    def body(self) -> dict[str, Any]:
        return {
            "error": {
                "message": self.message,
                "type": self.type,
                "param": self.param,
                "code": self.code,
            }
        }

    def sse_event(self) -> str:
        """The final event of a stream that failed after it started."""
        return f"data: {json.dumps(self.body())}\n\n"


def invalid_api_key(message: str) -> OpenAIError:
    return OpenAIError(401, message, "invalid_request_error", code="invalid_api_key")


def invalid_customer_signature(message: str) -> OpenAIError:
    """Customer headers that fail verification (add-live-account-context). Never echo them."""
    return OpenAIError(
        401, message, "invalid_request_error", code="invalid_customer_signature"
    )


def from_provider_error(exc: ProviderError) -> OpenAIError:
    """The status and type for each provider failure (design.md, decision 7)."""
    if isinstance(exc, ProviderBadRequest):
        return OpenAIError(400, exc.message, "invalid_request_error", param=exc.param)
    if isinstance(exc, ProviderTimeout):
        return OpenAIError(504, exc.message, "timeout")
    if isinstance(exc, ModelLoading):
        return OpenAIError(503, exc.message, "model_loading")
    if isinstance(exc, PaidProviderDisabled):
        return OpenAIError(503, exc.message, "provider_disabled")
    status = exc.status if isinstance(exc, ProviderUpstreamError) else None
    code = f"upstream_{status}" if status is not None else "upstream_error"
    return OpenAIError(502, exc.message, "provider_error", code=code)


def timeout_error() -> OpenAIError:
    return from_provider_error(ProviderTimeout("the model did not answer in time"))


def _respond(error: OpenAIError, headers: dict[str, str] | None = None) -> JSONResponse:
    headers = dict(headers or {})
    if error.status == 401:
        headers["WWW-Authenticate"] = "Bearer"
    return JSONResponse(error.body(), status_code=error.status, headers=headers)


async def _openai_error(request: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, OpenAIError)
    return _respond(exc)


async def _provider_error(request: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, ProviderError)
    return _respond(from_provider_error(exc))


async def _validation_error(request: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, RequestValidationError)
    errors = exc.errors()
    first = errors[0] if errors else {}
    loc = [str(part) for part in first.get("loc", ()) if part != "body"]
    message = first.get("msg", "invalid request")
    param = ".".join(loc) or None
    text = f"{param}: {message}" if param else message
    return _respond(OpenAIError(400, text, "invalid_request_error", param=param))


async def _http_error(request: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, StarletteHTTPException)
    type_ = "not_found_error" if exc.status_code == 404 else "invalid_request_error"
    return _respond(OpenAIError(exc.status_code, str(exc.detail), type_))


async def _unexpected_error(request: Request, exc: Exception) -> JSONResponse:
    log.exception("unhandled error", exc_info=exc)
    # Starlette sends this 500 from its outermost layer, outside RequestContextMiddleware,
    # so the request id header is added here (design decision 5).
    return _respond(
        OpenAIError(500, "internal gateway error", "server_error"),
        headers=request_id_header(request),
    )


def register_error_handlers(app: FastAPI) -> None:
    app.add_exception_handler(OpenAIError, _openai_error)
    app.add_exception_handler(ProviderError, _provider_error)
    app.add_exception_handler(RequestValidationError, _validation_error)
    app.add_exception_handler(StarletteHTTPException, _http_error)
    app.add_exception_handler(Exception, _unexpected_error)
