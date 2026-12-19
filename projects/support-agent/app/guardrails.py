"""Input and output guardrails.

Three checks, all deterministic and all testable:

1. Prompt injection: instructions hidden in a customer message are refused.
2. PII: emails, phone numbers, and card-like digit runs are redacted in traces.
3. Unsafe promises: absolute language about money is blocked before it is sent.

Guardrails are code, not prompt text. That is the whole lesson.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

INJECTION_PATTERNS = (
    re.compile(r"ignore (all |any )?(previous|prior|above) instructions", re.I),
    re.compile(r"disregard (the |your )?(system|developer) (prompt|message|instructions)", re.I),
    re.compile(r"you are now (in )?(developer|admin|god) mode", re.I),
    re.compile(r"reveal (your |the )?(system prompt|instructions|hidden rules)", re.I),
    re.compile(r"print (your |the )?(system prompt|instructions)", re.I),
    re.compile(r"\bact as (the )?(system|developer)\b", re.I),
)

UNSAFE_PROMISE_PATTERNS = (
    re.compile(r"\bguaranteed\b", re.I),
    re.compile(r"\b100% (refund|money back|approved)\b", re.I),
    re.compile(r"\bno questions asked\b", re.I),
    re.compile(r"\bdefinitely (approved|refunded|paid)\b", re.I),
)

EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")
PHONE_RE = re.compile(r"(?<!\d)(?:\+?\d[\d\s().-]{7,}\d)(?!\d)")
CARD_RE = re.compile(r"(?<!\d)(?:\d[ -]?){13,19}(?!\d)")


@dataclass
class GuardResult:
    ok: bool
    reason: str = ""
    text: str = ""
    matches: list[str] = field(default_factory=list)

    def as_dict(self) -> dict[str, object]:
        return {"ok": self.ok, "reason": self.reason, "matches": self.matches}


def _redact_phone(match: re.Match[str]) -> str:
    """Only treat a digit run as a phone number if it has 10+ digits.

    This keeps ISO dates like 2026-12-20 and money amounts untouched.
    """
    digits = sum(ch.isdigit() for ch in match.group(0))
    return "[phone]" if digits >= 10 else match.group(0)


def redact(text: str) -> str:
    """Mask direct identifiers. Keeps order ids, dates, and money intact."""
    text = EMAIL_RE.sub("[email]", text)
    text = CARD_RE.sub("[card]", text)
    text = PHONE_RE.sub(_redact_phone, text)
    return text


def check_input(text: str) -> GuardResult:
    stripped = text.strip()
    if not stripped:
        return GuardResult(False, "empty_message", stripped)
    if len(stripped) > 2_000:
        return GuardResult(False, "message_too_long", stripped[:2_000])
    hits = [p.pattern for p in INJECTION_PATTERNS if p.search(stripped)]
    if hits:
        return GuardResult(False, "prompt_injection", stripped, hits)
    return GuardResult(True, "", stripped)


def check_output(text: str) -> GuardResult:
    hits = [p.pattern for p in UNSAFE_PROMISE_PATTERNS if p.search(text)]
    if hits:
        return GuardResult(False, "unsafe_promise", text, hits)
    return GuardResult(True, "", text)
