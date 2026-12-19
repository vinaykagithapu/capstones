"""In-memory order store with idempotent create and pay operations.

The point is not persistence. It is that the service behaves like a paid
checkout: retries are safe, invalid money is refused, and a declined card
leaves a readable state instead of a stack trace.
"""

from __future__ import annotations

import threading
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

ALLOWED_STATUSES = ("pending", "paid", "failed", "shipped")


class StoreError(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass
class Order:
    id: str
    customer: str
    amount_cents: int
    currency: str = "USD"
    status: str = "pending"
    card_token: str = ""
    idempotency_key: str = ""
    created_at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())

    def as_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "customer": self.customer,
            "amount_cents": self.amount_cents,
            "currency": self.currency,
            "status": self.status,
            "idempotency_key": self.idempotency_key,
            "created_at": self.created_at,
        }


class Store:
    def __init__(self) -> None:
        self._orders: dict[str, Order] = {}
        self._keys: dict[str, str] = {}
        self._lock = threading.Lock()

    def create(
        self,
        *,
        customer: str,
        amount_cents: int,
        idempotency_key: str = "",
        currency: str = "USD",
    ) -> tuple[Order, bool]:
        """Returns (order, created). A repeated key returns the original order."""
        if amount_cents <= 0:
            raise StoreError("invalid_amount", "amount_cents must be positive")
        if amount_cents > 1_000_000:
            raise StoreError("amount_too_large", "amount_cents above 1,000,000 needs review")
        with self._lock:
            if idempotency_key and idempotency_key in self._keys:
                existing = self._orders[self._keys[idempotency_key]]
                return existing, False
            order = Order(
                id=f"ord_{uuid.uuid4().hex[:10]}",
                customer=customer,
                amount_cents=amount_cents,
                currency=currency,
                idempotency_key=idempotency_key,
            )
            self._orders[order.id] = order
            if idempotency_key:
                self._keys[idempotency_key] = order.id
            return order, True

    def get(self, order_id: str) -> Order:
        with self._lock:
            order = self._orders.get(order_id)
        if order is None:
            raise StoreError("order_not_found", f"No order {order_id!r}")
        return order

    def pay(self, order_id: str, card_token: str) -> tuple[Order, bool]:
        """Returns (order, newly_paid).

        A token beginning with ``tok_fail`` is declined. Paying an already-paid
        order is a no-op, so a retried request cannot double charge.
        """
        with self._lock:
            order = self._orders.get(order_id)
            if order is None:
                raise StoreError("order_not_found", f"No order {order_id!r}")
            if order.status == "paid":
                return order, False
            if order.status == "shipped":
                raise StoreError("already_shipped", "shipped orders cannot be paid again")
            if order.status == "failed":
                # A failed payment can be retried with a new token.
                order.status = "pending"
            if card_token.startswith("tok_fail"):
                order.status = "failed"
                order.card_token = card_token
                return order, False
            order.status = "paid"
            order.card_token = card_token
            return order, True

    def ship(self, order_id: str) -> Order:
        with self._lock:
            order = self._orders.get(order_id)
            if order is None:
                raise StoreError("order_not_found", f"No order {order_id!r}")
            if order.status != "paid":
                raise StoreError("not_paid", "only paid orders can ship")
            order.status = "shipped"
            return order
