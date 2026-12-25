"""FastAPI HTTP surface for modelmux."""

from __future__ import annotations

import json
import re
import secrets
import time
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, PlainTextResponse, StreamingResponse

from .config import Settings
from .errors import json_error
from .gateway import Gateway
from .traces import utc_now_iso
from .validation import RequestValidationError, validate_chat_request

REQUEST_ID_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")


def _reject_constant(token: str) -> Any:
    raise ValueError(f"non-finite JSON number {token!r} is not allowed")


def _nesting_depth(value: Any, limit: int = 8) -> bool:
    if limit < 0:
        return False
    if isinstance(value, dict):
        return all(_nesting_depth(item, limit - 1) for item in value.values())
    if isinstance(value, list):
        return all(_nesting_depth(item, limit - 1) for item in value)
    return True


def _extract_key(request: Request) -> str | None:
    authorization = request.headers.get("authorization", "")
    if authorization.lower().startswith("bearer "):
        token = authorization[7:].strip()
        if token:
            return token
    header_key = request.headers.get("x-api-key")
    if header_key:
        token = header_key.strip()
        if token:
            return token
    return None


def create_app(
    settings: Settings | None = None,
    *,
    gateway: Gateway | None = None,
) -> FastAPI:
    settings = settings or Settings.from_env()
    gateway = gateway or Gateway(settings)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        yield
        await gateway.aclose()

    app = FastAPI(
        title="modelmux",
        version=settings.version,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        lifespan=lifespan,
    )
    app.state.gateway = gateway

    @app.middleware("http")
    async def observe_request(request: Request, call_next):
        provided_id = request.headers.get("x-request-id", "")
        request_id = (
            provided_id
            if REQUEST_ID_RE.fullmatch(provided_id)
            else "req_" + secrets.token_hex(6)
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
                    response = json_error(
                        413,
                        "payload_too_large",
                        f"Request body exceeds {settings.max_body_bytes} bytes.",
                        request_id,
                    )
            if response is None:
                response = await call_next(request)
        except Exception:
            gateway.metrics.inc("errors_total")
            response = json_error(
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
        identity = getattr(request.state, "identity", None)
        if identity:
            access_line["identity"] = identity
        print(json.dumps(access_line, separators=(",", ":")), flush=True)
        return response

    async def read_json_object(
        request: Request, request_id: str
    ) -> tuple[dict[str, Any] | None, JSONResponse | None]:
        raw = await request.body()
        if len(raw) > settings.max_body_bytes:
            gateway.metrics.inc("body_too_large_total")
            return None, json_error(
                413,
                "payload_too_large",
                f"Request body exceeds {settings.max_body_bytes} bytes.",
                request_id,
            )
        if not raw:
            return None, json_error(
                400, "invalid_json", "Request body is empty.", request_id
            )
        try:
            payload = json.loads(raw.decode("utf-8"), parse_constant=_reject_constant)
        except (UnicodeDecodeError, json.JSONDecodeError, ValueError, RecursionError):
            return None, json_error(
                400,
                "invalid_json",
                "Request body must be valid UTF-8 JSON without NaN or Infinity.",
                request_id,
            )
        if not isinstance(payload, dict):
            return None, json_error(
                400,
                "invalid_request",
                "Request body must be a JSON object.",
                request_id,
            )
        if not _nesting_depth(payload):
            return None, json_error(
                400,
                "invalid_request",
                "Request body nesting is too deep (maximum 8 levels).",
                request_id,
            )
        return payload, None

    def authenticate_any(
        request: Request,
    ) -> tuple[Any | None, bool, JSONResponse | None]:
        key = _extract_key(request)
        identity = gateway.authenticate_agent(key)
        if identity is not None:
            request.state.identity = identity.identity_id
            return identity, False, None
        if gateway.is_admin_key(key):
            request.state.identity = "admin"
            return None, True, None
        gateway.metrics.inc("auth_failures_total")
        return (
            None,
            False,
            json_error(
                401,
                "unauthorized",
                "Missing or invalid API key. Use Authorization: Bearer <key>.",
                request.state.request_id,
                headers={"WWW-Authenticate": "Bearer"},
            ),
        )

    @app.get("/healthz")
    def healthz() -> dict[str, Any]:
        return {"status": "ok", "service": "modelmux", "version": settings.version}

    @app.get("/readyz")
    def readyz() -> dict[str, Any]:
        return {
            "status": "ready",
            "service": "modelmux",
            "version": settings.version,
            "aliases": list(settings.model_config.aliases),
            "providers": list(settings.model_config.providers),
            "models": sum(
                len(provider.models)
                for provider in settings.model_config.providers.values()
            ),
            "identities": len(settings.identities),
            "cache_entries": gateway.cache.count,
            "trace_events": gateway.traces.events,
            "circuits": gateway.circuit.snapshot(),
        }

    @app.get("/metrics")
    def metrics() -> PlainTextResponse:
        return PlainTextResponse(
            gateway.metrics.render(
                circuit_snapshot=gateway.circuit.snapshot(),
                cache_entries=gateway.cache.count,
                trace_events=gateway.traces.events,
                version=settings.version,
            ),
            media_type="text/plain; version=0.0.4",
        )

    @app.get("/v1/models")
    def models(request: Request) -> JSONResponse:
        identity, is_admin, auth_error = authenticate_any(request)
        if auth_error is not None:
            return auth_error
        allowed = (
            set(settings.model_config.aliases)
            if is_admin
            else set(identity.aliases)
        )
        data = [
            {
                "id": alias,
                "object": "model",
                "created": 0,
                "owned_by": "modelmux",
            }
            for alias in settings.model_config.aliases
            if alias in allowed
        ]
        return JSONResponse(content={"object": "list", "data": data})

    @app.post("/v1/chat/completions")
    async def chat_completions(request: Request) -> Any:
        request_id: str = request.state.request_id
        key = _extract_key(request)
        identity = gateway.authenticate_agent(key)
        if identity is None:
            gateway.metrics.inc("auth_failures_total")
            return json_error(
                401,
                "unauthorized",
                "Missing or invalid API key. Use Authorization: Bearer <key>.",
                request_id,
                headers={"WWW-Authenticate": "Bearer"},
            )
        request.state.identity = identity.identity_id
        rate = gateway.limiter.consume(identity.identity_id)
        rate_headers = {"X-RateLimit-Remaining": str(rate.remaining)}
        if not rate.allowed:
            gateway.metrics.inc("rate_limited_total")
            return json_error(
                429,
                "rate_limited",
                f"Rate limit exceeded; retry after {rate.retry_after} seconds.",
                request_id,
                headers={**rate_headers, "Retry-After": str(rate.retry_after)},
            )

        payload, parse_error = await read_json_object(request, request_id)
        if parse_error is not None:
            parse_error.headers["X-RateLimit-Remaining"] = rate_headers["X-RateLimit-Remaining"]
            return parse_error
        assert payload is not None
        try:
            chat_request = validate_chat_request(payload)
        except RequestValidationError as exc:
            gateway.metrics.inc_labeled(
                "chat_requests_total", {"outcome": "invalid_request"}
            )
            return json_error(
                exc.status_code,
                exc.code,
                str(exc),
                request_id,
                headers=rate_headers,
            )

        no_cache = request.headers.get("x-modelmux-no-cache", "").strip().lower() in {
            "1",
            "true",
            "yes",
        }
        outcome = await gateway.handle_chat(
            identity, chat_request, request_id, no_cache=no_cache
        )
        headers = {**rate_headers, **outcome.headers}
        if outcome.stream is not None:
            return StreamingResponse(
                outcome.stream,
                status_code=outcome.status_code,
                media_type="text/event-stream",
                headers=headers,
            )
        return JSONResponse(
            status_code=outcome.status_code,
            content=outcome.body,
            headers=headers,
        )

    @app.get("/v1/usage")
    def usage(request: Request) -> JSONResponse:
        identity, is_admin, auth_error = authenticate_any(request)
        if auth_error is not None:
            return auth_error
        request_id = request.state.request_id
        query_identity = request.query_params.get("identity")
        if identity is not None:
            if query_identity and query_identity != identity.identity_id:
                return json_error(
                    403,
                    "admin_required",
                    "Only the admin key may inspect another identity's usage.",
                    request_id,
                )
            return JSONResponse(content=gateway.budget.snapshot(identity.identity_id))
        if query_identity:
            if query_identity not in settings.identities:
                return json_error(
                    404,
                    "unknown_identity",
                    f"Unknown identity '{query_identity}'.",
                    request_id,
                )
            return JSONResponse(content=gateway.budget.snapshot(query_identity))
        return JSONResponse(
            content={
                "period": gateway.budget.current_period(),
                "identities": gateway.budget.all_snapshots(),
            }
        )

    @app.get("/v1/requests/{request_id}")
    def request_detail(request_id: str, request: Request) -> JSONResponse:
        identity, is_admin, auth_error = authenticate_any(request)
        if auth_error is not None:
            return auth_error
        record = gateway.recent.get(request_id)
        if record is None:
            return json_error(
                404,
                "request_not_found",
                f"Request '{request_id}' was not found.",
                request.state.request_id,
            )
        if identity is not None and record.get("identity") != identity.identity_id:
            return json_error(
                404,
                "request_not_found",
                f"Request '{request_id}' was not found.",
                request.state.request_id,
            )
        return JSONResponse(content=record)

    return app


app = create_app()
