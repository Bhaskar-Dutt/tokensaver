"""Eval reports by route and account outcome (spec eval-runner: fixed answers are not savings).

A fixed answer (route `fixed`: sign-in, not found, unavailable, a rejected signature) costs $0 and
never reaches a model. Counted as a $0 request against a full-price baseline it would inflate the
savings, so it gets its own row and stays out of the cache-hit rate, baseline, actual cost and
savings.
"""

from collections.abc import Iterable
from dataclasses import dataclass
from decimal import Decimal

from tokensaver.accounting.prices import PriceTable, projected_cost
from tokensaver.accounting.store import UsageRow

COST_LABEL = "projected cost at Claude list prices"
FIXED = "fixed"


@dataclass(frozen=True)
class OutcomeRow:
    route: str
    outcome: str | None
    requests: int
    projected_cost_usd: Decimal

    @property
    def label(self) -> str:
        return self.route if self.outcome is None else f"{self.route}/{self.outcome}"


@dataclass(frozen=True)
class OutcomeTable:
    rows: tuple[OutcomeRow, ...]
    counted_requests: int  # requests not answered with a fixed answer
    cache_hits: int
    baseline_usd: Decimal
    actual_usd: Decimal

    @property
    def cache_hit_rate(self) -> float | None:
        return (
            self.cache_hits / self.counted_requests if self.counted_requests else None
        )

    @property
    def savings_usd(self) -> Decimal:
        return self.baseline_usd - self.actual_usd

    def row(self, label: str) -> OutcomeRow | None:
        return next((r for r in self.rows if r.label == label), None)

    def markdown(self) -> str:
        lines = [
            f"| Route / outcome | Requests | Cost ({COST_LABEL}) |",
            "|---|---:|---:|",
        ]
        lines += [
            f"| {r.label} | {r.requests} | ${r.projected_cost_usd:.4f} |"
            for r in self.rows
        ]
        rate = self.cache_hit_rate
        lines += [
            "",
            (
                "Over requests not answered with a fixed answer "
                f"({self.counted_requests}; fixed answers are never cache hits or savings):"
            ),
            "",
            (
                f"- Cache-hit rate: {'n/a' if rate is None else f'{rate:.0%}'} "
                f"({self.cache_hits} of {self.counted_requests})"
            ),
            f"- Baseline: ${self.baseline_usd:.4f} ({COST_LABEL})",
            f"- Actual: ${self.actual_usd:.4f} ({COST_LABEL})",
            f"- Savings: ${self.savings_usd:.4f} ({COST_LABEL})",
        ]
        return "\n".join(lines)


def baseline_cost(prices: PriceTable, row: UsageRow) -> Decimal:
    """What `row` would have cost answered by its model: a cache hit priced from its stored
    token counts, any other row at its own projected cost."""
    if row.route != "cache":
        return row.projected_cost_usd
    price = prices.price_for(row.model)
    return projected_cost(price, row.input_tokens, 0, row.output_tokens)


def outcome_table(rows: Iterable[UsageRow], prices: PriceTable) -> OutcomeTable:
    """One row per route and account outcome, in first-seen order; totals without fixed rows."""
    groups: dict[tuple[str, str | None], list[UsageRow]] = {}
    for row in rows:
        groups.setdefault((row.route, row.account_outcome), []).append(row)
    table = tuple(
        OutcomeRow(
            route, outcome, len(rs), sum((r.projected_cost_usd for r in rs), Decimal(0))
        )
        for (route, outcome), rs in groups.items()
    )
    counted = [r for rs in groups.values() for r in rs if r.route != FIXED]
    return OutcomeTable(
        rows=table,
        counted_requests=len(counted),
        cache_hits=sum(1 for r in counted if r.route == "cache"),
        baseline_usd=sum((baseline_cost(prices, r) for r in counted), Decimal(0)),
        actual_usd=sum((r.projected_cost_usd for r in counted), Decimal(0)),
    )
