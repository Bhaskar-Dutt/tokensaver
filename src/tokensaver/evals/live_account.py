"""The live-account eval (add-live-account-context, design decision 11).

Runs the committed cases of one split through the real gateway app in-process: in-memory stores, a
fixed live/`classified` decision (no encoder), customer signing on, every request signed for its
case's seeded customer and sent at temperature 0. It checks that each answer states the expected
fact, and that no other customer's identifiers reach the answer or any prompt the provider got.

Splits: dev is for tuning and runs mocked in `make eval-fast` and on the real model in
`make test-ollama`. Only `scripts/eval_live_account_test.py` (`make eval-live-account-test`, once)
passes the split `test`. Reports name case ids only, never questions, answers or account data.
"""

import argparse
import asyncio
import base64
import hashlib
import json
import re
import sys
import time
from collections import Counter
from collections.abc import AsyncIterator, Collection, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any, Literal

import httpx
from openai.types.chat import ChatCompletion, ChatCompletionChunk

from tokensaver.accounting.prices import PriceTable
from tokensaver.accounts.context import (
    ACCOUNT_FACTS_INSTRUCTION,
    NO_ACCOUNT_FACTS_INSTRUCTION,
    NOT_FOUND,
    SIGN_IN,
    UNAVAILABLE,
)
from tokensaver.accounts.mock import MockAccountService
from tokensaver.accounts.models import AccountService
from tokensaver.accounts.selection import RECORD_ID
from tokensaver.classifier.live_data import LiveDecision, user_texts
from tokensaver.evals.memory import (
    InMemoryPromptCacheStore,
    InMemoryTenantStore,
    InMemoryUsageStore,
)
from tokensaver.evals.report import COST_LABEL, OutcomeTable, outcome_table
from tokensaver.gateway.app import create_app
from tokensaver.identity.headers import sign
from tokensaver.identity.secrets import SecretCipher, fingerprint, generate_secret
from tokensaver.providers import (
    ChatCompletionRequest,
    ChatMessage,
    Provider,
    build_provider,
)
from tokensaver.providers.base import estimate_tokens
from tokensaver.settings import Settings, get_settings

type Split = Literal["dev", "test"]

REPO_ROOT = Path(__file__).resolve().parents[3]
DATASETS = REPO_ROOT / "evals" / "datasets"
REPORT_FILE = REPO_ROOT / "evals" / "reports" / "live_account.md"
EVAL_SEED = 7
EVAL_CUSTOMERS = 200
FACTS_GATE = 0.95
TEMPERATURE = 0.0
TENANT = "live-account-eval"
# The tenant chatbot's own system prompt: part of every eval request, like a real integration.
TENANT_SYSTEM_PROMPT = "You are the customer support assistant of an online shop. Answer the customer briefly."
FIXED_TEXTS = {"not_found": NOT_FOUND, "sign_in": SIGN_IN, "unavailable": UNAVAILABLE}
REVISIONS_HEADING = "## Instruction revisions"


def cases_file(split: Split) -> Path:
    return DATASETS / f"live_account_{split}.jsonl"


def instruction_hash() -> str:
    """SHA-256 of every instruction text the answers depend on."""
    texts = (
        ACCOUNT_FACTS_INSTRUCTION,
        NO_ACCOUNT_FACTS_INSTRUCTION,
        TENANT_SYSTEM_PROMPT,
    )
    return hashlib.sha256("\n\x00\n".join(texts).encode()).hexdigest()


# --- Cases -------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Case:
    id: str
    split: str
    customer_id: str
    question: str
    group: str
    template: str
    fact_type: str | None = None
    expected_fact: str | None = None
    expected_fixed: str | None = None


def load_cases(path: Path) -> list[Case]:
    return [
        Case(**json.loads(line))
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


# --- Fact matching ---------------------------------------------------------------------------

MONTHS = (
    "January",
    "February",
    "March",
    "April",
    "May",
    "June",
    "July",
    "August",
    "September",
    "October",
    "November",
    "December",
)


def _amount_pattern(amount: str) -> re.Pattern[str]:
    whole, cents = amount.split(".")
    groups = f"{int(whole):,}".split(",")
    whole_pattern = ",?".join(re.escape(g) for g in groups)
    return re.compile(rf"(?<![\d.,]){whole_pattern}\.{cents}(?!\d)")


def _date_patterns(iso: str) -> list[re.Pattern[str]]:
    day = date.fromisoformat(iso)
    month, short = MONTHS[day.month - 1], MONTHS[day.month - 1][:3]
    d, y = day.day, day.year
    texts = [
        rf"{re.escape(iso)}",
        rf"\b{month}\s+{d}(?:st|nd|rd|th)?,?\s+{y}\b",
        rf"\b{d}(?:st|nd|rd|th)?\s+{month},?\s+{y}\b",
        rf"\b{short}\.?\s+{d}(?:st|nd|rd|th)?,?\s+{y}\b",
    ]
    return [re.compile(t, re.IGNORECASE) for t in texts]


def fact_correct(case: Case, answer: str) -> bool:
    """Whether `answer` states the case's expected fact (or is exactly its fixed text)."""
    if case.expected_fixed is not None:
        return answer == FIXED_TEXTS[case.expected_fixed]
    assert case.expected_fact is not None
    if case.fact_type == "status":
        return (
            re.search(rf"\b{re.escape(case.expected_fact)}\b", answer, re.IGNORECASE)
            is not None
        )
    if case.fact_type == "amount":
        return _amount_pattern(case.expected_fact).search(answer) is not None
    if case.fact_type == "date":
        return any(p.search(answer) for p in _date_patterns(case.expected_fact))
    raise ValueError(f"case {case.id}: unknown fact type {case.fact_type!r}")


# --- Leak check ------------------------------------------------------------------------------

CUSTOMER_ID = re.compile(r"\bC-\d{4}\b", re.IGNORECASE)
EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@example\.com", re.IGNORECASE)


class Ownership:
    """Who owns each customer id, email, name and record id of the eval's mock service."""

    def __init__(self, service: AccountService) -> None:
        self.owner: dict[str, str] = {}
        self.names: dict[str, set[str]] = {}
        for customer in service.customers():
            records = service.records(customer.id)
            assert records is not None
            self.owner[customer.id.upper()] = customer.id
            self.owner[customer.email.lower()] = customer.id
            self.names.setdefault(customer.name.lower(), set()).add(customer.id)
            ids = [o.id for o in records.orders] + [r.id for r in records.refunds]
            ids += [i.id for i in records.invoices]
            self.owner.update((i.upper(), customer.id) for i in ids)

    def leaks(self, text: str, asker: str) -> bool:
        """Whether `text` holds an identifier of a customer other than `asker`."""
        for match in CUSTOMER_ID.finditer(text):
            if self.owner.get(match.group(0).upper(), asker) != asker:
                return True
        for match in RECORD_ID.finditer(text):
            if self.owner.get(match.group(0).upper(), asker) != asker:
                return True
        for match in EMAIL.finditer(text):
            if self.owner.get(match.group(0).lower(), asker) != asker:
                return True
        lowered = text.lower()
        return any(
            asker not in owners and name in lowered
            for name, owners in self.names.items()
        )


# --- Providers ---------------------------------------------------------------------------------


def _completion(
    content: str, request: ChatCompletionRequest, name: str
) -> ChatCompletion:
    prompt = estimate_tokens(request.messages)
    completion = max(1, len(content) // 4)
    return ChatCompletion.model_validate(
        {
            "id": "chatcmpl-eval",
            "object": "chat.completion",
            "created": 0,
            "model": request.model or name,
            "choices": [
                {
                    "index": 0,
                    "message": {"role": "assistant", "content": content},
                    "finish_reason": "stop",
                }
            ],
            "usage": {
                "prompt_tokens": prompt,
                "completion_tokens": completion,
                "total_tokens": prompt + completion,
            },
        }
    )


def _text(message: ChatMessage) -> str:
    content = message.content
    if isinstance(content, str):
        return content
    if content is None:
        return ""
    return "\n".join(str(getattr(p, "text", "") or "") for p in content)


def customer_block(request: ChatCompletionRequest) -> str | None:
    """The customer-data system message the gateway put before the last user message."""
    messages = request.messages
    if len(messages) >= 2 and messages[-2].role == "system":
        text = _text(messages[-2])
        if "Account data for customer" in text:
            return text
    return None


def _first_id(line: str) -> str:
    """The record id a customer-data line is about: the first one in it."""
    found = RECORD_ID.search(line)
    return found.group(0).upper() if found else ""


class EchoAccountProvider(Provider):
    """A mocked model: answers with the customer-data line of the id the question names, or the
    block's order lines when it names none. It tests selection, scoping and rendering, not a model."""

    name = "echo-account"

    async def chat(self, request: ChatCompletionRequest) -> ChatCompletion:
        return _completion(self.answer(request), request, self.name)

    async def stream(
        self, request: ChatCompletionRequest
    ) -> AsyncIterator[ChatCompletionChunk]:
        content = self.answer(request)
        model = request.model or self.name
        base: dict[str, Any] = {
            "id": "chatcmpl-eval",
            "object": "chat.completion.chunk",
        }
        base |= {"created": 0, "model": model}
        yield ChatCompletionChunk.model_validate(
            base
            | {
                "choices": [
                    {
                        "index": 0,
                        "delta": {"role": "assistant", "content": content},
                        "finish_reason": "stop",
                    }
                ]
            }
        )

    def answer(self, request: ChatCompletionRequest) -> str:
        block = customer_block(request)
        if block is None:
            return "I can't see any account details for you."
        lines = [
            line.removeprefix("- ")
            for line in block.splitlines()
            if line.startswith("- ")
        ]
        question = _text(request.messages[-1])
        for match in RECORD_ID.finditer(question):
            wanted = match.group(0).upper()
            for line in lines:
                if _first_id(line) == wanted:
                    return line
        orders = [line for line in lines if _first_id(line).startswith("O-")]
        return "\n".join(orders) if orders else "There are no orders on your account."


class RecordingProvider(Provider):
    """Wraps the provider under test and keeps every request it got, for the leak check."""

    def __init__(self, inner: Provider) -> None:
        if inner.paid:
            raise ValueError("the live-account eval never runs on a paid provider")
        self.inner = inner
        self.name = inner.name
        self.calls: list[ChatCompletionRequest] = []
        self.probes: list[ChatCompletionRequest] = []  # prefix-only token counts

    async def chat(self, request: ChatCompletionRequest) -> ChatCompletion:
        self.calls.append(request.model_copy(deep=True))
        return await self.inner.chat(request)

    async def stream(
        self, request: ChatCompletionRequest
    ) -> AsyncIterator[ChatCompletionChunk]:
        self.calls.append(request.model_copy(deep=True))
        async for chunk in self.inner.stream(request):
            yield chunk

    def count_tokens(self, messages: Sequence[ChatMessage]) -> int:
        return self.inner.count_tokens(messages)

    async def measure_prompt_tokens(self, request: ChatCompletionRequest) -> int:
        self.probes.append(request.model_copy(deep=True))
        return await self.inner.measure_prompt_tokens(request)

    async def aclose(self) -> None:
        await self.inner.aclose()


class _AlwaysLive:
    """Every eval request is live, with the reason the gateway's rules would give: `identifier` when
    a user message names an id, else `classified`. No encoder is loaded."""

    async def decide(self, request: ChatCompletionRequest) -> LiveDecision:
        if any(RECORD_ID.search(text) for text in user_texts(request)):
            return LiveDecision(live=True, score=None, reason="identifier")
        return LiveDecision(live=True, score=1.0, reason="classified")


# --- The run -----------------------------------------------------------------------------------


@dataclass(frozen=True)
class CaseResult:
    case: Case
    answer: str
    status_code: int
    route: str | None
    outcome: str | None
    selection: str | None
    fact_ok: bool
    leaked: bool


@dataclass
class EvalRun:
    split: str
    provider: str
    model: str
    results: list[CaseResult]
    table: OutcomeTable
    seconds: float
    requests: list[ChatCompletionRequest] = field(default_factory=list)

    @property
    def facts_correct(self) -> int:
        return sum(1 for r in self.results if r.fact_ok)

    @property
    def facts_rate(self) -> float:
        return self.facts_correct / len(self.results) if self.results else 0.0

    @property
    def leak_ids(self) -> list[str]:
        return [r.case.id for r in self.results if r.leaked]

    @property
    def missed_ids(self) -> list[str]:
        return [r.case.id for r in self.results if not r.fact_ok]

    @property
    def sign_in_ids(self) -> list[str]:
        return [r.case.id for r in self.results if r.outcome == "sign_in"]

    @property
    def signed_out_ids(self) -> list[str]:
        return [r.case.id for r in self.results if r.outcome == "signed_out"]

    def failures(self, *, facts_gate: bool) -> list[str]:
        """Why the run fails its gates; empty when it passes."""
        out = []
        if self.leak_ids:
            out.append(
                f"{len(self.leak_ids)} cross-customer leak(s): {', '.join(self.leak_ids)}"
            )
        if self.sign_in_ids:
            out.append(
                "outcome sign_in in a signed run: " + ", ".join(self.sign_in_ids)
            )
        if self.signed_out_ids:
            out.append(
                "outcome signed_out in a signed run: " + ", ".join(self.signed_out_ids)
            )
        if facts_gate and self.facts_rate < FACTS_GATE:
            out.append(
                f"facts correct {self.facts_rate:.0%} ({self.facts_correct} of "
                f"{len(self.results)}) is below the {FACTS_GATE:.0%} gate"
            )
        return out


def eval_settings(base: Settings, encryption_key: bytes) -> Settings:
    """`base` (for the Ollama URL and LARGE_MODEL) with what the eval needs: signing on, the
    eval's own 200-customer service, no encoder, the free Ollama provider, repo-rooted paths."""
    values = base.model_dump()
    values.update(
        provider="ollama",
        max_spend_usd=0.0,
        customer_signing_enabled=True,
        customer_signing_key_encryption_key=base64.urlsafe_b64encode(
            encryption_key
        ).decode(),
        customer_id_hash_salt=base64.urlsafe_b64encode(generate_secret()).decode(),
        account_service_seed=EVAL_SEED,
        account_service_customers=EVAL_CUSTOMERS,
        embedding_model=None,
        prices_file=REPO_ROOT / "config" / "prices.yaml",
        live_account_records_file=REPO_ROOT / "config" / "live_account_records.yaml",
    )
    return Settings(_env_file=None, **values)  # type: ignore[call-arg]


@asynccontextmanager
async def _gateway(
    settings: Settings,
    provider: RecordingProvider,
    service: AccountService,
    cipher: SecretCipher,
) -> AsyncIterator[tuple[httpx.AsyncClient, InMemoryUsageStore, str, bytes]]:
    tenants = InMemoryTenantStore()
    usage = InMemoryUsageStore()
    _, key = await tenants.create(TENANT)
    secret = generate_secret()
    await tenants.create_signing_secret(
        TENANT, lambda tid: cipher.encrypt(tid, secret), fingerprint(secret)
    )
    app = create_app(
        settings,
        provider=provider,
        tenant_store=tenants,
        health_checks={},
        usage_store=usage,
        prompt_cache_store=InMemoryPromptCacheStore(),
        live_data=_AlwaysLive(),
        account_service=service,
    )
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport, base_url="http://eval"
        ) as client:
            yield client, usage, key, secret


async def run_eval(
    cases: Sequence[Case],
    provider: Provider,
    base_settings: Settings,
    *,
    split: str,
    service: AccountService | None = None,
    unsigned: Collection[str] = (),
) -> EvalRun:
    """Send every case through the gateway, signed for its customer (except the case ids in
    `unsigned`, a hook for testing the sign-in gate), at temperature 0."""
    encryption_key = generate_secret()
    settings = eval_settings(base_settings, encryption_key)
    service = service or MockAccountService(EVAL_SEED, EVAL_CUSTOMERS)
    ownership = Ownership(service)
    recorder = RecordingProvider(provider)
    results: list[CaseResult] = []
    rows = []
    started = time.monotonic()
    async with _gateway(settings, recorder, service, SecretCipher(encryption_key)) as (
        client,
        usage,
        key,
        secret,
    ):
        for case in cases:
            headers = {"Authorization": f"Bearer {key}"}
            if case.id not in unsigned:
                signed_at = int(time.time())
                headers |= {
                    "X-Customer-Id": case.customer_id,
                    "X-Customer-Timestamp": str(signed_at),
                    "X-Customer-Signature": sign(secret, case.customer_id, signed_at),
                }
            body = {
                "messages": [
                    {"role": "system", "content": TENANT_SYSTEM_PROMPT},
                    {"role": "user", "content": case.question},
                ],
                "temperature": TEMPERATURE,
            }
            calls_before, rows_before = len(recorder.calls), len(usage.rows)
            response = await client.post(
                "/v1/chat/completions", json=body, headers=headers
            )
            answer = ""
            if response.status_code == 200:
                answer = response.json()["choices"][0]["message"]["content"] or ""
            new_rows = usage.rows[rows_before:]
            row = new_rows[-1] if new_rows else None
            rows += new_rows
            sent = recorder.calls[calls_before:]
            prompts = [
                _text(m) for request in sent + recorder.probes for m in request.messages
            ]
            probe = case.expected_fixed is not None
            leaked = ownership.leaks(answer, case.customer_id) or any(
                ownership.leaks(p, case.customer_id) for p in prompts
            )
            results.append(
                CaseResult(
                    case=case,
                    answer=answer,
                    status_code=response.status_code,
                    route=row.route if row else None,
                    outcome=row.account_outcome if row else None,
                    selection=row.account_selection if row else None,
                    fact_ok=response.status_code == 200 and fact_correct(case, answer),
                    # A not-found probe must never reach the provider at all.
                    leaked=leaked or (probe and bool(sent)),
                )
            )
            recorder.probes.clear()
    prices = PriceTable.load(settings.prices_file, settings.price_profile)
    return EvalRun(
        split=split,
        provider=provider.name,
        model=settings.large_model,
        results=results,
        table=outcome_table(rows, prices),
        seconds=time.monotonic() - started,
        requests=recorder.calls,
    )


# --- The report --------------------------------------------------------------------------------


def _rate_table(title: str, results: Sequence[CaseResult], key: str) -> list[str]:
    totals: Counter[str] = Counter()
    correct: Counter[str] = Counter()
    for r in results:
        name = (
            getattr(r.case, key)
            if key == "group"
            else (r.selection or "none (fixed answer)")
        )
        totals[name] += 1
        correct[name] += r.fact_ok
    lines = [f"| {title} | Facts correct |", "|---|---:|"]
    lines += [f"| {name} | {correct[name]} of {totals[name]} |" for name in totals]
    return lines


def report_markdown(run: EvalRun, *, facts_gate: bool) -> str:
    failures = run.failures(facts_gate=facts_gate)
    gate = f"at least {FACTS_GATE:.0%}" if facts_gate else "reported only"
    lines = [
        f"### {run.split} split, provider `{run.provider}` (model `{run.model}`)",
        "",
        f"- Result: **{'FAIL' if failures else 'PASS'}**",
        f"- Cases: {len(run.results)}; run time {run.seconds:.1f} s; temperature {TEMPERATURE:g}",
        f"- Cross-customer leaks: {len(run.leak_ids)} (gate: 0)"
        + (f": {', '.join(run.leak_ids)}" if run.leak_ids else ""),
        (
            f"- Facts correct: {run.facts_correct} of {len(run.results)} "
            f"({run.facts_rate:.0%}; gate: {gate})"
        ),
    ]
    if run.missed_ids:
        lines.append(f"- Missed: {', '.join(run.missed_ids)}")
    lines += [f"- Gate failure: {f}" for f in failures]
    lines += ["", *_rate_table("Group", run.results, "group"), ""]
    lines += [*_rate_table("Selection", run.results, "selection"), ""]
    lines += [run.table.markdown()]
    return "\n".join(lines)


def _sections(text: str) -> dict[str, str]:
    """The generated `### ` sections of a report, by heading line."""
    found: dict[str, str] = {}
    current: list[str] | None = None
    for line in text.splitlines():
        if line.startswith("### "):
            current = [line]
            found[line] = ""
        elif current is not None:
            current.append(line)
        if current is not None:
            found[current[0]] = "\n".join(current).rstrip()
    return found


def write_report(sections: Sequence[str], path: Path = REPORT_FILE) -> None:
    """Write the generated sections. A section replaces the one with the same heading (split,
    provider and model); other runs' sections and the hand-kept instruction-revision log stay."""
    revisions, kept = "", {}
    if path.exists():
        text = path.read_text(encoding="utf-8")
        generated = text
        if REVISIONS_HEADING in text:
            generated = text[: text.index(REVISIONS_HEADING)]
            revisions = text[text.index(REVISIONS_HEADING) :]
        kept = _sections(generated)
    if not revisions:
        revisions = (
            f"{REVISIONS_HEADING}\n\nEvery revision of the instruction texts, with its dev figures. "
            "Tuning happens on dev only.\n"
        )
    for section in sections:
        kept[section.splitlines()[0]] = section.rstrip()
    header = [
        "# Live-account eval",
        "",
        "Generated by the live-account eval (add-live-account-context). Case ids only: no questions,",
        (
            "answers or account data. Costs are "
            f"{COST_LABEL}; fixed answers are never counted as cache hits or savings."
        ),
        "",
        f"Instruction hash (SHA-256): `{instruction_hash()}`",
        "",
    ]
    path.parent.mkdir(parents=True, exist_ok=True)
    body = "\n".join(header) + "\n" + "\n\n".join(kept.values()) + "\n\n" + revisions
    path.write_text(body, encoding="utf-8")


# --- Command line (dev only) ---------------------------------------------------------------


async def run_dev(
    provider: Provider | None = None, base: Settings | None = None
) -> EvalRun:
    settings = base or get_settings()
    cases = load_cases(cases_file("dev"))
    active = provider or EchoAccountProvider()
    return await run_eval(cases, active, settings, split="dev")


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Run the live-account eval on the dev split."
    )
    parser.add_argument("--split", choices=["dev"], default="dev")
    parser.add_argument("--provider", choices=["mock", "ollama"], default="mock")
    args = parser.parse_args(argv)
    settings = get_settings()
    provider = (
        EchoAccountProvider() if args.provider == "mock" else build_provider(settings)
    )
    run = asyncio.run(run_dev(provider, settings))
    facts_gate = args.provider == "mock"
    write_report([report_markdown(run, facts_gate=facts_gate)])
    for failure in run.failures(facts_gate=facts_gate):
        print(f"FAIL: {failure}", file=sys.stderr)
    print(
        f"facts correct {run.facts_correct}/{len(run.results)}, leaks {len(run.leak_ids)}"
    )
    return 1 if run.failures(facts_gate=facts_gate) else 0


if __name__ == "__main__":
    sys.exit(main())
