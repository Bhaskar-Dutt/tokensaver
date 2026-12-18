"""GET /v1/usage: a tenant's tokens and projected cost per UTC day."""

from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from typing import Any

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse

from tokensaver.accounting.store import DailyUsage
from tokensaver.gateway.auth import require_tenant
from tokensaver.gateway.errors import OpenAIError
from tokensaver.gateway.services import get_services
from tokensaver.tenants import Tenant

router = APIRouter()

LABELS = {
    "timezone": "UTC",
    "cost_basis": "projected at Claude list prices",
    "currency": "USD",
}
MAX_RANGE_DAYS = 366


@router.get("/v1/usage", response_model=None)
async def usage_report(
    request: Request,
    tenant: Tenant = Depends(require_tenant),  # noqa: B008 - FastAPI dependency
) -> JSONResponse:
    params = request.query_params
    named = _param(params.get("tenant"))
    if named is not None and named != tenant.name:
        raise OpenAIError(
            403,
            "An API key can only read its own tenant's usage.",
            "permission_error",
            param="tenant",
        )

    services = get_services(request)
    today = services.clock().date()
    start = _parse_date(_param(params.get("from")), "from", today.replace(day=1))
    end = _parse_date(_param(params.get("to")), "to", today)
    if start > end:
        raise _bad_range("'from' must not be after 'to'.")
    if (end - start).days + 1 > MAX_RANGE_DAYS:
        raise _bad_range(f"The range may span at most {MAX_RANGE_DAYS} days.")

    found = {d.day: d for d in await services.usage.daily(tenant.id, start, end)}
    days = [
        found.get(day, DailyUsage(day, 0, 0, 0, 0, 0, Decimal(0)))
        for day in (start + timedelta(days=i) for i in range((end - start).days + 1))
    ]
    total = _Totals.of(days)
    return JSONResponse(
        {
            "object": "usage_report",
            "tenant": tenant.name,
            "from": start.isoformat(),
            "to": end.isoformat(),
            **LABELS,
            "days": [_day_json(d) for d in days],
            "total": total.json(),
        }
    )


def _param(value: str | None) -> str | None:
    """An empty query value (`?tenant=&from=`) counts as absent."""
    return value or None


def _parse_date(value: str | None, param: str, default: date) -> date:
    if value is None:
        return default
    try:
        return date.fromisoformat(value) if len(value) == 10 else _invalid()
    except ValueError:
        raise OpenAIError(
            400,
            f"'{param}' must be a date in YYYY-MM-DD format (UTC).",
            "invalid_request_error",
            param=param,
        ) from None


def _invalid() -> date:
    raise ValueError("not YYYY-MM-DD")


def _bad_range(message: str) -> OpenAIError:
    return OpenAIError(400, message, "invalid_request_error", param="from")


@dataclass(frozen=True)
class _Totals:
    requests: int
    estimated_requests: int
    input_tokens: int
    cached_input_tokens: int
    cache_write_input_tokens: int
    output_tokens: int
    projected_cost_usd: Decimal

    @classmethod
    def of(cls, days: list[DailyUsage]) -> "_Totals":
        return cls(
            requests=sum(d.requests for d in days),
            estimated_requests=sum(d.estimated_requests for d in days),
            input_tokens=sum(d.input_tokens for d in days),
            cached_input_tokens=sum(d.cached_input_tokens for d in days),
            cache_write_input_tokens=sum(d.cache_write_input_tokens for d in days),
            output_tokens=sum(d.output_tokens for d in days),
            projected_cost_usd=sum((d.projected_cost_usd for d in days), Decimal(0)),
        )

    def json(self) -> dict[str, Any]:
        return {
            "requests": self.requests,
            "estimated_requests": self.estimated_requests,
            "input_tokens": self.input_tokens,
            "cached_input_tokens": self.cached_input_tokens,
            "cache_write_input_tokens": self.cache_write_input_tokens,
            "output_tokens": self.output_tokens,
            "projected_cost_usd": float(self.projected_cost_usd),
        }


def _day_json(day: DailyUsage) -> dict[str, Any]:
    return {"date": day.day.isoformat(), **_Totals.of([day]).json()}
