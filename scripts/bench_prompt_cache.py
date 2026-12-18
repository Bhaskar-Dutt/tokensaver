"""Prompt-cache benchmark: `make bench-prompt-cache`.

Sends N streaming requests (50 by default) through the running gateway. They all share one
synthetic support system prompt of well over 512 tokens and differ only in the question. The
script then reads their request-log rows from PostgreSQL and prints:
- the projected cache writes and reads;
- the projected cost with and without prompt caching, and the saving;
- time to first token for the first request and the median and p95 of the repeats.

Every cost is a projected cost at Claude list prices: this spends no money.

The benchmark runs as its own tenant, so its rows never mix with real usage: the key must
belong to BENCH_TENANT (default "bench"; create it once with `uv run tokensaver tenants create
bench`), or the script stops before sending anything.

Environment: TOKENSAVER_BASE_URL (default http://localhost:8000/v1), TOKENSAVER_API_KEY
(the bench tenant's key; never printed), BENCH_TENANT, and the gateway's own settings from
.env (DATABASE_URL, PRICES_FILE, PRICE_PROFILE).
"""

import argparse
import asyncio
import os
import statistics
import sys
import time
import uuid
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path

import openai
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from tokensaver.accounting.models import RequestLogRow
from tokensaver.accounting.prices import PriceTable, projected_cost
from tokensaver.accounting.store import UsageRow
from tokensaver.db import make_engine, make_sessionmaker
from tokensaver.settings import get_settings
from tokensaver.tenants import PostgresTenantStore, TenantStore, hash_key

INPUTS = Path(__file__).parent / "bench_prompt_cache_inputs"
LABEL = "projected cost at Claude list prices"
MAX_TOKENS = 32  # short answers keep 50 requests to about two minutes on the M2
DEFAULT_TENANT = "bench"


class WrongTenantError(Exception):
    """The API key is not an active key of the benchmark's tenant."""


async def ensure_bench_tenant(
    tenants: TenantStore, api_key: str, expected: str
) -> None:
    """Refuse a key that is unknown, revoked, or belongs to another tenant."""
    tenant = await tenants.get_active(hash_key(api_key))
    if tenant is None:
        raise WrongTenantError("TOKENSAVER_API_KEY is not an active tenant key.")
    if tenant.name != expected:
        raise WrongTenantError(
            f"TOKENSAVER_API_KEY belongs to tenant '{tenant.name}', not '{expected}'. "
            f"The benchmark keeps its rows apart from real usage: create its tenant with "
            f"`uv run tokensaver tenants create {expected}` and use that key."
        )


@dataclass(frozen=True)
class Sample:
    request_id: uuid.UUID
    ttft_s: float  # seconds from sending to the first content chunk


type Send = Callable[[str, str], Awaitable[Sample]]  # (system prompt, question)
type FetchRows = Callable[[Sequence[uuid.UUID]], Awaitable[Sequence[UsageRow]]]


@dataclass(frozen=True)
class Report:
    requests: int
    cache_writes: int
    cache_reads: int
    cost_with_caching: Decimal
    cost_without_caching: Decimal
    ttft_first_s: float
    ttft_repeat_median_s: float | None
    ttft_repeat_p95_s: float | None

    @property
    def saving(self) -> Decimal:
        return self.cost_without_caching - self.cost_with_caching

    @property
    def saving_percent(self) -> Decimal:
        if self.cost_without_caching == 0:
            return Decimal(0)
        return self.saving / self.cost_without_caching * 100


def load_inputs() -> tuple[str, list[str]]:
    system = (INPUTS / "system_prompt.md").read_text()
    questions = [
        line.strip()
        for line in (INPUTS / "questions.txt").read_text().splitlines()
        if line.strip()
    ]
    return system, questions


async def run_benchmark(
    send: Send,
    fetch_rows: FetchRows,
    prices: PriceTable,
    *,
    n: int = 50,
    system: str | None = None,
    questions: Sequence[str] | None = None,
) -> Report:
    """Send `n` requests one after another (as a support bot would), then price their rows."""
    if n < 1:
        raise ValueError("n must be at least 1")
    if system is None or questions is None:
        default_system, default_questions = load_inputs()
        system = system if system is not None else default_system
        questions = questions if questions is not None else default_questions

    samples = [await send(system, questions[i % len(questions)]) for i in range(n)]
    rows = {
        row.request_id: row for row in await fetch_rows([s.request_id for s in samples])
    }
    missing = [s.request_id for s in samples if s.request_id not in rows]
    if missing:
        raise RuntimeError(f"{len(missing)} request(s) have no request-log row")

    ordered = [rows[s.request_id] for s in samples]
    without = sum(
        (
            projected_cost(
                prices.price_for(row.model), row.input_tokens, 0, row.output_tokens
            )
            for row in ordered
        ),
        Decimal(0),
    )
    repeats = sorted(s.ttft_s for s in samples[1:])
    return Report(
        requests=n,
        cache_writes=sum(1 for row in ordered if row.cache_write_input_tokens > 0),
        cache_reads=sum(1 for row in ordered if row.cached_input_tokens > 0),
        cost_with_caching=sum((row.projected_cost_usd for row in ordered), Decimal(0)),
        cost_without_caching=without,
        ttft_first_s=samples[0].ttft_s,
        ttft_repeat_median_s=statistics.median(repeats) if repeats else None,
        ttft_repeat_p95_s=_p95(repeats),
    )


def _p95(values: Sequence[float]) -> float | None:
    """Nearest-rank 95th percentile of sorted `values`."""
    if not values:
        return None
    rank = max(1, -(-95 * len(values) // 100))  # ceil(0.95 * n)
    return values[rank - 1]


def format_report(report: Report) -> str:
    def usd(value: Decimal) -> str:
        return f"${value:.6f}"

    def seconds(value: float | None) -> str:
        return "n/a" if value is None else f"{value:.3f} s"

    repeats = report.requests - 1
    return "\n".join(
        [
            f"Prompt-cache benchmark: {report.requests} requests sharing one system prompt",
            f"  cache writes: {report.cache_writes}, cache reads: {report.cache_reads}",
            f"  with prompt caching:    {usd(report.cost_with_caching)} ({LABEL})",
            f"  without prompt caching: {usd(report.cost_without_caching)} ({LABEL})",
            (
                f"  saving:                 {usd(report.saving)} "
                f"({report.saving_percent:.1f}%) ({LABEL})"
            ),
            f"  time to first token, first request: {seconds(report.ttft_first_s)}",
            (
                f"  time to first token, other {repeats}: "
                f"median {seconds(report.ttft_repeat_median_s)}, "
                f"p95 {seconds(report.ttft_repeat_p95_s)}"
            ),
        ]
    )


# --- Against the running gateway ----------------------------------------------------------


def gateway_sender(client: openai.AsyncOpenAI) -> Send:
    async def send(system: str, question: str) -> Sample:
        started = time.perf_counter()
        ttft: float | None = None
        async with client.chat.completions.with_streaming_response.create(
            model="any",  # the gateway picks the model
            messages=[
                {"role": "system", "content": system},
                {"role": "user", "content": question},
            ],
            max_tokens=MAX_TOKENS,
            stream=True,
        ) as response:
            request_id = uuid.UUID(response.headers["x-request-id"])
            stream = await response.parse()
            async for chunk in stream:
                if ttft is None and any(c.delta.content for c in chunk.choices):
                    ttft = time.perf_counter() - started
        return Sample(
            request_id, ttft if ttft is not None else time.perf_counter() - started
        )

    return send


def postgres_fetcher(sessions: async_sessionmaker[AsyncSession]) -> FetchRows:
    async def fetch(ids: Sequence[uuid.UUID]) -> Sequence[UsageRow]:
        # A stream's row is written as its body ends; give the last one a moment.
        for _ in range(20):
            async with sessions() as session:
                found = (
                    await session.scalars(
                        select(RequestLogRow).where(RequestLogRow.request_id.in_(ids))
                    )
                ).all()
            if len(found) == len(ids):
                break
            await asyncio.sleep(0.25)
        return [_usage_row(r) for r in found]

    return fetch


def _usage_row(r: RequestLogRow) -> UsageRow:
    return UsageRow(
        request_id=r.request_id,
        tenant_id=r.tenant_id,
        created_at=r.created_at,
        route=r.route,
        cache_hit=r.cache_hit,
        stream=r.stream,
        model=r.model,
        stand_in_model=r.stand_in_model,
        price_profile=r.price_profile,
        input_tokens=r.input_tokens,
        cached_input_tokens=r.cached_input_tokens,
        output_tokens=r.output_tokens,
        usage_estimated=r.usage_estimated,
        projected_cost_usd=r.projected_cost_usd,
        latency_ms=r.latency_ms,
        status=r.status,
        error_type=r.error_type,
        cache_write_input_tokens=r.cache_write_input_tokens,
        prefix_hash=r.prefix_hash,
    )


async def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--requests", type=int, default=50, help="number of requests")
    args = parser.parse_args(argv)

    api_key = os.environ.get("TOKENSAVER_API_KEY")
    if not api_key:
        print("Set TOKENSAVER_API_KEY to a tenant key.", file=sys.stderr)
        return 2
    base_url = os.environ.get("TOKENSAVER_BASE_URL", "http://localhost:8000/v1")
    tenant = os.environ.get("BENCH_TENANT", DEFAULT_TENANT)
    settings = get_settings()
    prices = PriceTable.load(settings.prices_file, settings.price_profile)
    engine = make_engine(settings.database_url)
    sessions = make_sessionmaker(engine)
    client = openai.AsyncOpenAI(base_url=base_url, api_key=api_key, timeout=120)
    try:
        await ensure_bench_tenant(PostgresTenantStore(sessions), api_key, tenant)
        report = await run_benchmark(
            gateway_sender(client), postgres_fetcher(sessions), prices, n=args.requests
        )
    except WrongTenantError as exc:
        print(exc, file=sys.stderr)
        return 2
    finally:
        await client.close()
        await engine.dispose()
    print(format_report(report))
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
