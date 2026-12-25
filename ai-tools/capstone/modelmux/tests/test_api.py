from __future__ import annotations

import asyncio
import json
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, AsyncIterator, Mapping

from app.config import DEMO_ADMIN_KEY, DEMO_API_KEYS, ApiIdentity, Settings
from app.gateway import Gateway
from app.providers import Completion, Provider, ProviderError, StreamEvent

from .conftest import auth, chat_body


def parse_sse(raw: str) -> tuple[list[dict[str, Any]], str, str]:
    events: list[dict[str, Any]] = []
    content: list[str] = []
    for line in raw.splitlines():
        if not line.startswith("data:"):
            continue
        data = line[5:].strip()
        if data == "[DONE]":
            continue
        event = json.loads(data)
        events.append(event)
        choices = event.get("choices")
        if isinstance(choices, list) and choices:
            delta = choices[0].get("delta", {})
            if isinstance(delta, dict) and isinstance(delta.get("content"), str):
                content.append(delta["content"])
    final = next(
        (event for event in reversed(events) if isinstance(event.get("modelmux"), dict)),
        {},
    )
    return events, "".join(content), raw.rstrip().endswith("data: [DONE]")


def test_health_readiness_and_metrics_need_no_auth(make_client, make_settings) -> None:
    settings = make_settings()
    client = make_client(settings)
    health = client.get("/healthz")
    assert health.status_code == 200
    assert health.json() == {"status": "ok", "service": "modelmux", "version": "1.0.0"}
    assert health.headers["X-Content-Type-Options"] == "nosniff"
    assert health.headers["Cache-Control"] == "no-store"
    assert health.headers["X-Request-ID"].startswith("req_")

    ready = client.get("/readyz")
    assert ready.status_code == 200
    body = ready.json()
    assert body["status"] == "ready"
    assert body["aliases"] == ["coding", "fast", "reasoning", "local"]
    assert body["providers"] == ["orbit", "tessera", "local"]
    assert body["models"] == 5
    assert body["identities"] == 3
    assert body["cache_entries"] == 0 and body["trace_events"] == 0
    assert body["circuits"] == {}

    metrics = client.get("/metrics")
    assert metrics.status_code == 200
    assert metrics.headers["content-type"].startswith("text/plain")
    assert "modelmux_build_info{version=\"1.0.0\"} 1" in metrics.text
    assert "modelmux_requests_total 3" in metrics.text
    assert "modelmux_cache_entries 0" in metrics.text


def test_auth_envelopes_request_ids_and_x_api_key(make_client) -> None:
    client = make_client()
    response = client.post("/v1/chat/completions", json=chat_body())
    assert response.status_code == 401
    assert response.headers["WWW-Authenticate"] == "Bearer"
    assert response.headers["X-Request-ID"].startswith("req_")
    body = response.json()
    assert body["error"]["type"] == "authentication_error"
    assert body["error"]["code"] == "unauthorized"
    assert body["error"]["param"] is None
    assert "Bearer" in body["error"]["message"]
    assert body["request_id"] == response.headers["X-Request-ID"]

    wrong = client.post(
        "/v1/chat/completions",
        headers=auth("mm_agent_wrong_key"),
        json=chat_body(),
    )
    assert wrong.status_code == 401

    echoed = client.post(
        "/v1/chat/completions",
        headers={**auth(), "X-Request-ID": "client-id_1.2"},
        json=chat_body(temperature=0.5),
    )
    assert echoed.status_code == 200
    assert echoed.headers["X-Request-ID"] == "client-id_1.2"
    assert echoed.json()["modelmux"]["request_id"] == "client-id_1.2"

    replaced = client.post(
        "/v1/chat/completions",
        headers={**auth(), "X-Request-ID": "bad id with spaces"},
        json=chat_body(temperature=0.5),
    )
    assert replaced.status_code == 200
    assert replaced.headers["X-Request-ID"].startswith("req_")
    assert replaced.headers["X-Request-ID"] != "bad id with spaces"

    x_api_key = client.get("/v1/models", headers={"X-API-Key": "mm_agent_local_demo"})
    assert x_api_key.status_code == 200

    metrics = client.get("/metrics").text
    assert "modelmux_auth_failures_total 2" in metrics


def test_models_are_scoped_per_identity(make_client) -> None:
    client = make_client()
    builder = client.get("/v1/models", headers=auth())
    assert [item["id"] for item in builder.json()["data"]] == [
        "coding",
        "fast",
        "reasoning",
    ]
    assert all(item["object"] == "model" and item["owned_by"] == "modelmux" for item in builder.json()["data"])
    edge = client.get("/v1/models", headers=auth("mm_agent_local_demo"))
    assert [item["id"] for item in edge.json()["data"]] == ["local"]
    admin = client.get("/v1/models", headers=auth(DEMO_ADMIN_KEY))
    assert [item["id"] for item in admin.json()["data"]] == [
        "coding",
        "fast",
        "reasoning",
        "local",
    ]
    missing = client.get("/v1/models")
    assert missing.status_code == 401


def test_chat_completion_success_shape_headers_and_trace(make_client, make_settings) -> None:
    settings = make_settings()
    client = make_client(settings)
    response = client.post(
        "/v1/chat/completions",
        headers={**auth(), "X-Request-ID": "trace-shape"},
        json=chat_body(
            model="coding",
            messages=[{"role": "user", "content": "write a parser for csv"}],
            temperature=0,
            max_tokens=64,
        ),
    )
    assert response.status_code == 200
    body = response.json()
    assert body["object"] == "chat.completion"
    assert body["id"].startswith("chatcmpl_")
    assert body["model"] == "orbit-pro"
    assert body["choices"][0]["index"] == 0
    assert body["choices"][0]["finish_reason"] == "stop"
    assert body["choices"][0]["message"]["role"] == "assistant"
    assert body["choices"][0]["message"]["content"].startswith("[orbit/orbit-pro]")
    usage = body["usage"]
    assert usage["prompt_tokens"] > 0 and usage["completion_tokens"] > 0
    assert usage["total_tokens"] == usage["prompt_tokens"] + usage["completion_tokens"]
    assert body["modelmux"] == {
        "request_id": "trace-shape",
        "alias": "coding",
        "provider": "orbit",
        "model": "orbit-pro",
        "fallback_used": False,
        "attempts": 1,
        "cost_cents": 1,
        "cached": False,
    }
    assert response.headers["X-ModelMux-Alias"] == "coding"
    assert response.headers["X-ModelMux-Provider"] == "orbit"
    assert response.headers["X-ModelMux-Model"] == "orbit-pro"
    assert response.headers["X-ModelMux-Fallback"] == "false"
    assert response.headers["X-ModelMux-Cache"] == "miss"
    assert response.headers["X-ModelMux-Cost-Cents"] == "1"

    trace = client.get("/v1/requests/trace-shape", headers=auth())
    assert trace.status_code == 200
    record = trace.json()
    assert record["request_id"] == "trace-shape"
    assert record["identity"] == "builder"
    assert record["alias"] == "coding"
    assert record["stream"] is False
    assert record["outcome"] == "success"
    assert record["status_code"] == 200
    assert record["provider"] == "orbit" and record["model"] == "orbit-pro"
    assert record["fallback_used"] is False
    assert record["cached"] is False
    assert record["attempt_count"] == 1
    assert record["attempts"][0]["outcome"] == "success"
    assert record["prompt_tokens"] == usage["prompt_tokens"]
    assert record["completion_tokens"] == usage["completion_tokens"]
    assert record["cost_cents"] == 1
    assert len(record["prompt_sha256"]) == 64
    assert record["message_count"] == 1
    assert "parser" not in json.dumps(record).lower()

    trace_path: Path = settings.trace_log_path
    raw = trace_path.read_text(encoding="utf-8")
    lines = [json.loads(line) for line in raw.splitlines()]
    assert len(lines) == 1 and lines[0]["request_id"] == "trace-shape"
    assert "parser" not in raw.lower()

    # other agents cannot read another identity's trace; admin can
    assert client.get("/v1/requests/trace-shape", headers=auth("mm_agent_local_demo")).status_code == 404
    assert client.get("/v1/requests/trace-shape", headers=auth(DEMO_ADMIN_KEY)).status_code == 200
    assert client.get("/v1/requests/unknown-id", headers=auth()).status_code == 404


def test_fallback_and_circuit_breaker_lifecycle(make_settings, make_client, tmp_path) -> None:
    now = [0.0]

    def clock() -> float:
        return now[0]

    settings = make_settings(circuit_failure_threshold=3, circuit_cooldown_seconds=30)
    gateway = Gateway(settings, clock_monotonic=clock)
    client = make_client(settings, gateway)

    # three primary failures are masked by the local fallback
    for index in range(3):
        response = client.post(
            "/v1/chat/completions",
            headers=auth(),
            json=chat_body(
                model="fast",
                messages=[{"role": "user", "content": f"fuel [[fail:orbit]] {index}"}],
                temperature=0.5,
            ),
        )
        assert response.status_code == 200
        body = response.json()["modelmux"]
        assert body["provider"] == "local"
        assert body["model"] == "local-small"
        assert body["fallback_used"] is True
        assert body["attempts"] == 2
        assert body["cost_cents"] == 0
        assert response.headers["X-ModelMux-Fallback"] == "true"

    ready = client.get("/readyz").json()
    assert ready["circuits"]["orbit"]["state"] == "open"
    assert ready["circuits"]["orbit"]["failures"] == 3

    # while open, orbit is skipped entirely
    skipped = client.post(
        "/v1/chat/completions",
        headers=auth(),
        json=chat_body(
            model="fast",
            messages=[{"role": "user", "content": "skip primary"}],
            temperature=0.5,
        ),
    )
    assert skipped.status_code == 200
    body = skipped.json()["modelmux"]
    assert body["provider"] == "local" and body["attempts"] == 2
    assert body["fallback_used"] is True

    trace = client.get(f"/v1/requests/{skipped.headers['X-Request-ID']}", headers=auth()).json()
    assert trace["attempts"][0]["outcome"] == "circuit_open"

    # after the cooldown the half-open probe succeeds and closes the circuit
    now[0] = 30.0
    recovered = client.post(
        "/v1/chat/completions",
        headers=auth(),
        json=chat_body(
            model="fast",
            messages=[{"role": "user", "content": "primary recovered"}],
            temperature=0.5,
        ),
    )
    assert recovered.status_code == 200
    body = recovered.json()["modelmux"]
    assert body["provider"] == "orbit" and body["model"] == "orbit-lite"
    assert body["fallback_used"] is False
    assert client.get("/readyz").json()["circuits"]["orbit"]["state"] == "closed"

    metrics = client.get("/metrics").text
    assert 'modelmux_fallbacks_total 4' in metrics
    assert 'modelmux_provider_attempts_total{model="orbit-lite",outcome="circuit_open",provider="orbit"} 1' in metrics or (
        'modelmux_provider_attempts_total{provider="orbit",model="orbit-lite",outcome="circuit_open"} 1' in metrics
    )


def test_circuit_half_open_failure_reopens(make_settings, make_client) -> None:
    now = [0.0]
    settings = make_settings(circuit_failure_threshold=1, circuit_cooldown_seconds=10)
    gateway = Gateway(settings, clock_monotonic=lambda: now[0])
    client = make_client(settings, gateway)
    first = client.post(
        "/v1/chat/completions",
        headers=auth("mm_agent_local_demo"),
        json=chat_body(
            model="local",
            messages=[{"role": "user", "content": "[[fail:local]]"}],
            temperature=0.5,
        ),
    )
    assert first.status_code == 503
    assert first.json()["error"]["code"] == "all_providers_failed"
    assert first.json()["error"]["type"] == "api_error"

    blocked = client.post(
        "/v1/chat/completions",
        headers=auth("mm_agent_local_demo"),
        json=chat_body(
            model="local",
            messages=[{"role": "user", "content": "healthy but circuit open"}],
            temperature=0.5,
        ),
    )
    assert blocked.status_code == 503
    assert blocked.json()["error"]["code"] == "all_providers_unavailable"

    now[0] = 10.0
    half_open = client.post(
        "/v1/chat/completions",
        headers=auth("mm_agent_local_demo"),
        json=chat_body(
            model="local",
            messages=[{"role": "user", "content": "[[fail:local]] again"}],
            temperature=0.5,
        ),
    )
    assert half_open.status_code == 503
    assert half_open.json()["error"]["code"] == "all_providers_failed"
    assert gateway.circuit.snapshot()["local"]["state"] == "open"


def test_budget_rejection_and_zero_price_calls(make_settings, make_client) -> None:
    api_keys = {
        **DEMO_API_KEYS,
        "zero": {"key": "mm_agent_zero_demo", "aliases": ["local"], "budget_cents": 0},
    }
    settings = make_settings(api_keys=api_keys)
    client = make_client(settings)

    first = client.post(
        "/v1/chat/completions",
        headers=auth("mm_agent_probe_demo"),
        json=chat_body(temperature=0.5),
    )
    assert first.status_code == 200
    assert first.json()["modelmux"]["cost_cents"] == 1

    second = client.post(
        "/v1/chat/completions",
        headers=auth("mm_agent_probe_demo"),
        json=chat_body(temperature=0.5),
    )
    assert second.status_code == 402
    body = second.json()
    assert body["error"]["code"] == "budget_exceeded"
    assert body["error"]["type"] == "billing_error"
    assert body["budget"]["spent_cents"] == 1
    assert body["budget"]["budget_cents"] == 1
    assert body["budget"]["remaining_cents"] == 0
    assert second.headers["X-ModelMux-Budget-Remaining-Cents"] == "0"

    usage = client.get("/v1/usage", headers=auth("mm_agent_probe_demo"))
    assert usage.status_code == 200
    assert usage.json()["spent_cents"] == 1
    assert usage.json()["reserved_cents"] == 0
    assert usage.json()["remaining_cents"] == 0

    # zero-price calls remain allowed even on a zero budget
    free = client.post(
        "/v1/chat/completions",
        headers=auth("mm_agent_zero_demo"),
        json=chat_body(
            model="local",
            messages=[{"role": "user", "content": "local is free"}],
            temperature=0.5,
        ),
    )
    assert free.status_code == 200
    assert free.json()["modelmux"]["cost_cents"] == 0
    zero_usage = client.get("/v1/usage", headers=auth("mm_agent_zero_demo")).json()
    assert zero_usage["spent_cents"] == 0
    assert zero_usage["budget_cents"] == 0
    assert zero_usage["remaining_cents"] == 0

    scope = client.post(
        "/v1/chat/completions",
        headers=auth("mm_agent_zero_demo"),
        json=chat_body(),
    )
    assert scope.status_code == 403
    assert scope.json()["error"]["code"] == "model_scope_denied"

    unknown = client.post(
        "/v1/chat/completions",
        headers=auth(),
        json=chat_body(model="does-not-exist"),
    )
    assert unknown.status_code == 404
    assert unknown.json()["error"]["code"] == "model_not_found"

    metrics = client.get("/metrics").text
    assert "modelmux_budget_rejections_total 1" in metrics


def test_cache_hit_bypass_and_sampling_bypass(make_client) -> None:
    client = make_client()
    payload = chat_body( temperature=0)
    first = client.post("/v1/chat/completions", headers=auth(), json=payload)
    assert first.status_code == 200
    assert first.headers["X-ModelMux-Cache"] == "miss"
    assert first.json()["modelmux"]["cached"] is False
    assert first.headers["X-ModelMux-Cost-Cents"] == "1"
    first_usage = first.json()["usage"]

    second = client.post("/v1/chat/completions", headers=auth(), json=payload)
    assert second.status_code == 200
    body = second.json()
    assert body["modelmux"]["cached"] is True
    assert body["modelmux"]["cost_cents"] == 0
    assert body["modelmux"]["attempts"] == 0
    assert body["modelmux"]["provider"] == "orbit"
    assert body["usage"] == first_usage
    assert second.headers["X-ModelMux-Cache"] == "hit"
    assert second.headers["X-ModelMux-Cost-Cents"] == "0"

    bypass = client.post(
        "/v1/chat/completions",
        headers={**auth(), "X-ModelMux-No-Cache": "true"},
        json=payload,
    )
    assert bypass.status_code == 200
    assert bypass.headers["X-ModelMux-Cache"] == "bypass"
    assert bypass.json()["modelmux"]["cached"] is False
    assert bypass.json()["modelmux"]["cost_cents"] == 1

    sampling = chat_body(temperature=0.5)
    one = client.post("/v1/chat/completions", headers=auth(), json=sampling)
    two = client.post("/v1/chat/completions", headers=auth(), json=sampling)
    assert one.headers["X-ModelMux-Cache"] == "bypass"
    assert two.headers["X-ModelMux-Cache"] == "bypass"
    assert one.json()["modelmux"]["cached"] is False
    assert two.json()["modelmux"]["cached"] is False

    # cache keys are isolated per identity
    other = client.post(
        "/v1/chat/completions",
        headers=auth("mm_agent_probe_demo"),
        json=payload,
    )
    assert other.status_code == 200
    assert other.json()["modelmux"]["cached"] is False
    assert other.headers["X-ModelMux-Cache"] == "miss"

    builder_usage = client.get("/v1/usage", headers=auth()).json()
    # one miss + one bypass + two samples = 4 cents; the cache hit was free
    assert builder_usage["spent_cents"] == 4
    assert builder_usage["reserved_cents"] == 0

    metrics = client.get("/metrics").text
    assert "modelmux_cache_hits_total 1" in metrics
    assert "modelmux_errors_total 0" in metrics


def test_streaming_sse_success_fallback_and_trace(make_settings, make_client, tmp_path) -> None:
    settings = make_settings()
    client = make_client(settings)
    with client.stream(
        "POST",
        "/v1/chat/completions",
        headers={**auth(), "X-Request-ID": "stream-ok"},
        json=chat_body(
            model="fast",
            messages=[{"role": "user", "content": "stream a tiny poem"}],
            stream=True,
        ),
    ) as response:
        raw = "".join(response.iter_text())
        assert response.status_code == 200
        assert response.headers["content-type"].startswith("text/event-stream")
        assert response.headers["X-ModelMux-Provider"] == "orbit"
        assert response.headers["X-ModelMux-Cache"] == "bypass"
        assert response.headers["X-Accel-Buffering"] == "no"
    events, content, done = parse_sse(raw)
    assert done is True
    assert content.startswith("[orbit/orbit-lite]")
    assert events[0]["choices"][0]["delta"] == {"role": "assistant"}
    final = events[-1]
    assert final["modelmux"] == {
        "request_id": "stream-ok",
        "alias": "fast",
        "provider": "orbit",
        "model": "orbit-lite",
        "fallback_used": False,
        "attempts": 1,
        "cost_cents": 1,
        "cached": False,
    }
    assert final["choices"][0]["finish_reason"] == "stop"
    assert final["usage"]["total_tokens"] > 0
    assert all(event["object"] == "chat.completion.chunk" for event in events)

    trace = client.get("/v1/requests/stream-ok", headers=auth()).json()
    assert trace["outcome"] == "success"
    assert trace["stream"] is True
    assert trace["provider"] == "orbit"
    assert trace["attempts"][0]["outcome"] == "success"
    assert trace["cost_cents"] == 1
    assert "poem" not in json.dumps(trace).lower()

    # failure before the first chunk falls back without breaking the SSE stream
    with client.stream(
        "POST",
        "/v1/chat/completions",
        headers={**auth(), "X-Request-ID": "stream-fallback"},
        json=chat_body(
            model="fast",
            messages=[{"role": "user", "content": "stream [[fail:orbit]] please"}],
            stream=True,
        ),
    ) as fallback:
        raw_fallback = "".join(fallback.iter_text())
        assert fallback.status_code == 200
        assert fallback.headers["X-ModelMux-Provider"] == "local"
        assert fallback.headers["X-ModelMux-Fallback"] == "true"
    events, content, done = parse_sse(raw_fallback)
    assert done is True
    assert content.startswith("[local/local-small]")
    assert events[-1]["modelmux"]["fallback_used"] is True
    assert events[-1]["modelmux"]["attempts"] == 2
    assert events[-1]["modelmux"]["cost_cents"] == 0

    trace = client.get("/v1/requests/stream-fallback", headers=auth()).json()
    assert trace["fallback_used"] is True
    assert [a["outcome"] for a in trace["attempts"]] == ["error", "success"]


def test_stream_errors_before_first_byte_timeout_falls_back(make_settings, make_client) -> None:
    class SlowStreamProvider(Provider):
        name = "orbit"

        async def complete(self, model, messages, options):
            raise AssertionError("not used")  # pragma: no cover

        async def stream(self, model, messages, options) -> AsyncIterator[StreamEvent]:
            await asyncio.sleep(0.3)
            yield StreamEvent(content="too late")  # pragma: no cover

        async def aclose(self) -> None:
            return None

    settings = make_settings(provider_timeout_ms=50)
    gateway = Gateway(settings)
    gateway.providers["orbit"] = SlowStreamProvider()
    client = make_client(settings, gateway)
    response = client.post(
        "/v1/chat/completions",
        headers=auth(),
        json=chat_body(
            model="fast",
            messages=[{"role": "user", "content": "slow primary"}],
            stream=True,
        ),
    )
    assert response.status_code == 200
    events, content, done = parse_sse(response.text)
    assert done is True
    assert content.startswith("[local/local-small]")
    assert events[-1]["modelmux"]["provider"] == "local"
    assert events[-1]["modelmux"]["fallback_used"] is True
    assert gateway.circuit.snapshot()["orbit"]["failures"] == 1


def test_non_retryable_provider_error_does_not_fall_back(make_settings, make_client) -> None:
    class RejectingProvider(Provider):
        name = "orbit"

        async def complete(self, model, messages, options):
            raise ProviderError(
                "provider_rejected",
                "Provider rejected the request.",
                status_code=502,
                retryable=False,
            )

        async def aclose(self) -> None:
            return None

    settings = make_settings()
    gateway = Gateway(settings)
    gateway.providers["orbit"] = RejectingProvider()
    client = make_client(settings, gateway)
    response = client.post(
        "/v1/chat/completions",
        headers=auth(),
        json=chat_body(
            model="fast",
            messages=[{"role": "user", "content": "rejected"}],
            temperature=0.5,
        ),
    )
    assert response.status_code == 502
    body = response.json()
    assert body["error"]["code"] == "provider_rejected"
    assert body["error"]["type"] == "api_error"
    assert gateway.budget.snapshot("builder")["spent_cents"] == 0
    assert gateway.budget.snapshot("builder")["reserved_cents"] == 0
    trace = client.get(f"/v1/requests/{response.headers['X-Request-ID']}", headers=auth()).json()
    assert trace["attempt_count"] == 1
    assert trace["attempts"][0]["outcome"] == "error"


def test_stream_interrupted_mid_stream(make_settings, make_client) -> None:
    class BrokenMidStreamProvider(Provider):
        name = "orbit"

        async def complete(self, model, messages, options):
            raise AssertionError("not used")  # pragma: no cover

        async def stream(self, model, messages, options) -> AsyncIterator[StreamEvent]:
            yield StreamEvent(content="partial chunk ")
            raise ProviderError(
                "provider_stream_error",
                "Provider stream broke midway.",
                status_code=502,
                retryable=True,
            )

        async def aclose(self) -> None:
            return None

    settings = make_settings()
    gateway = Gateway(settings)
    gateway.providers["orbit"] = BrokenMidStreamProvider()
    client = make_client(settings, gateway)
    with client.stream(
        "POST",
        "/v1/chat/completions",
        headers={**auth(), "X-Request-ID": "stream-broken"},
        json=chat_body(
            model="fast",
            messages=[{"role": "user", "content": "break midway"}],
            stream=True,
        ),
    ) as response:
        raw = "".join(response.iter_text())
        assert response.status_code == 200
    assert "partial chunk" in raw
    assert "stream_interrupted" in raw
    assert "data: [DONE]" not in raw

    trace = client.get("/v1/requests/stream-broken", headers=auth()).json()
    assert trace["outcome"] == "stream_error"
    assert trace["error_code"] == "provider_stream_error"
    assert trace["attempts"][0]["outcome"] == "stream_error"
    assert trace["cost_cents"] == 0
    usage = client.get("/v1/usage", headers=auth()).json()
    assert usage["spent_cents"] == 0
    assert usage["reserved_cents"] == 0
    metrics = client.get("/metrics").text
    assert "modelmux_stream_errors_total 1" in metrics
    assert 'modelmux_chat_requests_total{outcome="stream_error"} 1' in metrics


def test_rate_limit_per_identity(make_settings, make_client) -> None:
    settings = make_settings(rate_limit_per_minute=60, rate_limit_burst=2)
    client = make_client(settings)
    one = client.post("/v1/chat/completions", headers=auth(), json=chat_body(temperature=0.5))
    two = client.post("/v1/chat/completions", headers=auth(), json=chat_body(temperature=0.5))
    three = client.post("/v1/chat/completions", headers=auth(), json=chat_body(temperature=0.5))
    assert [one.status_code, two.status_code] == [200, 200]
    assert three.status_code == 429
    body = three.json()
    assert body["error"]["code"] == "rate_limited"
    assert body["error"]["type"] == "rate_limit_error"
    assert three.headers["Retry-After"] == "1"
    assert three.headers["X-RateLimit-Remaining"] == "0"
    assert one.headers["X-RateLimit-Remaining"] == "1"

    other = client.post(
        "/v1/chat/completions",
        headers=auth("mm_agent_local_demo"),
        json=chat_body(
            model="local",
            messages=[{"role": "user", "content": "other identity"}],
            temperature=0.5,
        ),
    )
    assert other.status_code == 200
    metrics = client.get("/metrics").text
    assert "modelmux_rate_limited_total 1" in metrics


def test_request_validation_and_body_limits(make_settings, make_client) -> None:
    settings = make_settings(max_body_bytes=1024)
    client = make_client(settings)

    empty = client.post(
        "/v1/chat/completions",
        headers={**auth(), "Content-Type": "application/json"},
        content=b"",
    )
    assert empty.status_code == 400
    assert empty.json()["error"]["code"] == "invalid_json"

    bad_json = client.post(
        "/v1/chat/completions",
        headers={**auth(), "Content-Type": "application/json"},
        content=b"{not json",
    )
    assert bad_json.status_code == 400
    assert bad_json.json()["error"]["code"] == "invalid_json"

    nan_body = (
        b'{"model":"fast","messages":[{"role":"user","content":"hi"}],"temperature":NaN}'
    )
    nan = client.post(
        "/v1/chat/completions",
        headers={**auth(), "Content-Type": "application/json"},
        content=nan_body,
    )
    assert nan.status_code == 400
    assert nan.json()["error"]["code"] == "invalid_json"

    array = client.post(
        "/v1/chat/completions",
        headers={**auth(), "Content-Type": "application/json"},
        content=b"[]",
    )
    assert array.status_code == 400
    assert array.json()["error"]["code"] == "invalid_request"

    nested: Any = "leaf"
    for _ in range(12):
        nested = {"n": nested}
    deep = client.post(
        "/v1/chat/completions",
        headers={**auth(), "Content-Type": "application/json"},
        content=json.dumps({"model": "fast", "messages": nested}).encode(),
    )
    assert deep.status_code == 400
    assert "nesting" in deep.json()["error"]["message"]

    too_large = client.post(
        "/v1/chat/completions",
        headers=auth(),
        json=chat_body(messages=[{"role": "user", "content": "x" * 2000}]),
    )
    assert too_large.status_code == 413
    assert too_large.json()["error"]["code"] == "payload_too_large"

    unsupported = client.post(
        "/v1/chat/completions",
        headers=auth(),
        json=chat_body(logprobs=True),
    )
    assert unsupported.status_code == 400
    assert unsupported.json()["error"]["code"] == "invalid_request"
    assert "logprobs" in unsupported.json()["error"]["message"]

    invalid_message = client.post(
        "/v1/chat/completions",
        headers=auth(),
        json={"model": "fast", "messages": []},
    )
    assert invalid_message.status_code == 400
    assert invalid_message.json()["error"]["code"] == "invalid_request"

    metrics = client.get("/metrics").text
    assert "modelmux_body_too_large_total 1" in metrics
    assert 'modelmux_chat_requests_total{outcome="invalid_request"} 2' in metrics


def test_chunked_oversized_body_is_rejected(make_settings, make_client) -> None:
    settings = make_settings(max_body_bytes=512)
    client = make_client(settings)

    def chunks():
        yield b'{"model":"fast","messages":[{"role":"user","content":"'
        yield b"x" * 1000
        yield b'"}]}'

    response = client.post(
        "/v1/chat/completions",
        headers={**auth(), "Content-Type": "application/json"},
        content=chunks(),
    )
    assert response.status_code == 413
    assert response.json()["error"]["code"] == "payload_too_large"
    assert "modelmux_body_too_large_total 1" in client.get("/metrics").text


def test_usage_scoping(make_client) -> None:
    client = make_client()
    client.post("/v1/chat/completions", headers=auth(), json=chat_body(temperature=0.5))

    own = client.get("/v1/usage?identity=builder", headers=auth())
    assert own.status_code == 200
    assert own.json()["identity"] == "builder"
    assert own.json()["spent_cents"] == 1
    assert own.json()["remaining_cents"] == 499
    assert own.json()["period"] == datetime.now(timezone.utc).date().isoformat()

    cross = client.get("/v1/usage?identity=edge", headers=auth())
    assert cross.status_code == 403
    assert cross.json()["error"]["code"] == "admin_required"

    admin_all = client.get("/v1/usage", headers=auth(DEMO_ADMIN_KEY))
    assert admin_all.status_code == 200
    assert [entry["identity"] for entry in admin_all.json()["identities"]] == [
        "builder",
        "edge",
        "probe",
    ]
    assert admin_all.json()["period"] == own.json()["period"]

    admin_one = client.get("/v1/usage?identity=edge", headers=auth(DEMO_ADMIN_KEY))
    assert admin_one.status_code == 200
    assert admin_one.json()["identity"] == "edge"
    assert admin_one.json()["spent_cents"] == 0

    admin_missing = client.get("/v1/usage?identity=ghost", headers=auth(DEMO_ADMIN_KEY))
    assert admin_missing.status_code == 404
    assert admin_missing.json()["error"]["code"] == "unknown_identity"


def test_unhandled_exception_fails_closed(make_settings, make_client) -> None:
    settings = make_settings()
    gateway = Gateway(settings)

    async def boom(*args, **kwargs):
        raise RuntimeError("boom")

    gateway.handle_chat = boom  # type: ignore[method-assign]
    client = make_client(settings, gateway)
    response = client.post(
        "/v1/chat/completions",
        headers={**auth(), "X-Request-ID": "boom-request"},
        json=chat_body(),
    )
    assert response.status_code == 500
    assert response.headers["X-Request-ID"] == "boom-request"
    body = response.json()
    assert body["error"]["code"] == "internal_error"
    assert body["error"]["type"] == "api_error"
    assert body["request_id"] == "boom-request"
    assert "boom" not in body["error"]["message"]
    assert "modelmux_errors_total 1" in client.get("/metrics").text


def test_validation_happens_before_provider_call(make_client) -> None:
    client = make_client()
    response = client.post(
        "/v1/chat/completions",
        headers=auth(),
        json={"model": "fast", "messages": [{"role": "user", "content": "x"}], "n": 2},
    )
    assert response.status_code == 400
    assert client.get("/v1/usage", headers=auth()).json()["spent_cents"] == 0
    assert client.get("/readyz").json()["trace_events"] == 0
