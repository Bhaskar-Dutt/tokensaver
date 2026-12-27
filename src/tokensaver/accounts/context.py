"""Answering live requests from the verified customer's own records (add-live-account-context).

`plan_live_answer` is the decision table of design decision 3. For every request it returns:

- `None`: a static request; it goes on exactly as before, with no account data;
- a `FixedAnswer`: sent word for word with no provider call and zero projected cost
  (sign-in, not found, no records, unavailable);
- an `AccountContext`: one system message for the customer-data slot just before the last user
  message, never the cacheable prefix. It holds either the account-facts instruction and the
  chosen records (`answered`), or the no-account-facts instruction alone (`signed_out`).

Nothing here logs account data, a customer id or exception text: only the customer hash, the
chosen sections and the selection rule.

Every "is it on the account?" decision is made here, in code, never by the model: an id not on the
account gets the not-found answer, and a question whose asked kinds are all empty gets the no-records
answer. The model is called with account data only when the asked records exist.
"""

import logging
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Literal

import anyio

from tokensaver.accounts.models import AccountService, Customer, CustomerRecords
from tokensaver.accounts.render import render_customer_block
from tokensaver.accounts.selection import (
    KINDS,
    Chosen,
    RecordKeywords,
    RecordKind,
    Selection,
    choose,
    named_ids,
    unknown_ids,
)
from tokensaver.classifier.live_data import LiveDecision, user_texts
from tokensaver.identity.headers import CustomerIdentity
from tokensaver.providers import ChatCompletionRequest

log = logging.getLogger("tokensaver.accounts")

type Outcome = Literal[
    "answered", "signed_out", "sign_in", "not_found", "no_records", "unavailable"
]

SIGN_IN = "Please sign in to see your account details."
NOT_FOUND = "I can't find that on your account."
UNAVAILABLE = (
    "Sorry, I can't reach your account details right now. "
    "Please try again in a few minutes."
)
ACCOUNT_UNAVAILABLE = "account_unavailable"  # the row's error type
NO_RECORDS = "I don't see any {kinds} on your account."

ACCOUNT_FACTS_INSTRUCTION = (
    "You are answering a signed-in customer about their own account. The account records below "
    "are this customer's own orders, refunds and invoices, looked up for this question. Answer only "
    "from these records, giving each record's id and its status, amount or date exactly as written "
    "in the records. If the question names no order, refund or invoice id, it is about the records "
    "listed below: for each order listed, give its id and its current status. Never ask the "
    "customer for an id, and never guess or invent a status, amount, date, order, refund or invoice."
)
NO_ACCOUNT_FACTS_INSTRUCTION = (
    "No account records are available for this conversation. Do not state any specific order, "
    "refund, payment, invoice or account fact, such as a status, amount, date or number, and do "
    "not guess one. If the customer asks about their own order, refund, payment, invoice or "
    "account, ask them to sign in to see their account details. You may answer general "
    "questions about how the shop works."
)

# Without a customer, only a named id gets the sign-in answer: the classifier flags many general
# questions live (precision 0.53 on validation), and those still get a model answer.
SIGN_IN_REASONS = frozenset({"identifier"})


@dataclass
class AccountMetrics:
    """Counters; `add-observability` exports them under the same names."""

    # By cause: `timeout` or `error`.
    account_lookup_errors_total: Counter[str] = field(default_factory=Counter)
    # By outcome: `sign_in`, `not_found`, `no_records` or `unavailable`.
    account_fixed_answers_total: Counter[str] = field(default_factory=Counter)


@dataclass(frozen=True)
class FixedAnswer:
    text: str
    outcome: Outcome
    error_type: str | None = None  # set for `unavailable` only
    sections: str | None = None  # set for `no_records`: what was chosen, and why
    selection: Selection | None = None


def no_records_text(kinds: Sequence[RecordKind]) -> str:
    """ "I don't see any refunds or invoices on your account.", kinds in the fixed order."""
    names = [k for k in KINDS if k in kinds]
    joined = names[0] if len(names) == 1 else f"{', '.join(names[:-1])} or {names[-1]}"
    return NO_RECORDS.format(kinds=joined)


def empty_asked_kinds(chosen: Chosen, asked: frozenset[RecordKind]) -> list[RecordKind]:
    """The kinds the question asks about, when none of them has a record; else empty.

    Only a question without ids can get the no-records answer: named records exist once the id check
    passed. The asked kinds are the keyword kinds, or orders when no keyword matched.
    """
    if chosen.selection == "named_ids":
        return []
    kinds: list[RecordKind] = (
        [k for k in KINDS if k in asked]
        if chosen.selection == "keywords"
        else ["orders"]
    )
    held = {
        "orders": chosen.records.orders,
        "refunds": chosen.records.refunds,
        "invoices": chosen.records.invoices,
    }
    return [] if any(held[k] for k in kinds) else kinds


@dataclass(frozen=True)
class AccountContext:
    block: str  # the customer-data system message
    outcome: Outcome  # `answered` or `signed_out`
    sections: str | None = None
    selection: Selection | None = None


class AccountLookupFailed(Exception):
    def __init__(self, cause: Literal["timeout", "error"], kind: str) -> None:
        super().__init__(cause)
        self.cause = cause
        self.kind = kind  # the exception's type name; never its message


async def lookup_records(
    service: AccountService, customer_id: str, timeout_s: float
) -> CustomerRecords | None:
    """`service.records(customer_id)` in a worker thread, abandoned after `timeout_s`."""
    try:
        with anyio.fail_after(timeout_s):
            return await anyio.to_thread.run_sync(
                service.records, customer_id, abandon_on_cancel=True
            )
    except TimeoutError:
        raise AccountLookupFailed("timeout", "TimeoutError") from None
    except Exception as exc:  # noqa: BLE001 - any failure of the account system
        raise AccountLookupFailed("error", type(exc).__name__) from None


def _fixed(metrics: AccountMetrics, answer: FixedAnswer) -> FixedAnswer:
    metrics.account_fixed_answers_total[answer.outcome] += 1
    return answer


async def plan_live_answer(
    decision: LiveDecision,
    identity: CustomerIdentity | None,
    request: ChatCompletionRequest,
    service: AccountService,
    keywords: RecordKeywords,
    metrics: AccountMetrics,
    timeout_s: float,
) -> FixedAnswer | AccountContext | None:
    if not decision.live:
        return None
    if identity is None:
        if decision.reason in SIGN_IN_REASONS:
            return _fixed(metrics, FixedAnswer(SIGN_IN, "sign_in"))
        return AccountContext(NO_ACCOUNT_FACTS_INSTRUCTION, "signed_out")

    # One lookup by the verified id, always first: a foreign id and an unknown id then take the
    # same path, a set test on records already fetched.
    try:
        records = await lookup_records(service, identity.customer_id, timeout_s)
    except AccountLookupFailed as failure:
        metrics.account_lookup_errors_total[failure.cause] += 1
        log.warning(
            "account lookup failed (%s: %s); customer=%s",
            failure.cause,
            failure.kind,
            identity.customer_hash,
        )
        return _fixed(
            metrics, FixedAnswer(UNAVAILABLE, "unavailable", ACCOUNT_UNAVAILABLE)
        )
    if records is None:
        # A validly signed id the account system does not know: a customer with no records.
        # Saying so would reveal what the account system holds, so nothing is said.
        records = CustomerRecords(
            Customer(id=identity.customer_id, name="", email=""), (), (), ()
        )

    ids = named_ids(request)
    if unknown_ids(records, ids):
        return _fixed(metrics, FixedAnswer(NOT_FOUND, "not_found"))
    asked = keywords.kinds_in(user_texts(request))
    chosen = choose(records, ids, asked)
    log.info(
        "account context: sections=%s selection=%s customer=%s",
        chosen.sections,
        chosen.selection,
        identity.customer_hash,
    )
    empty = empty_asked_kinds(chosen, asked)
    if empty:
        return _fixed(
            metrics,
            FixedAnswer(
                no_records_text(empty),
                "no_records",
                sections=chosen.sections,
                selection=chosen.selection,
            ),
        )
    block = render_customer_block(
        chosen.records, kinds=chosen.kinds, contact=False, labels=True
    )
    return AccountContext(
        f"{ACCOUNT_FACTS_INSTRUCTION}\n\n{block}",
        "answered",
        chosen.sections,
        chosen.selection,
    )
