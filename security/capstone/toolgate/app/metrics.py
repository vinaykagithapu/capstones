"""In-process Prometheus text metrics for toolgate."""

from __future__ import annotations

import threading
import time
from collections import Counter
from typing import Iterable

_COUNTER_HELP = {
    "requests_total": "Total HTTP requests observed.",
    "tool_calls_total": "Total authenticated tool-call requests.",
    "auth_failures_total": "Requests rejected for missing or invalid credentials.",
    "rate_limited_total": "Requests rejected by per-identity rate limiting.",
    "injection_blocks_total": "Tool-call arguments blocked for prompt-injection markers.",
    "idempotency_replays_total": "Tool calls answered from an idempotency key.",
    "body_too_large_total": "Requests rejected for exceeding the body-size limit.",
    "errors_total": "Unhandled server errors converted to fail-closed 500 responses.",
    "approval_decisions_total": "Human approval decisions processed, labelled by decision.",
    "decisions_total": "Gateway decisions, labelled by outcome.",
}


class Metrics:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._counters: Counter[str] = Counter()
        self._labeled: dict[str, Counter[str]] = {}
        self._started = time.monotonic()

    def inc(self, name: str, amount: int = 1) -> None:
        with self._lock:
            self._counters[name] += amount

    def inc_label(self, name: str, label: str, amount: int = 1) -> None:
        with self._lock:
            self._labeled.setdefault(name, Counter())[label] += amount

    def get_label(self, name: str, label: str) -> int:
        with self._lock:
            return self._labeled.get(name, Counter()).get(label, 0)

    def render(self, *, audit_events: int, version: str) -> str:
        with self._lock:
            counters = dict(self._counters)
            labeled = {name: Counter(values) for name, values in self._labeled.items()}
            uptime = max(0.0, time.monotonic() - self._started)

        lines: list[str] = []
        extra_counters: Iterable[tuple[str, int]] = (
            ("toolgate_audit_events_total", audit_events),
        )
        for name, help_text in _COUNTER_HELP.items():
            metric = f"toolgate_{name}"
            lines.append(f"# HELP {metric} {help_text}")
            lines.append(f"# TYPE {metric} counter")
            if name in labeled:
                for label in sorted(labeled[name]):
                    lines.append(f'{metric}{{decision="{label}"}} {labeled[name][label]}')
            else:
                lines.append(f"{metric} {counters.get(name, 0)}")
        for metric, value in extra_counters:
            lines.append(f"# HELP {metric} Total events written to the verified audit chain.")
            lines.append(f"# TYPE {metric} gauge")
            lines.append(f"{metric} {value}")
        lines.append("# HELP toolgate_build_info Build metadata.")
        lines.append("# TYPE toolgate_build_info gauge")
        lines.append(f'toolgate_build_info{{version="{version}"}} 1')
        lines.append("# HELP toolgate_uptime_seconds Process uptime in seconds.")
        lines.append("# TYPE toolgate_uptime_seconds gauge")
        lines.append(f"toolgate_uptime_seconds {uptime:.3f}")
        return "\n".join(lines) + "\n"
