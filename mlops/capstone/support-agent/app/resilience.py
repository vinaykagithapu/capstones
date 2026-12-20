"""Reliability wrapper around an LLM provider.

Three controls, all testable without a network:

* timeout — the provider call has a hard deadline (configured in llm.py)
* retries — transient failures retry with exponential backoff
* circuit breaker + fallback — after repeated failures the breaker opens for a
  cooldown window and every request is served by the deterministic fallback
  composer instead of hanging. The answer is marked ``degraded`` and the trace
  records why, so the incident is visible instead of silent.
"""

from __future__ import annotations

import threading
import time
from dataclasses import replace
from typing import Any, Callable

from .llm import LLM, LLMResponse
from .retrieval import Chunk


def is_transient(exc: BaseException) -> bool:
    """Timeouts, connection errors, 429s, and 5xx responses are worth retrying."""
    if isinstance(exc, (TimeoutError, ConnectionError)):
        return True
    try:
        import httpx
    except ImportError:  # pragma: no cover - httpx is a dependency
        return False
    if isinstance(exc, (httpx.TimeoutException, httpx.TransportError)):
        return True
    if isinstance(exc, httpx.HTTPStatusError):
        status = exc.response.status_code
        return status == 429 or status >= 500
    return False


class ResilientLLM:
    def __init__(
        self,
        primary: LLM,
        fallback: LLM,
        *,
        max_retries: int = 2,
        backoff_base_s: float = 0.25,
        failure_threshold: int = 5,
        cooldown_s: float = 30.0,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.primary = primary
        self.fallback = fallback
        self.model = primary.model
        self.max_retries = max(0, max_retries)
        self.backoff_base_s = max(0.0, backoff_base_s)
        self.failure_threshold = max(1, failure_threshold)
        self.cooldown_s = max(0.0, cooldown_s)
        self._sleep = sleep
        self._clock = clock
        self._lock = threading.Lock()
        self._failures = 0
        self._open_until = 0.0
        self._stats = {
            "provider_failures": 0,
            "retries": 0,
            "circuit_opens": 0,
        }

    # -- observability -----------------------------------------------------

    @property
    def circuit_open(self) -> bool:
        with self._lock:
            return self._clock() < self._open_until

    def stats(self) -> dict[str, int]:
        """Provider-side counters; ``fallbacks`` is counted per served answer."""
        with self._lock:
            return dict(self._stats)

    def _bump(self, name: str) -> None:
        with self._lock:
            self._stats[name] = self._stats.get(name, 0) + 1

    # -- compose -----------------------------------------------------------

    def _fallback(self, *, reason: str, attempts: int, **kwargs: Any) -> LLMResponse:
        response = self.fallback.compose(**kwargs)
        return replace(
            response,
            degraded=True,
            fallback_reason=reason,
            attempts=attempts,
        )

    def compose(
        self,
        *,
        question: str,
        chunks: list[Chunk],
        tool_results: list[dict[str, Any]],
        intent: str,
        escalate_reason: str,
    ) -> LLMResponse:
        kwargs = {
            "question": question,
            "chunks": chunks,
            "tool_results": tool_results,
            "intent": intent,
            "escalate_reason": escalate_reason,
        }

        with self._lock:
            open_now = self._clock() < self._open_until
        if open_now:
            return self._fallback(reason="circuit_open", attempts=0, **kwargs)

        last_error: BaseException | None = None
        attempts = 0
        for attempt in range(1, self.max_retries + 2):
            attempts = attempt
            try:
                response = self.primary.compose(**kwargs)
            except Exception as exc:  # provider errors are isolated here
                last_error = exc
                if not is_transient(exc) or attempt > self.max_retries:
                    break
                self._bump("retries")
                self._sleep(self.backoff_base_s * (2 ** (attempt - 1)))
                continue
            with self._lock:
                self._failures = 0
                self._open_until = 0.0
            return replace(response, attempts=attempt)

        with self._lock:
            self._failures += 1
            if self._failures >= self.failure_threshold:
                self._open_until = self._clock() + self.cooldown_s
                self._stats["circuit_opens"] = self._stats.get("circuit_opens", 0) + 1
        self._bump("provider_failures")
        reason = f"provider_error:{type(last_error).__name__}"
        return self._fallback(reason=reason, attempts=attempts, **kwargs)
