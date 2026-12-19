"""HTTP service around the same agent.

    uvicorn app.server:app --host 0.0.0.0 --port 8000

Endpoints: GET /healthz, GET /readyz, GET /metrics, POST /ask.
"""

from __future__ import annotations

from typing import Any

from fastapi import FastAPI
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel, Field

from .agent import Agent, build_agent
from .config import load_config

app = FastAPI(title="support-agent", version="1.0.0", description="LLMOps capstone service")

_agent: Agent | None = None
_counters = {"requests": 0, "escalations": 0, "blocked": 0, "errors": 0}


def get_agent() -> Agent:
    global _agent
    if _agent is None:
        _agent = build_agent(load_config())
    return _agent


class AskRequest(BaseModel):
    question: str = Field(min_length=1, max_length=2000)


@app.get("/healthz")
def healthz() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/readyz")
def readyz() -> dict[str, Any]:
    agent = get_agent()
    return {"status": "ready", "model": agent.llm.model, "chunks": len(agent.retriever.chunks)}


@app.get("/metrics", response_class=PlainTextResponse)
def metrics() -> str:
    lines = [f"support_agent_{name}_total {value}" for name, value in _counters.items()]
    return "\n".join(lines) + "\n"


@app.post("/ask")
def ask(payload: AskRequest) -> dict[str, Any]:
    _counters["requests"] += 1
    try:
        answer = get_agent().answer(payload.question)
    except Exception:
        _counters["errors"] += 1
        raise
    if answer.escalated:
        _counters["escalations"] += 1
    if answer.blocked:
        _counters["blocked"] += 1
    return answer.as_dict()
