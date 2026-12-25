from __future__ import annotations

import threading
from datetime import datetime, timedelta, timezone

import pytest

from app.budget import BudgetLedger
from app.circuit import CircuitBreaker
from app.config import ApiIdentity
from app.tokens import (
    cost_cents,
    estimate_prompt_tokens,
    estimate_tokens,
    reservation_cents,
)


def test_estimate_tokens_and_prompt_overhead() -> None:
    assert estimate_tokens("") == 0
    assert estimate_tokens("a") == 1
    assert estimate_tokens("abcd") == 1
    assert estimate_tokens("abcde") == 2
    messages = [
        {"role": "system", "content": "you are helpful"},
        {"role": "user", "content": "write a parser"},
    ]
    assert estimate_prompt_tokens(messages) == estimate_tokens("you are helpful") + 4 + estimate_tokens("write a parser") + 4
    assert estimate_prompt_tokens([]) == 0


def test_cost_is_ceiled_integer_cents_and_free_is_zero() -> None:
    assert cost_cents(0, 0, input_cents_per_mtok=300, output_cents_per_mtok=1500) == 0
    assert cost_cents(1, 0, input_cents_per_mtok=0, output_cents_per_mtok=0) == 0
    assert cost_cents(1, 0, input_cents_per_mtok=1, output_cents_per_mtok=0) == 1
    assert cost_cents(1_000_000, 0, input_cents_per_mtok=300, output_cents_per_mtok=1500) == 300
    assert cost_cents(0, 1_000_000, input_cents_per_mtok=300, output_cents_per_mtok=1500) == 1500
    assert cost_cents(1, 1, input_cents_per_mtok=1, output_cents_per_mtok=1) == 1
    with pytest.raises(TypeError):
        cost_cents(1.5, 0, input_cents_per_mtok=1, output_cents_per_mtok=1)  # type: ignore[arg-type]


def test_reservation_uses_most_expensive_candidate() -> None:
    messages = [{"role": "user", "content": "hello world"}]
    reserved = reservation_cents(
        messages,
        max_tokens=100,
        max_input_cents_per_mtok=500,
        max_output_cents_per_mtok=2500,
    )
    # prompt ~7 tokens, 100 output tokens => (7*500 + 100*2500)/1e6 = 0.2535 -> 1 cent
    assert reserved == 1
    assert reservation_cents(messages, max_tokens=100, max_input_cents_per_mtok=0, max_output_cents_per_mtok=0) == 0


def identity(name: str, budget: int) -> ApiIdentity:
    return ApiIdentity(identity_id=name, key_digest="a" * 64, aliases=frozenset({"fast"}), budget_cents=budget)


def test_budget_reserve_reconcile_and_release() -> None:
    ledger = BudgetLedger({"a": identity("a", 10)})
    snapshot = ledger.snapshot("a")
    assert snapshot == {
        "identity": "a",
        "period": snapshot["period"],
        "budget_cents": 10,
        "spent_cents": 0,
        "reserved_cents": 0,
        "remaining_cents": 10,
    }
    reservation = ledger.reserve("a", 6)
    assert reservation is not None and reservation.reserved_cents == 6
    assert ledger.snapshot("a")["remaining_cents"] == 4
    assert ledger.reserve("a", 5) is None
    ledger.reconcile(reservation, 2)
    snapshot = ledger.snapshot("a")
    assert snapshot["spent_cents"] == 2 and snapshot["reserved_cents"] == 0 and snapshot["remaining_cents"] == 8
    # reconciling twice is ignored
    ledger.reconcile(reservation, 9)
    assert ledger.snapshot("a")["spent_cents"] == 2
    second = ledger.reserve("a", 3)
    assert second is not None
    ledger.release(second)
    assert ledger.snapshot("a")["reserved_cents"] == 0
    ledger.release(second)
    assert ledger.snapshot("a")["reserved_cents"] == 0


def test_zero_cost_reservation_allowed_at_zero_budget() -> None:
    ledger = BudgetLedger({"free": identity("free", 0)})
    reservation = ledger.reserve("free", 0)
    assert reservation is not None
    ledger.reconcile(reservation, 0)
    assert ledger.snapshot("free")["spent_cents"] == 0
    assert ledger.reserve("free", 1) is None


def test_budget_rolls_over_at_utc_midnight() -> None:
    now = [datetime(2026, 12, 25, 23, 59, tzinfo=timezone.utc)]

    def clock() -> datetime:
        return now[0]

    ledger = BudgetLedger({"a": identity("a", 5)}, clock=clock)
    first = ledger.reserve("a", 5)
    assert first is not None
    ledger.reconcile(first, 5)
    assert ledger.reserve("a", 1) is None
    now[0] = now[0] + timedelta(minutes=2)
    assert ledger.snapshot("a")["period"] == "2026-12-26"
    second = ledger.reserve("a", 5)
    assert second is not None
    assert ledger.snapshot("a")["spent_cents"] == 0
    assert ledger.snapshot("a")["reserved_cents"] == 5
    assert len(ledger.all_snapshots()) == 1


def test_budget_concurrent_reservations_never_overspend() -> None:
    ledger = BudgetLedger({"a": identity("a", 10)})
    results: list[bool] = []
    results_lock = threading.Lock()
    barrier = threading.Barrier(40)

    def worker() -> None:
        barrier.wait()
        reservation = ledger.reserve("a", 1)
        with results_lock:
            results.append(reservation is not None)
        if reservation is not None:
            ledger.reconcile(reservation, 1)

    threads = [threading.Thread(target=worker) for _ in range(40)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert sum(results) == 10
    assert ledger.snapshot("a")["spent_cents"] == 10
    assert ledger.snapshot("a")["reserved_cents"] == 0


def test_budget_errors() -> None:
    ledger = BudgetLedger({"a": identity("a", 1)})
    with pytest.raises(KeyError):
        ledger.reserve("missing", 1)
    with pytest.raises(ValueError):
        ledger.reserve("a", -1)
    with pytest.raises(KeyError):
        ledger.snapshot("missing")
    reservation = ledger.reserve("a", 1)
    assert reservation is not None
    with pytest.raises(ValueError):
        ledger.reconcile(reservation, -1)


def test_circuit_breaker_state_machine() -> None:
    now = [0.0]
    breaker = CircuitBreaker(failure_threshold=2, cooldown_seconds=10, clock=lambda: now[0])
    assert breaker.allow("orbit") is True
    breaker.record_failure("orbit")
    assert breaker.allow("orbit") is True
    assert breaker.snapshot()["orbit"]["state"] == "closed"
    breaker.record_failure("orbit")
    assert breaker.snapshot()["orbit"] == {
        "state": "open",
        "failures": 2,
        "cooldown_remaining_seconds": 10.0,
    }
    assert breaker.allow("orbit") is False
    now[0] = 4.0
    assert breaker.snapshot()["orbit"]["cooldown_remaining_seconds"] == 6.0
    assert breaker.allow("orbit") is False
    now[0] = 10.0
    # half-open allows exactly one trial at a time
    assert breaker.allow("orbit") is True
    assert breaker.allow("orbit") is False
    assert breaker.snapshot()["orbit"]["state"] == "half_open"
    breaker.release_trial("orbit")
    assert breaker.allow("orbit") is True
    breaker.record_failure("orbit")
    assert breaker.snapshot()["orbit"]["state"] == "open"
    now[0] = 20.0
    assert breaker.allow("orbit") is True
    breaker.record_success("orbit")
    assert breaker.snapshot()["orbit"] == {
        "state": "closed",
        "failures": 0,
        "cooldown_remaining_seconds": 0.0,
    }
    assert breaker.allow("orbit") is True
    assert breaker.allow("other") is True


def test_circuit_breaker_is_per_provider() -> None:
    breaker = CircuitBreaker(failure_threshold=1, cooldown_seconds=5, clock=lambda: 0.0)
    breaker.record_failure("orbit")
    assert breaker.allow("orbit") is False
    assert breaker.allow("tessera") is True
    assert set(breaker.snapshot()) == {"orbit"}
