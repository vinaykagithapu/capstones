"""Per-client token-bucket rate limiting.

In-process and intentionally small: one bucket per API key (or client IP when
auth is disabled). In a multi-replica deployment each replica enforces its own
share of the limit; put an edge limiter in front if you need a global cap.

RATE_LIMIT_RPM=0 disables limiting.
"""

from __future__ import annotations

import threading
import time
from typing import Callable


class RateLimiter:
    def __init__(self, rpm: int, clock: Callable[[], float] = time.monotonic) -> None:
        if rpm <= 0:
            raise ValueError("RateLimiter needs rpm > 0")
        self.rpm = rpm
        self.capacity = float(rpm)
        self.refill_per_second = rpm / 60.0
        self.clock = clock
        self._buckets: dict[str, tuple[float, float]] = {}
        self._lock = threading.Lock()

    def allow(self, key: str) -> tuple[bool, float]:
        """Consume one token. Returns (allowed, retry_after_seconds)."""
        now = self.clock()
        with self._lock:
            tokens, last = self._buckets.get(key, (self.capacity, now))
            tokens = min(self.capacity, tokens + max(0.0, now - last) * self.refill_per_second)
            if tokens >= 1.0:
                self._buckets[key] = (tokens - 1.0, now)
                return True, 0.0
            self._buckets[key] = (tokens, now)
            retry_after = (1.0 - tokens) / self.refill_per_second
            return False, retry_after
