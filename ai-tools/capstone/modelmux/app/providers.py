"""Provider adapters: deterministic fake providers and OpenAI-compatible HTTP."""

from __future__ import annotations

import asyncio
import json
import os
import time
from dataclasses import dataclass
from typing import Any, AsyncIterator, Mapping

import httpx

from .config import ProviderSpec, Settings
from .tokens import estimate_prompt_tokens, estimate_tokens


class ProviderError(Exception):
    def __init__(
        self,
        code: str,
        message: str,
        *,
        status_code: int = 502,
        retryable: bool = True,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code
        self.retryable = retryable


@dataclass(frozen=True)
class Completion:
    content: str
    finish_reason: str
    prompt_tokens: int
    completion_tokens: int
    created: int


@dataclass(frozen=True)
class StreamEvent:
    content: str = ""
    finish_reason: str | None = None
    prompt_tokens: int | None = None
    completion_tokens: int | None = None


class Provider:
    name: str

    async def complete(
        self,
        model: str,
        messages: list[dict[str, Any]],
        options: Mapping[str, Any],
    ) -> Completion:  # pragma: no cover - interface
        raise NotImplementedError

    async def stream(
        self,
        model: str,
        messages: list[dict[str, Any]],
        options: Mapping[str, Any],
    ) -> AsyncIterator[StreamEvent]:  # pragma: no cover - interface
        if False:  # pragma: no cover
            yield StreamEvent()

    async def aclose(self) -> None:
        return None


class FakeProvider(Provider):
    """Deterministic offline provider for tests, CI, and the live smoke."""

    def __init__(self, spec: ProviderSpec) -> None:
        if spec.type != "fake":
            raise ValueError("FakeProvider requires a fake provider spec")
        self.spec = spec
        self.name = spec.name

    def _check_fail(self, messages: list[dict[str, Any]]) -> None:
        marker = self.spec.fail_marker
        if not marker:
            return
        for message in messages:
            content = message.get("content")
            if isinstance(content, str) and marker in content:
                raise ProviderError(
                    "provider_unavailable",
                    f"Simulated failure for provider '{self.name}'.",
                    status_code=503,
                    retryable=True,
                )

    def _build(
        self,
        model: str,
        messages: list[dict[str, Any]],
        options: Mapping[str, Any],
    ) -> Completion:
        model_spec = self.spec.models.get(model)
        if model_spec is None:
            raise ProviderError(
                "provider_bad_response",
                f"Provider '{self.name}' does not serve model '{model}'.",
                status_code=502,
                retryable=False,
            )
        max_tokens = int(options.get("max_tokens") or model_spec.default_max_tokens)
        max_tokens = max(1, max_tokens)
        last_user = ""
        for message in reversed(messages):
            if message.get("role") == "user":
                last_user = str(message.get("content", ""))
                break
        summary = last_user.strip().replace("\n", " ")[:160] or "ok"
        content = f"[{self.name}/{model}] {summary}"
        content = content[: max_tokens * 4] or f"[{self.name}/{model}] ok"
        prompt_tokens = estimate_prompt_tokens(messages)
        completion_tokens = min(max_tokens, max(1, estimate_tokens(content)))
        return Completion(
            content=content,
            finish_reason="stop",
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            created=int(time.time()),
        )

    async def complete(
        self,
        model: str,
        messages: list[dict[str, Any]],
        options: Mapping[str, Any],
    ) -> Completion:
        self._check_fail(messages)
        if self.spec.latency_ms:
            await asyncio.sleep(self.spec.latency_ms / 1000.0)
        return self._build(model, messages, options)

    async def stream(
        self,
        model: str,
        messages: list[dict[str, Any]],
        options: Mapping[str, Any],
    ) -> AsyncIterator[StreamEvent]:
        self._check_fail(messages)
        if self.spec.latency_ms:
            await asyncio.sleep(self.spec.latency_ms / 1000.0)
        result = self._build(model, messages, options)
        content = result.content
        for index in range(0, len(content), 12):
            yield StreamEvent(content=content[index : index + 12])
        yield StreamEvent(
            content="",
            finish_reason=result.finish_reason,
            prompt_tokens=result.prompt_tokens,
            completion_tokens=result.completion_tokens,
        )


class OpenAICompatibleProvider(Provider):
    """Calls any OpenAI-compatible /chat/completions endpoint via httpx."""

    def __init__(
        self,
        spec: ProviderSpec,
        *,
        timeout_ms: int = 10000,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        if spec.type != "openai" or not spec.base_url:
            raise ValueError("OpenAICompatibleProvider requires an openai provider spec")
        self.spec = spec
        self.name = spec.name
        headers: dict[str, str] = {}
        if spec.api_key_env:
            api_key = os.environ.get(spec.api_key_env, "")
            if api_key:
                headers["Authorization"] = f"Bearer {api_key}"
        self._base_url = spec.base_url
        self._client = httpx.AsyncClient(
            timeout=httpx.Timeout(timeout_ms / 1000.0),
            headers=headers,
            transport=transport,
            follow_redirects=False,
        )

    @property
    def chat_completions_url(self) -> str:
        return f"{self._base_url}/chat/completions"

    async def aclose(self) -> None:
        await self._client.aclose()

    @staticmethod
    def _status_error(status_code: int) -> ProviderError:
        retryable = status_code >= 500 or status_code in {401, 403, 408, 409, 429}
        return ProviderError(
            "provider_error" if retryable else "provider_rejected",
            f"Upstream provider returned HTTP {status_code}.",
            status_code=503 if retryable else 502,
            retryable=retryable,
        )

    @staticmethod
    def _payload(
        model: str,
        messages: list[dict[str, Any]],
        options: Mapping[str, Any],
        *,
        stream: bool,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "model": model,
            "messages": messages,
            "stream": stream,
        }
        for key in (
            "temperature",
            "max_tokens",
            "top_p",
            "stop",
            "tools",
            "tool_choice",
            "response_format",
            "user",
        ):
            value = options.get(key)
            if value is not None:
                payload[key] = value
        if stream:
            payload["stream_options"] = {"include_usage": True}
        return payload

    @staticmethod
    def _parse_usage(
        raw_usage: Any,
        *,
        messages: list[dict[str, Any]],
        content: str,
    ) -> tuple[int, int]:
        prompt_tokens = estimate_prompt_tokens(messages)
        completion_tokens = estimate_tokens(content)
        if isinstance(raw_usage, Mapping):
            raw_prompt = raw_usage.get("prompt_tokens")
            raw_completion = raw_usage.get("completion_tokens")
            if isinstance(raw_prompt, int) and not isinstance(raw_prompt, bool) and raw_prompt >= 0:
                prompt_tokens = raw_prompt
            if (
                isinstance(raw_completion, int)
                and not isinstance(raw_completion, bool)
                and raw_completion >= 0
            ):
                completion_tokens = raw_completion
        return prompt_tokens, completion_tokens

    async def complete(
        self,
        model: str,
        messages: list[dict[str, Any]],
        options: Mapping[str, Any],
    ) -> Completion:
        payload = self._payload(model, messages, options, stream=False)
        try:
            response = await self._client.post(self.chat_completions_url, json=payload)
        except httpx.TimeoutException as exc:
            raise ProviderError(
                "provider_timeout",
                "Provider request timed out.",
                status_code=504,
                retryable=True,
            ) from exc
        except httpx.HTTPError as exc:
            raise ProviderError(
                "provider_unreachable",
                "Provider request failed.",
                status_code=503,
                retryable=True,
            ) from exc
        if response.status_code >= 400:
            raise self._status_error(response.status_code)
        try:
            data = response.json()
        except ValueError as exc:
            raise ProviderError(
                "provider_bad_response",
                "Provider returned non-JSON data.",
                status_code=502,
                retryable=True,
            ) from exc
        if not isinstance(data, dict):
            raise ProviderError(
                "provider_bad_response",
                "Provider returned an invalid response.",
                status_code=502,
                retryable=True,
            )
        choices = data.get("choices")
        if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
            raise ProviderError(
                "provider_bad_response",
                "Provider response has no choices.",
                status_code=502,
                retryable=True,
            )
        message = choices[0].get("message")
        if not isinstance(message, dict):
            raise ProviderError(
                "provider_bad_response",
                "Provider response has no message.",
                status_code=502,
                retryable=True,
            )
        content = message.get("content")
        if content is None:
            content = ""
        if not isinstance(content, str):
            raise ProviderError(
                "provider_bad_response",
                "Provider response content must be text.",
                status_code=502,
                retryable=True,
            )
        finish_reason = choices[0].get("finish_reason")
        if not isinstance(finish_reason, str) or not finish_reason:
            finish_reason = "stop"
        prompt_tokens, completion_tokens = self._parse_usage(
            data.get("usage"), messages=messages, content=content
        )
        return Completion(
            content=content,
            finish_reason=finish_reason,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            created=int(data.get("created") or time.time()),
        )

    async def stream(
        self,
        model: str,
        messages: list[dict[str, Any]],
        options: Mapping[str, Any],
    ) -> AsyncIterator[StreamEvent]:
        payload = self._payload(model, messages, options, stream=True)
        accumulated: list[str] = []
        finish_reason = "stop"
        prompt_tokens: int | None = None
        completion_tokens: int | None = None
        try:
            async with self._client.stream(
                "POST", self.chat_completions_url, json=payload
            ) as response:
                if response.status_code >= 400:
                    raise self._status_error(response.status_code)
                async for line in response.aiter_lines():
                    stripped = line.strip()
                    if not stripped or not stripped.startswith("data:"):
                        continue
                    raw = stripped[5:].strip()
                    if raw == "[DONE]":
                        break
                    try:
                        chunk = json.loads(raw)
                    except json.JSONDecodeError as exc:
                        raise ProviderError(
                            "provider_bad_response",
                            "Provider sent malformed stream data.",
                            status_code=502,
                            retryable=True,
                        ) from exc
                    if not isinstance(chunk, dict):
                        continue
                    if chunk.get("error"):
                        raise ProviderError(
                            "provider_stream_error",
                            "Provider reported a stream error.",
                            status_code=502,
                            retryable=True,
                        )
                    usage = chunk.get("usage")
                    if isinstance(usage, Mapping):
                        raw_prompt = usage.get("prompt_tokens")
                        raw_completion = usage.get("completion_tokens")
                        if (
                            isinstance(raw_prompt, int)
                            and not isinstance(raw_prompt, bool)
                            and raw_prompt >= 0
                        ):
                            prompt_tokens = raw_prompt
                        if (
                            isinstance(raw_completion, int)
                            and not isinstance(raw_completion, bool)
                            and raw_completion >= 0
                        ):
                            completion_tokens = raw_completion
                    choices = chunk.get("choices")
                    if isinstance(choices, list) and choices and isinstance(choices[0], dict):
                        first = choices[0]
                        delta = first.get("delta")
                        if isinstance(delta, Mapping):
                            content = delta.get("content")
                            if isinstance(content, str) and content:
                                accumulated.append(content)
                                yield StreamEvent(content=content)
                        raw_finish = first.get("finish_reason")
                        if isinstance(raw_finish, str) and raw_finish:
                            finish_reason = raw_finish
        except ProviderError:
            raise
        except httpx.TimeoutException as exc:
            raise ProviderError(
                "provider_timeout",
                "Provider stream timed out.",
                status_code=504,
                retryable=True,
            ) from exc
        except httpx.HTTPError as exc:
            raise ProviderError(
                "provider_unreachable",
                "Provider stream failed.",
                status_code=503,
                retryable=True,
            ) from exc

        if prompt_tokens is None:
            prompt_tokens = estimate_prompt_tokens(messages)
        if completion_tokens is None:
            completion_tokens = estimate_tokens("".join(accumulated))
        yield StreamEvent(
            content="",
            finish_reason=finish_reason,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
        )


def build_providers(settings: Settings) -> dict[str, Provider]:
    providers: dict[str, Provider] = {}
    for name, spec in settings.model_config.providers.items():
        if spec.type == "fake":
            providers[name] = FakeProvider(spec)
        elif spec.type == "openai":
            providers[name] = OpenAICompatibleProvider(
                spec, timeout_ms=settings.provider_timeout_ms
            )
        else:  # pragma: no cover - config validation prevents this
            raise ValueError(f"unsupported provider type {spec.type!r}")
    return providers
