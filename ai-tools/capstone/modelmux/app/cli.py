"""Operator CLI: show routes and summarize trace logs.

    python -m app.cli routes
    python -m app.cli summary --path var/traces.jsonl --json
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

from .config import DEFAULT_CONFIG_PATH, ConfigError, ModelConfig


def _price(cents_per_mtok: int) -> str:
    return f"${cents_per_mtok / 100:.2f}"


def cmd_routes(args: argparse.Namespace) -> int:
    try:
        config = ModelConfig.from_path(args.config)
    except ConfigError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    print(f"{'ALIAS':<14} ROUTES (in/out $ per 1M tokens, default max_tokens)")
    for alias, candidates in config.aliases.items():
        rendered = " -> ".join(
            f"{candidate.provider.name}/{candidate.model.model} "
            f"({_price(candidate.model.input_cents_per_mtok)}/"
            f"{_price(candidate.model.output_cents_per_mtok)} per M, "
            f"max {candidate.model.default_max_tokens})"
            for candidate in candidates
        )
        print(f"{alias:<14} {rendered}")
    return 0


def summarize_trace(path: str | Path) -> dict[str, Any]:
    outcomes: Counter[str] = Counter()
    by_alias: dict[str, dict[str, Any]] = {}
    by_provider: dict[str, dict[str, Any]] = {}
    requests = 0
    cached = 0
    fallbacks = 0
    errors = 0
    prompt_tokens = 0
    completion_tokens = 0
    cost_cents_total = 0
    malformed = 0
    trace_path = Path(path)
    for line in trace_path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            record = json.loads(line)
        except json.JSONDecodeError:
            malformed += 1
            continue
        if not isinstance(record, dict):
            malformed += 1
            continue
        requests += 1
        outcome = str(record.get("outcome", "unknown"))
        outcomes[outcome] += 1
        is_cached = bool(record.get("cached"))
        is_fallback = bool(record.get("fallback_used"))
        if is_cached:
            cached += 1
        if is_fallback:
            fallbacks += 1
        if outcome not in {"success", "cached"}:
            errors += 1
        prompt = int(record.get("prompt_tokens") or 0)
        completion = int(record.get("completion_tokens") or 0)
        cost = int(record.get("cost_cents") or 0)
        prompt_tokens += prompt
        completion_tokens += completion
        cost_cents_total += cost
        alias = str(record.get("alias") or "unknown")
        provider = str(record.get("provider") or "none")
        for bucket, name in ((by_alias, alias), (by_provider, provider)):
            entry = bucket.setdefault(
                name, {"requests": 0, "cost_cents": 0, "errors": 0}
            )
            entry["requests"] += 1
            entry["cost_cents"] += cost
            if outcome not in {"success", "cached"}:
                entry["errors"] += 1
    return {
        "path": str(trace_path),
        "requests": requests,
        "cached": cached,
        "fallbacks": fallbacks,
        "errors": errors,
        "prompt_tokens": prompt_tokens,
        "completion_tokens": completion_tokens,
        "total_tokens": prompt_tokens + completion_tokens,
        "cost_cents": cost_cents_total,
        "outcomes": dict(sorted(outcomes.items())),
        "by_alias": dict(sorted(by_alias.items())),
        "by_provider": dict(sorted(by_provider.items())),
        "malformed": malformed,
    }


def cmd_summary(args: argparse.Namespace) -> int:
    path = Path(args.path)
    try:
        summary = summarize_trace(path)
    except OSError as exc:
        print(f"error: cannot read trace file {path}: {exc}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(summary, indent=2))
    else:
        print(f"trace: {summary['path']}")
        print(
            f"requests: {summary['requests']} "
            f"(cached: {summary['cached']}, fallbacks: {summary['fallbacks']}, "
            f"errors: {summary['errors']})"
        )
        print(
            f"tokens: prompt {summary['prompt_tokens']} · "
            f"completion {summary['completion_tokens']} · "
            f"total {summary['total_tokens']}"
        )
        print(
            f"cost: {summary['cost_cents']} cents "
            f"(${summary['cost_cents'] / 100:.2f})"
        )
        print("outcomes: " + " ".join(
            f"{key}={value}" for key, value in summary["outcomes"].items()
        ))
        for label, key in (("by alias", "by_alias"), ("by provider", "by_provider")):
            print(f"{label}:")
            for name, entry in summary[key].items():
                print(
                    f"  {name:<14} requests={entry['requests']} "
                    f"cost_cents={entry['cost_cents']} errors={entry['errors']}"
                )
        if summary["malformed"]:
            print(f"malformed lines: {summary['malformed']}")
    if summary["malformed"]:
        print(f"FAIL: {summary['malformed']} malformed trace line(s)", file=sys.stderr)
        return 1
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.cli")
    sub = parser.add_subparsers(dest="command", required=True)

    routes = sub.add_parser("routes", help="Print the alias routing table")
    routes.add_argument("--config", default=str(DEFAULT_CONFIG_PATH))
    routes.set_defaults(func=cmd_routes)

    summary = sub.add_parser("summary", help="Summarize a JSONL trace log")
    summary.add_argument("--path", default="var/traces.jsonl")
    summary.add_argument("--json", action="store_true")
    summary.set_defaults(func=cmd_summary)

    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
