"""Daily per-identity budget ledger with atomic reservations.

A request reserves a conservative upper bound before any provider call. The
reservation is reconciled to the actual cost on success, or released on
failure. Reservations are taken under a lock so concurrent requests cannot
spend past an identity's daily budget.
"""

from __future__ import annotations

import secrets
import threading
from collections import OrderedDict
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Callable, Mapping

from .config import ApiIdentity


@dataclass(frozen=True)
class Reservation:
    reservation_id: str
    identity_id: str
    period: str
    reserved_cents: int


@dataclass
class _Ledger:
    period: str
    spent_cents: int = 0
    reserved_cents: int = 0


class BudgetLedger:
    def __init__(
        self,
        identities: Mapping[str, ApiIdentity],
        *,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._budgets = {identity.identity_id: identity.budget_cents for identity in identities.values()}
        self._clock = clock or (lambda: datetime.now(timezone.utc))
        self._lock = threading.Lock()
        self._ledgers: dict[tuple[str, str], _Ledger] = {}
        self._settled: "OrderedDict[str, None]" = OrderedDict()

    def current_period(self) -> str:
        return self._clock().astimezone(timezone.utc).date().isoformat()

    def _ledger(self, identity_id: str, period: str) -> _Ledger:
        key = (identity_id, period)
        ledger = self._ledgers.get(key)
        if ledger is None:
            ledger = _Ledger(period=period)
            self._ledgers[key] = ledger
        return ledger

    def _mark_settled(self, reservation_id: str) -> bool:
        if reservation_id in self._settled:
            return False
        self._settled[reservation_id] = None
        if len(self._settled) > 4096:
            self._settled.popitem(last=False)
        return True

    def reserve(self, identity_id: str, estimated_cents: int) -> Reservation | None:
        if identity_id not in self._budgets:
            raise KeyError(f"unknown identity {identity_id!r}")
        if estimated_cents < 0:
            raise ValueError("estimated_cents must be >= 0")
        period = self.current_period()
        with self._lock:
            ledger = self._ledger(identity_id, period)
            budget = self._budgets[identity_id]
            if (
                estimated_cents > 0
                and ledger.spent_cents + ledger.reserved_cents + estimated_cents > budget
            ):
                return None
            ledger.reserved_cents += estimated_cents
            return Reservation(
                reservation_id="rsv_" + secrets.token_hex(6),
                identity_id=identity_id,
                period=period,
                reserved_cents=estimated_cents,
            )

    def reconcile(self, reservation: Reservation, actual_cents: int) -> None:
        if actual_cents < 0:
            raise ValueError("actual_cents must be >= 0")
        with self._lock:
            if not self._mark_settled(reservation.reservation_id):
                return
            ledger = self._ledger(reservation.identity_id, reservation.period)
            ledger.reserved_cents = max(
                0, ledger.reserved_cents - reservation.reserved_cents
            )
            ledger.spent_cents += actual_cents

    def release(self, reservation: Reservation) -> None:
        with self._lock:
            if not self._mark_settled(reservation.reservation_id):
                return
            ledger = self._ledger(reservation.identity_id, reservation.period)
            ledger.reserved_cents = max(
                0, ledger.reserved_cents - reservation.reserved_cents
            )

    def snapshot(self, identity_id: str) -> dict[str, object]:
        if identity_id not in self._budgets:
            raise KeyError(f"unknown identity {identity_id!r}")
        period = self.current_period()
        with self._lock:
            ledger = self._ledger(identity_id, period)
            budget = self._budgets[identity_id]
            spent = ledger.spent_cents
            reserved = ledger.reserved_cents
        return {
            "identity": identity_id,
            "period": period,
            "budget_cents": budget,
            "spent_cents": spent,
            "reserved_cents": reserved,
            "remaining_cents": max(0, budget - spent - reserved),
        }

    def all_snapshots(self) -> list[dict[str, object]]:
        return [self.snapshot(identity_id) for identity_id in sorted(self._budgets)]
