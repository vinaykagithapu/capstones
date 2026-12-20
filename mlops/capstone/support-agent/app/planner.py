"""The planner: deterministic intent routing.

The model writes sentences. The planner decides what is true and what is
allowed. Keeping that split means the evals can assert on structure, and a
model swap only changes wording.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

ORDER_RE = re.compile(r"\b([A-Z]-\d{4})\b")
MONEY_RE = re.compile(r"(?:\$\s*|usd\s*)(\d+(?:\.\d{2})?)|(\d+(?:\.\d{2})?)\s*(?:dollars|usd)", re.I)

INTENTS = (
    "order_status",
    "refund",
    "delivery",
    "warranty",
    "cancel",
    "policy",
    "human",
    "unknown",
)

_KEYWORDS: dict[str, tuple[str, ...]] = {
    "human": ("human", "real person", "representative", "manager", "supervisor", "agent please"),
    "refund": ("refund", "money back", "return", "reimburse", "chargeback"),
    "cancel": ("cancel", "cancellation"),
    "warranty": ("warranty", "defect", "broken", "repair", "faulty"),
    "delivery": ("where is", "track", "tracking", "delivery", "deliver", "arrive", "eta", "shipped", "late"),
    "order_status": ("order status", "my order", "order", "status"),
    "policy": (
        "policy", "window", "how long", "how much", "shipping cost", "shipping fee",
        "express shipping", "standard shipping", "free shipping", "restocking",
    ),
}

ESCALATE_PHRASES = ("lawyer", "legal action", "sue", "injury", "safety", "allergic", "police")

# Intent-conditioned query expansion: retrieval reads the words a customer uses,
# the policy corpus uses the words a retailer writes. Appending the intent's
# vocabulary bridges the two without a vector database.
INTENT_QUERY = {
    "order_status": "order status delivery tracking shipped eta",
    "delivery": "delivery tracking eta shipped",
    "refund": "refund return policy window payment method",
    "cancel": "cancel cancellation processing shipped",
    "warranty": "warranty defect coverage",
    "policy": "shipping cost express free return window policy",
}


@dataclass
class Plan:
    intent: str
    order_id: str | None = None
    amount_cents: int | None = None
    tool_calls: list[tuple[str, dict[str, Any]]] = field(default_factory=list)
    escalate_reason: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {
            "intent": self.intent,
            "order_id": self.order_id,
            "amount_cents": self.amount_cents,
            "tool_calls": [name for name, _ in self.tool_calls],
            "escalate_reason": self.escalate_reason,
        }


def extract_order_id(text: str) -> str | None:
    match = ORDER_RE.search(text.upper())
    return match.group(1) if match else None


def extract_amount_cents(text: str) -> int | None:
    match = MONEY_RE.search(text)
    if not match:
        return None
    raw = match.group(1) or match.group(2)
    return int(round(float(raw) * 100))


def classify(text: str) -> str:
    lowered = text.lower()
    for intent in ("human", "refund", "cancel", "warranty", "order_status", "delivery", "policy"):
        if any(word in lowered for word in _KEYWORDS[intent]):
            return intent
    return "unknown"


def plan(question: str) -> Plan:
    intent = classify(question)
    order_id = extract_order_id(question)
    amount_cents = extract_amount_cents(question) if intent == "refund" else None

    result = Plan(intent=intent, order_id=order_id, amount_cents=amount_cents)

    if any(phrase in question.lower() for phrase in ESCALATE_PHRASES):
        result.escalate_reason = "sensitive_topic"
        return result

    if intent == "human":
        result.escalate_reason = "customer_requested_human"
        result.tool_calls.append(("escalate", {"reason": "customer_requested_human", "order_id": order_id}))
        return result

    if order_id and intent in {"order_status", "delivery", "refund", "cancel", "warranty"}:
        result.tool_calls.append(("lookup_order", {"order_id": order_id}))

    if intent == "refund" and order_id and amount_cents is not None:
        result.tool_calls.append(
            ("draft_refund", {"order_id": order_id, "amount_cents": amount_cents, "reason": "customer_request"})
        )

    return result
