"""Run the same eval set at several loop counts and measure the ladder.

Two questions this answers, per loop count:

  1. Does accuracy go up?  (graded deterministically, see grade.py)
  2. What does it cost?    (wall-clock seconds, tokens, peak RSS)

Cost per solved task is `total wall seconds / problems solved`, which is the
CPU analogue of NVIDIA's `generation cost of all attempts / number passed`.
Wall seconds are used instead of dollars because on this machine there is no
metered provider: the scarce resource is time on two cores.

Usage:
  python bench/ladder.py --loops 1 2 3 4
  python bench/ladder.py --loops 1 4 --thinking --limit 4 --out results/thinking.jsonl
  python bench/ladder.py --kv-probe            # peak RSS, per_loop vs last_loop
"""

from __future__ import annotations

import argparse
import json
import statistics
import time
from pathlib import Path

from grade import grade, load_items
from server import boot_time, peak_rss_mb, running

ROOT = Path(__file__).resolve().parent.parent
EVAL_SET = ROOT / "bench/evals.jsonl"
RESULTS = ROOT / "results"


def run_ladder(loops: list[int], items: list[dict], thinking: bool, ctx: int, threads: int, out: Path) -> list[dict]:
    rows: list[dict] = []
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text("")  # fresh run, append per row so a crash keeps evidence

    for k in loops:
        print(f"\n=== loops={k} thinking={thinking} items={len(items)} ===", flush=True)
        with running(loops=k, kv_mode="per_loop", ctx_size=ctx, threads=threads,
                     log_dir=RESULTS / "serve") as srv:
            boot = boot_time(srv)
            print(f"boot {boot}s  ctx={ctx} threads={threads}", flush=True)
            for item in items:
                max_tokens = item.get("max_tokens", 128)
                if thinking:
                    max_tokens = max(max_tokens, 512)
                res = srv.chat(
                    item["prompt"],
                    max_tokens=max_tokens,
                    thinking=thinking,
                    seed=sum(ord(c) for c in item["id"]),
                )
                verdict = grade(item, res["text"])
                row = {
                    "loops": k,
                    "kv_mode": "per_loop",
                    "thinking": thinking,
                    "ctx_size": ctx,
                    "threads": threads,
                    "id": item["id"],
                    "tier": item["tier"],
                    "category": item["category"],
                    "passed": verdict["passed"],
                    "reason": verdict["reason"],
                    "truncated": res["finish_reason"] == "length",
                    "prompt_tokens": res["prompt_tokens"],
                    "completion_tokens": res["completion_tokens"],
                    "wall_s": res["wall_s"],
                    "prefill_tps": round(res["prompt_per_second"] or 0, 2),
                    "decode_tps": round(res["predicted_per_second"] or 0, 2),
                    "boot_s": boot,
                    "answer": res["text"].strip()[:400],
                }
                rows.append(row)
                with open(out, "a", encoding="utf-8") as fh:
                    fh.write(json.dumps(row) + "\n")
                mark = "PASS" if row["passed"] else "fail"
                print(
                    f"  {item['id']:10s} {mark}  out={row['completion_tokens']:4d}t "
                    f"{row['wall_s']:7.1f}s  {row['decode_tps']:5.2f}t/s  {row['reason']}",
                    flush=True,
                )
    return rows


def summarize(rows: list[dict]) -> list[dict]:
    """One summary record per loop count."""
    out = []
    baseline = None
    for k in sorted({r["loops"] for r in rows}):
        sub = [r for r in rows if r["loops"] == k]
        solved = sum(1 for r in sub if r["passed"])
        wall = sum(r["wall_s"] for r in sub)
        cost_per_solved = wall / solved if solved else float("inf")
        if baseline is None:
            baseline = cost_per_solved
        rec = {
            "loops": k,
            "items": len(sub),
            "solved": solved,
            "accuracy": round(solved / len(sub), 4),
            "accuracy_easy": round(
                sum(r["passed"] for r in sub if r["tier"] == "easy")
                / max(1, sum(1 for r in sub if r["tier"] == "easy")), 4),
            "accuracy_hard": round(
                sum(r["passed"] for r in sub if r["tier"] == "hard")
                / max(1, sum(1 for r in sub if r["tier"] == "hard")), 4),
            "mean_completion_tokens": round(statistics.mean(r["completion_tokens"] for r in sub), 1),
            "mean_decode_tps": round(statistics.mean(r["decode_tps"] for r in sub), 2),
            "total_wall_s": round(wall, 1),
            "mean_wall_s": round(statistics.mean(r["wall_s"] for r in sub), 1),
            "truncated": sum(1 for r in sub if r["truncated"]),
            "cost_per_solved_s": round(cost_per_solved, 1),
            "cost_vs_loop1": round(cost_per_solved / baseline, 3) if baseline else None,
        }
        out.append(rec)
    return out


def kv_probe(loops: int = 4, ctx: int = 8192, threads: int = 4) -> list[dict]:
    """Peak RSS per KV mode at a fixed loop count, after touching a long context.

    Held constant: model, loop count, context length. Changed: whether every loop
    keeps its own attention KV cache or they share the last loop's.
    """
    filler = "The quick brown fox jumps over the lazy dog. " * 160  # ~2K tokens
    rows = []
    for mode in ("per_loop", "last_loop"):
        print(f"\n=== kv_mode={mode} loops={loops} ===", flush=True)
        server_rss = 0.0
        with running(loops=loops, kv_mode=mode, ctx_size=ctx, threads=threads,
                     log_dir=RESULTS / "serve") as srv:
            boot = boot_time(srv)  # read here: after a request this is spawn-to-answer
            pos = server_rss = peak_rss_mb(srv.pid)
            res = srv.chat(
                filler + "\nReply with exactly one word: ready",
                max_tokens=16,
                seed=7,
            )
            post = peak_rss_mb(srv.pid)
            rows.append({
                "loops": loops,
                "kv_mode": mode,
                "ctx_size": ctx,
                "rss_after_load_mb": round(pos, 1),
                "rss_after_long_prompt_mb": round(post, 1),
                "delta_mb": round(post - pos, 1),
                "prompt_tokens": res["prompt_tokens"],
                "boot_s": boot,
                "reply": res["text"].strip()[:80],
            })
            print(f"  rss {pos:.0f} -> {post:.0f} MB  prompt={res['prompt_tokens']}t", flush=True)
    return rows


def write_csv(summary: list[dict], path: Path) -> None:
    if not summary:
        return
    keys = list(summary[0])
    lines = [",".join(keys)]
    for rec in summary:
        lines.append(",".join(str(rec[k]) for k in keys))
    path.write_text("\n".join(lines) + "\n")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--loops", nargs="+", type=int, default=[1, 2, 3, 4])
    ap.add_argument("--limit", type=int, default=0, help="use only the first N items")
    ap.add_argument("--thinking", action="store_true", help="enable reasoning traces")
    ap.add_argument("--ctx-size", type=int, default=4096)
    ap.add_argument("--threads", type=int, default=2)
    ap.add_argument("--out", default=str(RESULTS / "ladder.jsonl"))
    ap.add_argument("--kv-probe", action="store_true", help="only run the KV memory probe")
    args = ap.parse_args()

    RESULTS.mkdir(parents=True, exist_ok=True)

    if args.kv_probe:
        rows = kv_probe(loops=max(args.loops), ctx=args.ctx_size, threads=args.threads)
        path = RESULTS / "kv-probe.jsonl"
        path.write_text("\n".join(json.dumps(r) for r in rows) + "\n")
        print(f"\nwrote {path}")
        return

    items = load_items(EVAL_SET)
    if args.limit:
        items = items[: args.limit]
    rows = run_ladder(args.loops, items, args.thinking, args.ctx_size, args.threads, Path(args.out))
    summary = summarize(rows)
    stem = Path(args.out).stem
    (RESULTS / f"{stem}-summary.json").write_text(json.dumps(summary, indent=2) + "\n")
    write_csv(summary, RESULTS / f"{stem}-summary.csv")

    print("\nsummary")
    header = f"{'loops':>5} {'acc':>6} {'easy':>6} {'hard':>6} {'out_tok':>8} {'wall_s':>8} {'t/s':>6} {'cost/solved':>12} {'vs k=1':>7}"
    print(header)
    print("-" * len(header))
    for rec in summary:
        print(
            f"{rec['loops']:>5} {rec['accuracy']:>6.3f} {rec['accuracy_easy']:>6.3f} "
            f"{rec['accuracy_hard']:>6.3f} {rec['mean_completion_tokens']:>8.1f} "
            f"{rec['total_wall_s']:>8.1f} {rec['mean_decode_tps']:>6.2f} "
            f"{rec['cost_per_solved_s']:>12.1f} {rec['cost_vs_loop1']:>7.2f}"
        )
    print(f"\nwrote {args.out}, {RESULTS / (stem + '-summary.json')}")


if __name__ == "__main__":
    main()
