"""The agent loop: guard, plan, retrieve, act, compose, guard, trace."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable

from .config import Config
from .guardrails import check_input, check_output, redact
from .llm import LLM
from .planner import INTENT_QUERY, plan
from .retrieval import Retriever
from .tools import Tools
from .tracing import Trace, TraceSink

StageCallback = Callable[[dict[str, Any]], None]


@dataclass
class Answer:
    text: str
    intent: str
    citations: list[str] = field(default_factory=list)
    tool_calls: list[dict[str, Any]] = field(default_factory=list)
    escalated: bool = False
    escalate_reason: str = ""
    blocked: bool = False
    trace_id: str = ""
    latency_ms: float = 0.0
    cost_usd: float = 0.0
    model: str = ""
    degraded: bool = False
    fallback_reason: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {
            "text": self.text,
            "intent": self.intent,
            "citations": self.citations,
            "tool_calls": self.tool_calls,
            "escalated": self.escalated,
            "escalate_reason": self.escalate_reason,
            "blocked": self.blocked,
            "trace_id": self.trace_id,
            "latency_ms": self.latency_ms,
            "cost_usd": self.cost_usd,
            "model": self.model,
            "degraded": self.degraded,
            "fallback_reason": self.fallback_reason,
        }


class Agent:
    def __init__(
        self,
        config: Config,
        retriever: Retriever,
        tools: Tools,
        llm: LLM,
        sink: TraceSink,
    ) -> None:
        self.config = config
        self.retriever = retriever
        self.tools = tools
        self.llm = llm
        self.sink = sink

    def answer(self, question: str, on_event: StageCallback | None = None) -> Answer:
        # The trace is a log: redact direct identifiers before anything is recorded.
        trace = Trace(redact(question), on_event=on_event)
        citations: list[str] = []
        tool_results: list[dict[str, Any]] = []

        with trace.span("guard.input") as span:
            guard = check_input(question)
            span.attributes.update(guard.as_dict())

        if not guard.ok:
            answer = Answer(
                text=(
                    "I did not act on that message. I can help with orders, refunds, "
                    "delivery, warranty, and policy questions."
                ),
                intent="blocked",
                escalated=True,
                escalate_reason=guard.reason,
                blocked=True,
                model=self.llm.model,
            )
            return self._finish(trace, answer, citations, tool_results)

        current_plan = plan(guard.text)

        with trace.span("retrieve", k=self.config.top_k) as span:
            expansion = INTENT_QUERY.get(current_plan.intent, "")
            query = f"{guard.text} {expansion}".strip()
            matches = self.retriever.search(query, k=self.config.top_k)
            chunks = [chunk for chunk, _ in matches]
            span.attributes.update(
                {
                    "chunks": [c.id for c in chunks],
                    "scores": [score for _, score in matches],
                }
            )
        citations = [c.id for c in chunks]

        for name, args in current_plan.tool_calls:
            with trace.span(f"tool.{name}") as span:
                call = self.tools.run(name, **args)
                span.attributes.update(call.as_dict())
            tool_results.append(call.as_dict())

        escalate_reason = current_plan.escalate_reason
        if not escalate_reason:
            failed = next((r for r in tool_results if not r["ok"]), None)
            if failed:
                escalate_reason = f"tool_failed:{failed['name']}"
            elif current_plan.intent == "unknown" and not chunks:
                escalate_reason = "no_evidence"
            elif current_plan.intent == "unknown":
                escalate_reason = "no_evidence"

        with trace.span("llm.compose", model=self.llm.model) as span:
            completion = self.llm.compose(
                question=guard.text,
                chunks=chunks,
                tool_results=tool_results,
                intent=current_plan.intent,
                escalate_reason=escalate_reason,
            )
            span.attributes.update(
                {
                    "prompt_tokens": completion.prompt_tokens,
                    "completion_tokens": completion.completion_tokens,
                    "cost_usd": completion.cost_usd,
                    "attempts": completion.attempts,
                    "degraded": completion.degraded,
                    "fallback_reason": completion.fallback_reason,
                }
            )

        text = completion.text
        with trace.span("guard.output") as span:
            out = check_output(text)
            span.attributes.update(out.as_dict())
        if not out.ok:
            escalate_reason = escalate_reason or "unsafe_output"
            text = (
                "I need a human support specialist to confirm the details before I state them."
            )

        text = redact(text)
        answer = Answer(
            text=text,
            intent=current_plan.intent,
            citations=citations,
            tool_calls=tool_results,
            escalated=bool(escalate_reason),
            escalate_reason=escalate_reason,
            model=completion.model,
            cost_usd=completion.cost_usd,
            degraded=completion.degraded,
            fallback_reason=completion.fallback_reason,
        )
        return self._finish(trace, answer, citations, tool_results, current_plan.as_dict())

    def _finish(
        self,
        trace: Trace,
        answer: Answer,
        citations: list[str],
        tool_results: list[dict[str, Any]],
        plan_dict: dict[str, Any] | None = None,
    ) -> Answer:
        answer.trace_id = trace.id
        record = trace.finish(
            intent=answer.intent,
            escalated=answer.escalated,
            escalate_reason=answer.escalate_reason,
            blocked=answer.blocked,
            citations=citations,
            tools=[r["name"] for r in tool_results],
            cost_usd=answer.cost_usd,
            over_budget=answer.cost_usd > self.config.request_budget_usd,
            degraded=answer.degraded,
            fallback_reason=answer.fallback_reason,
            model=answer.model,
            plan=plan_dict or {},
            answer=answer.text,
        )
        self.sink.write(record)
        answer.latency_ms = record["duration_ms"]
        return answer


def build_agent(config: Config) -> Agent:
    from .llm import build_llm
    from .retrieval import build_retriever

    retriever = build_retriever(config.data_dir)
    tools = Tools(config.data_dir / "orders.json", config.max_refund_cents)
    return Agent(config, retriever, tools, build_llm(config), TraceSink(config.trace_dir))
