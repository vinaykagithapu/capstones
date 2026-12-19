"""Prometheus-style metrics for the support-agent service.

Self-contained on purpose: counters, an in-flight gauge, and a latency
histogram rendered in the Prometheus text exposition format. No client library
needed, and the numbers are easy to read in a terminal.
"""

from __future__ import annotations

import threading
import time

LATENCY_BUCKETS_MS = (5, 10, 25, 50, 100, 250, 500, 1000, 2500, 5000)

COUNTER_HELP = {
    "requests": "Ask requests received (POST /ask and POST /ask/stream).",
    "stream_requests": "Streaming ask requests received (POST /ask/stream).",
    "escalations": "Answers escalated to a human specialist.",
    "blocked": "Requests refused by the input guardrail.",
    "errors": "Unhandled errors while serving a request.",
    "rate_limited": "Requests rejected by the rate limiter (HTTP 429).",
    "auth_failures": "Requests rejected for a missing or invalid API key (HTTP 401).",
    "fallbacks": "Answers served by the fallback composer because the primary failed.",
}


class Metrics:
    def __init__(self, service: str = "support_agent") -> None:
        self.service = service
        self.started_at = time.monotonic()
        self._lock = threading.Lock()
        self.counters = {name: 0 for name in COUNTER_HELP}
        self.in_flight = 0
        self._bucket_counts = [0] * len(LATENCY_BUCKETS_MS)
        self._latency_sum_ms = 0.0
        self._latency_count = 0

    def inc(self, name: str, amount: int = 1) -> None:
        with self._lock:
            self.counters[name] = self.counters.get(name, 0) + amount

    def snapshot_counters(self) -> dict[str, int]:
        with self._lock:
            return dict(self.counters)

    def enter(self) -> None:
        with self._lock:
            self.in_flight += 1

    def leave(self) -> None:
        with self._lock:
            self.in_flight = max(0, self.in_flight - 1)

    def observe_latency(self, duration_ms: float) -> None:
        with self._lock:
            for index, bound in enumerate(LATENCY_BUCKETS_MS):
                if duration_ms <= bound:
                    self._bucket_counts[index] += 1
            self._latency_sum_ms += duration_ms
            self._latency_count += 1

    def render_prometheus(self, extra: dict[str, int] | None = None) -> str:
        lines: list[str] = []
        counters = self.snapshot_counters()
        if extra:
            for name, value in extra.items():
                counters.setdefault(name, 0)
                counters[name] += value
        for name, value in counters.items():
            lines.append(f"# HELP {self.service}_{name}_total {COUNTER_HELP.get(name, name)}")
            lines.append(f"# TYPE {self.service}_{name}_total counter")
            lines.append(f"{self.service}_{name}_total {value}")
        with self._lock:
            buckets = list(self._bucket_counts)
            total_count = self._latency_count
            total_sum = round(self._latency_sum_ms, 2)
            in_flight = self.in_flight
        lines.append(
            f"# HELP {self.service}_http_request_duration_ms HTTP request latency in milliseconds."
        )
        lines.append(f"# TYPE {self.service}_http_request_duration_ms histogram")
        for bound, count in zip(LATENCY_BUCKETS_MS, buckets):
            lines.append(
                f'{self.service}_http_request_duration_ms_bucket{{le="{bound}"}} {count}'
            )
        lines.append(
            f'{self.service}_http_request_duration_ms_bucket{{le="+Inf"}} {total_count}'
        )
        lines.append(f"{self.service}_http_request_duration_ms_sum {total_sum}")
        lines.append(f"{self.service}_http_request_duration_ms_count {total_count}")
        lines.append(f"# TYPE {self.service}_requests_in_flight gauge")
        lines.append(f"{self.service}_requests_in_flight {in_flight}")
        lines.append(f"# TYPE {self.service}_uptime_seconds gauge")
        lines.append(f"{self.service}_uptime_seconds {round(time.monotonic() - self.started_at, 3)}")
        return "\n".join(lines) + "\n"
