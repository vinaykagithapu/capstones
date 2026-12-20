"""HTTP service around the same agent.

    uvicorn app.server:app --host 0.0.0.0 --port 8000

Endpoints:
    GET  /healthz      liveness probe
    GET  /readyz       readiness probe (model + indexed chunks)
    GET  /metrics      Prometheus text metrics
    POST /ask          ask one question
    POST /ask/stream   same answer as Server-Sent Events (stage.start / stage.end / answer)
    POST /feedback     record thumbs up/down for a trace id
"""

from __future__ import annotations

import json
import logging
import os
import queue
import socket
import sys
import threading
import time
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from typing import Any, Literal

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, PlainTextResponse, StreamingResponse
from pydantic import BaseModel, Field

from .agent import Agent, Answer, build_agent
from .config import Config, load_config
from .guardrails import redact
from .metrics import Metrics
from .ratelimit import RateLimiter
from .tracing import JsonlAppender

SERVICE = "support-agent"
SERVED_BY = os.getenv("HOSTNAME") or socket.gethostname()

access_logger = logging.getLogger("support_agent.access")
if not access_logger.handlers:
    _handler = logging.StreamHandler(sys.stdout)
    _handler.setFormatter(logging.Formatter("%(message)s"))
    access_logger.addHandler(_handler)
    access_logger.setLevel(logging.INFO)
    access_logger.propagate = False

# -- runtime state (built lazily so importing the module has no side effects) --

_config: Config | None = None
_agent: Agent | None = None
_limiter: RateLimiter | None = None
_feedback: JsonlAppender | None = None
_metrics = Metrics("support_agent")


def reset_runtime() -> None:
    """Drop cached runtime state. Used by tests."""
    global _config, _agent, _limiter, _feedback, _metrics
    _config = None
    _agent = None
    _limiter = None
    _feedback = None
    _metrics = Metrics("support_agent")


def get_config() -> Config:
    global _config
    if _config is None:
        _config = load_config()
    return _config


def get_agent() -> Agent:
    global _agent
    if _agent is None:
        _agent = build_agent(get_config())
    return _agent


def get_limiter() -> RateLimiter | None:
    global _limiter
    if _limiter is None:
        rpm = get_config().rate_limit_rpm
        if rpm <= 0:
            return None
        _limiter = RateLimiter(rpm)
    return _limiter


def get_feedback() -> JsonlAppender:
    global _feedback
    if _feedback is None:
        _feedback = JsonlAppender(get_config().trace_dir / "feedback.jsonl")
    return _feedback


@asynccontextmanager
async def lifespan(_: FastAPI):
    config = get_config()
    agent = get_agent()
    limiter = get_limiter()
    access_logger.info(
        json.dumps(
            {
                "event": "startup",
                "service": SERVICE,
                "served_by": SERVED_BY,
                "provider": config.provider,
                "model": config.model,
                "chunks": len(agent.retriever.chunks),
                "auth_required": config.auth_required,
                "rate_limit_rpm": config.rate_limit_rpm,
                "rate_limiter": limiter is not None,
            },
            sort_keys=True,
        )
    )
    yield
    access_logger.info(json.dumps({"event": "shutdown", "service": SERVICE}, sort_keys=True))


app = FastAPI(
    title=SERVICE,
    version="2.0.0",
    description="Production-grade LLMOps capstone: guarded support agent with observability.",
    lifespan=lifespan,
)


class AskRequest(BaseModel):
    question: str = Field(min_length=1, max_length=2000)


class FeedbackRequest(BaseModel):
    trace_id: str = Field(min_length=1, max_length=64)
    rating: Literal["up", "down"]
    comment: str = Field(default="", max_length=500)


# -- access control ------------------------------------------------------------


def _client_key(request: Request) -> str:
    supplied = request.headers.get("x-api-key")
    if supplied:
        return f"key:{supplied}"
    host = request.headers.get("x-forwarded-for", "").split(",")[0].strip()
    if not host and request.client is not None:
        host = request.client.host
    return f"ip:{host or 'unknown'}"


def check_access(request: Request, *, consume_rate: bool) -> JSONResponse | None:
    config = get_config()
    supplied = request.headers.get("x-api-key", "")
    if config.auth_required:
        import hmac

        valid = any(hmac.compare_digest(supplied, key) for key in config.api_keys)
        if not valid:
            _metrics.inc("auth_failures")
            return JSONResponse(
                status_code=401,
                content={
                    "error": "unauthorized",
                    "message": "Missing or invalid X-API-Key header.",
                },
                headers={"WWW-Authenticate": "ApiKey"},
            )
    if consume_rate:
        limiter = get_limiter()
        if limiter is not None:
            allowed, retry_after = limiter.allow(_client_key(request))
            if not allowed:
                _metrics.inc("rate_limited")
                seconds = max(1, int(retry_after + 0.999))
                return JSONResponse(
                    status_code=429,
                    content={
                        "error": "rate_limited",
                        "message": "Too many requests. Retry after the indicated seconds.",
                        "retry_after_seconds": seconds,
                    },
                    headers={"Retry-After": str(seconds)},
                )
    return None


def _account(answer: Answer) -> None:
    if answer.escalated:
        _metrics.inc("escalations")
    if answer.blocked:
        _metrics.inc("blocked")
    if answer.degraded:
        _metrics.inc("fallbacks")


def _provider_stats() -> dict[str, int]:
    llm = get_agent().llm
    stats = getattr(llm, "stats", None)
    if callable(stats):
        return stats()
    return {}


# -- structured access log + request id + latency histogram -------------------


def _log_access(
    *,
    request_id: str,
    request: Request,
    status: int,
    duration_ms: float,
) -> None:
    access_logger.info(
        json.dumps(
            {
                "event": "request",
                "request_id": request_id,
                "method": request.method,
                "path": request.url.path,
                "status": status,
                "duration_ms": round(duration_ms, 2),
                "served_by": SERVED_BY,
            },
            sort_keys=True,
        )
    )


@app.middleware("http")
async def observe(request: Request, call_next):
    request_id = request.headers.get("x-request-id") or f"req_{uuid.uuid4().hex[:12]}"
    request.state.request_id = request_id
    start = time.perf_counter()
    _metrics.enter()
    try:
        response = await call_next(request)
    except Exception:
        _metrics.leave()
        duration_ms = (time.perf_counter() - start) * 1000
        _metrics.inc("errors")
        _metrics.observe_latency(duration_ms)
        _log_access(
            request_id=request_id,
            request=request,
            status=500,
            duration_ms=duration_ms,
        )
        raise
    _metrics.leave()
    duration_ms = (time.perf_counter() - start) * 1000
    _metrics.observe_latency(duration_ms)
    if response.status_code >= 500:
        _metrics.inc("errors")
    _log_access(
        request_id=request_id,
        request=request,
        status=response.status_code,
        duration_ms=duration_ms,
    )
    response.headers["X-Request-ID"] = request_id
    response.headers["X-Served-By"] = SERVED_BY
    return response


# -- endpoints -----------------------------------------------------------------


@app.get("/healthz")
def healthz() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/readyz")
def readyz() -> dict[str, Any]:
    agent = get_agent()
    config = get_config()
    return {
        "status": "ready",
        "model": agent.llm.model,
        "provider": config.provider,
        "chunks": len(agent.retriever.chunks),
        "auth_required": config.auth_required,
        "rate_limit_rpm": config.rate_limit_rpm,
    }


@app.get("/metrics", response_class=PlainTextResponse)
def metrics() -> str:
    return _metrics.render_prometheus(extra=_provider_stats())


@app.post("/ask")
def ask(payload: AskRequest, request: Request):
    denied = check_access(request, consume_rate=True)
    if denied is not None:
        return denied
    _metrics.inc("requests")
    answer = get_agent().answer(payload.question)
    _account(answer)
    return answer.as_dict()


@app.post("/ask/stream")
async def ask_stream(payload: AskRequest, request: Request):
    denied = check_access(request, consume_rate=True)
    if denied is not None:
        return denied
    _metrics.inc("requests")
    _metrics.inc("stream_requests")

    def event_stream():
        events: "queue.Queue[dict[str, Any] | None]" = queue.Queue()

        def worker() -> None:
            try:
                answer = get_agent().answer(payload.question, on_event=events.put)
                _account(answer)
                events.put({"type": "answer", "answer": answer.as_dict()})
            except Exception:
                _metrics.inc("errors")
                events.put(
                    {
                        "type": "error",
                        "error": "internal_error",
                        "message": "The request failed. Check the server log with the request id.",
                    }
                )
            finally:
                events.put(None)

        threading.Thread(target=worker, name="ask-stream", daemon=True).start()
        while True:
            item = events.get()
            if item is None:
                break
            yield f"event: {item['type']}\ndata: {json.dumps(item, sort_keys=True)}\n\n"

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
            "X-Request-ID": getattr(request.state, "request_id", ""),
            "X-Served-By": SERVED_BY,
        },
    )


@app.post("/feedback", status_code=201)
def feedback(payload: FeedbackRequest, request: Request):
    denied = check_access(request, consume_rate=False)
    if denied is not None:
        return denied
    record = {
        "received_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "trace_id": payload.trace_id,
        "rating": payload.rating,
        "comment": redact(payload.comment),
        "request_id": getattr(request.state, "request_id", ""),
    }
    get_feedback().write(record)
    return {"status": "recorded", "trace_id": payload.trace_id, "rating": payload.rating}
