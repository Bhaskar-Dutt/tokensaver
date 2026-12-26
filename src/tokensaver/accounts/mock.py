"""A mock account service of seeded fake customers, orders, refunds and invoices.

No real customer data: names are made up from the lists below, emails use example.com (reserved by
RFC 2606), and dates count from a fixed day, never the clock. Only `random.Random(seed).random()` is
used, the one stream Python promises to keep the same across versions, so a seed gives the same
records everywhere.
"""

import random
from collections.abc import Sequence
from datetime import date, timedelta

from tokensaver.accounts.models import (
    Customer,
    CustomerRecords,
    Invoice,
    Order,
    OrderItem,
    OrderStatus,
    Refund,
    RefundStatus,
)

EPOCH = date(2026, 1, 1)
DEFAULT_CUSTOMERS = 50

FIRST_NAMES = (
    "Arlo",
    "Briar",
    "Calla",
    "Dorian",
    "Elowen",
    "Fennick",
    "Galen",
    "Hollis",
    "Isolde",
    "Jarrah",
    "Kestrel",
    "Lumen",
    "Marlo",
    "Nerys",
    "Orrin",
    "Perrin",
    "Quillon",
    "Rowan",
    "Sable",
    "Tamsin",
)
LAST_NAMES = (
    "Ashgrove",
    "Brambleton",
    "Copperkettle",
    "Dunmoss",
    "Emberlee",
    "Fernwhistle",
    "Glimmerdale",
    "Hollowmere",
    "Inkwater",
    "Juniperfold",
    "Kettlebrook",
    "Larkspurrow",
    "Mossbanks",
    "Nettlecombe",
    "Oakhollow",
    "Pebblecroft",
    "Quillfeather",
    "Rushwick",
    "Thistlewood",
    "Wrenfield",
)
CATALOGUE = (
    ("SKU-1001", "Ceramic mug"),
    ("SKU-1002", "Wool scarf"),
    ("SKU-1003", "Desk lamp"),
    ("SKU-1004", "Notebook set"),
    ("SKU-1005", "Water bottle"),
    ("SKU-1006", "Phone case"),
    ("SKU-1007", "Canvas tote"),
    ("SKU-1008", "Wireless mouse"),
)
ORDER_STATUSES: tuple[OrderStatus, ...] = (
    "processing",
    "shipped",
    "delivered",
    "cancelled",
)
REFUND_STATUSES: tuple[RefundStatus, ...] = (
    "requested",
    "approved",
    "paid",
    "rejected",
)


class _Draw:
    """Integer and choice draws built only on `random()`."""

    def __init__(self, seed: int) -> None:
        self._random = random.Random(seed).random

    def below(self, n: int) -> int:
        return min(int(self._random() * n), n - 1)

    def between(self, low: int, high: int) -> int:
        """An integer in [low, high]."""
        return low + self.below(high - low + 1)

    def pick[T](self, items: Sequence[T]) -> T:
        return items[self.below(len(items))]

    def chance(self, p: float) -> bool:
        return self._random() < p


class MockAccountService:
    def __init__(self, seed: int, customers: int = DEFAULT_CUSTOMERS) -> None:
        if not 1 <= customers <= 9_999:
            raise ValueError(f"customers must be between 1 and 9999 (got {customers})")
        self.seed = seed
        draw = _Draw(seed)
        self._records: dict[str, CustomerRecords] = {}
        self._orders: dict[str, Order] = {}
        counters = {"order": 0, "refund": 0, "invoice": 0}

        def next_id(kind: str, prefix: str) -> str:
            counters[kind] += 1
            return f"{prefix}-{counters[kind]:06d}"

        for n in range(1, customers + 1):
            first, last = draw.pick(FIRST_NAMES), draw.pick(LAST_NAMES)
            customer = Customer(
                id=f"C-{n:04d}",
                name=f"{first} {last}",
                email=f"{first}.{last}.{n:04d}@example.com".lower(),
            )
            orders, refunds, invoices = [], [], []
            for _ in range(draw.between(1, 5)):
                items = tuple(
                    OrderItem(
                        sku=sku,
                        name=name,
                        quantity=draw.between(1, 3),
                        unit_price_cents=draw.between(5, 150) * 100
                        + draw.pick((0, 49, 99)),
                    )
                    for sku, name in (
                        draw.pick(CATALOGUE) for _ in range(draw.between(1, 3))
                    )
                )
                placed_on = EPOCH + timedelta(days=draw.below(330))
                order = Order(
                    id=next_id("order", "O"),
                    customer_id=customer.id,
                    status=draw.pick(ORDER_STATUSES),
                    placed_on=placed_on,
                    items=items,
                    total_cents=sum(i.quantity * i.unit_price_cents for i in items),
                )
                orders.append(order)
                if order.status != "cancelled":
                    invoices.append(
                        Invoice(
                            id=next_id("invoice", "INV"),
                            order_id=order.id,
                            customer_id=customer.id,
                            amount_cents=order.total_cents,
                            issued_on=placed_on,
                        )
                    )
                if order.status in ("delivered", "cancelled") and draw.chance(0.35):
                    refunds.append(
                        Refund(
                            id=next_id("refund", "R"),
                            order_id=order.id,
                            customer_id=customer.id,
                            amount_cents=order.total_cents
                            if order.status == "cancelled"
                            else draw.between(1, order.total_cents),
                            status=draw.pick(REFUND_STATUSES),
                            requested_on=placed_on
                            + timedelta(days=draw.between(1, 20)),
                        )
                    )
            self._records[customer.id] = CustomerRecords(
                customer, tuple(orders), tuple(refunds), tuple(invoices)
            )
            self._orders.update((o.id, o) for o in orders)

    def customers(self) -> tuple[Customer, ...]:
        return tuple(r.customer for r in self._records.values())

    def customer(self, customer_id: str) -> Customer | None:
        records = self._records.get(customer_id)
        return records.customer if records else None

    def order(self, order_id: str) -> Order | None:
        return self._orders.get(order_id)

    def records(self, customer_id: str) -> CustomerRecords | None:
        return self._records.get(customer_id)
