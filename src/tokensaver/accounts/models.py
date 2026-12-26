"""Account records: what a live query is about. The mock service fills them with fake data."""

from dataclasses import dataclass
from datetime import date
from typing import Literal, Protocol

type OrderStatus = Literal["processing", "shipped", "delivered", "cancelled"]
type RefundStatus = Literal["requested", "approved", "paid", "rejected"]


@dataclass(frozen=True)
class Customer:
    id: str  # C-0001
    name: str
    email: str


@dataclass(frozen=True)
class OrderItem:
    sku: str
    name: str
    quantity: int
    unit_price_cents: int


@dataclass(frozen=True)
class Order:
    id: str  # O-000001
    customer_id: str
    status: OrderStatus
    placed_on: date
    items: tuple[OrderItem, ...]
    total_cents: int


@dataclass(frozen=True)
class Refund:
    id: str  # R-000001
    order_id: str
    customer_id: str
    amount_cents: int
    status: RefundStatus
    requested_on: date


@dataclass(frozen=True)
class Invoice:
    id: str  # INV-000001
    order_id: str
    customer_id: str
    amount_cents: int
    issued_on: date


@dataclass(frozen=True)
class CustomerRecords:
    customer: Customer
    orders: tuple[Order, ...]
    refunds: tuple[Refund, ...]
    invoices: tuple[Invoice, ...]


class AccountService(Protocol):
    """Where live account data comes from. Unknown ids give None, never an error."""

    def customers(self) -> tuple[Customer, ...]: ...

    def customer(self, customer_id: str) -> Customer | None: ...

    def order(self, order_id: str) -> Order | None: ...

    def records(self, customer_id: str) -> CustomerRecords | None: ...
