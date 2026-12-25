"""Append-only, hash-chained audit log for every gateway decision."""

from __future__ import annotations

import hashlib
import json
import threading
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

GENESIS_HASH = "0" * 64


class AuditChainError(RuntimeError):
    """Raised when an existing audit log cannot be safely extended."""


@dataclass(frozen=True)
class AuditVerification:
    ok: bool
    events: int
    head_hash: str
    error: str | None = None

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def canonical_json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def compute_event_hash(record_without_hash: dict[str, Any]) -> str:
    return hashlib.sha256(canonical_json(record_without_hash).encode("utf-8")).hexdigest()


class AuditLog:
    """Thread-safe JSONL audit chain.

    Each row commits to the previous row's hash, so editing, deleting, or
    reordering an earlier event breaks verification. The file is flushed after
    every append; production deployments should also ship it to a WORM store.
    """

    def __init__(self, path: Path | str) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._seq = 0
        self._last_hash = GENESIS_HASH
        self._load_tail()

    def _load_tail(self) -> None:
        if not self.path.exists():
            return
        verification = verify_audit_log(self.path)
        if not verification.ok:
            raise AuditChainError(
                f"existing audit log failed verification: {verification.error}"
            )
        lines = [line for line in self.path.read_text(encoding="utf-8").splitlines() if line.strip()]
        if not lines:
            return
        last = json.loads(lines[-1])
        if (
            not isinstance(last, dict)
            or not isinstance(last.get("seq"), int)
            or last["seq"] < 1
            or not isinstance(last.get("hash"), str)
            or len(last["hash"]) != 64
        ):
            raise AuditChainError("audit log tail is malformed; refusing to append")
        self._seq = last["seq"]
        self._last_hash = last["hash"]

    @property
    def event_count(self) -> int:
        with self._lock:
            return self._seq

    @property
    def head_hash(self) -> str:
        with self._lock:
            return self._last_hash

    def append(
        self,
        *,
        request_id: str,
        call_id: str,
        agent: str,
        tool: str,
        decision: str,
        reason: str,
        args_redacted: Any,
        meta: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        with self._lock:
            seq = self._seq + 1
            body: dict[str, Any] = {
                "seq": seq,
                "ts": utc_now_iso(),
                "request_id": request_id,
                "call_id": call_id,
                "agent": agent,
                "tool": tool,
                "decision": decision,
                "reason": reason,
                "args_redacted": args_redacted,
                "prev_hash": self._last_hash,
            }
            if meta:
                body["meta"] = meta
            event_hash = compute_event_hash(body)
            record = {**body, "hash": event_hash}
            with self.path.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(record, separators=(",", ":"), ensure_ascii=False) + "\n")
                handle.flush()
            self._seq = seq
            self._last_hash = event_hash
            return record


def verify_audit_log(path: Path | str) -> AuditVerification:
    log_path = Path(path)
    if not log_path.exists():
        return AuditVerification(ok=True, events=0, head_hash=GENESIS_HASH)
    previous = GENESIS_HASH
    events = 0
    try:
        text = log_path.read_text(encoding="utf-8")
    except OSError as exc:
        return AuditVerification(ok=False, events=0, head_hash="", error=f"cannot read audit log: {exc}")
    for line_number, line in enumerate(text.splitlines(), start=1):
        if not line.strip():
            return AuditVerification(
                ok=False,
                events=events,
                head_hash=previous,
                error=f"blank line at line {line_number}",
            )
        try:
            record = json.loads(line)
        except json.JSONDecodeError:
            return AuditVerification(
                ok=False,
                events=events,
                head_hash=previous,
                error=f"invalid JSON at line {line_number}",
            )
        if not isinstance(record, dict) or not isinstance(record.get("hash"), str):
            return AuditVerification(
                ok=False,
                events=events,
                head_hash=previous,
                error=f"malformed record at line {line_number}",
            )
        stored_hash = record["hash"]
        body = {key: value for key, value in record.items() if key != "hash"}
        if record.get("seq") != events + 1:
            return AuditVerification(
                ok=False,
                events=events,
                head_hash=previous,
                error=f"sequence break at line {line_number}",
            )
        if record.get("prev_hash") != previous:
            return AuditVerification(
                ok=False,
                events=events,
                head_hash=previous,
                error=f"hash chain break at line {line_number}",
            )
        expected = compute_event_hash(body)
        if stored_hash != expected:
            return AuditVerification(
                ok=False,
                events=events,
                head_hash=previous,
                error=f"tampered event at line {line_number}",
            )
        previous = stored_hash
        events += 1
    return AuditVerification(ok=True, events=events, head_hash=previous)
