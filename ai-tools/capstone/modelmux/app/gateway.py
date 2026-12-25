"""Core modelmux orchestration: auth, routing, budgets, cache, traces."""

from __future__ import annotations

import asyncio
import hmac
import json
import secrets
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, AsyncIterator, Callable, Mapping

from .budget import BudgetLedger, Reservation
from .cache import CachedResponse, ResponseCache, make_cache_key
from .circuit import CircuitBreaker
from .config import ApiIdentity, RouteCandidate, Settings, digest_secret
from .errors import error_body
from .metrics import Metrics
from .providers import Completion, Provider, ProviderError, StreamEvent, build_providers
from .ratelimit import TokenBucketLimiter
from .tokens import (
    cost_cents,
    estimate_prompt_tokens,
    estimate_tokens,
    reservation_cents,
)
from .traces import RecentRequests, TraceLog, prompt_digest, utc_now_iso
from .validation import ChatRequest


@dataclass
class ChatOutcome:
    status_code: int
    headers: dict[str, str]
    body: dict[str, Any] | None = None
    stream: AsyncIterator[str] | None = None


def _sse(payload: Mapping[str, Any]) -> str:
    return "data: " + json.dumps(payload, separators=(",", ":"), ensure_ascii=False) + "\n\n"


class Gateway:
    def __init__(
        self,
        settings: Settings,
        *,
        providers: Mapping[str, Provider] | None = None,
        clock_monotonic: Callable[[], float] = time.monotonic,
        now: Callable[[], datetime] | None = None,
    ) -> None:
        self.settings = settings
        self.config = settings.model_config
        self.providers: dict[str, Provider] = (
            dict(providers) if providers is not None else build_providers(settings)
        )
        self._clock = clock_monotonic
        self._now = now or (lambda: datetime.now(timezone.utc))
        self.circuit = CircuitBreaker(
            failure_threshold=settings.circuit_failure_threshold,
            cooldown_seconds=settings.circuit_cooldown_seconds,
            clock=clock_monotonic,
        )
        self.cache = ResponseCache(
            max_entries=settings.cache_max_entries,
            ttl_seconds=settings.cache_ttl_seconds,
            clock=clock_monotonic,
        )
        self.budget = BudgetLedger(settings.identities, clock=self._now)
        self.limiter = TokenBucketLimiter(
            settings.rate_limit_per_minute,
            settings.rate_limit_burst,
            clock=clock_monotonic,
        )
        self.traces = TraceLog(settings.trace_log_path)
        self.recent = RecentRequests()
        self.metrics = Metrics()

    async def aclose(self) -> None:
        for provider in self.providers.values():
            await provider.aclose()

    # -- authentication -------------------------------------------------
    def authenticate_agent(self, key: str | None) -> ApiIdentity | None:
        if not key:
            return None
        digest = digest_secret(key)
        found: ApiIdentity | None = None
        for identity in self.settings.identities.values():
            if hmac.compare_digest(identity.key_digest, digest):
                found = identity
        return found

    def is_admin_key(self, key: str | None) -> bool:
        if not key:
            return False
        return hmac.compare_digest(self.settings.admin_key_digest, digest_secret(key))

    # -- helpers --------------------------------------------------------
    def _base_trace(
        self,
        identity: ApiIdentity,
        request: ChatRequest,
        request_id: str,
        alias: str,
        started: float,
    ) -> dict[str, Any]:
        return {
            "ts": utc_now_iso(),
            "event": "chat",
            "request_id": request_id,
            "identity": identity.identity_id,
            "alias": alias,
            "stream": request.stream,
            "prompt_sha256": prompt_digest(request.messages),
            "message_count": len(request.messages),
            "duration_ms": round((self._clock() - started) * 1000, 3),
        }

    def _record_trace(self, record: dict[str, Any]) -> None:
        try:
            self.traces.append(record)
        except OSError:
            self.metrics.inc("trace_write_errors_total")
        self.recent.put(record)

    def _response_headers(
        self,
        *,
        alias: str,
        provider: str,
        model: str,
        fallback_used: bool,
        cache_status: str,
        cost_cents_value: int | None = None,
    ) -> dict[str, str]:
        headers = {
            "X-ModelMux-Alias": alias,
            "X-ModelMux-Provider": provider,
            "X-ModelMux-Model": model,
            "X-ModelMux-Fallback": "true" if fallback_used else "false",
            "X-ModelMux-Cache": cache_status,
        }
        if cost_cents_value is not None:
            headers["X-ModelMux-Cost-Cents"] = str(cost_cents_value)
        return headers

    def _completion_body(
        self,
        *,
        request_id: str,
        alias: str,
        provider: str,
        model: str,
        content: str,
        finish_reason: str,
        prompt_tokens: int,
        completion_tokens: int,
        fallback_used: bool,
        attempts: int,
        cost: int,
        cached: bool,
    ) -> dict[str, Any]:
        return {
            "id": "chatcmpl_" + secrets.token_hex(8),
            "object": "chat.completion",
            "created": int(time.time()),
            "model": model,
            "choices": [
                {
                    "index": 0,
                    "message": {"role": "assistant", "content": content},
                    "finish_reason": finish_reason,
                }
            ],
            "usage": {
                "prompt_tokens": prompt_tokens,
                "completion_tokens": completion_tokens,
                "total_tokens": prompt_tokens + completion_tokens,
            },
            "modelmux": {
                "request_id": request_id,
                "alias": alias,
                "provider": provider,
                "model": model,
                "fallback_used": fallback_used,
                "attempts": attempts,
                "cost_cents": cost,
                "cached": cached,
            },
        }

    def _error_outcome(
        self,
        identity: ApiIdentity,
        request: ChatRequest,
        request_id: str,
        *,
        status_code: int,
        code: str,
        message: str,
        started: float,
        attempts: list[dict[str, Any]] | None = None,
        extra_body: Mapping[str, Any] | None = None,
        headers: Mapping[str, str] | None = None,
    ) -> ChatOutcome:
        attempts = attempts or []
        self.metrics.inc_labeled("chat_requests_total", {"outcome": code})
        record = self._base_trace(identity, request, request_id, request.alias, started)
        record.update(
            {
                "outcome": code,
                "status_code": status_code,
                "provider": None,
                "model": None,
                "fallback_used": False,
                "attempts": attempts,
                "attempt_count": len(attempts),
                "cached": False,
                "prompt_tokens": 0,
                "completion_tokens": 0,
                "cost_cents": 0,
            }
        )
        self._record_trace(record)
        body = error_body(status_code, code, message, request_id, **(dict(extra_body) if extra_body else {}))
        return ChatOutcome(
            status_code=status_code,
            headers=dict(headers or {}),
            body=body,
        )

    # -- main entry point ----------------------------------------------
    async def handle_chat(
        self,
        identity: ApiIdentity,
        request: ChatRequest,
        request_id: str,
        *,
        no_cache: bool = False,
    ) -> ChatOutcome:
        started = self._clock()
        alias = request.alias
        candidates = self.config.aliases.get(alias)
        if candidates is None:
            return self._error_outcome(
                identity,
                request,
                request_id,
                status_code=404,
                code="model_not_found",
                message=f"Unknown model alias '{alias}'.",
                started=started,
            )
        if alias not in identity.aliases:
            return self._error_outcome(
                identity,
                request,
                request_id,
                status_code=403,
                code="model_scope_denied",
                message=f"Alias '{alias}' is not allowed for this API key.",
                started=started,
            )

        cache_key: str | None = None
        cache_eligible = (not request.stream) and request.temperature == 0 and not no_cache
        if cache_eligible:
            cache_key = make_cache_key(identity.identity_id, alias, request.cache_fields())
            cached = self.cache.get(cache_key)
            if cached is not None:
                return self._cached_outcome(
                    identity,
                    request,
                    request_id,
                    alias,
                    cached,
                    started,
                )

        max_input_price = max(c.model.input_cents_per_mtok for c in candidates)
        max_output_price = max(c.model.output_cents_per_mtok for c in candidates)
        reserve_max_tokens = (
            request.max_tokens
            if request.max_tokens is not None
            else max(c.model.default_max_tokens for c in candidates)
        )
        estimated = reservation_cents(
            request.messages,
            max_tokens=reserve_max_tokens,
            max_input_cents_per_mtok=max_input_price,
            max_output_cents_per_mtok=max_output_price,
        )
        reservation = self.budget.reserve(identity.identity_id, estimated)
        if reservation is None:
            snapshot = self.budget.snapshot(identity.identity_id)
            self.metrics.inc("budget_rejections_total")
            return self._error_outcome(
                identity,
                request,
                request_id,
                status_code=402,
                code="budget_exceeded",
                message="Daily budget exhausted for this API key.",
                started=started,
                extra_body={"budget": snapshot},
                headers={
                    "X-ModelMux-Budget-Remaining-Cents": str(snapshot["remaining_cents"])
                },
            )

        if request.stream:
            return await self._stream_chat(
                identity,
                request,
                request_id,
                alias,
                candidates,
                reservation,
                started,
            )
        return await self._complete_chat(
            identity,
            request,
            request_id,
            alias,
            candidates,
            reservation,
            cache_key,
            started,
        )

    def _cached_outcome(
        self,
        identity: ApiIdentity,
        request: ChatRequest,
        request_id: str,
        alias: str,
        cached: CachedResponse,
        started: float,
    ) -> ChatOutcome:
        self.metrics.inc("cache_hits_total")
        self.metrics.inc_labeled("chat_requests_total", {"outcome": "cached"})
        body = self._completion_body(
            request_id=request_id,
            alias=alias,
            provider=cached.provider,
            model=cached.model,
            content=cached.content,
            finish_reason=cached.finish_reason,
            prompt_tokens=cached.prompt_tokens,
            completion_tokens=cached.completion_tokens,
            fallback_used=cached.fallback_used,
            attempts=0,
            cost=0,
            cached=True,
        )
        headers = self._response_headers(
            alias=alias,
            provider=cached.provider,
            model=cached.model,
            fallback_used=cached.fallback_used,
            cache_status="hit",
            cost_cents_value=0,
        )
        record = self._base_trace(identity, request, request_id, alias, started)
        record.update(
            {
                "outcome": "cached",
                "status_code": 200,
                "provider": cached.provider,
                "model": cached.model,
                "fallback_used": cached.fallback_used,
                "attempts": [],
                "attempt_count": 0,
                "cached": True,
                "prompt_tokens": cached.prompt_tokens,
                "completion_tokens": cached.completion_tokens,
                "cost_cents": 0,
            }
        )
        self._record_trace(record)
        return ChatOutcome(status_code=200, headers=headers, body=body)

    async def _complete_chat(
        self,
        identity: ApiIdentity,
        request: ChatRequest,
        request_id: str,
        alias: str,
        candidates: tuple[RouteCandidate, ...],
        reservation: Reservation,
        cache_key: str | None,
        started: float,
    ) -> ChatOutcome:
        attempts: list[dict[str, Any]] = []
        for index, candidate in enumerate(candidates):
            provider_name = candidate.provider.name
            model_name = candidate.model.model
            provider = self.providers[provider_name]
            if not self.circuit.allow(provider_name):
                attempts.append(
                    {
                        "provider": provider_name,
                        "model": model_name,
                        "outcome": "circuit_open",
                    }
                )
                self.metrics.inc_labeled(
                    "provider_attempts_total",
                    {"provider": provider_name, "model": model_name, "outcome": "circuit_open"},
                )
                continue

            attempt_started = self._clock()
            options = request.provider_options(candidate.model)
            completion: Completion | None = None
            error: ProviderError | None = None
            try:
                completion = await asyncio.wait_for(
                    provider.complete(model_name, request.messages, options),
                    timeout=self.settings.provider_timeout_ms / 1000.0,
                )
            except asyncio.TimeoutError:
                error = ProviderError(
                    "provider_timeout",
                    "Provider call timed out.",
                    status_code=504,
                    retryable=True,
                )
            except ProviderError as exc:
                error = exc
            except Exception:
                error = ProviderError(
                    "provider_error",
                    "Provider call failed.",
                    status_code=502,
                    retryable=True,
                )
            duration_ms = round((self._clock() - attempt_started) * 1000, 3)

            if error is None and completion is not None:
                self.circuit.record_success(provider_name)
                attempts.append(
                    {
                        "provider": provider_name,
                        "model": model_name,
                        "outcome": "success",
                        "duration_ms": duration_ms,
                    }
                )
                self.metrics.inc_labeled(
                    "provider_attempts_total",
                    {"provider": provider_name, "model": model_name, "outcome": "success"},
                )
                actual_cost = cost_cents(
                    completion.prompt_tokens,
                    completion.completion_tokens,
                    input_cents_per_mtok=candidate.model.input_cents_per_mtok,
                    output_cents_per_mtok=candidate.model.output_cents_per_mtok,
                )
                self.budget.reconcile(reservation, actual_cost)
                fallback_used = index > 0
                if cache_key is not None:
                    self.cache.set(
                        cache_key,
                        CachedResponse(
                            alias=alias,
                            provider=provider_name,
                            model=model_name,
                            content=completion.content,
                            finish_reason=completion.finish_reason,
                            prompt_tokens=completion.prompt_tokens,
                            completion_tokens=completion.completion_tokens,
                            fallback_used=fallback_used,
                        ),
                    )
                body = self._completion_body(
                    request_id=request_id,
                    alias=alias,
                    provider=provider_name,
                    model=model_name,
                    content=completion.content,
                    finish_reason=completion.finish_reason,
                    prompt_tokens=completion.prompt_tokens,
                    completion_tokens=completion.completion_tokens,
                    fallback_used=fallback_used,
                    attempts=len(attempts),
                    cost=actual_cost,
                    cached=False,
                )
                headers = self._response_headers(
                    alias=alias,
                    provider=provider_name,
                    model=model_name,
                    fallback_used=fallback_used,
                    cache_status="miss" if cache_key is not None else "bypass",
                    cost_cents_value=actual_cost,
                )
                self.metrics.inc_labeled(
                    "tokens_total", {"kind": "prompt"}, completion.prompt_tokens
                )
                self.metrics.inc_labeled(
                    "tokens_total", {"kind": "completion"}, completion.completion_tokens
                )
                self.metrics.inc("cost_cents_total", actual_cost)
                if fallback_used:
                    self.metrics.inc("fallbacks_total")
                self.metrics.inc_labeled("chat_requests_total", {"outcome": "success"})
                record = self._base_trace(identity, request, request_id, alias, started)
                record.update(
                    {
                        "outcome": "success",
                        "status_code": 200,
                        "provider": provider_name,
                        "model": model_name,
                        "fallback_used": fallback_used,
                        "attempts": attempts,
                        "attempt_count": len(attempts),
                        "cached": False,
                        "prompt_tokens": completion.prompt_tokens,
                        "completion_tokens": completion.completion_tokens,
                        "cost_cents": actual_cost,
                        "duration_ms": round((self._clock() - started) * 1000, 3),
                    }
                )
                self._record_trace(record)
                return ChatOutcome(status_code=200, headers=headers, body=body)

            assert error is not None
            if not error.retryable:
                self.circuit.record_success(provider_name)
                attempts.append(
                    {
                        "provider": provider_name,
                        "model": model_name,
                        "outcome": "error",
                        "error_code": error.code,
                        "duration_ms": duration_ms,
                    }
                )
                self.metrics.inc_labeled(
                    "provider_attempts_total",
                    {"provider": provider_name, "model": model_name, "outcome": "error"},
                )
                self.budget.release(reservation)
                return self._error_outcome(
                    identity,
                    request,
                    request_id,
                    status_code=error.status_code,
                    code=error.code,
                    message=error.message,
                    started=started,
                    attempts=attempts,
                )

            self.circuit.record_failure(provider_name)
            attempts.append(
                {
                    "provider": provider_name,
                    "model": model_name,
                    "outcome": "error",
                    "error_code": error.code,
                    "duration_ms": duration_ms,
                }
            )
            self.metrics.inc_labeled(
                "provider_attempts_total",
                {"provider": provider_name, "model": model_name, "outcome": "error"},
            )

        self.budget.release(reservation)
        failed = any(attempt["outcome"] == "error" for attempt in attempts)
        if failed:
            code = "all_providers_failed"
            message = "All route candidates failed."
        else:
            code = "all_providers_unavailable"
            message = "All route candidates are temporarily unavailable."
        return self._error_outcome(
            identity,
            request,
            request_id,
            status_code=503,
            code=code,
            message=message,
            started=started,
            attempts=attempts,
        )

    async def _stream_chat(
        self,
        identity: ApiIdentity,
        request: ChatRequest,
        request_id: str,
        alias: str,
        candidates: tuple[RouteCandidate, ...],
        reservation: Reservation,
        started: float,
    ) -> ChatOutcome:
        attempts: list[dict[str, Any]] = []
        for index, candidate in enumerate(candidates):
            provider_name = candidate.provider.name
            model_name = candidate.model.model
            provider = self.providers[provider_name]
            if not self.circuit.allow(provider_name):
                attempts.append(
                    {
                        "provider": provider_name,
                        "model": model_name,
                        "outcome": "circuit_open",
                    }
                )
                self.metrics.inc_labeled(
                    "provider_attempts_total",
                    {"provider": provider_name, "model": model_name, "outcome": "circuit_open"},
                )
                continue

            attempt_started = self._clock()
            options = request.provider_options(candidate.model)
            gen: Any | None = None
            first: StreamEvent | None = None
            error: ProviderError | None = None
            try:
                gen = provider.stream(model_name, request.messages, options)
                first = await asyncio.wait_for(
                    gen.__anext__(),
                    timeout=self.settings.provider_timeout_ms / 1000.0,
                )
            except StopAsyncIteration:
                error = ProviderError(
                    "provider_bad_response",
                    "Provider stream produced no data.",
                    status_code=502,
                    retryable=True,
                )
            except asyncio.TimeoutError:
                error = ProviderError(
                    "provider_timeout",
                    "Provider stream timed out before the first byte.",
                    status_code=504,
                    retryable=True,
                )
            except ProviderError as exc:
                error = exc
            except Exception:
                error = ProviderError(
                    "provider_error",
                    "Provider stream failed before the first byte.",
                    status_code=502,
                    retryable=True,
                )
            duration_ms = round((self._clock() - attempt_started) * 1000, 3)

            if error is not None:
                if gen is not None:
                    try:
                        await gen.aclose()
                    except Exception:
                        pass
                if not error.retryable:
                    self.circuit.record_success(provider_name)
                    attempts.append(
                        {
                            "provider": provider_name,
                            "model": model_name,
                            "outcome": "error",
                            "error_code": error.code,
                            "duration_ms": duration_ms,
                        }
                    )
                    self.metrics.inc_labeled(
                        "provider_attempts_total",
                        {"provider": provider_name, "model": model_name, "outcome": "error"},
                    )
                    self.budget.release(reservation)
                    return self._error_outcome(
                        identity,
                        request,
                        request_id,
                        status_code=error.status_code,
                        code=error.code,
                        message=error.message,
                        started=started,
                        attempts=attempts,
                    )
                self.circuit.record_failure(provider_name)
                attempts.append(
                    {
                        "provider": provider_name,
                        "model": model_name,
                        "outcome": "error",
                        "error_code": error.code,
                        "duration_ms": duration_ms,
                    }
                )
                self.metrics.inc_labeled(
                    "provider_attempts_total",
                    {"provider": provider_name, "model": model_name, "outcome": "error"},
                )
                continue

            assert gen is not None and first is not None
            self.circuit.record_success(provider_name)
            attempts.append(
                {
                    "provider": provider_name,
                    "model": model_name,
                    "outcome": "success",
                    "duration_ms": duration_ms,
                }
            )
            self.metrics.inc_labeled(
                "provider_attempts_total",
                {"provider": provider_name, "model": model_name, "outcome": "success"},
            )
            fallback_used = index > 0
            headers = self._response_headers(
                alias=alias,
                provider=provider_name,
                model=model_name,
                fallback_used=fallback_used,
                cache_status="bypass",
            )
            headers["X-Accel-Buffering"] = "no"
            stream_iter = self._stream_response(
                identity=identity,
                request=request,
                request_id=request_id,
                alias=alias,
                candidate=candidate,
                first=first,
                gen=gen,
                reservation=reservation,
                attempts=attempts,
                fallback_used=fallback_used,
                started=started,
            )
            return ChatOutcome(status_code=200, headers=headers, stream=stream_iter)

        self.budget.release(reservation)
        failed = any(attempt["outcome"] == "error" for attempt in attempts)
        if failed:
            code = "all_providers_failed"
            message = "All route candidates failed."
        else:
            code = "all_providers_unavailable"
            message = "All route candidates are temporarily unavailable."
        return self._error_outcome(
            identity,
            request,
            request_id,
            status_code=503,
            code=code,
            message=message,
            started=started,
            attempts=attempts,
        )

    async def _stream_response(
        self,
        *,
        identity: ApiIdentity,
        request: ChatRequest,
        request_id: str,
        alias: str,
        candidate: RouteCandidate,
        first: StreamEvent,
        gen: Any,
        reservation: Reservation,
        attempts: list[dict[str, Any]],
        fallback_used: bool,
        started: float,
    ) -> AsyncIterator[str]:
        provider_name = candidate.provider.name
        model_name = candidate.model.model
        completion_id = "chatcmpl_" + secrets.token_hex(8)
        created = int(time.time())
        finish_reason = "stop"
        usage_prompt: int | None = None
        usage_completion: int | None = None
        content_parts: list[str] = []
        settled = False
        trace_recorded = False

        async def events() -> AsyncIterator[StreamEvent]:
            yield first
            async for event in gen:
                yield event

        try:
            yield _sse(
                {
                    "id": completion_id,
                    "object": "chat.completion.chunk",
                    "created": created,
                    "model": model_name,
                    "choices": [
                        {
                            "index": 0,
                            "delta": {"role": "assistant"},
                            "finish_reason": None,
                        }
                    ],
                }
            )
            try:
                async for event in events():
                    if event.content:
                        content_parts.append(event.content)
                        yield _sse(
                            {
                                "id": completion_id,
                                "object": "chat.completion.chunk",
                                "created": created,
                                "model": model_name,
                                "choices": [
                                    {
                                        "index": 0,
                                        "delta": {"content": event.content},
                                        "finish_reason": None,
                                    }
                                ],
                            }
                        )
                    if event.finish_reason is not None:
                        finish_reason = event.finish_reason
                    if event.prompt_tokens is not None:
                        usage_prompt = event.prompt_tokens
                    if event.completion_tokens is not None:
                        usage_completion = event.completion_tokens
            except Exception as exc:
                if isinstance(exc, ProviderError):
                    stream_error = exc
                else:
                    stream_error = ProviderError(
                        "provider_error",
                        "Provider stream failed.",
                        status_code=502,
                        retryable=True,
                    )
                self.circuit.record_failure(provider_name)
                self.budget.release(reservation)
                settled = True
                attempts[-1] = {
                    "provider": provider_name,
                    "model": model_name,
                    "outcome": "stream_error",
                    "error_code": stream_error.code,
                }
                self.metrics.inc("stream_errors_total")
                self.metrics.inc_labeled(
                    "chat_requests_total", {"outcome": "stream_error"}
                )
                record = self._base_trace(identity, request, request_id, alias, started)
                record.update(
                    {
                        "outcome": "stream_error",
                        "status_code": 200,
                        "provider": provider_name,
                        "model": model_name,
                        "fallback_used": fallback_used,
                        "attempts": attempts,
                        "attempt_count": len(attempts),
                        "cached": False,
                        "prompt_tokens": 0,
                        "completion_tokens": 0,
                        "cost_cents": 0,
                        "error_code": stream_error.code,
                    }
                )
                self._record_trace(record)
                trace_recorded = True
                yield _sse(
                    error_body(
                        502,
                        "stream_interrupted",
                        "The provider stream was interrupted.",
                        request_id,
                    )
                )
                return

            prompt_tokens = (
                usage_prompt
                if usage_prompt is not None
                else estimate_prompt_tokens(request.messages)
            )
            completion_tokens = (
                usage_completion
                if usage_completion is not None
                else estimate_tokens("".join(content_parts))
            )
            actual_cost = cost_cents(
                prompt_tokens,
                completion_tokens,
                input_cents_per_mtok=candidate.model.input_cents_per_mtok,
                output_cents_per_mtok=candidate.model.output_cents_per_mtok,
            )
            self.budget.reconcile(reservation, actual_cost)
            settled = True
            if fallback_used:
                self.metrics.inc("fallbacks_total")
            self.metrics.inc_labeled("tokens_total", {"kind": "prompt"}, prompt_tokens)
            self.metrics.inc_labeled(
                "tokens_total", {"kind": "completion"}, completion_tokens
            )
            self.metrics.inc("cost_cents_total", actual_cost)
            self.metrics.inc_labeled("chat_requests_total", {"outcome": "success"})
            final_chunk = {
                "id": completion_id,
                "object": "chat.completion.chunk",
                "created": created,
                "model": model_name,
                "choices": [
                    {
                        "index": 0,
                        "delta": {},
                        "finish_reason": finish_reason,
                    }
                ],
                "usage": {
                    "prompt_tokens": prompt_tokens,
                    "completion_tokens": completion_tokens,
                    "total_tokens": prompt_tokens + completion_tokens,
                },
                "modelmux": {
                    "request_id": request_id,
                    "alias": alias,
                    "provider": provider_name,
                    "model": model_name,
                    "fallback_used": fallback_used,
                    "attempts": len(attempts),
                    "cost_cents": actual_cost,
                    "cached": False,
                },
            }
            yield _sse(final_chunk)
            yield "data: [DONE]\n\n"
            record = self._base_trace(identity, request, request_id, alias, started)
            record.update(
                {
                    "outcome": "success",
                    "status_code": 200,
                    "provider": provider_name,
                    "model": model_name,
                    "fallback_used": fallback_used,
                    "attempts": attempts,
                    "attempt_count": len(attempts),
                    "cached": False,
                    "prompt_tokens": prompt_tokens,
                    "completion_tokens": completion_tokens,
                    "cost_cents": actual_cost,
                    "duration_ms": round((self._clock() - started) * 1000, 3),
                }
            )
            self._record_trace(record)
            trace_recorded = True
        except asyncio.CancelledError:
            if not settled:
                self.budget.release(reservation)
                settled = True
            self.metrics.inc_labeled(
                "chat_requests_total", {"outcome": "client_disconnected"}
            )
            if not trace_recorded:
                record = self._base_trace(identity, request, request_id, alias, started)
                record.update(
                    {
                        "outcome": "client_disconnected",
                        "status_code": 499,
                        "provider": provider_name,
                        "model": model_name,
                        "fallback_used": fallback_used,
                        "attempts": attempts,
                        "attempt_count": len(attempts),
                        "cached": False,
                        "prompt_tokens": 0,
                        "completion_tokens": 0,
                        "cost_cents": 0,
                    }
                )
                self._record_trace(record)
            raise
        finally:
            try:
                await gen.aclose()
            except Exception:
                pass
