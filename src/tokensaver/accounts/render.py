"""One customer's records as the text of a customer-data block for the prompt.

The block always goes after the cacheable prompt prefix (`build_layout(customer_block=...)`).
"""

from tokensaver.accounts.models import CustomerRecords


def _money(cents: int) -> str:
    return f"{cents // 100}.{cents % 100:02d} USD"


def render_customer_block(records: CustomerRecords) -> str:
    """The same records always give the same text."""
    c = records.customer
    lines = [
        (
            f"Account data for customer {c.id} ({c.name}, {c.email}). Use only these records to "
            "answer questions about this customer's own orders, refunds and invoices."
        ),
        "Orders:",
    ]
    for o in records.orders:
        items = ", ".join(f"{i.quantity} x {i.name}" for i in o.items)
        lines.append(
            f"- {o.id}: placed {o.placed_on.isoformat()}, {o.status}, total {_money(o.total_cents)} ({items})"
        )
    lines.append("Refunds:" if records.refunds else "Refunds: none")
    lines += [
        f"- {r.id} for {r.order_id}: {_money(r.amount_cents)}, {r.status}, requested {r.requested_on.isoformat()}"
        for r in records.refunds
    ]
    lines.append("Invoices:" if records.invoices else "Invoices: none")
    lines += [
        f"- {i.id} for {i.order_id}: {_money(i.amount_cents)}, issued {i.issued_on.isoformat()}"
        for i in records.invoices
    ]
    return "\n".join(lines)
