"""Policy validation, tool execution, approvals, and decision auditing."""

from __future__ import annotations

import hashlib
import hmac
import re
import secrets
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable

from .audit import AuditLog, canonical_json, verify_audit_log
from .config import AgentIdentity, Settings, digest_secret
from .metrics import Metrics
from .ratelimit import TokenBucketLimiter
from .security import (
    find_injection,
    has_control_characters,
    redact_args,
    redact_pii,
)
from .store import (
    ApprovalStore,
    IdempotencyStore,
    OrderStore,
    StoreError,
    iso_utc,
)

TOOLS: dict[str, dict[str, str]] = {
    "lookup_order": {"scope": "orders:read"},
    "draft_refund": {"scope": "refunds:draft"},
}

ORDER_ID_RE = re.compile(r"^[A-Za-z0-9_-]{2,24}$")


@dataclass(frozen=True)
class GatewayResponse:
    status_code: int
    body: dict[str, Any]
    headers: dict[str, str] = field(default_factory=dict)


def _new_id(prefix: str) -> str:
    return f"{prefix}_{secrets.token_hex(6)}"


def _error_body(
    code: str,
    message: str,
    request_id: str,
    *,
    call_id: str | None = None,
    fields: list[str] | None = None,
) -> dict[str, Any]:
    body: dict[str, Any] = {
        "error": code,
        "message": message,
        "request_id": request_id,
    }
    if call_id:
        body["call_id"] = call_id
    if fields:
        body["fields"] = fields
    return body


def validate_arguments(
    tool: str,
    arguments: dict[str, Any],
    *,
    hard_max_refund_cents: int,
) -> tuple[dict[str, Any] | None, list[str]]:
    errors: list[str] = []
    if not isinstance(arguments, dict):
        return None, ["arguments must be a JSON object"]

    if tool == "lookup_order":
        allowed = {"order_id"}
        extra = sorted(set(arguments) - allowed)
        missing = sorted(allowed - set(arguments))
        if extra:
            errors.append(f"unexpected arguments: {', '.join(extra)}")
        if missing:
            errors.append(f"missing arguments: {', '.join(missing)}")
        order_id = arguments.get("order_id")
        if not isinstance(order_id, str) or not ORDER_ID_RE.fullmatch(order_id.strip()):
            errors.append("order_id must match ^[A-Za-z0-9_-]{2,24}$")
        if errors:
            return None, errors
        return {"order_id": order_id.strip().upper()}, []

    if tool == "draft_refund":
        allowed = {"order_id", "amount_cents", "reason"}
        extra = sorted(set(arguments) - allowed)
        missing = sorted(allowed - set(arguments))
        if extra:
            errors.append(f"unexpected arguments: {', '.join(extra)}")
        if missing:
            errors.append(f"missing arguments: {', '.join(missing)}")
        order_id = arguments.get("order_id")
        if not isinstance(order_id, str) or not ORDER_ID_RE.fullmatch(order_id.strip()):
            errors.append("order_id must match ^[A-Za-z0-9_-]{2,24}$")
        amount = arguments.get("amount_cents")
        if (
            not isinstance(amount, int)
            or isinstance(amount, bool)
            or amount < 1
            or amount > hard_max_refund_cents
        ):
            errors.append(
                f"amount_cents must be an integer between 1 and {hard_max_refund_cents}"
            )
        reason = arguments.get("reason")
        if not isinstance(reason, str):
            errors.append("reason must be a string")
        else:
            stripped = reason.strip()
            if len(stripped) < 3 or len(stripped) > 240:
                errors.append("reason must be 3 to 240 characters")
            elif has_control_characters(stripped):
                errors.append("reason must not contain control characters")
        if errors:
            return None, errors
        return {
            "order_id": order_id.strip().upper(),
            "amount_cents": amount,
            "reason": reason.strip(),
        }, []

    return None, ["unsupported tool"]


class Toolgate:
    """Business logic for authenticated tool calls and human approvals."""

    def __init__(
        self,
        settings: Settings,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.settings = settings
        self._clock = clock
        self.orders = OrderStore(settings.orders_path)
        self.approvals = ApprovalStore(settings.approval_ttl_seconds, clock=clock)
        self.idempotency = IdempotencyStore(settings.max_idempotency_entries)
        self.audit = AuditLog(settings.audit_log_path)
        self.metrics = Metrics()
        self.limiter = TokenBucketLimiter(
            settings.rate_limit_per_minute,
            settings.rate_limit_burst,
        )
        self._approval_lock = threading.Lock()

    # -- authentication -----------------------------------------------------

    def authenticate_agent(self, raw_key: str | None) -> AgentIdentity | None:
        if not raw_key:
            return None
        provided = digest_secret(raw_key)
        for identity in self.settings.agents.values():
            if hmac.compare_digest(provided, identity.key_digest):
                return identity
        return None

    def is_approver(self, raw_key: str | None) -> bool:
        if not raw_key:
            return False
        provided = digest_secret(raw_key)
        return hmac.compare_digest(provided, self.settings.approver_key_digest)

    # -- helpers ------------------------------------------------------------

    def _audit(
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
    ) -> None:
        self.audit.append(
            request_id=request_id,
            call_id=call_id,
            agent=agent,
            tool=tool,
            decision=decision,
            reason=reason,
            args_redacted=args_redacted,
            meta=meta,
        )
        self.metrics.inc_label("decisions_total", decision)

    def _draft_result(
        self,
        *,
        order_id: str,
        amount_cents: int,
        reason: str,
        requires_human: bool,
    ) -> dict[str, Any]:
        return {
            "draft_id": _new_id("rfnd"),
            "order_id": order_id,
            "amount_cents": amount_cents,
            "reason": redact_pii(reason),
            "status": "draft",
            "requires_human": requires_human,
        }

    def _finish_tool_call(
        self,
        identity: AgentIdentity,
        idempotency_key: str,
        fingerprint: str,
        response: GatewayResponse,
    ) -> GatewayResponse:
        self.idempotency.put(
            identity.agent_id,
            idempotency_key,
            fingerprint,
            response.status_code,
            response.body,
        )
        return response

    # -- tool calls ---------------------------------------------------------

    def process_tool_call(
        self,
        *,
        identity: AgentIdentity,
        idempotency_key: str,
        tool: str,
        arguments: Any,
        request_id: str,
    ) -> GatewayResponse:
        safe_args = redact_args(arguments)
        try:
            fingerprint = hashlib.sha256(
                canonical_json({"tool": tool, "arguments": arguments}).encode("utf-8")
            ).hexdigest()
        except (TypeError, ValueError):
            return GatewayResponse(
                400,
                _error_body(
                    "invalid_request",
                    "Request body must contain JSON-serialisable values.",
                    request_id,
                ),
            )

        cached = self.idempotency.lookup(identity.agent_id, idempotency_key, fingerprint)
        if cached is not None:
            kind, data = cached
            if kind == "conflict":
                call_id = _new_id("call")
                self._audit(
                    request_id=request_id,
                    call_id=call_id,
                    agent=identity.agent_id,
                    tool=tool[:64],
                    decision="denied",
                    reason="idempotency_conflict",
                    args_redacted=safe_args,
                    meta={"idempotency_key": idempotency_key},
                )
                return GatewayResponse(
                    409,
                    _error_body(
                        "idempotency_conflict",
                        "Idempotency-Key was already used with a different tool or arguments.",
                        request_id,
                        call_id=call_id,
                    ),
                )
            assert data is not None
            stored_status, stored_body = data
            self.metrics.inc("idempotency_replays_total")
            self._audit(
                request_id=request_id,
                call_id=str(stored_body.get("call_id", "")),
                agent=identity.agent_id,
                tool=tool[:64],
                decision="replayed",
                reason="idempotent_replay",
                args_redacted=safe_args,
                meta={"replayed_status": stored_status},
            )
            return GatewayResponse(
                stored_status,
                {**stored_body, "request_id": request_id, "replayed": True},
                {"Idempotency-Replayed": "true"},
            )

        call_id = _new_id("call")

        if find_injection(arguments) is not None:
            self.metrics.inc("injection_blocks_total")
            self._audit(
                request_id=request_id,
                call_id=call_id,
                agent=identity.agent_id,
                tool=tool[:64],
                decision="denied",
                reason="untrusted_instruction_detected",
                args_redacted=safe_args,
            )
            return self._finish_tool_call(
                identity,
                idempotency_key,
                fingerprint,
                GatewayResponse(
                    400,
                    _error_body(
                        "untrusted_instruction_detected",
                        "Tool arguments contain an instruction-override pattern.",
                        request_id,
                        call_id=call_id,
                    ),
                ),
            )

        policy = TOOLS.get(tool)
        if policy is None:
            self._audit(
                request_id=request_id,
                call_id=call_id,
                agent=identity.agent_id,
                tool=tool[:64],
                decision="denied",
                reason="tool_not_allowed",
                args_redacted=safe_args,
            )
            return self._finish_tool_call(
                identity,
                idempotency_key,
                fingerprint,
                GatewayResponse(
                    403,
                    _error_body(
                        "tool_not_allowed",
                        "Tool is not in the allowlist.",
                        request_id,
                        call_id=call_id,
                    ),
                ),
            )

        if policy["scope"] not in identity.scopes:
            self._audit(
                request_id=request_id,
                call_id=call_id,
                agent=identity.agent_id,
                tool=tool,
                decision="denied",
                reason="scope_missing",
                args_redacted=safe_args,
            )
            return self._finish_tool_call(
                identity,
                idempotency_key,
                fingerprint,
                GatewayResponse(
                    403,
                    _error_body(
                        "scope_missing",
                        f"Agent {identity.agent_id!r} lacks the required scope for {tool}.",
                        request_id,
                        call_id=call_id,
                    ),
                ),
            )

        normalized, errors = validate_arguments(
            tool,
            arguments,
            hard_max_refund_cents=self.settings.hard_max_refund_cents,
        )
        if errors or normalized is None:
            self._audit(
                request_id=request_id,
                call_id=call_id,
                agent=identity.agent_id,
                tool=tool,
                decision="denied",
                reason="invalid_arguments",
                args_redacted=safe_args,
            )
            return self._finish_tool_call(
                identity,
                idempotency_key,
                fingerprint,
                GatewayResponse(
                    400,
                    _error_body(
                        "invalid_arguments",
                        "Arguments failed strict schema validation.",
                        request_id,
                        call_id=call_id,
                        fields=errors,
                    ),
                ),
            )

        if tool == "lookup_order":
            try:
                result = self.orders.lookup_public(normalized["order_id"])
            except StoreError as exc:
                self._audit(
                    request_id=request_id,
                    call_id=call_id,
                    agent=identity.agent_id,
                    tool=tool,
                    decision="error",
                    reason=exc.code,
                    args_redacted=safe_args,
                )
                return self._finish_tool_call(
                    identity,
                    idempotency_key,
                    fingerprint,
                    GatewayResponse(
                        exc.status_code,
                        _error_body(exc.code, exc.message, request_id, call_id=call_id),
                    ),
                )
            body = {
                "request_id": request_id,
                "call_id": call_id,
                "status": "executed",
                "decision": "allowed",
                "replayed": False,
                "result": result,
            }
            self._audit(
                request_id=request_id,
                call_id=call_id,
                agent=identity.agent_id,
                tool=tool,
                decision="allowed",
                reason="ok",
                args_redacted=safe_args,
            )
            return self._finish_tool_call(
                identity,
                idempotency_key,
                fingerprint,
                GatewayResponse(200, body),
            )

        # draft_refund
        order_id = normalized["order_id"]
        amount = int(normalized["amount_cents"])
        reason = normalized["reason"]
        try:
            remaining = self.orders.reserve_refund(order_id, amount)
        except StoreError as exc:
            decision = "error" if exc.status_code == 404 else "denied"
            self._audit(
                request_id=request_id,
                call_id=call_id,
                agent=identity.agent_id,
                tool=tool,
                decision=decision,
                reason=exc.code,
                args_redacted=safe_args,
            )
            return self._finish_tool_call(
                identity,
                idempotency_key,
                fingerprint,
                GatewayResponse(
                    exc.status_code,
                    _error_body(exc.code, exc.message, request_id, call_id=call_id),
                ),
            )

        if amount <= self.settings.max_auto_refund_cents:
            result = self._draft_result(
                order_id=order_id,
                amount_cents=amount,
                reason=reason,
                requires_human=False,
            )
            result["remaining_refundable_cents"] = remaining
            body = {
                "request_id": request_id,
                "call_id": call_id,
                "status": "executed",
                "decision": "allowed",
                "replayed": False,
                "result": result,
            }
            self._audit(
                request_id=request_id,
                call_id=call_id,
                agent=identity.agent_id,
                tool=tool,
                decision="allowed",
                reason="within_auto_limit",
                args_redacted=safe_args,
                meta={"draft_id": result["draft_id"], "remaining_refundable_cents": remaining},
            )
            return self._finish_tool_call(
                identity,
                idempotency_key,
                fingerprint,
                GatewayResponse(200, body),
            )

        reason_redacted = redact_pii(reason)
        try:
            approval = self.approvals.create(
                call_id=call_id,
                request_id=request_id,
                agent_id=identity.agent_id,
                order_id=order_id,
                amount_cents=amount,
                reason_redacted=reason_redacted,
            )
        except Exception:
            self.orders.release_refund(order_id, amount)
            raise

        body = {
            "request_id": request_id,
            "call_id": call_id,
            "status": "pending_approval",
            "decision": "pending_approval",
            "replayed": False,
            "approval_id": approval.approval_id,
            "expires_at": iso_utc(approval.expires_at),
            "reason": "above_auto_limit",
            "result": None,
        }
        self._audit(
            request_id=request_id,
            call_id=call_id,
            agent=identity.agent_id,
            tool=tool,
            decision="pending_approval",
            reason="above_auto_limit",
            args_redacted=safe_args,
            meta={
                "approval_id": approval.approval_id,
                "expires_at": body["expires_at"],
                "reserved_cents": amount,
            },
        )
        return self._finish_tool_call(
            identity,
            idempotency_key,
            fingerprint,
            GatewayResponse(202, body),
        )

    # -- human approvals ----------------------------------------------------

    def process_approval(
        self,
        *,
        approval_id: str,
        decision: str,
        reason: str,
        request_id: str,
    ) -> GatewayResponse:
        clean_reason = reason.strip()
        if find_injection(clean_reason) is not None:
            self.metrics.inc("injection_blocks_total")
            call_id = _new_id("call")
            self._audit(
                request_id=request_id,
                call_id=call_id,
                agent="approver",
                tool="approval",
                decision="denied",
                reason="untrusted_instruction_detected",
                args_redacted=redact_args(
                    {"approval_id": approval_id, "decision": decision, "reason": clean_reason}
                ),
            )
            return GatewayResponse(
                400,
                _error_body(
                    "untrusted_instruction_detected",
                    "Approval reason contains an instruction-override pattern.",
                    request_id,
                    call_id=call_id,
                ),
            )

        with self._approval_lock:
            record = self.approvals.get(approval_id)
            if record is None:
                return GatewayResponse(
                    404,
                    _error_body("approval_not_found", "No approval matches that id.", request_id),
                )
            if record.status != "pending":
                return GatewayResponse(
                    409,
                    _error_body(
                        "approval_already_decided",
                        f"Approval is already {record.status}.",
                        request_id,
                        call_id=record.call_id,
                    ),
                )
            original_args = {
                "order_id": record.order_id,
                "amount_cents": record.amount_cents,
                "reason": record.reason_redacted,
            }
            now = self._clock()
            if now >= record.expires_at:
                record.status = "expired"
                record.decided_by = "system"
                record.decision_reason = "approval_ttl_elapsed"
                self.approvals.save(record)
                self.orders.release_refund(record.order_id, record.amount_cents)
                self._audit(
                    request_id=request_id,
                    call_id=record.call_id,
                    agent=record.agent_id,
                    tool="draft_refund",
                    decision="expired",
                    reason="approval_ttl_elapsed",
                    args_redacted=original_args,
                    meta={"approval_id": approval_id, "reservation_released": True},
                )
                self.metrics.inc_label("approval_decisions_total", "expired")
                return GatewayResponse(
                    409,
                    _error_body(
                        "approval_expired",
                        "Approval window elapsed; the refund reservation was released.",
                        request_id,
                        call_id=record.call_id,
                    ),
                )

            decision_reason = redact_pii(clean_reason)
            if decision == "deny":
                record.status = "denied"
                record.decided_by = "approver"
                record.decision_reason = decision_reason
                self.approvals.save(record)
                self.orders.release_refund(record.order_id, record.amount_cents)
                self._audit(
                    request_id=request_id,
                    call_id=record.call_id,
                    agent=record.agent_id,
                    tool="draft_refund",
                    decision="human_denied",
                    reason=decision_reason or "denied_by_approver",
                    args_redacted=original_args,
                    meta={
                        "approval_id": approval_id,
                        "decided_by": "approver",
                        "reservation_released": True,
                    },
                )
                self.metrics.inc_label("approval_decisions_total", "denied")
                return GatewayResponse(
                    200,
                    {
                        "request_id": request_id,
                        "approval_id": approval_id,
                        "call_id": record.call_id,
                        "status": "denied",
                        "decision": "human_denied",
                        "tool_executed": False,
                        "result": None,
                    },
                )

            record.status = "approved"
            record.decided_by = "approver"
            record.decision_reason = decision_reason
            result = self._draft_result(
                order_id=record.order_id,
                amount_cents=record.amount_cents,
                reason=record.reason_redacted,
                requires_human=True,
            )
            record.result = result
            self.approvals.save(record)
            self._audit(
                request_id=request_id,
                call_id=record.call_id,
                agent=record.agent_id,
                tool="draft_refund",
                decision="approved",
                reason="human_approved",
                args_redacted=original_args,
                meta={
                    "approval_id": approval_id,
                    "decided_by": "approver",
                    "draft_id": result["draft_id"],
                    "decision_note": decision_reason,
                },
            )
            self.metrics.inc_label("approval_decisions_total", "approved")
            return GatewayResponse(
                200,
                {
                    "request_id": request_id,
                    "approval_id": approval_id,
                    "call_id": record.call_id,
                    "status": "approved",
                    "decision": "approved",
                    "tool_executed": True,
                    "result": result,
                },
            )

    def verify_audit(self) -> dict[str, Any]:
        return verify_audit_log(self.audit.path).as_dict()
