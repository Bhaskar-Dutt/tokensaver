"""Unit tests of the record keywords and the selection rules (add-live-account-context)."""

from pathlib import Path

import pytest

from tokensaver.accounts import MockAccountService, render_customer_block
from tokensaver.accounts.models import CustomerRecords
from tokensaver.accounts.selection import (
    RecordsConfigError,
    choose,
    load_record_keywords,
    named_ids,
    unknown_ids,
)
from tokensaver.providers import ChatCompletionRequest

REPO = Path(__file__).resolve().parents[1]
KEYWORDS = load_record_keywords(REPO / "config" / "live_account_records.yaml")


def write(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "records.yaml"
    path.write_text(text)
    return path


VALID = "orders: [order]\nrefunds: [refund]\ninvoices: [invoice]\n"


def test_the_committed_records_file_loads() -> None:
    assert KEYWORDS.kinds_in(["where is my parcel"]) == {"orders"}
    assert KEYWORDS.kinds_in(["has my refund been paid yet"]) == {"refunds"}
    assert KEYWORDS.kinds_in(["I was charged twice"]) == {"invoices"}
    assert KEYWORDS.kinds_in(["any news on my stuff?"]) == frozenset()
    # Word boundaries: "reorder" is not "order".
    assert KEYWORDS.kinds_in(["can I reorder?"]) == frozenset()


@pytest.mark.parametrize(
    ("text", "named"),
    [
        (VALID + "coupons: [coupon]\n", "coupons"),
        ("orders: [order]\nrefunds: []\ninvoices: [invoice]\n", "refunds"),
        ("orders: [Order]\nrefunds: [refund]\ninvoices: [invoice]\n", "Order"),
        ("orders: [order]\nrefunds: [order]\ninvoices: [invoice]\n", "order"),
        ("orders: [order]\ninvoices: [invoice]\n", "refunds"),
        ("- just a list\n", "mapping"),
    ],
)
def test_a_bad_records_file_is_refused(tmp_path: Path, text: str, named: str) -> None:
    with pytest.raises(RecordsConfigError, match=named):
        load_record_keywords(write(tmp_path, text))


def test_a_missing_records_file_is_refused(tmp_path: Path) -> None:
    with pytest.raises(RecordsConfigError, match="cannot read"):
        load_record_keywords(tmp_path / "absent.yaml")


def request_of(*texts: str) -> ChatCompletionRequest:
    messages = [{"role": "user", "content": t} for t in texts]
    messages.insert(1, {"role": "assistant", "content": "about O-999999?"})
    return ChatCompletionRequest.model_validate({"messages": messages})


def test_named_ids_come_only_from_user_messages() -> None:
    request = request_of("where is o-000002 and INV-000007", "and R-000003, O-000002?")
    assert named_ids(request) == ["O-000002", "INV-000007", "R-000003"]


def rich_customer() -> CustomerRecords:
    """A seeded customer with at least two orders, a refund and an invoice."""
    service = MockAccountService(7, customers=200)
    for customer in service.customers():
        records = service.records(customer.id)
        assert records is not None
        if len(records.orders) >= 2 and records.refunds and records.invoices:
            return records
    raise AssertionError("no such seeded customer")


def test_a_named_refund_brings_its_order() -> None:
    records = rich_customer()
    refund = records.refunds[0]

    chosen = choose(records, [refund.id], frozenset())

    assert chosen.selection == "named_ids"
    assert [r.id for r in chosen.records.refunds] == [refund.id]
    assert [o.id for o in chosen.records.orders] == [refund.order_id]
    assert chosen.records.invoices == ()
    assert chosen.sections == "orders,refunds"


def test_a_named_order_adds_its_refunds_only_when_asked() -> None:
    records = rich_customer()
    order = next(
        o for o in records.orders if any(r.order_id == o.id for r in records.refunds)
    )

    plain = choose(records, [order.id], frozenset())
    asked = choose(records, [order.id], frozenset({"refunds"}))

    assert plain.sections == "orders" and plain.records.refunds == ()
    assert asked.sections == "orders,refunds"
    assert {r.order_id for r in asked.records.refunds} == {order.id}


def test_invoice_keywords_send_invoices_and_their_orders() -> None:
    records = rich_customer()

    chosen = choose(records, [], frozenset({"invoices"}))

    assert chosen.selection == "keywords"
    assert chosen.records.invoices == records.invoices
    assert {o.id for o in chosen.records.orders} == {
        i.order_id for i in records.invoices
    }
    assert chosen.records.refunds == ()


def test_unknown_ids_are_those_not_on_the_account() -> None:
    records = rich_customer()
    own = records.orders[0].id

    assert unknown_ids(records, [own]) == []
    assert unknown_ids(records, [own, "O-999999"]) == ["O-999999"]


# --- render_customer_block options (task 4.2) ----------------------------------------------


def test_the_default_block_is_unchanged() -> None:
    records = rich_customer()
    full = render_customer_block(records)
    assert full == render_customer_block(
        records, kinds=["orders", "refunds", "invoices"], contact=True
    )
    assert records.customer.email in full and records.customer.name in full


def test_an_omitted_kind_has_no_section() -> None:
    records = rich_customer()
    block = render_customer_block(records, kinds=["orders"], contact=False)

    assert "Orders:" in block
    assert "Refunds" not in block and "Invoices" not in block


def test_contact_false_leaves_out_name_and_email() -> None:
    records = rich_customer()
    block = render_customer_block(records, kinds=["orders"], contact=False)

    assert records.customer.id in block
    assert records.customer.name not in block
    assert records.customer.email not in block
    assert "Only the records relevant to this question are listed." in block


# --- The gateway loads the records file at startup (task 5.1) -------------------------------


def test_the_gateway_refuses_a_bad_records_file(tmp_path: Path) -> None:
    from tests.fakes import make_settings
    from tokensaver.gateway.app import create_app

    bad = write(tmp_path, "orders: [order]\n")
    with pytest.raises(RecordsConfigError, match="refunds"):
        create_app(make_settings(live_account_records_file=bad))
    assert create_app(make_settings()).title == "TokenSaver gateway"


async def test_the_gateway_builds_the_seeded_mock_service() -> None:
    from tests.fakes import make_settings, running_gateway

    settings = make_settings(account_service_seed=8, account_service_customers=12)
    async with running_gateway(settings=settings) as gw:
        accounts = gw.services.accounts
        assert isinstance(accounts, MockAccountService)
        assert accounts.seed == 8 and len(accounts.customers()) == 12


def test_labelled_lines_name_every_field() -> None:
    records = MockAccountService(7).records("C-0002")
    assert records is not None
    plain = render_customer_block(records, contact=False)
    labelled = render_customer_block(records, contact=False, labels=True)

    order, refund, invoice = records.orders[0], records.refunds[0], records.invoices[0]
    assert (
        f"- Order {order.id}: status {order.status}; order date {order.placed_on.isoformat()}; "
        f"total {order.total_cents // 100}.{order.total_cents % 100:02d} USD; items "
    ) in labelled
    assert (
        f"- Refund {refund.id} for order {refund.order_id}: status {refund.status}; "
        in labelled
    )
    assert f"- Invoice {invoice.id} for order {invoice.order_id}: amount " in labelled
    # Same records, same sections, one line each: only the line format differs.
    assert len(plain.splitlines()) == len(labelled.splitlines())
    assert render_customer_block(records) == render_customer_block(
        records, labels=False
    )
