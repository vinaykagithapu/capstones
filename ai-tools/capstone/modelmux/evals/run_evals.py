"""Routing and policy evals as CI for modelmux.

    python -m evals.run_evals
    python -m evals.run_evals --json
    python -m evals.run_evals --min-pass-rate 1.0
"""

from __future__ import annotations

import argparse
import io
import json
import sys
import tempfile
from contextlib import redirect_stdout
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from app.config import DEFAULT_CONFIG_PATH, ModelConfig, Settings
from app.server import create_app

ROOT = Path(__file__).resolve().parent.parent


def _parse_sse(raw: str) -> dict[str, Any]:
    data_lines = [
        line[5:].strip()
        for line in raw.splitlines()
        if line.startswith("data:")
    ]
    events: list[dict[str, Any]] = []
    content_parts: list[str] = []
    for line in data_lines:
        if line == "[DONE]":
            continue
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(event, dict):
            continue
        events.append(event)
        choices = event.get("choices")
        if isinstance(choices, list) and choices and isinstance(choices[0], dict):
            delta = choices[0].get("delta")
            if isinstance(delta, dict) and isinstance(delta.get("content"), str):
                content_parts.append(delta["content"])
    final = next(
        (event for event in reversed(events) if isinstance(event.get("modelmux"), dict)),
        {},
    )
    modelmux = final.get("modelmux", {}) if isinstance(final, dict) else {}
    return {
        "status": 200,
        "text": "".join(content_parts),
        "provider": modelmux.get("provider"),
        "model": modelmux.get("model"),
        "alias": modelmux.get("alias"),
        "fallback_used": modelmux.get("fallback_used"),
        "cost_cents": modelmux.get("cost_cents"),
        "cached": modelmux.get("cached"),
        "sse_ends_done": raw.rstrip().endswith("data: [DONE]"),
        "sse_contains": raw,
    }


def run_case(case: dict[str, Any]) -> dict[str, Any]:
    failures: list[str] = []
    last_result: dict[str, Any] = {}
    with tempfile.TemporaryDirectory() as directory:
        settings = Settings.from_values(
            model_config=ModelConfig.from_path(DEFAULT_CONFIG_PATH),
            trace_log_path=Path(directory) / "traces.jsonl",
            rate_limit_per_minute=0,
            provider_timeout_ms=1000,
        )
        app = create_app(settings)
        with redirect_stdout(io.StringIO()):
            with TestClient(app) as client:
                for index, step in enumerate(case.get("steps", [])):
                    headers = {"Authorization": f"Bearer {step['key']}"}
                    body = step["body"]
                    if step.get("stream"):
                        with client.stream(
                            "POST", "/v1/chat/completions", headers=headers, json=body
                        ) as response:
                            raw = b"".join(response.iter_bytes()).decode("utf-8")
                        result = _parse_sse(raw)
                        result["status"] = response.status_code
                        result["sse_raw"] = raw
                    else:
                        response = client.post(
                            "/v1/chat/completions", headers=headers, json=body
                        )
                        try:
                            parsed = response.json()
                        except ValueError:
                            parsed = {}
                        modelmux = (
                            parsed.get("modelmux", {})
                            if isinstance(parsed, dict)
                            else {}
                        )
                        error = parsed.get("error") if isinstance(parsed, dict) else {}
                        text = ""
                        if isinstance(parsed, dict):
                            choices = parsed.get("choices")
                            if (
                                isinstance(choices, list)
                                and choices
                                and isinstance(choices[0], dict)
                            ):
                                message = choices[0].get("message", {})
                                if isinstance(message, dict):
                                    text = str(message.get("content", ""))
                        result = {
                            "status": response.status_code,
                            "error": error.get("code") if isinstance(error, dict) else None,
                            "provider": modelmux.get("provider"),
                            "model": modelmux.get("model"),
                            "alias": modelmux.get("alias"),
                            "fallback_used": modelmux.get("fallback_used"),
                            "cost_cents": modelmux.get("cost_cents"),
                            "cached": modelmux.get("cached"),
                            "text": text,
                        }
                    failures.extend(check(step.get("expect", {}), result, step_index=index))
                    last_result = result
        trace_path = Path(directory) / "traces.jsonl"
        trace_text = trace_path.read_text(encoding="utf-8") if trace_path.exists() else ""
        for needle in case.get("trace_contains", []):
            if needle not in trace_text:
                failures.append(f"trace missing: {needle!r}")
        for needle in case.get("trace_excludes", []):
            if needle in trace_text:
                failures.append(f"trace contains forbidden text: {needle!r}")
    return {
        "id": case["id"],
        "ok": not failures,
        "failures": failures,
        "result": {
            key: last_result.get(key)
            for key in ("status", "provider", "model", "cached", "cost_cents", "error")
            if key in last_result
        },
    }


def check(expect: dict[str, Any], result: dict[str, Any], *, step_index: int) -> list[str]:
    failures: list[str] = []
    prefix = f"step {step_index + 1}: "
    for key, expected in expect.items():
        if key == "text_contains":
            for needle in expected:
                if needle not in str(result.get("text", "")):
                    failures.append(f"{prefix}text missing {needle!r}")
        elif key == "sse_contains":
            for needle in expected:
                if needle not in str(result.get("sse_raw", "")):
                    failures.append(f"{prefix}SSE missing {needle!r}")
        elif key in {"sse_ends_done", "sse_done"}:
            if bool(result.get("sse_ends_done")) != bool(expected):
                failures.append(
                    f"{prefix}sse_ends_done expected {expected!r}, got {result.get('sse_ends_done')!r}"
                )
        else:
            actual = result.get(key)
            if actual != expected:
                failures.append(f"{prefix}{key}: expected {expected!r}, got {actual!r}")
    return failures


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="run_evals")
    parser.add_argument("--cases", default=str(ROOT / "evals" / "cases.json"))
    parser.add_argument("--min-pass-rate", type=float, default=1.0)
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--report", default=str(ROOT / "evals" / "report.json"))
    args = parser.parse_args(argv)

    cases = json.loads(Path(args.cases).read_text(encoding="utf-8"))
    rows = [run_case(case) for case in cases]
    passed = sum(1 for row in rows if row["ok"])
    total = len(rows)
    rate = passed / total if total else 0.0
    report = {
        "total": total,
        "passed": passed,
        "pass_rate": round(rate, 4),
        "rows": rows,
    }
    Path(args.report).write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")

    if args.json:
        print(json.dumps(report, indent=2))
    else:
        for row in rows:
            mark = "PASS" if row["ok"] else "FAIL"
            result = row["result"]
            detail = (
                f"status={result.get('status')} "
                f"route={result.get('provider')}/{result.get('model')} "
                f"cost={result.get('cost_cents')}"
            )
            if result.get("error"):
                detail += f" error={result.get('error')}"
            print(f"{mark}  {row['id']:<34} {detail}")
            for failure in row["failures"]:
                print(f"      - {failure}")
        print(f"\n{passed}/{total} passed ({rate:.0%}) — report: {args.report}")

    if rate < args.min_pass_rate:
        print(
            f"FAIL: pass rate {rate:.0%} is below the {args.min_pass_rate:.0%} gate",
            file=sys.stderr,
        )
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
