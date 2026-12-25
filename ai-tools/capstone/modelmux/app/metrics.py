"""In-process Prometheus text metrics for modelmux."""

from __future__ import annotations

import threading
import time
from collections import Counter
from typing import Any, Mapping

_COUNTER_HELP: dict[str, str] = {
    "requests_total": "Total HTTP requests observed.",
    "chat_requests_total": "Chat completion requests by outcome.",
    "auth_failures_total": "Requests rejected for missing or invalid credentials.",
    "rate_limited_total": "Requests rejected by per-identity rate limiting.",
    "body_too_large_total": "Requests rejected for exceeding the body-size limit.",
    "budget_rejections_total": "Requests rejected because the daily budget was exhausted.",
    "cache_hits_total": "Deterministic completions served from the response cache.",
    "fallbacks_total": "Successful completions served by a non-primary route candidate.",
    "stream_errors_total": "Streaming responses interrupted after the first byte.",
    "errors_total": "Unhandled server errors converted to fail-closed 500 responses.",
    "trace_write_errors_total": "Trace records that could not be written.",
    "tokens_total": "Tokens processed, labelled by kind (prompt or completion).",
    "cost_cents_total": "Total cost in integer cents recorded for provider calls.",
    "provider_attempts_total": "Provider call attempts by provider, model, and outcome.",
}

_LABELED = {
    "chat_requests_total": ("outcome",),
    "tokens_total": ("kind",),
    "provider_attempts_total": ("provider", "model", "outcome"),
}


def _escape(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")


def _format_labels(labels: tuple[tuple[str, str], ...]) -> str:
    if not labels:
        return ""
    inner = ",".join(f'{key}="{_escape(value)}"' for key, value in labels)
    return "{" + inner + "}"


class Metrics:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._counters: Counter[str] = Counter()
        self._labeled: dict[str, Counter[tuple[tuple[str, str], ...]]] = {}
        self._started = time.monotonic()

    def inc(self, name: str, amount: int = 1) -> None:
        with self._lock:
            self._counters[name] += amount

    def inc_labeled(
        self, name: str, labels: Mapping[str, str], amount: int = 1
    ) -> None:
        key = tuple(sorted(labels.items()))
        with self._lock:
            self._labeled.setdefault(name, Counter())[key] += amount

    def render(
        self,
        *,
        circuit_snapshot: Mapping[str, Mapping[str, Any]],
        cache_entries: int,
        trace_events: int,
        version: str,
    ) -> str:
        with self._lock:
            counters = dict(self._counters)
            labeled = {
                name: Counter(values) for name, values in self._labeled.items()
            }
            uptime = max(0.0, time.monotonic() - self._started)

        lines: list[str] = []
        for name, help_text in _COUNTER_HELP.items():
            metric = f"modelmux_{name}"
            lines.append(f"# HELP {metric} {help_text}")
            lines.append(f"# TYPE {metric} counter")
            if name in _LABELED:
                series = labeled.get(name, Counter())
                for labels in sorted(series):
                    lines.append(
                        f"{metric}{_format_labels(labels)} {series[labels]}"
                    )
            else:
                lines.append(f"{metric} {counters.get(name, 0)}")

        lines.extend(
            [
                "# HELP modelmux_cache_entries Current response cache entries.",
                "# TYPE modelmux_cache_entries gauge",
                f"modelmux_cache_entries {cache_entries}",
                "# HELP modelmux_trace_events Trace records written since process start.",
                "# TYPE modelmux_trace_events counter",
                f"modelmux_trace_events {trace_events}",
                "# HELP modelmux_provider_circuit_open Whether a provider circuit is open (1) or not (0).",
                "# TYPE modelmux_provider_circuit_open gauge",
            ]
        )
        for provider, state in sorted(circuit_snapshot.items()):
            is_open = 1 if state.get("state") == "open" else 0
            lines.append(
                f'modelmux_provider_circuit_open{{provider="{_escape(provider)}"}} {is_open}'
            )
        lines.extend(
            [
                "# HELP modelmux_provider_circuit_failures Consecutive failed attempts per provider circuit.",
                "# TYPE modelmux_provider_circuit_failures gauge",
            ]
        )
        for provider, state in sorted(circuit_snapshot.items()):
            lines.append(
                f'modelmux_provider_circuit_failures{{provider="{_escape(provider)}"}} {int(state.get("failures", 0))}'
            )
        lines.extend(
            [
                "# HELP modelmux_build_info Build metadata.",
                "# TYPE modelmux_build_info gauge",
                f'modelmux_build_info{{version="{_escape(version)}"}} 1',
                "# HELP modelmux_uptime_seconds Process uptime in seconds.",
                "# TYPE modelmux_uptime_seconds gauge",
                f"modelmux_uptime_seconds {uptime:.3f}",
            ]
        )
        return "\n".join(lines) + "\n"
