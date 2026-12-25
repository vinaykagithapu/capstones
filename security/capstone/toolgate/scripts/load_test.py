#!/usr/bin/env python3
"""Small stdlib-only load test for toolgate.

Sends unique-idempotent-key lookup_order calls, reports latency percentiles,
and asks the gateway to verify its audit chain after the run.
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
        {"tool": "lookup_order", "arguments": {"order_id": "A-1001"}}
    ).encode("utf-8")
    request = urllib.request.Request(
        url + "/v1/tool-calls",
        data=body,
        method="POST",
        headers={
            "Content-Type": "application/json",
            "X-API-Key": api_key,
            "Idempotency-Key": f"load-{index}",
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


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--url", default="http://127.0.0.1:8000")
    parser.add_argument("--api-key", default="tg_agent_support_demo")
    parser.add_argument("--approver-key", default="tg_approver_demo")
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
    result = {
        "requests": args.requests,
        "concurrency": args.concurrency,
        "status_counts": {str(k): v for k, v in sorted(counter.items())},
        "elapsed_s": round(elapsed, 3),
        "rps": round(args.requests / elapsed, 1) if elapsed > 0 else 0.0,
        "mean_ms": round(statistics.fmean(ordered) * 1000, 2),
        "p95_ms": round(ordered[p95_index] * 1000, 2),
        "max_ms": round(ordered[-1] * 1000, 2),
    }

    verify_request = urllib.request.Request(
        args.url + "/v1/audit/verify",
        headers={"X-Approver-Key": args.approver_key},
    )
    with urllib.request.urlopen(verify_request, timeout=15) as response:
        verification = json.loads(response.read().decode("utf-8"))
    result["audit_ok"] = verification.get("ok")
    result["audit_events"] = verification.get("events")
    print(json.dumps(result, indent=2))

    if counter.get(200, 0) != args.requests or not verification.get("ok"):
        print("load test FAILED")
        return 1
    if verification.get("events", 0) < args.requests:
        print("audit event count smaller than request count")
        return 1
    print("load test passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
