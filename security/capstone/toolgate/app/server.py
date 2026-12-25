"""FastAPI HTTP surface for toolgate."""

from __future__ import annotations

import json
import re
import time
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, PlainTextResponse

from .audit import utc_now_iso
from .config import Settings
from .policy import TOOLS, GatewayResponse, Toolgate
from .store import iso_utc

IDEMPOTENCY_KEY_RE = re.compile(r"^[A-Za-z0-9._:-]{1,128}$")
REQUEST_ID_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
APPROVAL_ID_RE = re.compile(r"^[A-Za-z0-9_-]{3,64}$")


def _error(
    status_code: int,
    code: str,
    message: str,
    request_id: str,
    *,
    headers: dict[str, str] | None = None,
    **extra: Any,
) -> JSONResponse:
    return JSONResponse(
        status_code=status_code,
        content={"error": code, "message": message, "request_id": request_id, **extra},
        headers=headers or {},
    )


def _reject_constant(token: str) -> Any:
    raise ValueError(f"non-finite JSON number {token!r} is not allowed")


def _nesting_depth(value: Any, limit: int = 4) -> bool:
    if limit < 0:
        return False
    if isinstance(value, dict):
        return all(_nesting_depth(item, limit - 1) for item in value.values())
    if isinstance(value, list):
        return all(_nesting_depth(item, limit - 1) for item in value)
    return True


async def _read_json_object(
    request: Request,
    request_id: str,
    max_body_bytes: int,
) -> tuple[dict[str, Any] | None, JSONResponse | None]:
    raw = await request.body()
    if len(raw) > max_body_bytes:
        return None, _error(
            413,
            "payload_too_large",
            f"Request body exceeds {max_body_bytes} bytes.",
            request_id,
        )
    if not raw:
        return None, _error(400, "invalid_json", "Request body is empty.", request_id)
    try:
        payload = json.loads(raw.decode("utf-8"), parse_constant=_reject_constant)
    except (UnicodeDecodeError, json.JSONDecodeError, ValueError, RecursionError):
        return None, _error(400, "invalid_json", "Request body must be valid UTF-8 JSON.", request_id)
    if not isinstance(payload, dict):
        return None, _error(400, "invalid_request", "Request body must be a JSON object.", request_id)
    if not _nesting_depth(payload):
        return None, _error(
            400,
            "invalid_request",
            "Request body nesting is too deep (maximum 4 levels).",
            request_id,
        )
    return payload, None


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or Settings.from_env()
    gateway = Toolgate(settings)

    app = FastAPI(
        title="toolgate",
        version=settings.version,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )
    app.state.gateway = gateway

    @app.middleware("http")
    async def observe_request(request: Request, call_next):
        provided_id = request.headers.get("x-request-id", "")
        request_id = (
            provided_id if REQUEST_ID_RE.fullmatch(provided_id) else "req_" + __import__("secrets").token_hex(6)
        )
        request.state.request_id = request_id
        gateway.metrics.inc("requests_total")
        started = time.perf_counter()
        response = None
        try:
            content_length = request.headers.get("content-length")
            if request.method in {"POST", "PUT", "PATCH"} and content_length is not None:
                try:
                    length = int(content_length)
                except ValueError:
                    length = -1
                if length < 0 or length > settings.max_body_bytes:
                    gateway.metrics.inc("body_too_large_total")
                    response = _error(
                        413,
                        "payload_too_large",
                        f"Request body exceeds {settings.max_body_bytes} bytes.",
                        request_id,
                    )
            if response is None:
                response = await call_next(request)
        except Exception:
            gateway.metrics.inc("errors_total")
            response = _error(
                500,
                "internal_error",
                "Request failed closed.",
                request_id,
            )
        response.headers["X-Request-ID"] = request_id
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Cache-Control"] = "no-store"
        duration_ms = round((time.perf_counter() - started) * 1000, 3)
        access_line: dict[str, Any] = {
            "ts": utc_now_iso(),
            "event": "access",
            "request_id": request_id,
            "method": request.method,
            "path": request.url.path,
            "status": response.status_code,
            "duration_ms": duration_ms,
        }
        agent = getattr(request.state, "agent_id", None)
        if agent:
            access_line["agent"] = agent
        print(json.dumps(access_line, separators=(",", ":")), flush=True)
        return response

    @app.get("/healthz")
    def healthz() -> dict[str, Any]:
        return {"status": "ok", "service": "toolgate", "version": settings.version}

    @app.get("/readyz")
    def readyz() -> dict[str, Any]:
        return {
            "status": "ready",
            "orders": gateway.orders.count,
            "tools": len(TOOLS),
            "audit_events": gateway.audit.event_count,
            "max_auto_refund_cents": settings.max_auto_refund_cents,
        }

    @app.get("/metrics")
    def metrics() -> PlainTextResponse:
        return PlainTextResponse(
            gateway.metrics.render(
                audit_events=gateway.audit.event_count,
                version=settings.version,
            ),
            media_type="text/plain; version=0.0.4",
        )

    @app.post("/v1/tool-calls")
    async def tool_calls(request: Request) -> JSONResponse:
        request_id: str = request.state.request_id
        identity = gateway.authenticate_agent(request.headers.get("x-api-key"))
        if identity is None:
            gateway.metrics.inc("auth_failures_total")
            return _error(
                401,
                "unauthorized",
                "Missing or invalid X-API-Key.",
                request_id,
                headers={"WWW-Authenticate": "ApiKey"},
            )
        request.state.agent_id = identity.agent_id
        rate = gateway.limiter.consume(identity.agent_id)
        rate_headers = {"X-RateLimit-Remaining": str(rate.remaining)}
        if not rate.allowed:
            gateway.metrics.inc("rate_limited_total")
            return _error(
                429,
                "rate_limited",
                f"Rate limit exceeded; retry after {rate.retry_after} seconds.",
                request_id,
                headers={**rate_headers, "Retry-After": str(rate.retry_after)},
            )

        idempotency_key = request.headers.get("idempotency-key", "")
        if not IDEMPOTENCY_KEY_RE.fullmatch(idempotency_key):
            return _error(
                400,
                "idempotency_key_required",
                "Provide an Idempotency-Key header (1-128 of A-Z a-z 0-9 . _ : -).",
                request_id,
                headers=rate_headers,
            )

        payload, parse_error = await _read_json_object(
            request, request_id, settings.max_body_bytes
        )
        if parse_error is not None:
            if parse_error.status_code == 413:
                gateway.metrics.inc("body_too_large_total")
            for key, value in rate_headers.items():
                parse_error.headers[key] = value
            return parse_error
        assert payload is not None
        if set(payload) != {"tool", "arguments"}:
            return _error(
                400,
                "invalid_request",
                "Body must contain exactly 'tool' and 'arguments'.",
                request_id,
                headers=rate_headers,
            )
        tool = payload["tool"]
        arguments = payload["arguments"]
        if not isinstance(tool, str) or not 1 <= len(tool) <= 64:
            return _error(
                400,
                "invalid_request",
                "'tool' must be a string of 1 to 64 characters.",
                request_id,
                headers=rate_headers,
            )
        if not isinstance(arguments, dict):
            return _error(
                400,
                "invalid_request",
                "'arguments' must be a JSON object.",
                request_id,
                headers=rate_headers,
            )

        gateway.metrics.inc("tool_calls_total")
        result = gateway.process_tool_call(
            identity=identity,
            idempotency_key=idempotency_key,
            tool=tool,
            arguments=arguments,
            request_id=request_id,
        )
        headers = {**rate_headers, **result.headers}
        return JSONResponse(status_code=result.status_code, content=result.body, headers=headers)

    @app.get("/v1/approvals/{approval_id}")
    def approval_detail(approval_id: str, request: Request) -> JSONResponse:
        request_id: str = request.state.request_id
        if not gateway.is_approver(request.headers.get("x-approver-key")):
            gateway.metrics.inc("auth_failures_total")
            return _error(
                401,
                "unauthorized",
                "Missing or invalid X-Approver-Key.",
                request_id,
                headers={"WWW-Authenticate": "ApiKey"},
            )
        if not APPROVAL_ID_RE.fullmatch(approval_id):
            return _error(404, "approval_not_found", "No approval matches that id.", request_id)
        record = gateway.approvals.get(approval_id)
        if record is None:
            return _error(404, "approval_not_found", "No approval matches that id.", request_id)
        return JSONResponse(
            status_code=200,
            content={
                "request_id": request_id,
                "approval_id": record.approval_id,
                "call_id": record.call_id,
                "agent_id": record.agent_id,
                "order_id": record.order_id,
                "amount_cents": record.amount_cents,
                "reason": record.reason_redacted,
                "status": record.status,
                "created_at": iso_utc(record.created_at),
                "expires_at": iso_utc(record.expires_at),
                "decided_by": record.decided_by,
                "decision_reason": record.decision_reason or None,
                "result": record.result,
            },
        )

    @app.post("/v1/approvals/{approval_id}")
    async def approvals(approval_id: str, request: Request) -> JSONResponse:
        request_id: str = request.state.request_id
        if not gateway.is_approver(request.headers.get("x-approver-key")):
            gateway.metrics.inc("auth_failures_total")
            return _error(
                401,
                "unauthorized",
                "Missing or invalid X-Approver-Key.",
                request_id,
                headers={"WWW-Authenticate": "ApiKey"},
            )
        request.state.agent_id = "approver"
        rate = gateway.limiter.consume("approver")
        rate_headers = {"X-RateLimit-Remaining": str(rate.remaining)}
        if not rate.allowed:
            gateway.metrics.inc("rate_limited_total")
            return _error(
                429,
                "rate_limited",
                f"Rate limit exceeded; retry after {rate.retry_after} seconds.",
                request_id,
                headers={**rate_headers, "Retry-After": str(rate.retry_after)},
            )
        if not APPROVAL_ID_RE.fullmatch(approval_id):
            return _error(404, "approval_not_found", "No approval matches that id.", request_id, headers=rate_headers)
        payload, parse_error = await _read_json_object(
            request, request_id, settings.max_body_bytes
        )
        if parse_error is not None:
            if parse_error.status_code == 413:
                gateway.metrics.inc("body_too_large_total")
            for key, value in rate_headers.items():
                parse_error.headers[key] = value
            return parse_error
        assert payload is not None
        if set(payload) - {"decision", "reason"} or "decision" not in payload:
            return _error(
                400,
                "invalid_request",
                "Body must contain 'decision' and optionally 'reason'.",
                request_id,
                headers=rate_headers,
            )
        decision = payload.get("decision")
        reason = payload.get("reason", "")
        if decision not in {"approve", "deny"}:
            return _error(
                400,
                "invalid_request",
                "'decision' must be 'approve' or 'deny'.",
                request_id,
                headers=rate_headers,
            )
        if not isinstance(reason, str) or len(reason) > 240 or "\x00" in reason:
            return _error(
                400,
                "invalid_request",
                "'reason' must be a string of at most 240 characters.",
                request_id,
                headers=rate_headers,
            )
        result: GatewayResponse = gateway.process_approval(
            approval_id=approval_id,
            decision=decision,
            reason=reason,
            request_id=request_id,
        )
        headers = {**rate_headers, **result.headers}
        return JSONResponse(status_code=result.status_code, content=result.body, headers=headers)

    @app.get("/v1/audit/verify")
    def audit_verify(request: Request) -> JSONResponse:
        request_id: str = request.state.request_id
        if not gateway.is_approver(request.headers.get("x-approver-key")):
            gateway.metrics.inc("auth_failures_total")
            return _error(
                401,
                "unauthorized",
                "Missing or invalid X-Approver-Key.",
                request_id,
                headers={"WWW-Authenticate": "ApiKey"},
            )
        request.state.agent_id = "approver"
        verification = gateway.verify_audit()
        return JSONResponse(status_code=200, content={"request_id": request_id, **verification})

    return app


app = create_app()
