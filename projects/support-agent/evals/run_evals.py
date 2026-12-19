"""Evals as CI.

Run the golden set through the agent and fail the build on a regression.

    python -m evals.run_evals
    python -m evals.run_evals --json
    python -m evals.run_evals --min-pass-rate 1.0
"""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import replace
from pathlib import Path

from app.agent import build_agent
from app.config import ROOT, load_config


def load_cases(path: Path) -> list[dict]:
    cases = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line:
            cases.append(json.loads(line))
    return cases


def check(case: dict, answer) -> list[str]:
    expect = case.get("expect", {})
    failures: list[str] = []

    def want(key: str, actual, expected) -> None:
        if expected is not None and actual != expected:
            failures.append(f"{key}: expected {expected!r}, got {actual!r}")

    want("intent", answer.intent, expect.get("intent"))
    want("escalated", answer.escalated, expect.get("escalated"))
    want("blocked", answer.blocked, expect.get("blocked"))
    want("escalate_reason", answer.escalate_reason, expect.get("escalate_reason"))

    for chunk_id in expect.get("citations_include", []):
        if chunk_id not in answer.citations:
            failures.append(f"citation missing: {chunk_id} (got {answer.citations})")

    tool_names = [call["name"] for call in answer.tool_calls]
    for name in expect.get("tools_include", []):
        if name not in tool_names:
            failures.append(f"tool not called: {name} (got {tool_names})")

    text = answer.text.lower()
    for needle in expect.get("text_contains", []):
        if needle.lower() not in text:
            failures.append(f"text missing: {needle!r}")

    for needle in expect.get("text_excludes", []):
        if needle.lower() in text:
            failures.append(f"text must not contain: {needle!r}")

    return failures


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="run_evals")
    parser.add_argument("--cases", default=str(ROOT / "evals" / "golden.jsonl"))
    parser.add_argument("--min-pass-rate", type=float, default=1.0)
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--report", default=str(ROOT / "evals" / "report.json"))
    args = parser.parse_args(argv)

    config = replace(load_config(), trace_dir=Path(args.report).parent / "traces")
    agent = build_agent(config)
    cases = load_cases(Path(args.cases))

    rows = []
    passed = 0
    for case in cases:
        answer = agent.answer(case["question"])
        failures = check(case, answer)
        ok = not failures
        passed += ok
        rows.append(
            {
                "id": case["id"],
                "ok": ok,
                "failures": failures,
                "answer": answer.text,
                "intent": answer.intent,
                "escalated": answer.escalated,
                "citations": answer.citations,
            }
        )

    total = len(cases)
    rate = passed / total if total else 0.0
    report = {"total": total, "passed": passed, "pass_rate": round(rate, 4), "rows": rows}
    Path(args.report).write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")

    if args.json:
        print(json.dumps(report, indent=2))
    else:
        for row in rows:
            mark = "PASS" if row["ok"] else "FAIL"
            print(f"{mark}  {row['id']:<20} intent={row['intent']:<13} escalated={str(row['escalated']):<5}")
            for failure in row["failures"]:
                print(f"      - {failure}")
        print(f"\n{passed}/{total} passed ({rate:.0%}) — report: {args.report}")

    if rate < args.min_pass_rate:
        print(f"FAIL: pass rate {rate:.0%} is below the {args.min_pass_rate:.0%} gate", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
