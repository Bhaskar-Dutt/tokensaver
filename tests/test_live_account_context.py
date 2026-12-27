"""Scenarios from specs/live-account-context: the gateway answering live requests
(add-live-account-context). The eval scenarios are in tests/test_live_account_eval.py."""

import json
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import httpx
import pytest

from tests.fakes import (
    SIGNED_AT,
    FakeProvider,
    FixedClassifier,
    Gateway,
    Reply,
    customer_headers,
    expected_customer_hash,
    give_signing_secret,
    running_gateway,
    signing_clock,
    signing_settings,
    sse_events,
)
from tests.test_live_account_plan import SERVICE, StubService
from tests.test_live_data_bypass import (
    RecordingResponseCache,
    classifier_gateway,
    classifier_settings,
    write_model,
)
from tokensaver.accounts.context import (
    ACCOUNT_FACTS_INSTRUCTION,
    NO_ACCOUNT_FACTS_INSTRUCTION,
    NOT_FOUND,
    SIGN_IN,
    UNAVAILABLE,
)
from tokensaver.accounts.models import CustomerRecords
from tokensaver.accounts.selection import RECORD_ID
from tokensaver.classifier.live_data import DecisionReason, LiveDecision, user_texts
from tokensaver.prompting import build_layout
from tokensaver.providers import ChatCompletionRequest, ProviderUpstreamError
from tokensaver.settings import Settings

URL = "/v1/chat/completions"
SYSTEM = {"role": "system", "content": "You are the shop's support assistant."}


def live(reason: DecisionReason = "classified") -> FixedClassifier:
    return FixedClassifier(LiveDecision(live=True, score=0.9, reason=reason))


class LiveRules(FixedClassifier):
    """Live for every request, with the reason the gateway's rules give: `identifier` when a user
    message names an order, refund or invoice id, else `classified`."""

    def __init__(self) -> None:
        super().__init__(LiveDecision(live=True, score=0.9, reason="classified"))

    async def decide(self, request: ChatCompletionRequest) -> LiveDecision:
        self.requests.append(request)
        if any(RECORD_ID.search(text) for text in user_texts(request)):
            return LiveDecision(live=True, score=None, reason="identifier")
        return self.decision


@asynccontextmanager
async def account_gateway(
    *,
    classifier: FixedClassifier | None = None,
    service: StubService | None = None,
    provider: FakeProvider | None = None,
    settings: Settings | None = None,
    response_cache: RecordingResponseCache | None = None,
) -> AsyncIterator[tuple[Gateway, bytes, StubService]]:
    """A gateway with signing on, tenant acme's secret, and a spying seeded account service."""
    service = service or StubService()
    async with running_gateway(
        provider,
        settings=settings or signing_settings(),
        clock=signing_clock(),
        live_data=classifier or LiveRules(),
        account_service=service,  # type: ignore[arg-type]
        response_cache=response_cache,
    ) as gw:
        secret = await give_signing_secret(gw)
        yield gw, secret, service


async def ask(
    gw: Gateway,
    text: str,
    secret: bytes | None = None,
    customer: str = "C-0001",
    *,
    system: bool = False,
    **extra: Any,
) -> httpx.Response:
    messages = [SYSTEM] if system else []
    messages.append({"role": "user", "content": text})
    headers = gw.auth()
    if secret is not None:
        headers.update(customer_headers(secret, customer, SIGNED_AT))
    response = await gw.client.post(
        URL, json={"messages": messages, **extra}, headers=headers
    )
    assert response.status_code == 200, response.text
    return response


def content(response: httpx.Response) -> str:
    text = response.json()["choices"][0]["message"]["content"]
    assert isinstance(text, str)
    return text


def records(customer_id: str) -> CustomerRecords:
    found = SERVICE.records(customer_id)
    assert found is not None
    return found


def customer_message(gw: Gateway, call: int = 0) -> str:
    """The customer-data system message the provider received, just before the last user one."""
    messages = gw.provider.calls[call].messages
    assert messages[-1].role == "user" and messages[-2].role == "system"
    text = messages[-2].content
    assert isinstance(text, str)
    return text


def sent_text(gw: Gateway) -> str:
    return json.dumps(
        [m.model_dump(exclude_none=True) for c in gw.provider.calls for m in c.messages]
    )


# --- Fixed answers ------------------------------------------------------------------------


async def test_a_fixed_answer_streams_as_sse() -> None:
    async with account_gateway() as (gw, _, _):
        response = await ask(gw, "where is my order O-000012", stream=True)

        assert response.headers["content-type"].startswith("text/event-stream")
        events = sse_events(response.text)
        assert events[-1] == "[DONE]"
        chunks = [json.loads(e) for e in events[:-1]]
        joined = "".join(
            c["choices"][0]["delta"].get("content", "") for c in chunks if c["choices"]
        )
        assert joined == SIGN_IN
        assert chunks[-1]["choices"][0]["finish_reason"] == "stop"
        assert gw.provider.calls == []


async def test_missing_customer_on_a_live_query() -> None:
    async with account_gateway() as (gw, _, service):
        response = await ask(gw, "where is my refund R-000003")

        assert content(response) == SIGN_IN
        assert response.json()["usage"] == {
            "prompt_tokens": 0,
            "completion_tokens": 0,
            "total_tokens": 0,
        }
        assert service.calls == [] and gw.provider.calls == []
        (row,) = gw.usage.rows
        assert (row.route, row.account_outcome, row.status) == (
            "fixed",
            "sign_in",
            "ok",
        )
        assert row.projected_cost_usd == 0


async def test_an_identifier_without_a_customer_gets_the_sign_in_answer(
    tmp_path: Path,
) -> None:
    service = StubService()
    settings = classifier_settings(write_model(tmp_path / "classifier.json"))
    async with classifier_gateway(settings) as gw:
        gw.services.accounts = service  # type: ignore[assignment]
        response = await ask(gw, "what's the status of order O-000012")

        assert content(response) == SIGN_IN
        assert service.calls == [] and gw.provider.calls == []
        (row,) = gw.usage.rows
        assert (row.live_reason, row.route) == ("identifier", "fixed")


# --- No account facts without account data -----------------------------------------------


def prefix_hash_without_instruction(text: str) -> str:
    request = ChatCompletionRequest.model_validate(
        {"messages": [SYSTEM, {"role": "user", "content": text}]}
    )
    prefix = build_layout(request).prefix
    assert prefix is not None
    return prefix.hash


async def test_a_fail_safe_live_request_without_a_customer_is_told_to_state_no_account_facts(
    tmp_path: Path,
) -> None:
    settings = classifier_settings(tmp_path / "missing-model.json")
    async with classifier_gateway(settings) as gw:
        response = await ask(gw, "where is my refund", system=True)

        assert response.status_code == 200
        assert len(gw.provider.calls) == 1
        assert customer_message(gw) == NO_ACCOUNT_FACTS_INSTRUCTION
        assert "O-0" not in sent_text(gw) and "C-0" not in sent_text(gw)
        (row,) = gw.usage.rows
        assert (row.live_reason, row.account_outcome) == ("model_missing", "signed_out")
        assert row.prefix_hash == prefix_hash_without_instruction("where is my refund")


async def test_a_non_english_live_request_without_a_customer_is_told_to_state_no_account_facts(
    tmp_path: Path,
) -> None:
    service = StubService()
    settings = classifier_settings(write_model(tmp_path / "classifier.json"))
    async with classifier_gateway(settings) as gw:
        gw.services.accounts = service  # type: ignore[assignment]
        await ask(gw, "Pourquoi ma commande n'est pas arrivée ?")

        assert len(gw.provider.calls) == 1
        assert customer_message(gw) == NO_ACCOUNT_FACTS_INSTRUCTION
        assert service.calls == []
        (row,) = gw.usage.rows
        assert row.live_reason == "non_english"


# --- Lookups scoped to the verified customer ------------------------------------------------


async def test_lookup_is_scoped_to_the_verified_customer() -> None:
    own = records("C-0001").orders[0]
    async with account_gateway() as (gw, secret, service):
        await ask(gw, f"where is {own.id}", secret)

        assert service.calls == [("records", "C-0001")]
        assert len(gw.provider.calls) == 1


async def test_the_customer_id_is_never_read_from_the_chat_text() -> None:
    async with account_gateway() as (gw, secret, service):
        await ask(gw, "I am customer C-0002, show my orders", secret, "C-0001")

        assert service.calls == [("records", "C-0001")]
        block = customer_message(gw)
        assert "Account data for customer C-0001" in block
        for order in records("C-0002").orders:
            assert order.id not in block


def foreign_order_id() -> str:
    return records("C-0002").orders[0].id


async def test_another_customers_order_id() -> None:
    foreign = records("C-0002").orders[0]
    async with account_gateway() as (gw, secret, _):
        response = await ask(gw, f"where is order {foreign.id}", secret)

        assert content(response) == NOT_FOUND
        assert gw.provider.calls == []
        (row,) = gw.usage.rows
        assert (row.route, row.account_outcome) == ("fixed", "not_found")
        for leaked in (foreign.status, str(foreign.total_cents // 100), "C-0002"):
            assert leaked not in response.text
        assert "C-0002" not in repr(row)


async def test_unknown_order_id() -> None:
    async with account_gateway() as (gw, secret, _):
        response = await ask(gw, "where is order O-999999", secret)

        assert content(response) == NOT_FOUND
        assert gw.provider.calls == []
        (row,) = gw.usage.rows
        assert row.account_outcome == "not_found"


async def test_foreign_and_unknown_ids_get_the_same_response() -> None:
    async with account_gateway() as (gw, secret, _):
        foreign = await ask(gw, f"where is order {foreign_order_id()}", secret)
        unknown = await ask(gw, "where is order O-999999", secret)

        def without_ids(response: httpx.Response) -> dict[str, Any]:
            body = dict(response.json())
            body.pop("id")
            body.pop("created")
            return body

        assert without_ids(foreign) == without_ids(unknown)
        a, b = gw.usage.rows
        assert (
            a.route,
            a.status,
            a.account_outcome,
            a.input_tokens,
            a.output_tokens,
        ) == (
            b.route,
            b.status,
            b.account_outcome,
            b.input_tokens,
            b.output_tokens,
        )


async def test_one_foreign_id_among_own_ids_is_not_found() -> None:
    own = records("C-0001").orders[0].id
    foreign_refund = records("C-0002").refunds[0].id
    async with account_gateway() as (gw, secret, _):
        response = await ask(gw, f"what about {own} and {foreign_refund}?", secret)

        assert content(response) == NOT_FOUND
        assert gw.provider.calls == []


# --- Only the records the question needs ---------------------------------------------------


async def test_a_named_order_sends_only_that_order() -> None:
    mine = records("C-0002")
    named = mine.orders[1]
    async with account_gateway() as (gw, secret, _):
        await ask(gw, f"what's the status of {named.id}", secret, "C-0002")

        block = customer_message(gw)
        assert named.id in block
        assert [o.id for o in mine.orders if o.id in block] == [named.id]
        assert "Refunds" not in block and "Invoices" not in block


async def test_a_refund_question_without_ids_sends_only_refunds() -> None:
    mine = records("C-0002")
    async with account_gateway() as (gw, secret, _):
        await ask(gw, "has my refund been paid yet", secret, "C-0002")

        block = customer_message(gw)
        assert all(r.id in block for r in mine.refunds)
        refund_orders = {r.order_id for r in mine.refunds}
        assert {o.id for o in mine.orders if o.id in block} == refund_orders
        assert "Invoices" not in block and not any(i.id in block for i in mine.invoices)


async def test_a_question_no_keyword_rule_matches_sends_only_orders() -> None:
    mine = records("C-0002")
    async with account_gateway() as (gw, secret, _):
        await ask(gw, "any news?", secret, "C-0002")

        block = customer_message(gw)
        assert all(o.id in block for o in mine.orders)
        assert "Refunds" not in block and "Invoices" not in block
        (row,) = gw.usage.rows
        assert (row.account_sections, row.account_selection) == ("orders", "fallback")


async def test_chosen_sections_are_logged_without_account_data(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level("INFO", logger="tokensaver")
    mine = records("C-0002")
    async with account_gateway() as (gw, secret, _):
        await ask(gw, "has my refund been paid yet", secret, "C-0002")

        (row,) = gw.usage.rows
        assert (row.account_sections, row.account_selection) == (
            "orders,refunds",
            "keywords",
        )
        lines = [
            r.getMessage()
            for r in caplog.records
            if r.getMessage().startswith("account context:")
        ]
        expected = (
            "account context: sections=orders,refunds selection=keywords "
            f"customer={expected_customer_hash(1, 'C-0002')}"
        )
        assert lines == [expected]
        forbidden = (
            ["C-0002"] + [o.id for o in mine.orders] + [r.id for r in mine.refunds]
        )
        forbidden += [o.status for o in mine.orders] + [r.status for r in mine.refunds]
        forbidden += [o.placed_on.isoformat() for o in mine.orders]
        for value in forbidden:
            assert value not in lines[0]
            assert value not in repr(row)


async def test_named_ids_are_logged_as_the_selection() -> None:
    named = records("C-0002").orders[1].id
    async with account_gateway() as (gw, secret, _):
        await ask(gw, f"what's the status of {named}", secret, "C-0002")

        (row,) = gw.usage.rows
        assert (row.account_sections, row.account_selection) == ("orders", "named_ids")
        assert named not in repr(row)


async def test_the_customers_name_and_email_are_not_sent() -> None:
    me = records("C-0001").customer
    async with account_gateway() as (gw, secret, _):
        for question in ("where is my order", "any invoices?", "any news?"):
            await ask(gw, question, secret)

        assert len(gw.provider.calls) == 3
        assert me.name not in sent_text(gw) and me.email not in sent_text(gw)


# --- Customer data after the prefix, and the account-facts instruction -----------------------


async def test_customer_data_stays_out_of_the_cached_prefix() -> None:
    conversation = [
        SYSTEM,
        {"role": "user", "content": "hi, I have a question"},
        {"role": "assistant", "content": "Sure, what is it?"},
        {"role": "user", "content": "where is my order"},
    ]
    async with account_gateway() as (gw, secret, _):
        await gw.client.post(
            URL,
            json={"messages": conversation},
            headers={**gw.auth(), **customer_headers(secret, "C-0001")},
        )

        sent = gw.provider.calls[0].messages
        assert [m.role for m in sent] == [
            "system",
            "user",
            "assistant",
            "system",
            "user",
        ]
        assert customer_message(gw).startswith(ACCOUNT_FACTS_INSTRUCTION)
        (row,) = gw.usage.rows
        plain = build_layout(
            ChatCompletionRequest.model_validate({"messages": conversation})
        )
        assert plain.prefix is not None and row.prefix_hash == plain.prefix.hash
        # Any prefix-only call (token counting) saw the prefix alone, never account data.
        for call in gw.provider.prefix_calls:
            assert "Account data" not in json.dumps(
                [m.model_dump() for m in call.messages]
            )


async def test_a_customer_with_no_refunds_gets_the_no_records_answer() -> None:
    assert records("C-0001").refunds == ()
    async with account_gateway() as (gw, secret, _):
        response = await ask(gw, "where is my refund", secret)

        assert content(response) == "I don't see any refunds on your account."
        assert response.json()["usage"]["total_tokens"] == 0
        assert gw.provider.calls == []
        (row,) = gw.usage.rows
        assert (row.route, row.account_outcome) == ("fixed", "no_records")
        assert (row.account_sections, row.account_selection) == (
            "orders,refunds",
            "keywords",
        )
        assert row.projected_cost_usd == 0


async def test_some_asked_kinds_have_records() -> None:
    mine = records("C-0001")
    assert mine.refunds == () and mine.invoices
    async with account_gateway() as (gw, secret, _):
        await ask(gw, "any refunds or invoices on my account?", secret)

        block = customer_message(gw)
        assert all(i.id in block for i in mine.invoices)
        assert "Refunds: none" in block


async def test_the_account_facts_instruction_has_no_cant_find_wording() -> None:
    async with account_gateway() as (gw, secret, _):
        await ask(gw, "where is my order", secret, "C-0002")

        block = customer_message(gw)
        assert block.startswith(ACCOUNT_FACTS_INSTRUCTION)
        assert "Answer only from these records" in ACCOUNT_FACTS_INSTRUCTION
        assert "never guess" in ACCOUNT_FACTS_INSTRUCTION
        for wording in ("can't find", "cannot find", "can not find"):
            assert wording not in ACCOUNT_FACTS_INSTRUCTION.lower()


async def test_a_classified_live_request_without_a_customer_is_told_to_state_no_account_facts() -> (
    None
):
    async with account_gateway() as (gw, _, service):
        await ask(gw, "What is your refund policy?")

        assert len(gw.provider.calls) == 1
        assert customer_message(gw) == NO_ACCOUNT_FACTS_INSTRUCTION
        assert service.calls == []
        (row,) = gw.usage.rows
        assert (row.live_reason, row.account_outcome, row.route) == (
            "classified",
            "signed_out",
            "large",
        )


# --- Account service failure ----------------------------------------------------------------


async def test_account_service_down(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level("DEBUG")
    service = StubService(fail=ConnectionError("C-0001 db down"))
    async with account_gateway(service=service) as (gw, secret, _):
        response = await ask(gw, "where is my order", secret)

        assert content(response) == UNAVAILABLE
        assert gw.provider.calls == []
        metrics = gw.services.account_metrics
        assert metrics.account_lookup_errors_total == {"error": 1}
        (row,) = gw.usage.rows
        assert (row.route, row.status, row.error_type, row.account_outcome) == (
            "fixed",
            "error",
            "account_unavailable",
            "unavailable",
        )
        assert row.projected_cost_usd == 0
        assert not [r for r in caplog.records if "C-0001" in r.getMessage()]
        assert not [r for r in caplog.records if r.exc_info]


async def test_a_slow_account_service_times_out() -> None:
    service = StubService(delay_s=1.0)
    settings = signing_settings(account_lookup_timeout_s=0.1)
    async with account_gateway(service=service, settings=settings) as (gw, secret, _):
        started = time.monotonic()
        response = await ask(gw, "where is my order", secret)
        elapsed = time.monotonic() - started

        assert elapsed < 0.5
        assert content(response) == UNAVAILABLE
        assert gw.services.account_metrics.account_lookup_errors_total == {"timeout": 1}


# --- Static requests and caching ------------------------------------------------------------


async def test_a_static_request_with_a_verified_customer_gets_no_account_data() -> None:
    async with account_gateway(classifier=FixedClassifier()) as (gw, secret, service):
        await ask(gw, "what is your refund policy", secret)

        assert service.calls == []
        (call,) = gw.provider.calls
        assert [m.role for m in call.messages] == ["user"]


async def test_live_answer_not_cached() -> None:
    cache = RecordingResponseCache()
    flaky = StubService()
    async with account_gateway(service=flaky, response_cache=cache) as (gw, secret, _):
        for _ in range(2):
            await ask(gw, "where is my order", secret)  # answered from account data
            await ask(gw, "where is O-000001")  # sign-in
            await ask(gw, "where is O-999999", secret)  # not found
        flaky.fail = ConnectionError("down")
        for _ in range(2):
            await ask(gw, "where is my order", secret)  # unavailable

        assert (cache.lookups, cache.stores) == ([], [])
        assert len(gw.provider.calls) == 2  # the account-data request, both times
        outcomes = [r.account_outcome for r in gw.usage.rows]
        assert (
            outcomes == ["answered", "sign_in", "not_found"] * 2 + ["unavailable"] * 2
        )


# --- No account data or customer ids in logs ------------------------------------------------


def forbidden_values(*customer_ids: str) -> list[str]:
    """Everything of these customers that must never reach a log line or a request-log row."""
    values: list[str] = []
    for customer_id in customer_ids:
        mine = records(customer_id)
        values += [customer_id, mine.customer.name, mine.customer.email]
        values += [o.id for o in mine.orders]
        values += [r.id for r in mine.refunds] + [i.id for i in mine.invoices]
        values += [f"{o.total_cents / 100:.2f}" for o in mine.orders]
        values += [o.placed_on.isoformat() for o in mine.orders]
        values += [r.requested_on.isoformat() for r in mine.refunds]
    return values


async def test_no_account_data_in_logs(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level("DEBUG")
    service = StubService()
    provider = FakeProvider(
        Reply("ok"),
        Reply("ok"),
        Reply("ok"),
        Reply("ok"),
        ProviderUpstreamError("upstream broke", status=500),
        Reply("ok"),
    )
    classifier = LiveRules()
    async with account_gateway(
        service=service, provider=provider, classifier=classifier
    ) as (gw, secret, _):
        _, beta_key = await gw.tenants.create("beta")
        beta_secret = await give_signing_secret(gw, "beta")
        c1, c2 = records("C-0001"), records("C-0002")

        async def send(text: str, customer: str | None, **extra: Any) -> None:
            headers = gw.auth()
            if customer is not None:
                headers.update(customer_headers(secret, customer))
            messages = [{"role": "user", "content": text}]
            await gw.client.post(
                URL, json={"messages": messages, **extra}, headers=headers
            )

        for customer, mine, other in (("C-0001", c1, c2), ("C-0002", c2, c1)):
            await send("where is my order", customer)  # keywords
            await send(f"status of {mine.orders[0].id}?", customer)  # named ids
            await send("any news?", customer, stream=True)  # fallback, streamed
            await send(f"where is {other.orders[0].id}", customer)  # not found
        await send(
            "where is my refund", "C-0002"
        )  # provider fails with data in the prompt
        await send(f"where is {c1.orders[0].id}", None)  # sign-in
        await send("where is my order", None)  # signed out (classified)
        classifier.decision = LiveDecision(live=False, score=0.1, reason="classified")
        await send("what is your refund policy", "C-0001")  # static, signed
        classifier.decision = LiveDecision(
            live=True, score=None, reason="model_missing"
        )
        await send("where is my refund", None)  # signed out
        await send("where is my refund", "C-0001")  # fail-safe, signed: no refunds
        classifier.decision = LiveDecision(live=True, score=0.9, reason="classified")
        service.fail = ConnectionError("C-0001 Arlo db down at O-000001")
        await send("where is my order", "C-0001")  # unavailable
        service.fail, service.delay_s = None, 1.0
        gw.services.settings.account_lookup_timeout_s = 0.05
        await send("where is my order", "C-0002")  # timeout
        service.delay_s = 0.0
        await gw.client.post(
            URL,
            json={"messages": [{"role": "user", "content": "where is my order"}]},
            headers={
                **gw.auth(beta_key),
                **customer_headers(beta_secret, "C-0001"),
            },
        )

        assert gw.services.account_metrics.account_lookup_errors_total == {
            "error": 1,
            "timeout": 1,
        }
        rows = gw.usage.rows
        outcomes = {r.account_outcome for r in rows}
        assert {
            "answered",
            "sign_in",
            "signed_out",
            "not_found",
            "no_records",
            "unavailable",
        } <= outcomes
        lines = [r.getMessage() for r in caplog.records]
        lines += [str(r.exc_info) for r in caplog.records if r.exc_info]
        for value in forbidden_values("C-0001", "C-0002"):
            assert not [line for line in lines if value in line], value
            for row in rows:
                assert all(value not in str(v) for v in vars(row).values()), value

        hashes = {
            (r.tenant_id, r.customer_hash) for r in rows if r.customer_hash is not None
        }
        acme = {h for t, h in hashes if t == 1}
        assert expected_customer_hash(1, "C-0001") in acme
        assert expected_customer_hash(1, "C-0002") in acme
        assert expected_customer_hash(1, "C-0001") != expected_customer_hash(
            1, "C-0002"
        )
        assert (2, expected_customer_hash(2, "C-0001")) in hashes
        assert expected_customer_hash(2, "C-0001") != expected_customer_hash(
            1, "C-0001"
        )
