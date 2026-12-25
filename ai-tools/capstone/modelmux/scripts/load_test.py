#!/usr/bin/env python3
"""Small stdlib-only load test for modelmux.

Sends unique fast-alias completions, reports latency percentiles, and checks
the daily budget ledger and trace count afterwards.
"""

from __future__ import annotations

import argparse
import json
import statistics
import threading
import time
import urllib.error
import urllib.request
from collections import Counter
from concurrent.futures import ThreadPoolExecutor


def one_call(url: str, api_key: str, index: int) -> tuple[int, float]:
    body = json.dumps(
        {
            "model": "fast",
            "messages": [{"role": "user", "content": f"load request {index}"}],
            "temperature": 0.5,
            "max_tokens": 16,
        }
    ).encode("utf-8")
    request = urllib.request.Request(
        url + "/v1/chat/completions",
        data=body,
        method="POST",
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {api_key}",
        },
    )
    started = time.perf_counter()
    try:
        with urllib.request.urlopen(request, timeout=15) as response:
            response.read()
            status = response.status
    except urllib.error.HTTPError as exc:
        exc.read()
        status = exc.code
    except Exception:
        status = 0
    return status, time.perf_counter() - started


def get_json(url: str, api_key: str) -> dict:
    request = urllib.request.Request(
        url, headers={"Authorization": f"Bearer {api_key}"}
    )
    with urllib.request.urlopen(request, timeout=15) as response:
        return json.loads(response.read().decode("utf-8"))


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--url", default="http://127.0.0.1:8000")
    parser.add_argument("--api-key", default="mm_agent_build_demo")
    parser.add_argument("--admin-key", default="mm_admin_demo")
    parser.add_argument("--identity", default="builder")
    parser.add_argument("--requests", type=int, default=120)
    parser.add_argument("--concurrency", type=int, default=10)
    args = parser.parse_args()

    counter: Counter[int] = Counter()
    latencies: list[float] = []
    lock = threading.Lock()

    def worker(index: int) -> None:
        status, duration = one_call(args.url, args.api_key, index)
        with lock:
            counter[status] += 1
            latencies.append(duration)

    started = time.perf_counter()
    with ThreadPoolExecutor(max_workers=args.concurrency) as pool:
        list(pool.map(worker, range(args.requests)))
    elapsed = time.perf_counter() - started

    ordered = sorted(latencies)
    p95_index = min(len(ordered) - 1, int(len(ordered) * 0.95))
    usage = get_json(
        f"{args.url}/v1/usage?identity={args.identity}", args.admin_key
    )
    ready = get_json(f"{args.url}/readyz", args.admin_key)
    result = {
        "requests": args.requests,
        "concurrency": args.concurrency,
        "status_counts": {str(k): v for k, v in sorted(counter.items())},
        "elapsed_s": round(elapsed, 3),
        "rps": round(args.requests / elapsed, 1) if elapsed > 0 else 0.0,
        "mean_ms": round(statistics.fmean(ordered) * 1000, 2),
        "p95_ms": round(ordered[p95_index] * 1000, 2),
        "max_ms": round(ordered[-1] * 1000, 2),
        "spent_cents": usage.get("spent_cents"),
        "budget_cents": usage.get("budget_cents"),
        "reserved_cents": usage.get("reserved_cents"),
        "trace_events": ready.get("trace_events"),
    }
    print(json.dumps(result, indent=2))

    if counter.get(200, 0) != args.requests:
        print("load test FAILED: not every request returned 200")
        return 1
    if usage.get("spent_cents") != args.requests:
        print(
            f"load test FAILED: spent_cents {usage.get('spent_cents')} != requests {args.requests}"
        )
        return 1
    if usage.get("reserved_cents") != 0:
        print("load test FAILED: reservations were not settled")
        return 1
    if ready.get("trace_events", 0) < args.requests:
        print("load test FAILED: trace event count smaller than request count")
        return 1
    print("load test passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
