"""Per-provider circuit breaker with a single half-open trial."""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass
from typing import Callable


@dataclass
class _State:
    state: str = "closed"
    failures: int = 0
    opened_at: float | None = None
    half_open_in_flight: bool = False


class CircuitBreaker:
    def __init__(
        self,
        *,
        failure_threshold: int = 3,
        cooldown_seconds: float = 30.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.failure_threshold = failure_threshold
        self.cooldown_seconds = cooldown_seconds
        self._clock = clock
        self._lock = threading.Lock()
        self._states: dict[str, _State] = {}

    def _state(self, provider: str, now: float) -> _State:
        state = self._states.setdefault(provider, _State())
        if (
            state.state == "open"
            and state.opened_at is not None
            and now - state.opened_at >= self.cooldown_seconds
        ):
            state.state = "half_open"
            state.half_open_in_flight = False
        return state

    def allow(self, provider: str) -> bool:
        with self._lock:
            if provider not in self._states:
                return True
            state = self._state(provider, self._clock())
            if state.state == "closed":
                return True
            if state.state == "open":
                return False
            # half_open: only one probe at a time.
            if state.half_open_in_flight:
                return False
            state.half_open_in_flight = True
            return True

    def record_success(self, provider: str) -> None:
        with self._lock:
            state = self._state(provider, self._clock())
            state.state = "closed"
            state.failures = 0
            state.opened_at = None
            state.half_open_in_flight = False

    def record_failure(self, provider: str) -> None:
        with self._lock:
            now = self._clock()
            state = self._state(provider, now)
            state.failures += 1
            if state.state == "half_open":
                state.state = "open"
                state.opened_at = now
                state.half_open_in_flight = False
            elif state.failures >= self.failure_threshold:
                state.state = "open"
                state.opened_at = now

    def release_trial(self, provider: str) -> None:
        """Release a half-open probe slot without recording an outcome."""
        with self._lock:
            state = self._states.get(provider)
            if state is not None and state.state == "half_open":
                state.half_open_in_flight = False

    def snapshot(self) -> dict[str, dict[str, object]]:
        with self._lock:
            now = self._clock()
            result: dict[str, dict[str, object]] = {}
            for name in sorted(self._states):
                state = self._state(name, now)
                remaining = 0.0
                if state.state == "open" and state.opened_at is not None:
                    remaining = max(0.0, self.cooldown_seconds - (now - state.opened_at))
                result[name] = {
                    "state": state.state,
                    "failures": state.failures,
                    "cooldown_remaining_seconds": round(remaining, 3),
                }
            return result
