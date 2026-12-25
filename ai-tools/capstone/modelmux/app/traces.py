"""PII-free request traces: metadata and prompt digests only, never content."""

from __future__ import annotations

import copy
import hashlib
import json
import threading
from collections import OrderedDict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


def utc_now_iso() -> str:
    return (
        datetime.now(timezone.utc)
        .isoformat(timespec="milliseconds")
        .replace("+00:00", "Z")
    )


def prompt_digest(messages: list[dict[str, Any]]) -> str:
    canonical = json.dumps(
        messages, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


class TraceLog:
    """Append-only JSONL trace sink (metadata only)."""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self._lock = threading.Lock()
        self.events = 0

    def append(self, record: dict[str, Any]) -> None:
        line = json.dumps(record, separators=(",", ":"), sort_keys=False)
        with self._lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.path.open("a", encoding="utf-8") as handle:
                handle.write(line + "\n")
                handle.flush()
            self.events += 1


class RecentRequests:
    """Bounded in-memory index of recent trace records by request id."""

    def __init__(self, *, max_entries: int = 512) -> None:
        self.max_entries = max_entries
        self._lock = threading.Lock()
        self._records: "OrderedDict[str, dict[str, Any]]" = OrderedDict()

    def put(self, record: dict[str, Any]) -> None:
        request_id = record.get("request_id")
        if not isinstance(request_id, str):
            return
        with self._lock:
            self._records[request_id] = copy.deepcopy(record)
            self._records.move_to_end(request_id)
            while len(self._records) > self.max_entries:
                self._records.popitem(last=False)

    def get(self, request_id: str) -> dict[str, Any] | None:
        with self._lock:
            record = self._records.get(request_id)
            return copy.deepcopy(record) if record is not None else None

    @property
    def count(self) -> int:
        with self._lock:
            return len(self._records)
