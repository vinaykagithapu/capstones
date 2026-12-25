from __future__ import annotations

import pytest

from app.cache import CachedResponse, ResponseCache, make_cache_key
from app.ratelimit import TokenBucketLimiter
from app.validation import RequestValidationError, validate_chat_request


def response(content: str = "ok") -> CachedResponse:
    return CachedResponse(
        alias="fast",
        provider="orbit",
        model="orbit-lite",
        content=content,
        finish_reason="stop",
        prompt_tokens=4,
        completion_tokens=1,
        fallback_used=False,
    )


def test_cache_ttl_lru_and_disable() -> None:
    now = [0.0]
    cache = ResponseCache(max_entries=2, ttl_seconds=10, clock=lambda: now[0])
    assert cache.get("a") is None
    cache.set("a", response("a"))
    cache.set("b", response("b"))
    assert cache.get("a") is not None  # refreshes LRU order
    cache.set("c", response("c"))
    assert cache.get("b") is None
    assert cache.get("a") is not None and cache.get("c") is not None
    now[0] = 10.0
    assert cache.get("a") is None
    assert cache.count == 0

    disabled = ResponseCache(max_entries=2, ttl_seconds=0, clock=lambda: now[0])
    disabled.set("a", response())
    assert disabled.get("a") is None
    assert disabled.count == 0


def test_cache_prunes_expired_entries_on_set() -> None:
    now = [0.0]
    cache = ResponseCache(max_entries=10, ttl_seconds=5, clock=lambda: now[0])
    cache.set("old", response("old"))
    now[0] = 6.0
    cache.set("fresh", response("fresh"))
    assert cache.count == 1
    assert cache.get("old") is None
    assert cache.get("fresh") is not None


def test_cache_key_is_canonical_and_tenant_scoped() -> None:
    fields = {"messages": [{"role": "user", "content": "hi"}], "temperature": 0.0}
    reordered = {"temperature": 0.0, "messages": [{"role": "user", "content": "hi"}]}
    assert make_cache_key("builder", "fast", fields) == make_cache_key("builder", "fast", reordered)
    assert make_cache_key("builder", "fast", fields) != make_cache_key("edge", "fast", fields)
    assert make_cache_key("builder", "fast", fields) != make_cache_key("builder", "coding", fields)
    assert make_cache_key("builder", "fast", fields) != make_cache_key(
        "builder", "fast", {"messages": [{"role": "user", "content": "bye"}], "temperature": 0.0}
    )


def test_token_bucket_burst_refill_and_isolation() -> None:
    now = [0.0]
    limiter = TokenBucketLimiter(per_minute=60, burst=2, clock=lambda: now[0])
    first = limiter.consume("builder")
    assert first.allowed is True and first.retry_after == 0
    second = limiter.consume("builder")
    assert second.allowed is True
    third = limiter.consume("builder")
    assert third.allowed is False
    assert third.remaining == 0
    assert third.retry_after == 1
    assert limiter.consume("edge").allowed is True
    now[0] = 1.0
    assert limiter.consume("builder").allowed is True
    assert limiter.consume("builder").allowed is False


def test_token_bucket_disabled() -> None:
    limiter = TokenBucketLimiter(per_minute=0, burst=1)
    for _ in range(5):
        decision = limiter.consume("builder")
        assert decision.allowed is True
        assert decision.remaining == 1


def valid_payload() -> dict:
    return {
        "model": "fast",
        "messages": [{"role": "user", "content": "hello"}],
    }


def test_validate_valid_request_and_provider_options() -> None:
    request = validate_chat_request(
        {
            "model": "fast",
            "messages": [
                {"role": "system", "content": "be brief"},
                {"role": "user", "content": "hello", "name": "vinay"},
                {"role": "assistant", "content": "", "tool_calls": [{"id": "call_1"}]},
                {"role": "tool", "content": "result", "tool_call_id": "call_1"},
            ],
            "temperature": 0,
            "max_tokens": 32,
            "top_p": 0.9,
            "stop": ["END"],
            "tools": [{"type": "function", "function": {"name": "lookup", "parameters": {}}}],
            "tool_choice": "auto",
            "response_format": {"type": "json_object"},
            "user": "tenant-1",
        }
    )
    assert request.alias == "fast"
    assert request.temperature == 0.0
    assert request.stream is False
    assert len(request.messages) == 4

    class Model:
        default_max_tokens = 128

    options = request.provider_options(Model())  # type: ignore[arg-type]
    assert options["max_tokens"] == 32
    assert options["temperature"] == 0.0
    assert options["stop"] == ["END"]
    assert options["tool_choice"] == "auto"

    minimal = validate_chat_request(valid_payload())
    minimal_options = minimal.provider_options(Model())  # type: ignore[arg-type]
    assert minimal_options == {"max_tokens": 128}
    fields = minimal.cache_fields()
    assert fields["messages"] == minimal.messages


@pytest.mark.parametrize(
    "mutate, message",
    [
        (lambda p: p.update(logprobs=True), "Unsupported parameter"),
        (lambda p: p.pop("model"), "model"),
        (lambda p: p.update(model=""), "model"),
        (lambda p: p.update(messages=[]), "non-empty list"),
        (lambda p: p.update(messages="hi"), "non-empty list"),
        (lambda p: p.update(messages=[{"role": "user", "content": "x"}] * 101), "at most 100"),
        (lambda p: p.update(messages=["x"]), "must be an object"),
        (lambda p: p.update(messages=[{"role": "wizard", "content": "x"}]), "role must be"),
        (lambda p: p.update(messages=[{"role": "user"}]), "missing 'content'"),
        (lambda p: p.update(messages=[{"role": "user", "content": [{"type": "text", "text": "x"}]}]), "content must be a string"),
        (lambda p: p.update(messages=[{"role": "user", "content": "x" * 20001}]), "exceeds 20000"),
        (lambda p: p.update(messages=[{"role": "user", "content": "   "}]), "must not be empty"),
        (lambda p: p.update(messages=[{"role": "system", "content": "only system"}]), "at least one user"),
        (lambda p: p.update(messages=[{"role": "user", "content": "x", "extra": 1}]), "unsupported keys"),
        (lambda p: p.update(messages=[{"role": "user", "content": "x", "name": ""}]), "name must be"),
        (lambda p: p.update(messages=[{"role": "tool", "content": "x"}]), "tool_call_id"),
        (lambda p: p.update(messages=[{"role": "assistant", "content": "x", "tool_calls": []}]), "tool_calls"),
        (lambda p: p.update(temperature=True), "temperature"),
        (lambda p: p.update(temperature="hot"), "temperature"),
        (lambda p: p.update(temperature=2.5), "between 0 and 2"),
        (lambda p: p.update(max_tokens=True), "max_tokens"),
        (lambda p: p.update(max_tokens=0), "max_tokens"),
        (lambda p: p.update(max_tokens=4097), "max_tokens"),
        (lambda p: p.update(stream="yes"), "stream"),
        (lambda p: p.update(top_p=0), "top_p"),
        (lambda p: p.update(top_p=1.5), "top_p"),
        (lambda p: p.update(stop=""), "stop"),
        (lambda p: p.update(stop=[""]), "stop"),
        (lambda p: p.update(stop=123), "stop"),
        (lambda p: p.update(tools="x"), "tools"),
        (lambda p: p.update(tools=[{"type": "retrieval", "function": {"name": "x"}}]), "type must be"),
        (lambda p: p.update(tools=[{"type": "function", "function": {"name": ""}}]), "function.name"),
        (lambda p: p.update(tool_choice="maybe"), "tool_choice"),
        (lambda p: p.update(tool_choice={"type": ""}), "tool_choice"),
        (lambda p: p.update(response_format={"type": "xml"}), "response_format"),
        (lambda p: p.update(user=""), "user"),
    ],
)
def test_invalid_requests_are_rejected(mutate, message: str) -> None:
    payload = valid_payload()
    mutate(payload)
    with pytest.raises(RequestValidationError, match=message):
        validate_chat_request(payload)


def test_non_finite_temperature_rejected() -> None:
    payload = valid_payload()
    payload["temperature"] = float("nan")
    with pytest.raises(RequestValidationError, match="finite"):
        validate_chat_request(payload)
    payload["temperature"] = float("inf")
    with pytest.raises(RequestValidationError, match="finite"):
        validate_chat_request(payload)
