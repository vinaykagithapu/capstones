"""Tiny Prometheus-style counters and JSON access logs (stdlib only)."""

from __future__ import annotations

import json
import sys
import threading
import time
from typing import Any


class Metrics:
    """Per-app counters. One instance per ``create_app()`` keeps tests isolated."""

    def __init__(self) -> None:
        self._counters: dict[str, int] = {
            "requests": 0,
            "orders_created": 0,
            "payments_paid": 0,
            "payments_failed": 0,
            "payment_retries": 0,
            "errors": 0,
        }
        self._lock = threading.Lock()
        self._started = time.time()

    def incr(self, name: str, amount: int = 1) -> None:
        with self._lock:
            self._counters[name] = self._counters.get(name, 0) + amount

    def snapshot(self) -> dict[str, int]:
        with self._lock:
            return dict(self._counters)

    def render(self) -> str:
        lines = [f"checkout_api_{k}_total {v}" for k, v in sorted(self.snapshot().items())]
        lines.append(f"checkout_api_uptime_seconds {time.time() - self._started:.1f}")
        return "\n".join(lines) + "\n"


def log_event(event: str, **fields: Any) -> None:
    record = {"ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "event": event}
    record.update(fields)
    print(json.dumps(record, sort_keys=True), file=sys.stdout, flush=True)
