"""Unit tests of the live-answer decision table (add-live-account-context, design decision 3)."""

import time

import pytest

from tests.test_live_account_selection import KEYWORDS
from tokensaver.accounts import MockAccountService
from tokensaver.accounts.context import (
    ACCOUNT_FACTS_INSTRUCTION,
    NO_ACCOUNT_FACTS_INSTRUCTION,
    NOT_FOUND,
    SIGN_IN,
    UNAVAILABLE,
    AccountContext,
    AccountMetrics,
    FixedAnswer,
    no_records_text,
    plan_live_answer,
)
from tokensaver.accounts.models import Customer, CustomerRecords, Order
from tokensaver.accounts.selection import Selection
from tokensaver.classifier.live_data import DecisionReason, LiveDecision
from tokensaver.identity.headers import CustomerIdentity
from tokensaver.providers import ChatCompletionRequest

SERVICE = MockAccountService(7)
ME = CustomerIdentity("C-0001", "h" * 64)


class StubService:
    """Records every call; `records` may raise or stall."""

    def __init__(self, fail: Exception | None = None, delay_s: float = 0.0) -> None:
        self.calls: list[tuple[str, str]] = []
        self.fail = fail
        self.delay_s = delay_s

    def customers(self) -> tuple[Customer, ...]:
        return SERVICE.customers()

    def customer(self, customer_id: str) -> Customer | None:
        self.calls.append(("customer", customer_id))
        return SERVICE.customer(customer_id)

    def order(self, order_id: str) -> Order | None:
        self.calls.append(("order", order_id))
        return SERVICE.order(order_id)

    def records(self, customer_id: str) -> CustomerRecords | None:
        self.calls.append(("records", customer_id))
        time.sleep(self.delay_s)
        if self.fail is not None:
            raise self.fail
        return SERVICE.records(customer_id)


def ask(text: str) -> ChatCompletionRequest:
    return ChatCompletionRequest.model_validate(
        {"messages": [{"role": "user", "content": text}]}
    )


def live(reason: DecisionReason = "classified") -> LiveDecision:
    return LiveDecision(live=True, score=None, reason=reason)


async def plan(
    text: str,
    identity: CustomerIdentity | None = ME,
    decision: LiveDecision | None = None,
    service: StubService | None = None,
    metrics: AccountMetrics | None = None,
    timeout_s: float = 1.0,
) -> FixedAnswer | AccountContext | None:
    return await plan_live_answer(
        decision or live(),
        identity,
        ask(text),
        service or StubService(),
        KEYWORDS,
        metrics or AccountMetrics(),
        timeout_s,
    )


async def test_static_requests_get_no_plan() -> None:
    service = StubService()
    static = LiveDecision(live=False, score=0.1, reason="classified")
    assert await plan("where is my order", decision=static, service=service) is None
    assert service.calls == []


async def test_an_identifier_decision_without_a_customer_gets_sign_in() -> None:
    metrics, service = AccountMetrics(), StubService()
    answer = await plan(
        "where is my order O-000012",
        None,
        live("identifier"),
        service=service,
        metrics=metrics,
    )
    assert answer == FixedAnswer(SIGN_IN, "sign_in")
    assert service.calls == []
    assert metrics.account_fixed_answers_total["sign_in"] == 1


@pytest.mark.parametrize(
    "reason", ["classified", "model_missing", "timeout", "non_english"]
)
async def test_other_live_decisions_without_a_customer_state_no_facts(
    reason: DecisionReason,
) -> None:
    answer = await plan("where is my order", None, live(reason))
    assert answer == AccountContext(NO_ACCOUNT_FACTS_INSTRUCTION, "signed_out")


async def test_a_signed_question_gets_its_records() -> None:
    service = StubService()
    answer = await plan("where is my order", service=service)

    assert isinstance(answer, AccountContext)
    assert answer.outcome == "answered"
    assert answer.block.startswith(ACCOUNT_FACTS_INSTRUCTION)
    assert answer.sections == "orders" and answer.selection == "keywords"
    assert service.calls == [("records", "C-0001")]


async def test_an_id_not_on_the_account_is_not_found() -> None:
    other = SERVICE.records("C-0002")
    assert other is not None
    service = StubService()

    foreign = await plan(f"where is {other.orders[0].id}", service=service)
    unknown = await plan("where is O-999999", service=service)

    assert foreign == unknown == FixedAnswer(NOT_FOUND, "not_found")
    assert [c[0] for c in service.calls] == ["records", "records"]


async def test_a_failing_service_is_unavailable() -> None:
    metrics = AccountMetrics()
    answer = await plan(
        "where is my order", service=StubService(ConnectionError("x")), metrics=metrics
    )
    assert answer == FixedAnswer(UNAVAILABLE, "unavailable", "account_unavailable")
    assert metrics.account_lookup_errors_total == {"error": 1}


async def test_a_slow_service_times_out() -> None:
    metrics = AccountMetrics()
    started = time.monotonic()
    answer = await plan(
        "where is my order",
        service=StubService(delay_s=1.0),
        metrics=metrics,
        timeout_s=0.1,
    )
    assert time.monotonic() - started < 0.5
    assert isinstance(answer, FixedAnswer) and answer.outcome == "unavailable"
    assert metrics.account_lookup_errors_total == {"timeout": 1}


async def test_an_unknown_signed_customer_has_no_records() -> None:
    answer = await plan("where is my refund", CustomerIdentity("C-9999", "h" * 64))
    assert answer == FixedAnswer(
        "I don't see any refunds on your account.",
        "no_records",
        sections="orders,refunds",
        selection="keywords",
    )
    assert await plan("where is O-000001", CustomerIdentity("C-9999", "h" * 64)) == (
        FixedAnswer(NOT_FOUND, "not_found")
    )


@pytest.mark.parametrize(
    ("question", "text", "sections", "selection"),
    [
        (
            "where is my refund",
            "I don't see any refunds on your account.",
            "orders,refunds",
            "keywords",
        ),
        (
            "any refunds or invoices?",
            "I don't see any refunds or invoices on your account.",
            "orders,refunds,invoices",
            "keywords",
        ),
        ("any news?", "I don't see any orders on your account.", "orders", "fallback"),
    ],
)
async def test_empty_asked_kinds_get_the_no_records_answer(
    question: str, text: str, sections: str, selection: Selection
) -> None:
    metrics, service = AccountMetrics(), StubService()
    answer = await plan(
        question,
        CustomerIdentity("C-9999", "h" * 64),  # validly signed, no records
        service=service,
        metrics=metrics,
    )
    assert answer == FixedAnswer(
        text, "no_records", sections=sections, selection=selection
    )
    assert metrics.account_fixed_answers_total["no_records"] == 1


async def test_some_asked_kinds_with_records_reach_the_provider() -> None:
    # C-0001 (seed 7) has invoices but no refunds.
    answer = await plan(
        "any refunds or invoices?", CustomerIdentity("C-0001", "h" * 64)
    )
    assert isinstance(answer, AccountContext)
    assert "Refunds: none" in answer.block and "Invoice INV-" in answer.block


def test_no_records_names_the_kinds_in_order() -> None:
    assert no_records_text(["invoices"]) == "I don't see any invoices on your account."
    assert (
        no_records_text(["invoices", "orders", "refunds"])
        == "I don't see any orders, refunds or invoices on your account."
    )
