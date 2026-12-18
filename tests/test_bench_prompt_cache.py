"""The prompt-cache benchmark (scripts/bench_prompt_cache.py) against the in-process gateway."""

import asyncio
import json
import time
import uuid
from collections.abc import Sequence
from decimal import Decimal

import pytest

from scripts.bench_prompt_cache import (
    LABEL,
    Sample,
    WrongTenantError,
    ensure_bench_tenant,
    format_report,
    load_inputs,
    run_benchmark,
)
from tests.fakes import (
    PRICES_FILE,
    FakeProvider,
    Gateway,
    InMemoryTenantStore,
    Reply,
    running_gateway,
)
from tokensaver.accounting.prices import PriceTable
from tokensaver.accounting.store import UsageRow

USAGE = {"prompt_tokens": 632, "completion_tokens": 10, "total_tokens": 642}


def in_process(gw: Gateway) -> tuple[object, object]:
    async def send(system: str, question: str) -> Sample:
        body = {
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": question},
            ],
            "stream": True,
        }
        started = time.perf_counter()
        ttft: float | None = None
        async with gw.client.stream(
            "POST", "/v1/chat/completions", json=body, headers=gw.auth()
        ) as response:
            request_id = uuid.UUID(response.headers["x-request-id"])
            async for line in response.aiter_lines():
                if ttft is None and line.startswith("data: {"):
                    chunk = json.loads(line[len("data: ") :])
                    if any(c["delta"].get("content") for c in chunk["choices"]):
                        ttft = time.perf_counter() - started
        assert ttft is not None
        return Sample(request_id, ttft)

    async def fetch_rows(ids: Sequence[uuid.UUID]) -> Sequence[UsageRow]:
        return [row for row in gw.usage.rows if row.request_id in set(ids)]

    return send, fetch_rows


async def test_benchmark_prints_projected_saving_and_time_to_first_token() -> None:
    prices = PriceTable.load(PRICES_FILE, "claude-list-2026-12")
    reply = Reply(chunks=["Three to", " five days."], usage=USAGE)
    async with running_gateway(FakeProvider(reply)) as gw:
        send, fetch_rows = in_process(gw)
        report = await run_benchmark(send, fetch_rows, prices, n=5)  # type: ignore[arg-type]

    assert (report.requests, report.cache_writes, report.cache_reads) == (5, 1, 4)
    assert report.cost_with_caching < report.cost_without_caching
    # 1 write (0.001664) + 4 reads (0.000224) against 5 x 0.001364 without caching.
    assert report.cost_with_caching == Decimal("0.001664") + 4 * Decimal("0.000224")
    assert report.cost_without_caching == 5 * Decimal("0.001364")
    assert report.ttft_repeat_median_s is not None
    assert report.ttft_repeat_p95_s is not None

    text = format_report(report)
    assert "5 requests" in text
    assert "cache writes: 1, cache reads: 4" in text
    assert "with prompt caching:" in text and "without prompt caching:" in text
    assert f"saving:                 ${report.saving:.6f}" in text
    assert f"({report.saving_percent:.1f}%)" in text
    assert "time to first token, first request:" in text
    assert "time to first token, other 4: median" in text and "p95" in text
    for line in text.splitlines():
        if "$" in line:
            assert LABEL in line


def test_benchmark_inputs_are_synthetic_and_long_enough() -> None:
    system, questions = load_inputs()

    assert len(system.encode()) > 2 * 512  # comfortably over the 512-token minimum
    assert "synthetic" in system
    assert len(questions) >= 10


def test_benchmark_refuses_rows_it_cannot_find() -> None:
    report_rows: list[UsageRow] = []

    async def send(system: str, question: str) -> Sample:
        return Sample(uuid.uuid4(), 0.1)

    async def fetch_rows(ids: Sequence[uuid.UUID]) -> Sequence[UsageRow]:
        return report_rows

    prices = PriceTable.load(PRICES_FILE, "claude-list-2026-12")
    with pytest.raises(RuntimeError, match="no request-log row"):
        asyncio.run(run_benchmark(send, fetch_rows, prices, n=2))


async def test_benchmark_refuses_a_key_of_another_tenant() -> None:
    tenants = InMemoryTenantStore()
    _, bench_key = await tenants.create("bench")
    _, dev_key = await tenants.create("dev")
    await tenants.revoke("bench")
    _, other_bench_key = await tenants.create("bench2")

    await ensure_bench_tenant(tenants, other_bench_key, "bench2")
    with pytest.raises(WrongTenantError, match="belongs to tenant 'dev', not 'bench'"):
        await ensure_bench_tenant(tenants, dev_key, "bench")
    with pytest.raises(WrongTenantError, match="not an active tenant key"):
        await ensure_bench_tenant(tenants, bench_key, "bench")  # revoked
    with pytest.raises(WrongTenantError, match="not an active tenant key"):
        await ensure_bench_tenant(tenants, "ts_unknown", "bench")
