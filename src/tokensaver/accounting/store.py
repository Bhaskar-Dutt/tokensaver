"""Where request-log rows go: the `UsageStore` protocol and its PostgreSQL implementation."""

import uuid
from dataclasses import asdict, dataclass
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from typing import Protocol

from sqlalchemy import Date, cast, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from tokensaver.accounting.models import RequestLogRow


@dataclass(frozen=True)
class UsageRow:
    """One request-log row, fully priced. It holds no prompt or completion text."""

    request_id: uuid.UUID
    tenant_id: int
    created_at: datetime
    route: str
    cache_hit: bool
    stream: bool
    model: str
    stand_in_model: str
    price_profile: str
    input_tokens: int
    cached_input_tokens: int
    output_tokens: int
    usage_estimated: bool
    projected_cost_usd: Decimal
    latency_ms: int
    status: str
    error_type: str | None
    cache_write_input_tokens: int = 0
    prefix_hash: str | None = None
    live_data: bool | None = None
    live_score: float | None = None
    live_reason: str | None = None
    account_outcome: str | None = None
    account_sections: str | None = None
    account_selection: str | None = None
    customer_hash: str | None = None


@dataclass(frozen=True)
class DailyUsage:
    day: date
    requests: int
    estimated_requests: int
    input_tokens: int
    cached_input_tokens: int
    output_tokens: int
    projected_cost_usd: Decimal
    cache_write_input_tokens: int = 0


class UsageStore(Protocol):
    async def insert(self, row: UsageRow) -> bool:
        """Store `row` unless its request id already has a row. True if it was written."""
        ...

    async def daily(self, tenant_id: int, start: date, end: date) -> list[DailyUsage]:
        """Per-UTC-day totals for `tenant_id`, `start` to `end` inclusive; empty days left out."""
        ...


def utc_midnight(day: date) -> datetime:
    return datetime.combine(day, time(), tzinfo=UTC)


class PostgresUsageStore:
    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self._sessions = sessions

    async def insert(self, row: UsageRow) -> bool:
        statement = (
            insert(RequestLogRow)
            .values(**asdict(row))
            # Idempotent per request id: a second record keeps the first row unchanged.
            .on_conflict_do_nothing(index_elements=[RequestLogRow.request_id])
            .returning(RequestLogRow.id)
        )
        async with self._sessions() as session:
            written = (await session.execute(statement)).first() is not None
            await session.commit()
        return written

    async def daily(self, tenant_id: int, start: date, end: date) -> list[DailyUsage]:
        log = RequestLogRow
        day = cast(func.timezone("UTC", log.created_at), Date).label("day")
        query = (
            select(
                day,
                func.count().label("requests"),
                func.count().filter(log.usage_estimated).label("estimated_requests"),
                func.sum(log.input_tokens).label("input_tokens"),
                func.sum(log.cached_input_tokens).label("cached_input_tokens"),
                func.sum(log.cache_write_input_tokens).label(
                    "cache_write_input_tokens"
                ),
                func.sum(log.output_tokens).label("output_tokens"),
                func.sum(log.projected_cost_usd).label("projected_cost_usd"),
            )
            .where(
                log.tenant_id == tenant_id,
                log.created_at >= utc_midnight(start),
                log.created_at < utc_midnight(end + timedelta(days=1)),
            )
            .group_by(day)
            .order_by(day)
        )
        async with self._sessions() as session:
            result = await session.execute(query)
            return [
                DailyUsage(
                    day=r.day,
                    requests=r.requests,
                    estimated_requests=r.estimated_requests,
                    input_tokens=int(r.input_tokens),
                    cached_input_tokens=int(r.cached_input_tokens),
                    cache_write_input_tokens=int(r.cache_write_input_tokens),
                    output_tokens=int(r.output_tokens),
                    projected_cost_usd=Decimal(r.projected_cost_usd),
                )
                for r in result
            ]
