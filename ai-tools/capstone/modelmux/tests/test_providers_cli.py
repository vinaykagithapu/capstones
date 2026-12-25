from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any, AsyncIterator

import httpx
import pytest

from app.cli import main, summarize_trace
from app.config import (
    DEFAULT_CONFIG_PATH,
    ConfigError,
    ModelConfig,
    ModelSpec,
    ProviderSpec,
    Settings,
)
from app.providers import (
    Completion,
    FakeProvider,
    OpenAICompatibleProvider,
    ProviderError,
    StreamEvent,
    build_providers,
)


def openai_spec(base_url: str = "https://api.example.test/v1", api_key_env: str | None = "TEST_PROVIDER_KEY") -> ProviderSpec:
    model = ModelSpec(
        provider="remote",
        model="remote-model",
        input_cents_per_mtok=10,
        output_cents_per_mtok=20,
        default_max_tokens=64,
    )
    return ProviderSpec(
        name="remote",
        type="openai",
        models={"remote-model": model},
        base_url=base_url,
        api_key_env=api_key_env,
    )


MESSAGES = [{"role": "user", "content": "hello"}]
OPTIONS = {
    "max_tokens": 32,
    "temperature": 0,
    "top_p": 0.9,
    "stop": ["STOP"],
    "tools": [{"type": "function", "function": {"name": "f"}}],
    "tool_choice": "auto",
    "response_format": {"type": "json_object"},
    "user": "tenant",
}


def test_complete_success_sends_auth_and_options(monkeypatch) -> None:
    monkeypatch.setenv("TEST_PROVIDER_KEY", "secret-value")
    seen: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["auth"] = request.headers.get("authorization")
        seen["body"] = json.loads(request.content.decode("utf-8"))
        return httpx.Response(
            200,
            json={
                "id": "chatcmpl_upstream",
                "created": 1700000000,
                "choices": [
                    {
                        "index": 0,
                        "message": {"role": "assistant", "content": "upstream says hi"},
                        "finish_reason": "length",
                    }
                ],
                "usage": {"prompt_tokens": 11, "completion_tokens": 7, "total_tokens": 18},
            },
        )

    async def run() -> Completion:
        provider = OpenAICompatibleProvider(
            openai_spec(), timeout_ms=1000, transport=httpx.MockTransport(handler)
        )
        try:
            return await provider.complete("remote-model", MESSAGES, OPTIONS)
        finally:
            await provider.aclose()

    completion = asyncio.run(run())
    assert completion.content == "upstream says hi"
    assert completion.finish_reason == "length"
    assert completion.prompt_tokens == 11
    assert completion.completion_tokens == 7
    assert completion.created == 1700000000
    assert seen["url"] == "https://api.example.test/v1/chat/completions"
    assert seen["auth"] == "Bearer secret-value"
    payload = seen["body"]
    assert payload["model"] == "remote-model"
    assert payload["stream"] is False
    assert payload["max_tokens"] == 32
    assert payload["temperature"] == 0
    assert payload["top_p"] == 0.9
    assert payload["stop"] == ["STOP"]
    assert payload["tool_choice"] == "auto"
    assert "stream_options" not in payload


def test_complete_without_api_key_env_omits_authorization(monkeypatch) -> None:
    monkeypatch.delenv("TEST_PROVIDER_KEY", raising=False)
    seen: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["auth"] = request.headers.get("authorization")
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": None}}],
            },
        )

    async def run() -> Completion:
        provider = OpenAICompatibleProvider(
            openai_spec(), timeout_ms=1000, transport=httpx.MockTransport(handler)
        )
        try:
            return await provider.complete("remote-model", MESSAGES, {})
        finally:
            await provider.aclose()

    completion = asyncio.run(run())
    assert seen["auth"] is None
    assert completion.content == ""
    assert completion.finish_reason == "stop"
    assert completion.prompt_tokens > 0
    assert completion.created > 0


@pytest.mark.parametrize(
    "response, code, status, retryable",
    [
        (httpx.Response(500, json={}), "provider_error", 503, True),
        (httpx.Response(429, json={}), "provider_error", 503, True),
        (httpx.Response(401, json={}), "provider_error", 503, True),
        (httpx.Response(400, json={"error": "bad"}), "provider_rejected", 502, False),
        (httpx.Response(200, text="not json"), "provider_bad_response", 502, True),
        (httpx.Response(200, json=[]), "provider_bad_response", 502, True),
        (httpx.Response(200, json={"choices": []}), "provider_bad_response", 502, True),
        (httpx.Response(200, json={"choices": [{"message": "x"}]}), "provider_bad_response", 502, True),
        (httpx.Response(200, json={"choices": [{"message": {"content": 5}}]}), "provider_bad_response", 502, True),
    ],
)
def test_complete_errors(response: httpx.Response, code: str, status: int, retryable: bool) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return response

    async def run() -> None:
        provider = OpenAICompatibleProvider(
            openai_spec(), timeout_ms=1000, transport=httpx.MockTransport(handler)
        )
        try:
            with pytest.raises(ProviderError) as captured:
                await provider.complete("remote-model", MESSAGES, {})
        finally:
            await provider.aclose()
        assert captured.value.code == code
        assert captured.value.status_code == status
        assert captured.value.retryable is retryable

    asyncio.run(run())


@pytest.mark.parametrize(
    "exc, code, status",
    [
        (httpx.ReadTimeout("slow"), "provider_timeout", 504),
        (httpx.ConnectError("down"), "provider_unreachable", 503),
    ],
)
def test_complete_transport_errors(exc: Exception, code: str, status: int) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise exc

    async def run() -> None:
        provider = OpenAICompatibleProvider(
            openai_spec(), timeout_ms=1000, transport=httpx.MockTransport(handler)
        )
        try:
            with pytest.raises(ProviderError) as captured:
                await provider.complete("remote-model", MESSAGES, {})
        finally:
            await provider.aclose()
        assert captured.value.code == code
        assert captured.value.status_code == status
        assert captured.value.retryable is True

    asyncio.run(run())


def test_constructor_validates_spec() -> None:
    fake_spec = ProviderSpec(
        name="x",
        type="fake",
        models={
            "m": ModelSpec("x", "m", 0, 0, 8),
        },
    )
    with pytest.raises(ValueError):
        OpenAICompatibleProvider(fake_spec, transport=httpx.MockTransport(lambda r: httpx.Response(200)))
    with pytest.raises(ValueError):
        FakeProvider(openai_spec())


@pytest.mark.parametrize(
    "content, expected_events",
    [
        (
            "".join(
                [
                    'data: {"choices":[{"delta":{"role":"assistant"}}]}\n\n',
                    'data: {"choices":[{"delta":{"content":"Hel"}}]}\n\n',
                    'data: {"choices":[{"delta":{"content":"lo"}}]}\n\n',
                    'data: {"choices":[{"delta":{},"finish_reason":"stop"}]}\n\n',
                    'data: {"choices":[],"usage":{"prompt_tokens":20,"completion_tokens":9}}\n\n',
                    "data: [DONE]\n\n",
                ]
            ),
            ("Hello", "stop", 20, 9),
        ),
        (
            'data: {"choices":[{"delta":{"content":null}}]}\n\n'
            'data: {"choices":[{"delta":{"content":"one"}}]}\n\n'
            "data: [DONE]\n\n",
            ("one", "stop", None, None),
        ),
    ],
)
def test_stream_parses_sse_chunks_usage_and_estimates(content: str, expected_events: tuple) -> None:
    seen: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["body"] = json.loads(request.content.decode("utf-8"))
        return httpx.Response(200, text=content, headers={"content-type": "text/event-stream"})

    async def run() -> list[StreamEvent]:
        provider = OpenAICompatibleProvider(
            openai_spec(), timeout_ms=1000, transport=httpx.MockTransport(handler)
        )
        events: list[StreamEvent] = []
        try:
            async for event in provider.stream("remote-model", MESSAGES, OPTIONS):
                events.append(event)
        finally:
            await provider.aclose()
        return events

    events = asyncio.run(run())
    assert seen["body"]["stream"] is True
    assert seen["body"]["stream_options"] == {"include_usage": True}
    content_text = "".join(event.content for event in events)
    final = events[-1]
    assert content_text == expected_events[0]
    assert final.finish_reason == expected_events[1]
    if expected_events[2] is not None:
        assert final.prompt_tokens == expected_events[2]
        assert final.completion_tokens == expected_events[3]
    else:
        assert final.prompt_tokens > 0
        assert final.completion_tokens > 0


@pytest.mark.parametrize(
    "response, code",
    [
        (httpx.Response(400, json={}), "provider_rejected"),
        (httpx.Response(500, json={}), "provider_error"),
        (httpx.Response(200, text="data: {bad\n\n"), "provider_bad_response"),
        (httpx.Response(200, text='data: {"error":{"message":"x"}}\n\n'), "provider_stream_error"),
    ],
)
def test_stream_errors(response: httpx.Response, code: str) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return response

    async def run() -> None:
        provider = OpenAICompatibleProvider(
            openai_spec(), timeout_ms=1000, transport=httpx.MockTransport(handler)
        )
        try:
            with pytest.raises(ProviderError) as captured:
                async for _ in provider.stream("remote-model", MESSAGES, {}):
                    pass
        finally:
            await provider.aclose()
        assert captured.value.code == code

    asyncio.run(run())


def test_stream_transport_error() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("slow")

    async def run() -> None:
        provider = OpenAICompatibleProvider(
            openai_spec(), timeout_ms=1000, transport=httpx.MockTransport(handler)
        )
        try:
            with pytest.raises(ProviderError) as captured:
                async for _ in provider.stream("remote-model", MESSAGES, {}):
                    pass
        finally:
            await provider.aclose()
        assert captured.value.code == "provider_timeout"

    asyncio.run(run())


def test_fake_provider_failure_marker_and_stream() -> None:
    spec = ProviderSpec(
        name="fake",
        type="fake",
        models={"m": ModelSpec("fake", "m", 1, 1, 16)},
        fail_marker="[[fail:fake]]",
    )
    provider = FakeProvider(spec)

    async def run() -> None:
        completion = await provider.complete(
            "m", [{"role": "user", "content": "hello"}], {"max_tokens": 8}
        )
        assert completion.content == "[fake/m] hello"
        with pytest.raises(ProviderError) as captured:
            await provider.complete("m", [{"role": "user", "content": "[[fail:fake]]"}], {})
        assert captured.value.code == "provider_unavailable"
        assert captured.value.status_code == 503
        with pytest.raises(ProviderError):
            await provider.complete("missing-model", [{"role": "user", "content": "x"}], {})
        stream_content = ""
        final: StreamEvent | None = None
        async for event in provider.stream("m", [{"role": "user", "content": "hello"}], {"max_tokens": 8}):
            stream_content += event.content
            if event.finish_reason:
                final = event
        assert stream_content == "[fake/m] hello" and final is not None
        assert final.prompt_tokens and final.completion_tokens
        await provider.aclose()

    asyncio.run(run())


def test_build_providers_from_settings(tmp_path: Path, monkeypatch) -> None:
    raw = json.loads(DEFAULT_CONFIG_PATH.read_text(encoding="utf-8"))
    raw["providers"]["remote"] = {
        "type": "openai",
        "base_url": "https://api.example.test/v1",
        "api_key_env": "TEST_PROVIDER_KEY",
        "models": {
            "m": {
                "input_cents_per_mtok": 1,
                "output_cents_per_mtok": 2,
                "default_max_tokens": 8,
            }
        },
    }
    raw["aliases"]["remote"] = [{"provider": "remote", "model": "m"}]
    monkeypatch.setenv("TEST_PROVIDER_KEY", "key")
    settings = Settings.from_values(
        model_config=raw,
        trace_log_path=tmp_path / "traces.jsonl",
        rate_limit_per_minute=0,
    )
    providers = build_providers(settings)
    assert set(providers) == {"orbit", "tessera", "local", "remote"}
    assert isinstance(providers["remote"], OpenAICompatibleProvider)
    asyncio.run(providers["remote"].aclose())


def write_trace(path: Path) -> None:
    records = [
        {
            "request_id": "r1",
            "outcome": "success",
            "alias": "fast",
            "provider": "orbit",
            "cached": False,
            "fallback_used": False,
            "prompt_tokens": 10,
            "completion_tokens": 5,
            "cost_cents": 1,
        },
        {
            "request_id": "r2",
            "outcome": "cached",
            "alias": "fast",
            "provider": "orbit",
            "cached": True,
            "fallback_used": False,
            "prompt_tokens": 10,
            "completion_tokens": 5,
            "cost_cents": 0,
        },
        {
            "request_id": "r3",
            "outcome": "success",
            "alias": "coding",
            "provider": "local",
            "cached": False,
            "fallback_used": True,
            "prompt_tokens": 20,
            "completion_tokens": 10,
            "cost_cents": 0,
        },
        {
            "request_id": "r4",
            "outcome": "budget_exceeded",
            "alias": "fast",
            "provider": None,
            "cached": False,
            "fallback_used": False,
            "prompt_tokens": 0,
            "completion_tokens": 0,
            "cost_cents": 0,
        },
    ]
    path.write_text("\n".join(json.dumps(record) for record in records) + "\n", encoding="utf-8")


def test_cli_routes_and_summary(tmp_path: Path, capsys) -> None:
    assert main(["routes"]) == 0
    output = capsys.readouterr().out
    assert "coding" in output and "orbit/orbit-pro" in output
    assert "fast" in output and "local/local-small" in output
    assert "$3.00/$15.00" in output

    trace = tmp_path / "traces.jsonl"
    write_trace(trace)
    summary = summarize_trace(trace)
    assert summary["requests"] == 4
    assert summary["cached"] == 1
    assert summary["fallbacks"] == 1
    assert summary["errors"] == 1
    assert summary["prompt_tokens"] == 40
    assert summary["completion_tokens"] == 20
    assert summary["total_tokens"] == 60
    assert summary["cost_cents"] == 1
    assert summary["outcomes"] == {
        "budget_exceeded": 1,
        "cached": 1,
        "success": 2,
    }
    assert summary["by_alias"]["fast"] == {"requests": 3, "cost_cents": 1, "errors": 1}
    assert summary["by_provider"]["orbit"] == {"requests": 2, "cost_cents": 1, "errors": 0}
    assert summary["by_provider"]["none"] == {"requests": 1, "cost_cents": 0, "errors": 1}

    assert main(["summary", "--path", str(trace)]) == 0
    text = capsys.readouterr().out
    assert "requests: 4 (cached: 1, fallbacks: 1, errors: 1)" in text
    assert "cost: 1 cents ($0.01)" in text

    assert main(["summary", "--path", str(trace), "--json"]) == 0
    parsed = json.loads(capsys.readouterr().out)
    assert parsed["requests"] == 4


def test_cli_failure_paths(tmp_path: Path, capsys) -> None:
    assert main(["routes", "--config", str(tmp_path / "missing.json")]) == 1
    assert "error:" in capsys.readouterr().err

    assert main(["summary", "--path", str(tmp_path / "missing.jsonl")]) == 1
    assert "error:" in capsys.readouterr().err

    bad = tmp_path / "bad.jsonl"
    bad.write_text('{"outcome":"success"}\nnot json\n', encoding="utf-8")
    assert main(["summary", "--path", str(bad)]) == 1
    captured = capsys.readouterr()
    assert "malformed lines: 1" in captured.out
    assert summarize_trace(bad)["malformed"] == 1


def test_cli_summary_ignores_blank_lines(tmp_path: Path) -> None:
    trace = tmp_path / "trace.jsonl"
    trace.write_text('\n\n{"outcome":"success"}\n\n', encoding="utf-8")
    summary = summarize_trace(trace)
    assert summary["requests"] == 1
    assert summary["malformed"] == 0
