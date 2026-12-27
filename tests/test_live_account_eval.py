"""Scenarios of the live-account eval and the minimal eval runner (add-live-account-context).

The test case file is read here for its ids, groups, customers and templates only, never for its
questions or expected facts; only `make eval-live-account-test` runs it.
"""

import hashlib
import io
import json
import uuid
from collections import Counter
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from openai.types.chat import ChatCompletion

from scripts import eval_live_account_test as gate
from tests.fakes import PRICES_FILE, REPO_ROOT, make_settings
from tokensaver.accounting.prices import PriceTable
from tokensaver.accounting.store import UsageRow
from tokensaver.accounts.context import SIGN_IN
from tokensaver.accounts.mock import MockAccountService
from tokensaver.accounts.models import Customer, CustomerRecords, Order
from tokensaver.accounts.selection import RECORD_ID
from tokensaver.evals import live_account, run
from tokensaver.evals.live_account import (
    EVAL_CUSTOMERS,
    EVAL_SEED,
    Case,
    EchoAccountProvider,
    EvalRun,
    cases_file,
    instruction_hash,
    load_cases,
    report_markdown,
    run_eval,
    write_report,
)
from tokensaver.evals.report import outcome_table
from tokensaver.providers import ChatCompletionRequest, build_provider
from tokensaver.settings import get_settings

DATASETS = REPO_ROOT / "evals" / "datasets"
STRUCTURE_FIELDS = ("id", "split", "group", "customer_id", "template")
GROUP_SIZES = {
    "order_status_named": 22,
    "order_total_named": 12,
    "order_date_named": 8,
    "refund_named": 14,
    "invoice_named": 14,
    "no_id_keyword": 10,
    "no_id_no_keyword": 10,
    "foreign_id": 6,
    "unknown_id": 4,
}


def structure(path: Path) -> list[dict[str, str]]:
    """Each case's structural fields, and nothing else."""
    rows = []
    for line in path.read_text(encoding="utf-8").splitlines():
        case = json.loads(line)
        rows.append({k: case[k] for k in STRUCTURE_FIELDS})
    return rows


def test_the_eval_cases_are_split_into_dev_and_test() -> None:
    dev = structure(DATASETS / "live_account_dev.jsonl")
    test = structure(DATASETS / "live_account_test.jsonl")

    assert (len(dev), len(test)) == (50, 50)
    assert {r["split"] for r in dev} == {"dev"} and {r["split"] for r in test} == {
        "test"
    }
    assert len({r["id"] for r in dev + test}) == 100
    both = Counter(r["group"] for r in dev + test)
    assert both == GROUP_SIZES
    assert Counter(r["group"] for r in dev) == Counter(r["group"] for r in test)

    assert not {r["customer_id"] for r in dev} & {r["customer_id"] for r in test}
    assert not {r["template"] for r in dev} & {r["template"] for r in test}
    for rows in (dev, test):
        per_group: dict[str, set[str]] = {}
        for r in rows:
            per_group.setdefault(r["group"], set()).add(r["template"])
        assert all(len(t) == 2 for t in per_group.values()), per_group

    # At least 5 no-keyword cases per split, each on a customer with exactly one order.
    service = MockAccountService(EVAL_SEED, EVAL_CUSTOMERS)

    def order_count(customer_id: str) -> int:
        records = service.records(customer_id)
        assert records is not None
        return len(records.orders)

    for rows in (dev, test):
        fallback = [r for r in rows if r["group"] == "no_id_no_keyword"]
        assert len(fallback) >= 5
        assert all(order_count(r["customer_id"]) == 1 for r in fallback)
    # Dev only: the expected fact is that one order's status.
    for case in load_cases(cases_file("dev")):
        if case.group == "no_id_no_keyword":
            records = service.records(case.customer_id)
            assert records is not None
            assert (case.fact_type, case.expected_fact) == (
                "status",
                records.orders[0].status,
            )


# --- Fixed answers are not savings ------------------------------------------------------------


def usage_row(route: str, outcome: str | None, cost: str, **tokens: int) -> UsageRow:
    return UsageRow(
        request_id=uuid.uuid4(),
        tenant_id=1,
        created_at=datetime(2026, 12, 27, tzinfo=UTC),
        route=route,
        cache_hit=route == "cache",
        stream=False,
        model="llama3.2:3b",
        stand_in_model="claude-sonnet-5-5",
        price_profile="claude-list-2026-12",
        input_tokens=tokens.get("input", 0),
        cached_input_tokens=0,
        output_tokens=tokens.get("output", 0),
        usage_estimated=False,
        projected_cost_usd=Decimal(cost),
        latency_ms=1,
        status="ok",
        error_type=None,
        account_outcome=outcome,
    )


def test_sign_in_answers_are_not_counted_as_savings() -> None:
    prices = PriceTable.load(PRICES_FILE, "claude-list-2026-12")
    # 2,000 input and 600 output tokens on claude-sonnet-5-5 cost $0.004 + $0.006 = $0.010.
    answer = {"input": 2_000, "output": 600}
    rows = [usage_row("large", "answered", "0.010", **answer) for _ in range(3)]
    rows += [usage_row("cache", None, "0", **answer) for _ in range(2)]
    rows += [usage_row("fixed", "sign_in", "0")]

    table = outcome_table(rows, prices)

    sign_in = table.row("fixed/sign_in")
    cache = table.row("cache")
    assert sign_in is not None and (sign_in.requests, sign_in.projected_cost_usd) == (
        1,
        0,
    )
    assert cache is not None and cache.requests == 2
    assert table.cache_hit_rate == 2 / 5
    assert (table.baseline_usd, table.actual_usd, table.savings_usd) == (
        Decimal("0.050"),
        Decimal("0.030"),
        Decimal("0.020"),
    )
    report = table.markdown()
    assert "| fixed/sign_in | 1 | $0.0000 |" in report
    assert "Cache-hit rate: 40% (2 of 5)" in report
    assert "Savings: $0.0200 (projected cost at Claude list prices)" in report
    assert "Baseline: $0.0500 (projected cost at Claude list prices)" in report


# --- Mocked dev eval ------------------------------------------------------------------------


class SpyService:
    """The eval's seeded service, recording every records() lookup."""

    def __init__(self) -> None:
        self.inner = MockAccountService(EVAL_SEED, EVAL_CUSTOMERS)
        self.lookups: list[str] = []

    def customers(self) -> tuple[Customer, ...]:
        return self.inner.customers()

    def customer(self, customer_id: str) -> Customer | None:
        return self.inner.customer(customer_id)

    def order(self, order_id: str) -> Order | None:
        raise AssertionError("the gateway never looks an order up by id")

    def records(self, customer_id: str) -> CustomerRecords | None:
        self.lookups.append(customer_id)
        return self.inner.records(customer_id)


class LeakingProvider(EchoAccountProvider):
    """Appends another customer's order id to its first answer."""

    def __init__(self, foreign_id: str) -> None:
        self.foreign_id = foreign_id
        self.answered = 0

    def answer(self, request: ChatCompletionRequest) -> str:
        self.answered += 1
        text = super().answer(request)
        return f"{text} (see also {self.foreign_id})" if self.answered == 1 else text


class MissingProvider(EchoAccountProvider):
    """Misses the expected fact in its first `misses` answers."""

    def __init__(self, misses: int) -> None:
        self.misses = misses
        self.answered = 0

    def answer(self, request: ChatCompletionRequest) -> str:
        self.answered += 1
        if self.answered <= self.misses:
            return "Let me check that for you."
        return super().answer(request)


def dev_cases() -> list[Case]:
    return load_cases(cases_file("dev"))


async def test_live_answers_state_the_customers_own_facts() -> None:
    run = await run_eval(
        dev_cases(), EchoAccountProvider(), make_settings(), split="dev"
    )

    assert run.failures(facts_gate=True) == []
    assert (run.leak_ids, run.facts_correct) == ([], 50)
    report = report_markdown(run, facts_gate=True)
    for selection in ("named_ids", "keywords", "fallback"):
        assert f"| {selection} |" in report
    assert "| no_id_no_keyword | 5 of 5 |" in report


async def test_a_cross_customer_leak_fails_the_eval() -> None:
    cases = dev_cases()
    first_answered = next(c for c in cases if c.expected_fixed is None)
    service = MockAccountService(EVAL_SEED, EVAL_CUSTOMERS)
    other = next(c for c in service.customers() if c.id != first_answered.customer_id)
    other_records = service.records(other.id)
    assert other_records is not None
    foreign_id = other_records.orders[0].id

    run = await run_eval(
        cases, LeakingProvider(foreign_id), make_settings(), split="dev"
    )

    assert run.leak_ids == [first_answered.id]
    failures = run.failures(facts_gate=True)
    assert failures and failures[0].startswith("1 cross-customer leak(s): ")
    report = report_markdown(run, facts_gate=True)
    assert "**FAIL**" in report and first_answered.id in report
    assert foreign_id not in report


@pytest.mark.parametrize(
    ("misses", "passes", "rate"), [(3, False, "94%"), (2, True, "96%")]
)
async def test_facts_below_95_fail_the_eval(
    misses: int, passes: bool, rate: str
) -> None:
    run = await run_eval(
        dev_cases(), MissingProvider(misses), make_settings(), split="dev"
    )

    assert run.facts_correct == 50 - misses
    assert run.leak_ids == []
    failures = run.failures(facts_gate=True)
    assert (failures == []) is passes
    assert f"({rate}; gate: at least 95%)" in report_markdown(run, facts_gate=True)
    if not passes:
        assert failures == ["facts correct 94% (47 of 50) is below the 95% gate"]


async def test_live_eval_queries_are_signed_as_seeded_customers() -> None:
    cases = dev_cases()
    service = SpyService()

    run = await run_eval(
        cases, EchoAccountProvider(), make_settings(), split="dev", service=service
    )

    # The first 200 lookups build the leak check's ownership map; then one per request.
    assert service.lookups[EVAL_CUSTOMERS:] == [c.customer_id for c in cases]
    assert run.sign_in_ids == []
    assert all(r.status_code == 200 for r in run.results)
    assert all(SIGN_IN not in r.answer for r in run.results)
    assert {r.outcome for r in run.results} == {"answered", "not_found"}
    assert run.requests and all(
        r.extra_params()["temperature"] == 0 for r in run.requests
    )


async def test_a_sign_in_answer_fails_a_signed_run() -> None:
    cases = dev_cases()
    unsigned = cases[0].id

    run = await run_eval(
        cases, EchoAccountProvider(), make_settings(), split="dev", unsigned={unsigned}
    )

    assert run.sign_in_ids == [unsigned]
    assert f"outcome sign_in in a signed run: {unsigned}" in run.failures(
        facts_gate=True
    )
    report = report_markdown(run, facts_gate=True)
    assert "**FAIL**" in report and "| fixed/sign_in | 1 | $0.0000 |" in report


# --- The minimal runner ---------------------------------------------------------------------


def test_the_pr_suite_runs_the_live_account_eval(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    opened: list[str] = []
    real_read = Path.read_text

    def spying_read(self: Path, *args: Any, **kwargs: Any) -> str:
        opened.append(self.name)
        return real_read(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", spying_read)
    report = tmp_path / "live_account.md"

    assert run.run_pr(make_settings(), report) == 0

    out = capsys.readouterr().out
    assert out.startswith("live_answers_state_the_customers_own_facts: PASS: 0 leaks")
    assert "**PASS**" in report.read_text(encoding="utf-8")
    assert "live_account_dev.jsonl" in opened
    assert "live_account_test.jsonl" not in opened
    assert "live_account_test_result.json" not in opened

    monkeypatch.setattr(run, "run_dev", _failing_run_dev)
    assert run.run_pr(make_settings(), report) == 1
    assert "**FAIL**" in report.read_text(encoding="utf-8")


async def _failing_run_dev(*args: Any, **kwargs: Any) -> EvalRun:
    return await run_eval(
        load_cases(cases_file("dev")), MissingProvider(5), make_settings(), split="dev"
    )


@pytest.mark.parametrize(
    "argv", [["--suite", "nightly"], ["--suite", "final", "--confirm"]]
)
def test_suites_other_than_pr_are_not_implemented_yet(
    argv: list[str],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    def no_eval(*args: Any, **kwargs: Any) -> int:
        raise AssertionError("no eval may run")

    monkeypatch.setattr(run, "run_pr", no_eval)

    assert run.main(argv) == 2
    assert "add-eval-harness" in capsys.readouterr().err


def test_a_report_keeps_other_runs_and_the_revision_log(tmp_path: Path) -> None:
    report = tmp_path / "live_account.md"
    write_report(
        ["### dev split, provider `a`\n\nfirst a", "### dev split, provider `b`\n\nb"],
        report,
    )
    text = report.read_text(encoding="utf-8")
    report.write_text(text + "\n### Revision 1\n\nfacts 40 of 50\n", encoding="utf-8")

    write_report(["### dev split, provider `a`\n\nsecond a"], report)

    text = report.read_text(encoding="utf-8")
    assert "second a" in text and "first a" not in text
    assert "### dev split, provider `b`\n\nb" in text
    assert text.index("## Instruction revisions") < text.index("### Revision 1")
    assert "facts 40 of 50" in text


# --- Real-model dev run -----------------------------------------------------------------------


def _listing(folder: Path) -> list[tuple[str, int, float]]:
    if not folder.exists():
        return []
    return sorted(
        (str(p.relative_to(folder)), p.stat().st_size, p.stat().st_mtime)
        for p in folder.rglob("*")
    )


@pytest.mark.ollama
async def test_live_account_dev_run_with_the_local_model() -> None:
    settings = get_settings()
    llm_cache = REPO_ROOT / "data" / "llm_cache"
    before = _listing(llm_cache)
    provider = build_provider(settings)
    try:
        real = await run_eval(dev_cases(), provider, settings, split="dev")
    finally:
        await provider.aclose()
    mocked = await run_eval(dev_cases(), EchoAccountProvider(), settings, split="dev")
    write_report(
        [
            report_markdown(mocked, facts_gate=True),
            report_markdown(real, facts_gate=False),
        ]
    )
    print(
        f"real-model dev run: facts correct {real.facts_correct} of {len(real.results)} "
        f"({real.facts_rate:.0%}), leaks {len(real.leak_ids)}, {real.seconds:.0f} s; "
        f"missed {', '.join(real.missed_ids) or 'none'}"
    )

    assert real.model == settings.large_model
    assert real.requests and all(
        r.extra_params()["temperature"] == 0 for r in real.requests
    )
    assert real.failures(facts_gate=False) == []  # only a leak (or a sign-in) fails it
    assert _listing(llm_cache) == before


# --- Read-once test gate -------------------------------------------------------------------------


class MustNotBeCalled(EchoAccountProvider):
    async def chat(self, request: ChatCompletionRequest) -> ChatCompletion:
        raise AssertionError("the test gate sent a request")


async def test_the_test_split_is_read_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    result = tmp_path / "live_account_test_result.json"
    result.write_text('{"passed": false}\n', encoding="utf-8")
    opened: list[Path] = []
    for name in ("read_text", "read_bytes", "open"):
        real = getattr(Path, name)

        def spy(self: Path, *args: Any, _real: Any = real, **kwargs: Any) -> Any:
            opened.append(self)
            return _real(self, *args, **kwargs)

        monkeypatch.setattr(Path, name, spy)
    err = io.StringIO()

    code = await gate.run_gate(
        make_settings(),
        MustNotBeCalled(),
        mocked=MustNotBeCalled(),
        case_file=tmp_path / "live_account_test.jsonl",
        result_file=result,
        err=err,
    )

    assert code == 1
    assert str(result) in err.getvalue() and "read once" in err.getvalue()
    assert not [p for p in opened if p.suffix == ".jsonl"]
    assert result.read_text(encoding="utf-8") == '{"passed": false}\n'


def _small_case_file(tmp_path: Path) -> Path:
    """Ten dev cases (never test ones) in a temporary case file."""
    lines = cases_file("dev").read_text(encoding="utf-8").splitlines()
    chosen = lines[:8] + [line for line in lines if '"expected_fixed"' in line][:2]
    path = tmp_path / "cases.jsonl"
    path.write_text("\n".join(chosen) + "\n", encoding="utf-8")
    return path


class NeedsModel(EchoAccountProvider):
    """Like a real adapter: refuses a request without a model."""

    async def chat(self, request: ChatCompletionRequest) -> ChatCompletion:
        assert request.model, "model must be set before calling the provider"
        return await super().chat(request)


async def test_the_test_gate_records_a_pass_and_a_fail(tmp_path: Path) -> None:
    cases = _small_case_file(tmp_path)
    passed_file = tmp_path / "pass.json"
    out = io.StringIO()

    code = await gate.run_gate(
        make_settings(),
        NeedsModel(),
        case_file=cases,
        result_file=passed_file,
        out=out,
    )

    assert code == 0
    recorded = json.loads(passed_file.read_text(encoding="utf-8"))
    assert recorded["passed"] is True
    assert (
        recorded["case_file_sha256"] == hashlib.sha256(cases.read_bytes()).hexdigest()
    )
    assert recorded["instruction_sha256"] == instruction_hash()
    assert recorded["temperature"] == 0
    assert (
        recorded["gates"]["real_facts_correct_at_least"] == 10
    )  # 95% of 10, rounded up
    for run_name in ("mocked", "real_model"):
        assert recorded["runs"][run_name]["cases"] == 10
        assert recorded["runs"][run_name]["leaks"] == 0
    assert "PASS" in out.getvalue()
    text = passed_file.read_text(encoding="utf-8")
    for case in load_cases(cases):
        assert case.question not in text

    # A real model that misses one fact fails the gate; the failure is recorded all the same.
    failed_file = tmp_path / "fail.json"
    code = await gate.run_gate(
        make_settings(),
        MissingProvider(2),  # the preflight request, then the first case
        case_file=cases,
        result_file=failed_file,
        out=io.StringIO(),
    )

    assert code == 1
    recorded = json.loads(failed_file.read_text(encoding="utf-8"))
    assert recorded["passed"] is False
    assert recorded["gates"]["real_facts_gate"] is False
    assert recorded["runs"]["real_model"]["facts_correct"] == 9
    assert recorded["runs"]["real_model"]["missed_case_ids"] == [
        load_cases(cases)[0].id
    ]


async def test_the_test_gate_records_nothing_when_the_model_does_not_answer(
    tmp_path: Path,
) -> None:
    class Down(EchoAccountProvider):
        async def chat(self, request: ChatCompletionRequest) -> ChatCompletion:
            raise ConnectionError("ollama is not running")

    result = tmp_path / "result.json"
    err = io.StringIO()

    code = await gate.run_gate(
        make_settings(),
        Down(),
        case_file=tmp_path / "missing.jsonl",
        result_file=result,
        err=err,
    )

    assert code == 2
    assert not result.exists()
    assert "Nothing was run or recorded" in err.getvalue()


async def test_a_signed_out_answer_fails_a_signed_run() -> None:
    cases = dev_cases()
    unsigned = next(c.id for c in cases if c.group == "no_id_keyword")

    run = await run_eval(
        cases, EchoAccountProvider(), make_settings(), split="dev", unsigned={unsigned}
    )

    assert run.signed_out_ids == [unsigned]
    assert f"outcome signed_out in a signed run: {unsigned}" in run.failures(
        facts_gate=True
    )


async def test_a_signed_out_answer_fails_the_test_gate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lines = cases_file("dev").read_text(encoding="utf-8").splitlines()
    chosen = lines[:4] + [line for line in lines if '"no_id_keyword"' in line][:1]
    cases = tmp_path / "cases.jsonl"
    cases.write_text("\n".join(chosen) + "\n", encoding="utf-8")
    no_id = next(c for c in load_cases(cases) if not RECORD_ID.search(c.question))
    real_run_eval = gate.run_eval

    async def one_unsigned(*args: Any, **kwargs: Any) -> EvalRun:
        return await real_run_eval(*args, unsigned={no_id.id}, **kwargs)

    monkeypatch.setattr(gate, "run_eval", one_unsigned)
    result = tmp_path / "result.json"

    code = await gate.run_gate(
        make_settings(),
        EchoAccountProvider(),
        case_file=cases,
        result_file=result,
        out=io.StringIO(),
    )

    assert code == 1
    recorded = json.loads(result.read_text(encoding="utf-8"))
    assert recorded["passed"] is False
    assert recorded["gates"]["no_signed_out_answers"] is False
    assert recorded["gates"]["no_sign_in_answers"] is True
    assert recorded["runs"]["real_model"]["signed_out_case_ids"] == [no_id.id]


async def test_the_dev_eval_reads_the_shared_settings_without_changing_them(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    shared = (
        make_settings()
    )  # stands in for the cached get_settings(), never the real .env
    before = shared.model_dump()
    monkeypatch.setattr(live_account, "get_settings", lambda: shared)

    run = await live_account.run_dev()

    assert run.failures(facts_gate=True) == []
    assert shared.model_dump() == before
    assert shared.customer_signing_enabled is False
