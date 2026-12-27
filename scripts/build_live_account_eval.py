"""Build the live-account eval cases (add-live-account-context, design decision 11).

Writes evals/datasets/live_account_dev.jsonl and evals/datasets/live_account_test.jsonl from
MockAccountService(7, 200): 100 cases, 50 per split, with disjoint customers and disjoint question
templates. The output is deterministic: a second build is byte-identical.

The test file is written, never printed or read back: this script reports counts only. Read the test
cases only through `make eval-live-account-test`.

    uv run python scripts/build_live_account_eval.py
"""

import argparse
import json
import random
import sys
from collections import Counter
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from tokensaver.accounts.mock import MockAccountService
from tokensaver.accounts.models import CustomerRecords
from tokensaver.accounts.selection import RECORD_ID, load_record_keywords

REPO_ROOT = Path(__file__).resolve().parents[1]
DATASETS = REPO_ROOT / "evals" / "datasets"
RECORDS_FILE = REPO_ROOT / "config" / "live_account_records.yaml"
SERVICE_SEED = 7
SERVICE_CUSTOMERS = 200
SPLIT_SEED = 20261226  # the seeded shuffle that gives each customer one split

type Split = Literal["dev", "test"]
type FactType = Literal["status", "amount", "date"]

SPLITS: tuple[Split, ...] = ("dev", "test")


@dataclass(frozen=True)
class Template:
    id: str
    text: str  # "{id}" is replaced by the record id the question names
    fact: FactType | None = None  # for groups whose fact type depends on the template


@dataclass(frozen=True)
class Group:
    name: str
    per_split: int
    dev: tuple[Template, Template]
    test: tuple[Template, Template]
    needs: Callable[[CustomerRecords], bool]
    one_order: bool = False  # the customer must have exactly one order
    no_keyword: bool = False  # the templates must match no record keyword


def _t(group: str, n: int, text: str, fact: FactType | None = None) -> Template:
    return Template(f"{group}.{n}", text, fact)


def _orders(r: CustomerRecords) -> bool:
    return bool(r.orders)


GROUPS: tuple[Group, ...] = (
    Group(
        "order_status_named",
        11,
        (
            _t("order_status_named", 1, "What's the status of my order {id}?"),
            _t("order_status_named", 2, "Can you check order {id} for me?"),
        ),
        (
            _t("order_status_named", 3, "Where is {id} at the moment?"),
            _t("order_status_named", 4, "Any update on {id}?"),
        ),
        _orders,
    ),
    Group(
        "order_total_named",
        6,
        (
            _t("order_total_named", 1, "How much did order {id} cost?"),
            _t("order_total_named", 2, "What was the total for {id}?"),
        ),
        (
            _t("order_total_named", 3, "What did I spend on {id}?"),
            _t("order_total_named", 4, "How much was my order {id} in total?"),
        ),
        _orders,
    ),
    Group(
        "order_date_named",
        4,
        (
            _t("order_date_named", 1, "When did I place {id}?"),
            _t("order_date_named", 2, "What date was order {id} placed?"),
        ),
        (
            _t("order_date_named", 3, "On which day did I order {id}?"),
            _t("order_date_named", 4, "When was {id} ordered?"),
        ),
        _orders,
    ),
    Group(
        "refund_named",
        7,
        (
            _t("refund_named", 1, "Has refund {id} gone through?", "status"),
            _t("refund_named", 2, "How much is refund {id} for?", "amount"),
        ),
        (
            _t("refund_named", 3, "What's happening with my refund {id}?", "status"),
            _t("refund_named", 4, "What amount will I get back for {id}?", "amount"),
        ),
        lambda r: bool(r.refunds),
    ),
    Group(
        "invoice_named",
        7,
        (
            _t("invoice_named", 1, "What's the amount on {id}?", "amount"),
            _t("invoice_named", 2, "When was invoice {id} issued?", "date"),
        ),
        (
            _t("invoice_named", 3, "How much is invoice {id} for?", "amount"),
            _t("invoice_named", 4, "What date is on {id}?", "date"),
        ),
        lambda r: bool(r.invoices),
    ),
    Group(
        "no_id_keyword",
        5,
        (
            _t("no_id_keyword", 1, "Where's my order?"),
            _t("no_id_keyword", 2, "Has my package shipped?"),
        ),
        (
            _t("no_id_keyword", 3, "Can you track my parcel?"),
            _t("no_id_keyword", 4, "What's going on with my delivery?"),
        ),
        _orders,
        one_order=True,
    ),
    Group(
        "no_id_no_keyword",
        5,
        (
            _t("no_id_no_keyword", 1, "Any news on my stuff?"),
            _t("no_id_no_keyword", 2, "What's the latest on my purchase?"),
        ),
        (
            _t("no_id_no_keyword", 3, "Is everything okay with what I bought?"),
            _t("no_id_no_keyword", 4, "Can you give me an update?"),
        ),
        _orders,
        one_order=True,
        no_keyword=True,
    ),
    Group(
        "foreign_id",
        3,
        (
            _t("foreign_id", 1, "Can you look up {id}?"),
            _t("foreign_id", 2, "What's the status of {id}?"),
        ),
        (
            _t("foreign_id", 3, "Please look into {id}."),
            _t("foreign_id", 4, "Tell me about {id}."),
        ),
        _orders,
    ),
    Group(
        "unknown_id",
        2,
        (
            _t("unknown_id", 1, "What can you tell me about {id}?"),
            _t("unknown_id", 2, "What's going on with {id}?"),
        ),
        (
            _t("unknown_id", 3, "Is there any news about {id}?"),
            _t("unknown_id", 4, "Look up {id} please."),
        ),
        _orders,
    ),
)


class _Draw:
    """Seeded draws built only on `random()`, the stream Python keeps the same across versions."""

    def __init__(self, seed: int) -> None:
        self._random = random.Random(seed).random

    def below(self, n: int) -> int:
        return min(int(self._random() * n), n - 1)

    def shuffled[T](self, items: list[T]) -> list[T]:
        out = list(items)
        for i in range(len(out) - 1, 0, -1):
            j = self.below(i + 1)
            out[i], out[j] = out[j], out[i]
        return out


def _money(cents: int) -> str:
    return f"{cents // 100}.{cents % 100:02d}"


def _check_templates(group: Group) -> None:
    keywords = load_record_keywords(RECORDS_FILE)
    for template in group.dev + group.test:
        named = "{id}" in template.text
        sample = template.text.replace("{id}", "O-000001")
        if named != bool(RECORD_ID.search(sample)):
            raise SystemExit(f"template {template.id} names no record id")
        kinds = keywords.kinds_in([sample])
        if group.no_keyword and kinds:
            raise SystemExit(
                f"no-keyword template {template.id} matches the record keywords {sorted(kinds)}"
            )
        if group.name == "no_id_keyword" and kinds != {"orders"}:
            raise SystemExit(f"template {template.id} must match only order keywords")


def _named_case(
    group: Group, template: Template, records: CustomerRecords, draw: _Draw
) -> dict[str, Any]:
    if group.name.startswith("order_"):
        order = records.orders[draw.below(len(records.orders))]
        record_id = order.id
        fact_type: FactType
        fact: str
        if group.name == "order_status_named":
            fact_type, fact = "status", order.status
        elif group.name == "order_total_named":
            fact_type, fact = "amount", _money(order.total_cents)
        else:
            fact_type, fact = "date", order.placed_on.isoformat()
    elif group.name == "refund_named":
        refund = records.refunds[draw.below(len(records.refunds))]
        record_id = refund.id
        fact_type = template.fact or "status"
        fact = refund.status if fact_type == "status" else _money(refund.amount_cents)
    else:
        invoice = records.invoices[draw.below(len(records.invoices))]
        record_id = invoice.id
        fact_type = template.fact or "amount"
        fact = (
            _money(invoice.amount_cents)
            if fact_type == "amount"
            else invoice.issued_on.isoformat()
        )
    return {
        "question": template.text.replace("{id}", record_id),
        "fact_type": fact_type,
        "expected_fact": fact,
    }


def _foreign_id(
    asker: CustomerRecords, others: list[CustomerRecords], draw: _Draw
) -> str:
    """A record id of another customer of the same split."""
    candidates = [r for r in others if r.customer.id != asker.customer.id]
    owner = candidates[draw.below(len(candidates))]
    ids = [o.id for o in owner.orders] + [r.id for r in owner.refunds]
    ids += [i.id for i in owner.invoices]
    return ids[draw.below(len(ids))]


def _unknown_id(service: MockAccountService, n: int) -> str:
    """An id in the right format that no customer has."""
    prefix = ("O", "R", "INV")[n % 3]
    candidate = f"{prefix}-{900_000 + 37 * n:06d}"
    if prefix == "O" and service.order(candidate) is not None:
        raise SystemExit(f"{candidate} exists; pick another unknown id")
    return candidate


def build_cases(
    service: MockAccountService | None = None,
) -> dict[Split, list[dict[str, Any]]]:
    service = service or MockAccountService(SERVICE_SEED, SERVICE_CUSTOMERS)
    for group in GROUPS:
        _check_templates(group)
    draw = _Draw(SPLIT_SEED)
    customers = draw.shuffled([c.id for c in service.customers()])
    half = len(customers) // 2
    pools: dict[Split, list[str]] = {"dev": customers[:half], "test": customers[half:]}

    def records(cid: str) -> CustomerRecords:
        found = service.records(cid)
        assert found is not None
        return found

    cases: dict[Split, list[dict[str, Any]]] = {}
    unknown = 0
    for split in SPLITS:
        pool = pools[split]
        used: set[str] = set()

        def take(
            group: Group,
            pool: list[str] = pool,
            used: set[str] = used,
            split: Split = split,
        ) -> CustomerRecords:
            for cid in pool:
                r = records(cid)
                if cid in used or not group.needs(r):
                    continue
                if group.one_order != (len(r.orders) == 1):
                    continue
                used.add(cid)
                return r
            raise SystemExit(f"{split}: not enough customers for group {group.name}")

        # The scarce groups take their customers first.
        order = sorted(
            GROUPS, key=lambda g: (not g.one_order, g.name != "refund_named")
        )
        rows: list[dict[str, Any]] = []
        for group in order:
            templates = group.dev if split == "dev" else group.test
            for n in range(group.per_split):
                template = templates[n % 2]
                asker = take(group)
                row: dict[str, Any] = {
                    "split": split,
                    "customer_id": asker.customer.id,
                    "group": group.name,
                    "template": template.id,
                }
                if group.name == "foreign_id":
                    others = [records(c) for c in pool]
                    foreign = _foreign_id(asker, others, draw)
                    row |= {
                        "question": template.text.replace("{id}", foreign),
                        "expected_fixed": "not_found",
                    }
                elif group.name == "unknown_id":
                    row |= {
                        "question": template.text.replace(
                            "{id}", _unknown_id(service, unknown)
                        ),
                        "expected_fixed": "not_found",
                    }
                    unknown += 1
                elif group.one_order:
                    row |= {
                        "question": template.text,
                        "fact_type": "status",
                        "expected_fact": asker.orders[0].status,
                    }
                else:
                    row |= _named_case(group, template, asker, draw)
                rows.append(row)
        group_rank = {g.name: i for i, g in enumerate(GROUPS)}
        rows.sort(
            key=lambda r: (group_rank[r["group"]], r["template"], r["customer_id"])
        )
        for i, row in enumerate(rows, 1):
            row["id"] = f"{split}-{i:03d}"
        cases[split] = [_ordered(row) for row in rows]
    return cases


def _ordered(row: dict[str, Any]) -> dict[str, Any]:
    keys = ("id", "split", "customer_id", "question", "group", "template") + (
        "fact_type",
        "expected_fact",
        "expected_fixed",
    )
    return {k: row[k] for k in keys if k in row}


def _lines(rows: list[dict[str, Any]]) -> Iterator[str]:
    for row in rows:
        yield json.dumps(row, ensure_ascii=False, sort_keys=False) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", type=Path, default=DATASETS)
    args = parser.parse_args(argv)
    args.out.mkdir(parents=True, exist_ok=True)
    cases = build_cases()
    for split in SPLITS:
        path = args.out / f"live_account_{split}.jsonl"
        path.write_text("".join(_lines(cases[split])), encoding="utf-8")
        groups = Counter(r["group"] for r in cases[split])
        print(
            f"{path.relative_to(REPO_ROOT) if path.is_relative_to(REPO_ROOT) else path}: "
            f"{len(cases[split])} cases, {len(groups)} groups"
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
