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
from typing import Any, Callable, Iterator

from .guardrails import redact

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
    def __init__(
        self,
        question: str,
        on_event: Callable[[dict[str, Any]], None] | None = None,
    ) -> None:
        self.id = f"tr_{uuid.uuid4().hex[:12]}"
        self.started_at = time.perf_counter()
        self.question = question
        self.spans: list[Span] = []
        self.attributes: dict[str, Any] = {}
        self.on_event = on_event

    def _emit(self, event: dict[str, Any]) -> None:
        if self.on_event is not None:
            self.on_event(event)

    @contextmanager
    def span(self, name: str, **attributes: Any) -> Iterator[Span]:
        span = Span(name=name, started_at=time.perf_counter(), attributes=dict(attributes))
        self._emit({"type": "stage.start", "stage": name})
        try:
            yield span
        finally:
            span.ended_at = time.perf_counter()
            self.spans.append(span)
            self._emit(
                {
                    "type": "stage.end",
                    "stage": name,
                    "duration_ms": span.duration_ms,
                }
            )

    def finish(self, **attributes: Any) -> dict[str, Any]:
        self.attributes.update(attributes)
        return {
            "trace_id": self.id,
            "question": self.question,
            "duration_ms": round((time.perf_counter() - self.started_at) * 1000, 2),
            "spans": [s.as_dict() for s in self.spans],
            **self.attributes,
        }


class JsonlAppender:
    """Append-only JSONL writer that is safe across threads."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()

    def write(self, record: dict[str, Any]) -> None:
        line = json.dumps(record, sort_keys=True)
        with self._lock:
            with self.path.open("a", encoding="utf-8") as handle:
                handle.write(line + "\n")


def _redact_value(value: Any) -> Any:
    """Mask direct identifiers in every string of a record before it is stored."""
    if isinstance(value, str):
        return redact(value)
    if isinstance(value, dict):
        return {key: _redact_value(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_redact_value(item) for item in value]
    return value


class TraceSink(JsonlAppender):
    """Per-request trace records in traces/traces.jsonl (redacted on write)."""

    def __init__(self, trace_dir: Path) -> None:
        super().__init__(trace_dir / "traces.jsonl")

    def write(self, record: dict[str, Any]) -> None:
        super().write(_redact_value(record))
