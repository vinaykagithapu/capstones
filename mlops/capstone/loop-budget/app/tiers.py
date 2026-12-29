"""Keep one llama-server warm per loop count, and measure what that costs.

Two facts make this unusual:

  * The loop count cannot change per request, so a "tier" is a process.
  * The weights are mmapped from one file, so two tiers share the same physical
    pages in the page cache. A second tier costs its KV cache and its own
    buffers, not another 2.7 GB.

That second fact is why an elastic router is affordable at all on 7.7 GB, and it
is measured rather than assumed: `scripts/measure_tiers.sh` records total RSS and
MemAvailable with one tier and with two.
"""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, field

import httpx

from bench.server import DEFAULT_BIN, DEFAULT_MODEL, build_command, free_port, peak_rss_mb
import subprocess


@dataclass
class Tier:
    loops: int
    port: int
    proc: subprocess.Popen
    base_url: str
    boot_s: float = 0.0
    served: int = 0
    latencies: list[float] = field(default_factory=list)

    def p95(self) -> float:
        if not self.latencies:
            return 0.0
        ordered = sorted(self.latencies)
        idx = min(len(ordered) - 1, int(round(0.95 * (len(ordered) - 1))))
        return ordered[idx]

    def mean(self) -> float:
        return sum(self.latencies) / len(self.latencies) if self.latencies else 0.0


class TierPool:
    """A set of servers, one per loop count, started together."""

    def __init__(self, loops: list[int], threads_per_tier: int = 2, ctx_size: int = 4096):
        self.loops = sorted(set(loops))
        self.threads_per_tier = threads_per_tier
        self.ctx_size = ctx_size
        self.tiers: dict[int, Tier] = {}
        self.logs = []

    async def start(self, boot_timeout: float = 600) -> None:
        for k in self.loops:
            port = free_port(8399 + 10 * self.loops.index(k))
            log_path = f"/tmp/opencode/loop-budget-tier-{k}.log"
            self.logs.append(log_path)
            started = time.perf_counter()
            with open(log_path, "wb") as log:
                proc = subprocess.Popen(
                    build_command(
                        bin_path=DEFAULT_BIN,
                        model_path=DEFAULT_MODEL,
                        port=port,
                        loops=k,
                        kv_mode="per_loop",
                        ctx_size=self.ctx_size,
                        threads=self.threads_per_tier,
                    ),
                    stdout=log,
                    stderr=subprocess.STDOUT,
                )
            tier = Tier(loops=k, port=port, proc=proc, base_url=f"http://127.0.0.1:{port}")
            await self._wait_healthy(tier, boot_timeout)
            tier.boot_s = round(time.perf_counter() - started, 1)
            self.tiers[k] = tier

    async def _wait_healthy(self, tier: Tier, timeout: float) -> None:
        deadline = time.time() + timeout
        async with httpx.AsyncClient(timeout=3) as client:
            while time.time() < deadline:
                if tier.proc.poll() is not None:
                    raise RuntimeError(f"tier k={tier.loops} exited early; see log")
                try:
                    r = await client.get(f"{tier.base_url}/health")
                    if r.status_code == 200:
                        return
                except httpx.HTTPError:
                    pass
                await asyncio.sleep(0.5)
        raise TimeoutError(f"tier k={tier.loops} not healthy after {timeout}s")

    def pick(self, loops: int) -> Tier:
        if loops in self.tiers:
            return self.tiers[loops]
        raise KeyError(f"no tier running at {loops} loops (have {sorted(self.tiers)})")

    async def ask(self, loops: int, prompt: str, max_tokens: int = 128, thinking: bool = False) -> dict:
        tier = self.pick(loops)
        payload = {
            "model": "dory",
            "messages": [{"role": "user", "content": prompt}],
            "max_tokens": max_tokens,
            "temperature": 1.0,
            "top_p": 0.95,
            "top_k": 0,
            "min_p": 0.0,
            "chat_template_kwargs": {"enable_thinking": thinking},
        }
        started = time.perf_counter()
        async with httpx.AsyncClient(timeout=1800) as client:
            resp = await client.post(f"{tier.base_url}/v1/chat/completions", json=payload)
            resp.raise_for_status()
            data = resp.json()
        wall = time.perf_counter() - started
        tier.served += 1
        tier.latencies.append(wall)
        choice = data["choices"][0]
        return {
            "text": choice["message"].get("content") or "",
            "finish_reason": choice.get("finish_reason"),
            "loops": loops,
            "wall_s": round(wall, 3),
            "completion_tokens": (data.get("usage") or {}).get("completion_tokens", 0),
        }

    def snapshot(self) -> dict:
        return {
            "tiers": [
                {
                    "loops": t.loops,
                    "boot_s": t.boot_s,
                    "served": t.served,
                    "p95_s": round(t.p95(), 3),
                    "mean_s": round(t.mean(), 3),
                    "peak_rss_mb": round(peak_rss_mb(t.proc.pid), 1),
                }
                for t in self.tiers.values()
            ]
        }

    def stop(self) -> None:
        for tier in self.tiers.values():
            if tier.proc.poll() is None:
                tier.proc.terminate()
                try:
                    tier.proc.wait(timeout=30)
                except subprocess.TimeoutExpired:
                    tier.proc.kill()
        self.tiers.clear()
