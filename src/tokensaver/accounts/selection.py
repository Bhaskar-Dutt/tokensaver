"""Which of the verified customer's records a live question needs (add-live-account-context).

Data minimisation, in order:
1. Named ids (`O-`, `R-`, `INV-` and six digits) in the user messages: those records, plus the
   order of each named refund or invoice; a named order's refunds or invoices only when the
   keywords ask for that kind. Selection `named_ids`.
2. No named id: every record of each kind the keywords match; refunds and invoices bring the
   orders they belong to. Selection `keywords`.
3. No id and no keyword: the customer's orders. Selection `fallback`.

Ids are resolved only among the customer's own records. Any named id not among them makes the
question "not found" (`unknown_ids`), whoever else may own it.
"""

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, get_args

import yaml

from tokensaver.accounts.models import CustomerRecords
from tokensaver.classifier.live_data import user_texts
from tokensaver.providers import ChatCompletionRequest

type RecordKind = Literal["orders", "refunds", "invoices"]
type Selection = Literal["named_ids", "keywords", "fallback"]

KINDS: tuple[RecordKind, ...] = get_args(RecordKind.__value__)
RECORD_ID = re.compile(r"\b(?:O|R|INV)-\d{6}\b", re.IGNORECASE)


class RecordsConfigError(ValueError):
    """The record-keywords file is invalid; the gateway does not start."""


@dataclass(frozen=True)
class RecordKeywords:
    patterns: Mapping[RecordKind, re.Pattern[str]]

    def kinds_in(self, texts: Iterable[str]) -> frozenset[RecordKind]:
        text = "\n".join(texts)
        return frozenset(k for k, p in self.patterns.items() if p.search(text))


def load_record_keywords(path: Path) -> RecordKeywords:
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as exc:
        raise RecordsConfigError(
            f"{path}: cannot read the record keywords: {exc}"
        ) from exc
    if not isinstance(raw, dict):
        raise RecordsConfigError(
            f"{path}: expected a mapping of record kinds to keywords"
        )
    unknown = sorted(str(k) for k in raw if k not in KINDS)
    if unknown:
        raise RecordsConfigError(
            f"{path}: unknown record kind {', '.join(unknown)}; known: {', '.join(KINDS)}"
        )
    seen: dict[str, str] = {}
    patterns: dict[RecordKind, re.Pattern[str]] = {}
    for kind in KINDS:
        words = raw.get(kind)
        if not isinstance(words, list) or not words:
            raise RecordsConfigError(
                f"{path}: kind {kind} needs a non-empty keyword list"
            )
        for word in words:
            if not isinstance(word, str) or not word.strip() or word != word.lower():
                raise RecordsConfigError(
                    f"{path}: keyword {word!r} of {kind} must be a non-empty lowercase string"
                )
            if word in seen:
                raise RecordsConfigError(
                    f"{path}: keyword {word!r} is under both {seen[word]} and {kind}"
                )
            seen[word] = kind
        alternatives = "|".join(
            re.escape(w) for w in sorted(words, key=len, reverse=True)
        )
        patterns[kind] = re.compile(rf"\b(?:{alternatives})\b", re.IGNORECASE)
    return RecordKeywords(patterns)


def named_ids(request: ChatCompletionRequest) -> list[str]:
    """Order, refund and invoice ids in the user messages, uppercased, in first-seen order."""
    found: dict[str, None] = {}
    for text in user_texts(request):
        for match in RECORD_ID.finditer(text):
            found.setdefault(match.group(0).upper(), None)
    return list(found)


@dataclass(frozen=True)
class Chosen:
    records: CustomerRecords  # cut down to what the question needs
    kinds: frozenset[RecordKind]  # the sections to render
    selection: Selection

    @property
    def sections(self) -> str:
        """The chosen kinds in the fixed order orders,refunds,invoices (logged)."""
        return ",".join(k for k in KINDS if k in self.kinds)


def unknown_ids(records: CustomerRecords, ids: Iterable[str]) -> list[str]:
    """Named ids that are not among this customer's own records."""
    own = {o.id for o in records.orders}
    own |= {r.id for r in records.refunds}
    own |= {i.id for i in records.invoices}
    return [i for i in ids if i not in own]


def choose(
    records: CustomerRecords, ids: list[str], keyword_kinds: frozenset[RecordKind]
) -> Chosen:
    """The records to send. Every id in `ids` must be the customer's own (see unknown_ids)."""
    orders, refunds, invoices = records.orders, records.refunds, records.invoices
    if ids:
        wanted = set(ids)
        refund_ids = [r for r in refunds if r.id in wanted]
        invoice_ids = [i for i in invoices if i.id in wanted]
        named_orders = {o.id for o in orders if o.id in wanted}
        if "refunds" in keyword_kinds:
            refund_ids += [
                r for r in refunds if r.order_id in named_orders and r not in refund_ids
            ]
        if "invoices" in keyword_kinds:
            invoice_ids += [
                i
                for i in invoices
                if i.order_id in named_orders and i not in invoice_ids
            ]
        order_ids = named_orders | {r.order_id for r in refund_ids}
        order_ids |= {i.order_id for i in invoice_ids}
        kinds: set[RecordKind] = {"orders"}
        if refund_ids or "refunds" in keyword_kinds:
            kinds.add("refunds")
        if invoice_ids or "invoices" in keyword_kinds:
            kinds.add("invoices")
        selection: Selection = "named_ids"
    elif keyword_kinds:
        kinds = set(keyword_kinds) | {"orders"}
        refund_ids = list(refunds) if "refunds" in kinds else []
        invoice_ids = list(invoices) if "invoices" in kinds else []
        if "orders" in keyword_kinds:
            order_ids = {o.id for o in orders}
        else:
            order_ids = {r.order_id for r in refund_ids} | {
                i.order_id for i in invoice_ids
            }
        selection = "keywords"
    else:
        kinds, refund_ids, invoice_ids = {"orders"}, [], []
        order_ids = {o.id for o in orders}
        selection = "fallback"
    cut = CustomerRecords(
        customer=records.customer,
        orders=tuple(o for o in orders if o.id in order_ids),
        refunds=tuple(r for r in refunds if r in refund_ids),
        invoices=tuple(i for i in invoices if i in invoice_ids),
    )
    return Chosen(cut, frozenset(kinds), selection)
