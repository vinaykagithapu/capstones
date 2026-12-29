"""Compare routing strategies on the same eval set, on the same hardware.

Each strategy answers every item; what changes is how much compute it spends and
therefore accuracy, mean latency, and p95. The table this prints is the whole
point of the capstone: a cheaper policy has to be cheaper *and* no worse, or it
is just a slower way to be wrong.

Usage:
  python bench/compare.py                 # all four strategies, live, tiers 1 and 2
  python bench/compare.py --from-ladder results/ladder.jsonl   # replay a committed run
  python bench/compare.py --limit 8       # quick pass
"""

from __future__ import annotations

import argparse
import asyncio
import json
import statistics
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))  # so `app` imports work when run as a script

from app.policy import STRATEGIES, decide, needs_escalation  # noqa: E402
from app.tiers import TierPool  # noqa: E402

sys.path.insert(0, str(ROOT / "bench"))
from grade import grade, load_items  # noqa: E402

RESULTS = ROOT / "results"


async def run_strategy(pool: TierPool, strategy: str, items: list[dict]) -> list[dict]:
    rows = []
    for item in items:
        prompt = item["prompt"]
        loops = decide(strategy, prompt, cheap=min(pool.loops), expensive=max(pool.loops))
        first = await pool.ask(loops, prompt, max_tokens=item.get("max_tokens", 128))
        answer, used, escalated = first["text"], [loops], False
        wall = first["wall_s"]

        if strategy == "escalate" and needs_escalation(prompt, answer, first["finish_reason"] == "length"):
            higher = max(pool.loops)
            if higher != loops:
                second = await pool.ask(higher, prompt, max_tokens=item.get("max_tokens", 128))
                answer, escalated = second["text"], True
                used.append(higher)
                wall += second["wall_s"]

        verdict = grade(item, answer)
        rows.append({
            "strategy": strategy,
            "id": item["id"],
            "tier": item["tier"],
            "loops_used": used,
            "escalated": escalated,
            "passed": verdict["passed"],
            "reason": verdict["reason"],
            "wall_s": round(wall, 3),
            "answer": answer.strip()[:200],
        })
        print(f"  {strategy:9s} {item['id']:10s} loops={used} {'PASS' if verdict['passed'] else 'fail'} {wall:7.1f}s", flush=True)
    return rows


def replay_from_ladder(
    items: list[dict], strategies: list[str], ladder_path: Path, tiers: list[int]
) -> tuple[list[dict], dict]:
    """Recompute every strategy from the per-item measurements already on disk.

    Why this exists: a live comparison needs two warm tiers, and on this host two
    tiers cannot be sustained alongside a desktop (stage 3 measured the second tier
    falling to 0.02 tok/s before the client timed out). The per-item wall times and
    answers at each loop count are already measured under identical conditions, and
    the policy code below is the same code the live proxy runs, so replaying it over
    those rows answers the same question without pretending to have served them.
    """
    by_id: dict[str, dict[int, dict]] = {}
    for line in ladder_path.read_text().splitlines():
        if not line.strip():
            continue
        rec = json.loads(line)
        if rec["loops"] not in tiers:  # only the tiers this deployment runs
            continue
        by_id.setdefault(rec["id"], {})[rec["loops"]] = rec

    rows: list[dict] = []
    for strategy in strategies:
        for item in items:
            measured = by_id[item["id"]]
            cheap, expensive = min(measured), max(measured)
            loops = decide(strategy, item["prompt"], cheap=cheap, expensive=expensive)
            first = measured[loops]
            answer, used, escalated = first["answer"], [loops], False
            wall = first["wall_s"]

            if (
                strategy == "escalate"
                and needs_escalation(item["prompt"], answer, bool(first.get("truncated")))
                and expensive != loops
            ):
                second = measured[expensive]
                answer, escalated = second["answer"], True
                used.append(expensive)
                wall += second["wall_s"]

            verdict = grade(item, answer)
            rows.append({
                "strategy": strategy,
                "id": item["id"],
                "tier": item["tier"],
                "loops_used": used,
                "escalated": escalated,
                "passed": verdict["passed"],
                "reason": verdict["reason"],
                "wall_s": round(wall, 3),
                # the stored verdict and the re-grade must agree; a mismatch means
                # the grader changed under a committed measurement
                "verdict_matches_measurement": bool(verdict["passed"]) == bool(measured[used[-1]]["passed"]),
                "answer": answer.strip()[:200],
            })
            print(
                f"  {strategy:9s} {item['id']:10s} loops={used} "
                f"{'PASS' if verdict['passed'] else 'fail'} {wall:7.1f}s (replay)",
                flush=True,
            )
    return rows, {"mode": "ladder-replay", "source": str(ladder_path), "tiers": sorted(tiers)}


def summarize(rows: list[dict]) -> list[dict]:
    out = []
    r_loops = sorted({max(r["loops_used"]) for r in rows} | {min(min(r["loops_used"]) for r in rows)})
    for strategy in STRATEGIES:
        sub = [r for r in rows if r["strategy"] == strategy]
        if not sub:
            continue
        solved = sum(1 for r in sub if r["passed"])
        wall = sum(r["wall_s"] for r in sub)
        lat = sorted(r["wall_s"] for r in sub)
        p95 = lat[min(len(lat) - 1, int(round(0.95 * (len(lat) - 1))))]
        label = {"floor": f"always{min(r_loops)}", "ceiling": f"always{max(r_loops)}"}.get(strategy, strategy)
        out.append({
            "strategy": strategy,
            "label": label,
            "items": len(sub),
            "solved": solved,
            "accuracy": round(solved / len(sub), 4),
            "mean_loops": round(statistics.mean(sum(r["loops_used"]) for r in sub), 2),
            "escalations": sum(1 for r in sub if r["escalated"]),
            "mean_latency_s": round(statistics.mean(r["wall_s"] for r in sub), 1),
            "p95_latency_s": round(p95, 1),
            "total_wall_s": round(wall, 1),
            "cost_per_solved_s": round(wall / solved, 1) if solved else None,
        })
    return out


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--threads", type=int, default=2, help="threads per tier")
    ap.add_argument("--ctx-size", type=int, default=2048,
                    help="context per tier; two warm tiers must fit in RAM together")
    ap.add_argument("--tiers", type=int, nargs="+", default=[1, 2],
                    help="warm loop counts to route between (default 1 2, from stage 2)")
    ap.add_argument("--strategies", nargs="+", default=list(STRATEGIES))
    ap.add_argument("--from-ladder", default="",
                    help="replay strategies over a committed results/ladder.jsonl "
                         "instead of serving live (two warm tiers do not fit here)")
    args = ap.parse_args()

    items = load_items(ROOT / "bench/evals.jsonl")
    if args.limit:
        items = items[: args.limit]

    RESULTS.mkdir(parents=True, exist_ok=True)

    if args.from_ladder:
        rows, snapshot = replay_from_ladder(
            items, args.strategies, Path(args.from_ladder), sorted(set(args.tiers))
        )
        summary = summarize(rows)
        mismatches = sum(1 for r in rows if not r["verdict_matches_measurement"])
        (RESULTS / "routing.json").write_text(
            json.dumps({"summary": summary, "tiers": snapshot, "rows": rows}, indent=2) + "\n"
        )
        print(f"\nreplay integrity: {len(rows) - mismatches}/{len(rows)} verdicts match the measurement")
    else:
        pool = TierPool(args.tiers, threads_per_tier=args.threads, ctx_size=args.ctx_size)
        print(f"starting tiers {sorted(args.tiers)} ...", flush=True)
        await pool.start()
        print("tiers up:", {k: v.boot_s for k, v in pool.tiers.items()}, flush=True)

        rows = []
        try:
            for strategy in args.strategies:
                print(f"\n=== strategy={strategy} ===", flush=True)
                rows += await run_strategy(pool, strategy, items)
        finally:
            snapshot = pool.snapshot()
            pool.stop()

        summary = summarize(rows)
        (RESULTS / "routing.json").write_text(
            json.dumps({"summary": summary, "tiers": snapshot, "rows": rows}, indent=2) + "\n"
        )

    header = f"{'strategy':10s} {'acc':>6} {'mean_k':>7} {'escal':>6} {'mean_s':>8} {'p95_s':>7} {'cost/solved':>12}"
    print("\n" + header)
    print("-" * len(header))
    for rec in summary:
        print(
            f"{rec['label']:10s} {rec['accuracy']:>6.3f} {rec['mean_loops']:>7.2f} "
            f"{rec['escalations']:>6d} {rec['mean_latency_s']:>8.1f} {rec['p95_latency_s']:>7.1f} "
            f"{str(rec['cost_per_solved_s']):>12s}"
        )
    print(f"\nwrote {RESULTS / 'routing.json'}")


if __name__ == "__main__":
    asyncio.run(main())
