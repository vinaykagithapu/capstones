"""Bounded TTL cache for deterministic (temperature 0) completions."""

from __future__ import annotations

import hashlib
import json
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass
from typing import Any, Callable, Mapping


@dataclass(frozen=True)
class CachedResponse:
    alias: str
    provider: str
    model: str
    content: str
    finish_reason: str
    prompt_tokens: int
    completion_tokens: int
    fallback_used: bool


@dataclass
class _Entry:
    expires_at: float
    response: CachedResponse


class ResponseCache:
    def __init__(
        self,
        *,
        max_entries: int = 256,
        ttl_seconds: float = 300.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.max_entries = max_entries
        self.ttl_seconds = ttl_seconds
        self._clock = clock
        self._lock = threading.Lock()
        self._entries: "OrderedDict[str, _Entry]" = OrderedDict()

    @property
    def count(self) -> int:
        with self._lock:
            now = self._clock()
            self._prune_expired(now)
            return len(self._entries)

    def _prune_expired(self, now: float) -> None:
        expired = [key for key, entry in self._entries.items() if entry.expires_at <= now]
        for key in expired:
            self._entries.pop(key, None)

    def get(self, key: str) -> CachedResponse | None:
        if self.ttl_seconds <= 0:
            return None
        with self._lock:
            now = self._clock()
            entry = self._entries.get(key)
            if entry is None:
                return None
            if entry.expires_at <= now:
                self._entries.pop(key, None)
                return None
            self._entries.move_to_end(key)
            return entry.response

    def set(self, key: str, response: CachedResponse) -> None:
        if self.ttl_seconds <= 0:
            return
        with self._lock:
            now = self._clock()
            self._prune_expired(now)
            self._entries[key] = _Entry(expires_at=now + self.ttl_seconds, response=response)
            self._entries.move_to_end(key)
            while len(self._entries) > self.max_entries:
                self._entries.popitem(last=False)


def make_cache_key(
    identity_id: str,
    alias: str,
    cache_fields: Mapping[str, Any],
) -> str:
    """Canonical per-identity cache key; excludes stream and metadata."""
    payload = {
        "identity": identity_id,
        "alias": alias,
        "request": cache_fields,
    }
    canonical = json.dumps(
        payload,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()
