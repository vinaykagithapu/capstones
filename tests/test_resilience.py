import json

from app.llm import FakeLLM, LLMResponse
from app.resilience import ResilientLLM

CALL = dict(question="q", chunks=[], tool_results=[], intent="order_status", escalate_reason="")


def _response(text: str = "primary answer") -> LLMResponse:
    return LLMResponse(
        text=text, prompt_tokens=1, completion_tokens=1, cost_usd=0.0, model="primary-model"
    )


class Scripted:
    model = "primary-model"

    def __init__(self, outcomes):
        self.outcomes = list(outcomes)
        self.calls = 0

    def compose(self, **kwargs):
        self.calls += 1
        outcome = self.outcomes.pop(0) if self.outcomes else TimeoutError("scripted")
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome


class Switchable:
    model = "primary-model"

    def __init__(self, fail: bool = True) -> None:
        self.fail = fail
        self.calls = 0

    def compose(self, **kwargs):
        self.calls += 1
        if self.fail:
            raise TimeoutError("provider down")
        return _response("recovered answer")


class Fallback:
    model = "fallback-model"

    def compose(self, **kwargs):
        return LLMResponse(
            text="fallback answer",
            prompt_tokens=2,
            completion_tokens=2,
            cost_usd=0.0,
            model="fallback-model",
        )


def test_transient_failures_retry_with_exponential_backoff():
    sleeps: list[float] = []
    primary = Scripted([TimeoutError(), TimeoutError(), _response()])
    llm = ResilientLLM(primary, Fallback(), max_retries=2, backoff_base_s=0.25, sleep=sleeps.append)
    result = llm.compose(**CALL)
    assert result.text == "primary answer"
    assert result.degraded is False
    assert result.attempts == 3
    assert sleeps == [0.25, 0.5]
    assert primary.calls == 3
    assert llm.stats() == {"provider_failures": 0, "retries": 2, "circuit_opens": 0}


def test_persistent_failure_falls_back_and_marks_degraded():
    sleeps: list[float] = []
    primary = Scripted([TimeoutError(), TimeoutError(), TimeoutError()])
    llm = ResilientLLM(primary, Fallback(), max_retries=2, backoff_base_s=0.25, sleep=sleeps.append)
    result = llm.compose(**CALL)
    assert result.text == "fallback answer"
    assert result.model == "fallback-model"
    assert result.degraded is True
    assert result.fallback_reason == "provider_error:TimeoutError"
    assert result.attempts == 3
    assert len(sleeps) == 2
    stats = llm.stats()
    assert stats["provider_failures"] == 1
    assert stats["retries"] == 2


def test_non_transient_error_is_not_retried():
    sleeps: list[float] = []
    primary = Scripted([ValueError("bad request")])
    llm = ResilientLLM(primary, Fallback(), max_retries=2, backoff_base_s=0.25, sleep=sleeps.append)
    result = llm.compose(**CALL)
    assert result.degraded is True
    assert result.fallback_reason == "provider_error:ValueError"
    assert result.attempts == 1
    assert sleeps == []
    assert primary.calls == 1


def test_circuit_opens_after_threshold_and_recovers_after_cooldown():
    clock = [0.0]
    primary = Switchable(fail=True)
    llm = ResilientLLM(
        primary,
        Fallback(),
        max_retries=0,
        failure_threshold=2,
        cooldown_s=30.0,
        sleep=lambda _: None,
        clock=lambda: clock[0],
    )
    first = llm.compose(**CALL)
    second = llm.compose(**CALL)
    assert first.degraded is True and second.degraded is True
    assert llm.circuit_open is True
    assert primary.calls == 2

    third = llm.compose(**CALL)
    assert third.degraded is True
    assert third.fallback_reason == "circuit_open"
    assert third.attempts == 0
    assert primary.calls == 2  # short-circuited: the provider was not called
    assert llm.stats()["circuit_opens"] == 1

    clock[0] += 31.0
    primary.fail = False
    recovered = llm.compose(**CALL)
    assert recovered.text == "recovered answer"
    assert recovered.degraded is False
    assert llm.circuit_open is False
    assert primary.calls == 3


def test_agent_marks_trace_degraded_when_provider_is_down(agent):
    agent.llm = ResilientLLM(
        Switchable(fail=True),
        FakeLLM(),
        max_retries=1,
        backoff_base_s=0.0,
        failure_threshold=5,
        sleep=lambda _: None,
    )
    answer = agent.answer("Where is order A-1001?")
    assert answer.degraded is True
    assert answer.fallback_reason == "provider_error:TimeoutError"
    assert answer.model == "fake-policy-v1"
    assert "BlueDart" in answer.text
    records = [json.loads(line) for line in agent.sink.path.read_text().splitlines()]
    record = next(r for r in records if r["trace_id"] == answer.trace_id)
    assert record["degraded"] is True
    assert record["fallback_reason"] == "provider_error:TimeoutError"
    compose = next(s for s in record["spans"] if s["name"] == "llm.compose")
    assert compose["attributes"]["degraded"] is True
    assert compose["attributes"]["attempts"] == 2
