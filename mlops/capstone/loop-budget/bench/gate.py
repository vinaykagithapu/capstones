"""Fail the build when the pinned budget gets worse.

Stage 4 of the capstone. A model capstone usually gates on an eval score. This
one gates on an eval score *at a fixed compute budget*, because the whole point
of Dory2.0 is that the same checkpoint can produce many scores depending on how
much compute you hand it. A pipeline that reports "accuracy went up" without
recording the loop count has measured nothing.

Usage:
  python bench/gate.py                     # compares results/ladder-summary.json
  python bench/gate.py --summary path.json --baseline results/baseline.json
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def load(path: Path) -> dict:
    if not path.exists():
        sys.exit(f"gate: missing {path}. Run `make ladder` first.")
    return json.loads(path.read_text())


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--summary", default=str(ROOT / "results/ladder-summary.json"))
    ap.add_argument("--baseline", default=str(ROOT / "results/baseline.json"))
    args = ap.parse_args()

    summary = load(Path(args.summary))
    baseline = load(Path(args.baseline))

    pinned = baseline["pinned_loops"]
    row = next((r for r in summary if r["loops"] == pinned), None)
    if row is None:
        sys.exit(f"gate: summary has no run at the pinned loop count {pinned}")

    acc_floor = baseline["accuracy"] - baseline.get("accuracy_tolerance", 0.05)
    cost_ceiling = baseline["cost_per_solved_s"] * (1 + baseline.get("cost_tolerance", 0.15))

    checks = [
        (
            "accuracy",
            row["accuracy"],
            acc_floor,
            f"accuracy at k={pinned} is {row['accuracy']:.3f}, floor {acc_floor:.3f}",
            row["accuracy"] >= acc_floor,
        ),
        (
            "cost_per_solved",
            row["cost_per_solved_s"],
            cost_ceiling,
            f"cost per solved task at k={pinned} is {row['cost_per_solved_s']:.1f}s, ceiling {cost_ceiling:.1f}s",
            row["cost_per_solved_s"] <= cost_ceiling,
        ),
        (
            "truncation",
            row["truncated"],
            0,
            f"{row['truncated']} answers hit max_tokens at k={pinned}",
            row["truncated"] == 0,
        ),
    ]

    failed = 0
    print(f"gate: pinned budget k={pinned}  ({row['items']} items)\n")
    for name, value, threshold, message, ok in checks:
        print(f"  [{'PASS' if ok else 'FAIL'}] {name:16s} {message}")
        failed += 0 if ok else 1

    print()
    if failed:
        sys.exit(f"gate: {failed} check(s) failed")
    print("gate: all checks passed")


if __name__ == "__main__":
    main()
