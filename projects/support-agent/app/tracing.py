"""Tracing and cost accounting.

One JSON object per request, one JSONL file per process. Every answer carries a
trace id, so a customer complaint can be replayed instead of guessed at.
"""

from __future__ import annotations

import json
import threading
import time
import uuid
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterator

# USD per 1M tokens. Fake provider is free; real providers can be filled in.
PRICES: dict[str, tuple[float, float]] = {
    "fake-policy-v1": (0.0, 0.0),
    "gpt-4o-mini": (0.15, 0.60),
    "gpt-4.1-mini": (0.40, 1.60),
}


def price_for(model: str, prompt_tokens: int, completion_tokens: int) -> float:
    inp, out = PRICES.get(model, (0.0, 0.0))
    return round((prompt_tokens * inp + completion_tokens * out) / 1_000_000, 8)


@dataclass
class Span:
    name: str
    started_at: float
    attributes: dict[str, Any] = field(default_factory=dict)
    ended_at: float = 0.0

    @property
    def duration_ms(self) -> float:
        end = self.ended_at or time.perf_counter()
        return round((end - self.started_at) * 1000, 2)

    def as_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "duration_ms": self.duration_ms,
            "attributes": self.attributes,
        }


class Trace:
    def __init__(self, question: str) -> None:
        self.id = f"tr_{uuid.uuid4().hex[:12]}"
        self.started_at = time.perf_counter()
        self.question = question
        self.spans: list[Span] = []
        self.attributes: dict[str, Any] = {}

    @contextmanager
    def span(self, name: str, **attributes: Any) -> Iterator[Span]:
        span = Span(name=name, started_at=time.perf_counter(), attributes=dict(attributes))
        try:
            yield span
        finally:
            span.ended_at = time.perf_counter()
            self.spans.append(span)

    def finish(self, **attributes: Any) -> dict[str, Any]:
        self.attributes.update(attributes)
        return {
            "trace_id": self.id,
            "question": self.question,
            "duration_ms": round((time.perf_counter() - self.started_at) * 1000, 2),
            "spans": [s.as_dict() for s in self.spans],
            **self.attributes,
        }


class TraceSink:
    """Append-only JSONL writer. Safe for the threaded server."""

    def __init__(self, trace_dir: Path) -> None:
        self.dir = trace_dir
        self.dir.mkdir(parents=True, exist_ok=True)
        self.path = self.dir / "traces.jsonl"
        self._lock = threading.Lock()

    def write(self, record: dict[str, Any]) -> None:
        line = json.dumps(record, sort_keys=True)
        with self._lock:
            with self.path.open("a", encoding="utf-8") as handle:
                handle.write(line + "\n")
