"""One customer's records as the text of a customer-data block for the prompt.

The block always goes after the cacheable prompt prefix (`build_layout(customer_block=...)`).
"""

from collections.abc import Collection

from tokensaver.accounts.models import CustomerRecords


def _money(cents: int) -> str:
    return f"{cents // 100}.{cents % 100:02d} USD"


def render_customer_block(
    records: CustomerRecords,
    *,
    kinds: Collection[str] | None = None,
    contact: bool = True,
    labels: bool = False,
) -> str:
    """The same records always give the same text.

    `kinds` limits the sections to those record kinds (`orders`, `refunds`, `invoices`); an
    unselected kind gets no section at all, and a selected kind with no records says "none".
    `contact=False` leaves the customer's name and email out of the header. `labels=True` names
    every field of a record line ("status shipped; order date 2026-03-04; ..."), which small models
    read more reliably. The defaults give the whole block exactly as before add-live-account-context.
    """
    c = records.customer
    show = set(kinds) if kinds is not None else {"orders", "refunds", "invoices"}
    if contact:
        header = (
            f"Account data for customer {c.id} ({c.name}, {c.email}). Use only these records to "
            "answer questions about this customer's own orders, refunds and invoices."
        )
    else:
        header = (
            f"Account data for customer {c.id}. Only the records relevant to this question "
            "are listed."
        )
    lines = [header]
    if "orders" in show:
        if kinds is None or records.orders:
            lines.append("Orders:")
        else:
            lines.append("Orders: none")
        for o in records.orders:
            items = ", ".join(f"{i.quantity} x {i.name}" for i in o.items)
            if labels:
                lines.append(
                    f"- Order {o.id}: status {o.status}; order date {o.placed_on.isoformat()}; "
                    f"total {_money(o.total_cents)}; items {items}"
                )
            else:
                lines.append(
                    f"- {o.id}: placed {o.placed_on.isoformat()}, {o.status}, "
                    f"total {_money(o.total_cents)} ({items})"
                )
    if "refunds" in show:
        lines.append("Refunds:" if records.refunds else "Refunds: none")
        lines += [
            (
                f"- Refund {r.id} for order {r.order_id}: status {r.status}; "
                f"amount {_money(r.amount_cents)}; request date {r.requested_on.isoformat()}"
            )
            if labels
            else (
                f"- {r.id} for {r.order_id}: {_money(r.amount_cents)}, {r.status}, "
                f"requested {r.requested_on.isoformat()}"
            )
            for r in records.refunds
        ]
    if "invoices" in show:
        lines.append("Invoices:" if records.invoices else "Invoices: none")
        lines += [
            (
                f"- Invoice {i.id} for order {i.order_id}: amount {_money(i.amount_cents)}; "
                f"issue date {i.issued_on.isoformat()}"
            )
            if labels
            else (
                f"- {i.id} for {i.order_id}: {_money(i.amount_cents)}, "
                f"issued {i.issued_on.isoformat()}"
            )
            for i in records.invoices
        ]
    return "\n".join(lines)
