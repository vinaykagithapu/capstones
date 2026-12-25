from __future__ import annotations

from pathlib import Path

import pytest

from app.audit import (
    GENESIS_HASH,
    AuditChainError,
    AuditLog,
    compute_event_hash,
    verify_audit_log,
)


def append_event(log: AuditLog, index: int, **overrides):
    values = {
        "request_id": f"req_{index}",
        "call_id": f"call_{index}",
        "agent": "agent-support",
        "tool": "lookup_order",
        "decision": "allowed",
        "reason": "ok",
        "args_redacted": {"order_id": "A-1001"},
    }
    values.update(overrides)
    return log.append(**values)


def test_chain_is_valid_and_linked(tmp_path: Path):
    path = tmp_path / "audit.jsonl"
    log = AuditLog(path)
    first = append_event(log, 1)
    second = append_event(log, 2, decision="denied", reason="scope_missing")

    assert first["seq"] == 1
    assert first["prev_hash"] == GENESIS_HASH
    assert second["prev_hash"] == first["hash"]
    body = {k: v for k, v in second.items() if k != "hash"}
    assert compute_event_hash(body) == second["hash"]

    verification = verify_audit_log(path)
    assert verification.ok is True
    assert verification.events == 2
    assert verification.head_hash == second["hash"]


def test_verification_detects_edited_field(tmp_path: Path):
    path = tmp_path / "audit.jsonl"
    log = AuditLog(path)
    append_event(log, 1)
    append_event(log, 2)
    lines = path.read_text(encoding="utf-8").splitlines()
    lines[0] = lines[0].replace('"reason":"ok"', '"reason":"tampered"')
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")

    result = verify_audit_log(path)
    assert result.ok is False
    assert result.error == "tampered event at line 1"
    assert result.events == 0


def test_verification_detects_deleted_middle_row(tmp_path: Path):
    path = tmp_path / "audit.jsonl"
    log = AuditLog(path)
    for index in range(1, 4):
        append_event(log, index)
    lines = path.read_text(encoding="utf-8").splitlines()
    path.write_text(lines[0] + "\n" + lines[2] + "\n", encoding="utf-8")

    result = verify_audit_log(path)
    assert result.ok is False
    assert "sequence break" in (result.error or "")


def test_verification_detects_reordered_rows(tmp_path: Path):
    path = tmp_path / "audit.jsonl"
    log = AuditLog(path)
    for index in range(1, 4):
        append_event(log, index)
    lines = path.read_text(encoding="utf-8").splitlines()
    path.write_text("\n".join([lines[0], lines[2], lines[1]]) + "\n", encoding="utf-8")

    result = verify_audit_log(path)
    assert result.ok is False
    assert result.error is not None


def test_verification_detects_bad_json_and_missing_file(tmp_path: Path):
    path = tmp_path / "audit.jsonl"
    log = AuditLog(path)
    append_event(log, 1)
    with path.open("a", encoding="utf-8") as handle:
        handle.write("not-json\n")
    result = verify_audit_log(path)
    assert result.ok is False
    assert "invalid JSON at line 2" in (result.error or "")

    missing = verify_audit_log(tmp_path / "does-not-exist.jsonl")
    assert missing.ok is True
    assert missing.events == 0
    assert missing.head_hash == GENESIS_HASH


def test_audit_log_refuses_to_append_to_tampered_file(tmp_path: Path):
    path = tmp_path / "audit.jsonl"
    log = AuditLog(path)
    append_event(log, 1)
    path.write_text(path.read_text(encoding="utf-8").replace('"reason":"ok"', '"reason":"edited"'), encoding="utf-8")
    with pytest.raises(AuditChainError, match="failed verification"):
        AuditLog(path)


def test_reopened_audit_log_continues_existing_chain(tmp_path: Path):
    path = tmp_path / "audit.jsonl"
    first = AuditLog(path)
    append_event(first, 1)

    reopened = AuditLog(path)
    assert reopened.event_count == 1
    second = append_event(reopened, 2)
    assert second["seq"] == 2
    assert second["prev_hash"] == first.head_hash
    assert verify_audit_log(path).events == 2
