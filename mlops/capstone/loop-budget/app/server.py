"""OpenAI-compatible proxy that spends loop count per request.

The proxy is deliberately thin: it never rewrites the answer, it only decides
which warm server to use and records what that decision cost. Every response
carries `loops_used` and `escalated` so a caller can audit the routing without
reading logs.
"""

from __future__ import annotations

import os
import time
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel

from app.policy import decide, needs_escalation
from app.tiers import TierPool

STRATEGY = os.environ.get("LOOP_STRATEGY", "rule")
TIERS = [int(x) for x in os.environ.get("LOOP_TIERS", "1,2").split(",")]
THREADS = int(os.environ.get("LOOP_THREADS_PER_TIER", "2"))
CTX = int(os.environ.get("LOOP_CTX", "4096"))

pool: TierPool | None = None


@asynccontextmanager
async def lifespan(_: FastAPI):
    global pool
    pool = TierPool(TIERS, threads_per_tier=THREADS, ctx_size=CTX)
    await pool.start()
    try:
        yield
    finally:
        pool.stop()


app = FastAPI(title="loop-budget", version="1.0.0", lifespan=lifespan)


class Message(BaseModel):
    role: str
    content: str


class CompletionRequest(BaseModel):
    model: str = "dory"
    messages: list[Message]
    max_tokens: int = 128
    strategy: str | None = None
    thinking: bool = False


@app.get("/healthz")
async def healthz():
    return {"ok": True, "strategy": STRATEGY, "tiers": sorted(pool.tiers) if pool else []}


@app.get("/v1/models")
async def models():
    return {"object": "list", "data": [{"id": "dory", "object": "model"}]}


@app.post("/v1/chat/completions")
async def completions(req: CompletionRequest):
    assert pool is not None
    prompt = "\n".join(m.content for m in req.messages if m.role == "user")
    strategy = req.strategy or STRATEGY
    started = time.perf_counter()

    loops = decide(strategy, prompt, cheap=min(TIERS), expensive=max(TIERS))
    first = await pool.ask(loops, prompt, max_tokens=req.max_tokens, thinking=req.thinking)
    answer, escalated, used = first["text"], False, [loops]

    if strategy == "escalate" and needs_escalation(prompt, answer, first["finish_reason"] == "length"):
        higher = max(TIERS)
        if higher != loops:
            second = await pool.ask(higher, prompt, max_tokens=req.max_tokens, thinking=req.thinking)
            answer, escalated = second["text"], True
            used.append(higher)

    return {
        "id": f"chatcmpl-{int(started * 1000)}",
        "object": "chat.completion",
        "created": int(started),
        "model": "dory",
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": answer},
                "finish_reason": first["finish_reason"],
            }
        ],
        "loops_used": used,
        "escalated": escalated,
        "strategy": strategy,
        "latency_s": round(time.perf_counter() - started, 3),
    }


@app.get("/stats")
async def stats():
    assert pool is not None
    return {"strategy": STRATEGY, **pool.snapshot()}


@app.get("/metrics", response_class=PlainTextResponse)
async def metrics():
    """Prometheus text format, no client library."""
    assert pool is not None
    lines = [
        "# HELP loopbudget_tier_requests Requests served per loop tier",
        "# TYPE loopbudget_tier_requests counter",
    ]
    for tier in pool.tiers.values():
        lines.append(f'loopbudget_tier_requests{{loops="{tier.loops}"}} {tier.served}')
    lines += [
        "# HELP loopbudget_tier_p95_seconds p95 latency per tier",
        "# TYPE loopbudget_tier_p95_seconds gauge",
    ]
    for tier in pool.tiers.values():
        lines.append(f'loopbudget_tier_p95_seconds{{loops="{tier.loops}"}} {tier.p95():.3f}')
    return "\n".join(lines) + "\n"
