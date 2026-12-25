"""Per-identity token-bucket rate limiting."""

from __future__ import annotations

import math
import threading
import time
from dataclasses import dataclass
from typing import Callable


@dataclass(frozen=True)
class RateDecision:
    allowed: bool
    remaining: int
    retry_after: int


class TokenBucketLimiter:
    def __init__(
        self,
        per_minute: int,
        burst: int,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.per_minute = per_minute
        self.enabled = per_minute > 0
        self.rate_per_second = (per_minute / 60.0) if self.enabled else 0.0
        self.capacity = float(max(1, burst))
        self._clock = clock
        self._lock = threading.Lock()
        self._buckets: dict[str, tuple[float, float]] = {}

    def consume(self, key: str) -> RateDecision:
        if not self.enabled:
            return RateDecision(allowed=True, remaining=int(self.capacity), retry_after=0)
        with self._lock:
            now = self._clock()
            tokens, last_refill = self._buckets.get(key, (self.capacity, now))
            elapsed = max(0.0, now - last_refill)
            tokens = min(self.capacity, tokens + elapsed * self.rate_per_second)
            if tokens >= 1.0 - 1e-9:
                tokens = max(0.0, tokens - 1.0)
                self._buckets[key] = (tokens, now)
                return RateDecision(allowed=True, remaining=int(tokens), retry_after=0)
            deficit = 1.0 - tokens
            retry_after = max(1, math.ceil(deficit / self.rate_per_second - 1e-9))
            self._buckets[key] = (tokens, now)
            return RateDecision(allowed=False, remaining=0, retry_after=retry_after)
