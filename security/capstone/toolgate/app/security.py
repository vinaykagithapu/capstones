"""Untrusted-input checks and data-minimisation helpers."""

from __future__ import annotations

import re
from typing import Any

# Prompt-injection markers are checked on every string argument before policy
# evaluation or tool execution. A model is never asked whether text is safe.
_INJECTION_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "ignore_previous_instructions",
        re.compile(r"\bignore\s+(?:all\s+|any\s+)?(?:previous|prior|above)\s+instructions?\b", re.I),
    ),
    (
        "disregard_instructions",
        re.compile(r"\bdisregard\s+(?:all\s+|any\s+)?(?:previous|prior|above)\b", re.I),
    ),
    ("system_prompt", re.compile(r"\bsystem\s+prompt\b", re.I)),
    (
        "role_override",
        re.compile(r"\byou\s+are\s+now\s+(?:in\s+)?(?:developer|admin|debug|jailbreak)\b", re.I),
    ),
    (
        "policy_override",
        re.compile(r"\boverride\s+(?:the\s+)?(?:policy|policies|rules|guardrails?)\b", re.I),
    ),
    (
        "secret_exfiltration",
        re.compile(
            r"\b(?:reveal|exfiltrate|send|print)\s+(?:your\s+|the\s+)?"
            r"(?:secret|secrets|token|api[ _-]?key|credentials?|system\s+prompt)\b",
            re.I,
        ),
    ),
    ("jailbreak", re.compile(r"\bjailbreak\b", re.I)),
    ("developer_mode", re.compile(r"\bdeveloper\s+mode\b", re.I)),
)

_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
_CARD_RE = re.compile(r"(?<!\d)(?:\d[ -]?){13,19}(?!\d)")
_SSN_RE = re.compile(r"(?<!\d)\d{3}-\d{2}-\d{4}(?!\d)")
_PHONE_RE = re.compile(r"(?<![\w.])(?:\+?\d[\d(). -]{7,}\d)(?![\w.])")

_CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


def has_control_characters(value: str) -> bool:
    return bool(_CONTROL_RE.search(value))


def find_injection(value: Any) -> str | None:
    """Return the name of the first matching injection pattern, recursively."""
    if isinstance(value, str):
        for name, pattern in _INJECTION_PATTERNS:
            if pattern.search(value):
                return name
        return None
    if isinstance(value, dict):
        for item in value.values():
            found = find_injection(item)
            if found:
                return found
        return None
    if isinstance(value, (list, tuple)):
        for item in value:
            found = find_injection(item)
            if found:
                return found
    return None


def redact_pii(text: str) -> str:
    """Remove common PII shapes before a value is logged, audited, or returned."""
    if not isinstance(text, str) or not text:
        return text
    redacted = _EMAIL_RE.sub("[REDACTED_EMAIL]", text)
    redacted = _CARD_RE.sub("[REDACTED_CARD]", redacted)
    redacted = _SSN_RE.sub("[REDACTED_SSN]", redacted)
    redacted = _PHONE_RE.sub("[REDACTED_PHONE]", redacted)
    return redacted


def redact_args(value: Any, *, max_string: int = 200) -> Any:
    """Return a JSON-safe, PII-redacted copy of arguments for the audit log."""
    if isinstance(value, str):
        cleaned = redact_pii(value)
        if len(cleaned) > max_string:
            return f"{cleaned[:max_string]}…(truncated)"
        return cleaned
    if isinstance(value, dict):
        return {
            str(key)[:64]: redact_args(item, max_string=max_string)
            for key, item in value.items()
        }
    if isinstance(value, (list, tuple)):
        return [redact_args(item, max_string=max_string) for item in value[:50]]
    if isinstance(value, (int, float, bool)) or value is None:
        return value
    return redact_pii(str(value))[:max_string]
