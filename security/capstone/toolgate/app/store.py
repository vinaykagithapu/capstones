"""Thread-safe state for toolgate: orders, approvals, and idempotency keys.

State is deliberately in-memory for the capstone. The security model and
production boundary are documented on the site and in README.md.
"""

from __future__ import annotations

import copy
import json
import secrets
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable


class StoreError(Exception):
    def __init__(self, code: str, message: str, status_code: int = 400) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code


def iso_utc(timestamp: float) -> str:
    return (
        datetime.fromtimestamp(timestamp, timezone.utc)
        .strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3]
        + "Z"
    )


class OrderStore:
    """Holds the six demo orders and tracks refund reservations in code."""

    def __init__(self, orders_path: Path | str) -> None:
        path = Path(orders_path)
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict) or not data:
            raise ValueError("orders file must be a non-empty JSON object")
        orders: dict[str, dict[str, Any]] = {}
        for key, order in data.items():
            if not isinstance(order, dict) or "id" not in order:
                raise ValueError(f"order {key!r} is malformed")
            orders[str(order["id"]).upper()] = dict(order)
        self._orders = orders
        self._reserved: dict[str, int] = {}
        self._lock = threading.Lock()

    @property
    def count(self) -> int:
        with self._lock:
            return len(self._orders)

    def _normalise(self, order_id: str) -> str:
        return str(order_id).strip().upper()

    def lookup_public(self, order_id: str) -> dict[str, Any]:
        """Return only the fields a support tool needs — never customer PII."""
        key = self._normalise(order_id)
        with self._lock:
            order = self._orders.get(key)
            if order is None:
                raise StoreError("order_not_found", f"No order matches {order_id!r}.", 404)
            base = int(order.get("refundable_cents", 0))
            reserved = int(self._reserved.get(key, 0))
            remaining = max(0, base - reserved)
            items = order.get("items") or []
            return {
                "order_id": order["id"],
                "item": ", ".join(str(item) for item in items),
                "order_status": order.get("status", "unknown"),
                "total_cents": int(order.get("total_cents", 0)),
                "refundable_cents": base,
                "reserved_cents": reserved,
                "remaining_refundable_cents": remaining,
                "final_sale": bool(order.get("final_sale", False)),
            }

    def reserve_refund(self, order_id: str, amount_cents: int) -> int:
        """Reserve refundable balance atomically; return remaining after reserve."""
        key = self._normalise(order_id)
        with self._lock:
            order = self._orders.get(key)
            if order is None:
                raise StoreError("order_not_found", f"No order matches {order_id!r}.", 404)
            base = int(order.get("refundable_cents", 0))
            reserved = int(self._reserved.get(key, 0))
            remaining = max(0, base - reserved)
            if amount_cents > remaining:
                raise StoreError(
                    "exceeds_refundable_balance",
                    f"Refund of {amount_cents} cents exceeds the remaining refundable "
                    f"balance of {remaining} cents.",
                    403,
                )
            self._reserved[key] = reserved + amount_cents
            return remaining - amount_cents

    def release_refund(self, order_id: str, amount_cents: int) -> None:
        key = self._normalise(order_id)
        with self._lock:
            reserved = int(self._reserved.get(key, 0))
            self._reserved[key] = max(0, reserved - amount_cents)


@dataclass
class ApprovalRecord:
    approval_id: str
    call_id: str
    request_id: str
    agent_id: str
    order_id: str
    amount_cents: int
    reason_redacted: str
    created_at: float
    expires_at: float
    status: str = "pending"
    decided_by: str | None = None
    decision_reason: str = ""
    result: dict[str, Any] | None = None


class ApprovalStore:
    def __init__(
        self,
        ttl_seconds: int,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.ttl_seconds = ttl_seconds
        self._clock = clock
        self._records: dict[str, ApprovalRecord] = {}
        self._lock = threading.Lock()

    def create(
        self,
        *,
        call_id: str,
        request_id: str,
        agent_id: str,
        order_id: str,
        amount_cents: int,
        reason_redacted: str,
    ) -> ApprovalRecord:
        now = self._clock()
        record = ApprovalRecord(
            approval_id="apr_" + secrets.token_hex(6),
            call_id=call_id,
            request_id=request_id,
            agent_id=agent_id,
            order_id=order_id,
            amount_cents=amount_cents,
            reason_redacted=reason_redacted,
            created_at=now,
            expires_at=now + self.ttl_seconds,
        )
        with self._lock:
            self._records[record.approval_id] = record
        return replace(record)

    def get(self, approval_id: str) -> ApprovalRecord | None:
        with self._lock:
            record = self._records.get(approval_id)
            return replace(record) if record is not None else None

    def save(self, record: ApprovalRecord) -> None:
        with self._lock:
            self._records[record.approval_id] = replace(record)


@dataclass(frozen=True)
class IdempotencyEntry:
    fingerprint: str
    status_code: int
    body: dict[str, Any]


class IdempotencyStore:
    """Bounded in-memory idempotency cache keyed by (agent_id, key)."""

    def __init__(self, max_entries: int) -> None:
        self._max_entries = max_entries
        self._lock = threading.Lock()
        self._entries: OrderedDict[tuple[str, str], IdempotencyEntry] = OrderedDict()

    def lookup(
        self, agent_id: str, key: str, fingerprint: str
    ) -> tuple[str, tuple[int, dict[str, Any]] | None] | None:
        with self._lock:
            entry = self._entries.get((agent_id, key))
            if entry is None:
                return None
            if entry.fingerprint != fingerprint:
                return ("conflict", None)
            self._entries.move_to_end((agent_id, key))
            return ("replay", (entry.status_code, copy.deepcopy(entry.body)))

    def put(
        self,
        agent_id: str,
        key: str,
        fingerprint: str,
        status_code: int,
        body: dict[str, Any],
    ) -> None:
        with self._lock:
            composite = (agent_id, key)
            self._entries[composite] = IdempotencyEntry(
                fingerprint=fingerprint,
                status_code=status_code,
                body=copy.deepcopy(body),
            )
            self._entries.move_to_end(composite)
            while len(self._entries) > self._max_entries:
                self._entries.popitem(last=False)
