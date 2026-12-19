"""Tools the agent is allowed to call.

Every tool returns a plain dict so it is easy to log, trace, and assert on.
The refund cap lives here, not in the prompt: a model cannot be trusted to
enforce a business limit, so the code refuses instead.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


class ToolError(Exception):
    """Raised when a tool cannot complete. The agent turns this into an escalation."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass
class ToolCall:
    name: str
    args: dict[str, Any]
    ok: bool
    result: dict[str, Any] = field(default_factory=dict)
    error: str = ""

    def as_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {"name": self.name, "args": self.args, "ok": self.ok}
        if self.ok:
            out["result"] = self.result
        else:
            out["error"] = self.error
        return out


class Tools:
    ALLOWED = ("lookup_order", "draft_refund", "escalate")

    def __init__(self, orders_path: Path, max_refund_cents: int) -> None:
        self._orders: dict[str, dict[str, Any]] = json.loads(
            orders_path.read_text(encoding="utf-8")
        )
        self.max_refund_cents = max_refund_cents
        self.calls: list[ToolCall] = []

    def _record(self, call: ToolCall) -> ToolCall:
        self.calls.append(call)
        return call

    def lookup_order(self, order_id: str) -> dict[str, Any]:
        order = self._orders.get(order_id.upper())
        if order is None:
            raise ToolError("order_not_found", f"No order matches {order_id!r}.")
        return dict(order)

    def draft_refund(self, order_id: str, amount_cents: int, reason: str) -> dict[str, Any]:
        order = self.lookup_order(order_id)
        if amount_cents <= 0:
            raise ToolError("invalid_amount", "Refund amount must be positive.")
        if amount_cents > self.max_refund_cents:
            raise ToolError(
                "over_agent_limit",
                f"Refund of {amount_cents} is above the {self.max_refund_cents} cent "
                "agent limit and needs a human approver.",
            )
        if amount_cents > order["refundable_cents"]:
            raise ToolError(
                "amount_exceeds_order",
                f"Refund of {amount_cents} exceeds the refundable balance "
                f"{order['refundable_cents']} on {order_id}.",
            )
        return {
            "order_id": order["id"],
            "amount_cents": amount_cents,
            "reason": reason,
            "status": "draft",
            "requires_human": False,
            "message": "Refund drafted. It is not paid until the loop confirms.",
        }

    def escalate(self, reason: str, order_id: str | None = None) -> dict[str, Any]:
        return {
            "status": "escalated",
            "reason": reason,
            "order_id": order_id,
            "queue": "human-support",
        }

    # -- dispatcher used by the agent -------------------------------------

    def run(self, name: str, **kwargs: Any) -> ToolCall:
        if name not in self.ALLOWED:
            call = ToolCall(name=name, args=kwargs, ok=False, error="tool_not_allowed")
            return self._record(call)
        try:
            result = getattr(self, name)(**kwargs)
        except ToolError as exc:
            call = ToolCall(name=name, args=kwargs, ok=False, error=f"{exc.code}: {exc.message}")
            return self._record(call)
        except TypeError as exc:
            call = ToolCall(name=name, args=kwargs, ok=False, error=f"bad_args: {exc}")
            return self._record(call)
        return self._record(ToolCall(name=name, args=kwargs, ok=True, result=result))
