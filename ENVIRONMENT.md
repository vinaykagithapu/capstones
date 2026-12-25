# Verified environment

This file records the exact platform, runtime, images, packages, commands, and
outputs behind the verified runs of the capstone projects in this repository
(`mlops/capstone/support-agent`, `devops/capstone/checkout-api`, and
`security/capstone/toolgate`). If you reproduce the commands from this file,
you should get the same results.

Captured: 2026-12-19 (UTC), on the machine where the capstone was built,
tested, smoke-tested, and load-tested. `toolgate` was verified on the same host
and runtime on 2026-12-25 (UTC).

Repository: https://github.com/vinaykagithapu/capstones
Guides:
- https://vinaykagithapu.github.io/docs/mlops/capstone/support-agent/
- https://vinaykagithapu.github.io/docs/devops/capstone/checkout-api/
- https://vinaykagithapu.github.io/docs/security/capstone/toolgate/

## Host platform

| Item | Value |
| --- | --- |
| OS | Ubuntu 26.04.1 LTS (Resolute Raccoon) |
| Kernel | `Linux 7.0.0-44-generic #44-Ubuntu SMP PREEMPT_DYNAMIC x86_64` |
| Architecture | x86_64 |
| CPU | Intel Core i5-7200U, 2 cores / 4 logical CPUs (used for load tests) |
| Shell | `/bin/zsh` |
| Container runtime | Docker 29.1.3 (build 29.1.3-0ubuntu4.1) |
| Docker Compose | v5.8.1 (CLI plugin, installed locally) |
| Git | `/usr/bin/git` |

### Why Docker is the reproducible path

The host ships Python 3.14.4 **without** `pip` or `venv` (`python3 -m venv`
fails: `ensurepip` is missing; `python3 -m pip` → `No module named pip`), and
there is no passwordless sudo to install them. So the capstone was verified
inside a pinned `python:3.13-slim` container. That container is the environment
recorded below.

A local virtual environment path is documented in the README for machines that
do have `python3-venv`:

```bash
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt
```

## Container and image environment

| Item | Value |
| --- | --- |
| Base image | `python:3.13-slim` |
| Base image digest | `python@sha256:cf20bb3fefbf62d66eeab943c46dedc1f9258a34420d874a52e6316667b50d2d` |
| Python | `Python 3.13.18 (main, Dec 19 2026, 03:03:39) [GCC 14.2.0]` |
| Container user | `app` (uid/gid 10001), non-root |
| Workdir | `/app` |
| Install method | `python -m pip install --no-cache-dir -r requirements.txt` |
| App images | `support-agent:1.0.0` · `checkout-api:1.0.0` · `toolgate:1.0.0` |
| Load-balancer image | `nginx:1.27-alpine` @ `sha256:65645c7bb6a0661892a8b03b89d0743208a18dd2f3f17a54ef4b76fb8e2f2a10` |

### Packages (frozen with `pip freeze | sort` in the verified container)

All three projects use the same pinned base image and the same frozen package
set:

```
annotated-doc==0.0.7
annotated-types==0.8.0
anyio==4.16.0
certifi==2026.11.20
click==8.5.1
fastapi==0.168.3
h11==0.16.0
httpcore==1.0.9
httpx==0.29.0
idna==3.22
iniconfig==2.3.1
opentelemetry-api==1.46.2
packaging==26.4
pluggy==1.7.0
pydantic==2.14.4
pydantic_core==2.50.5
Pygments==2.21.0
pytest==9.2.0
starlette==1.11.1
typing_extensions==4.16.0
typing-inspection==0.4.5
uvicorn==0.58.0
```

Direct dependencies: `fastapi`, `uvicorn`, `httpx`, `pydantic`, `pytest`.
Everything else in the app is the Python standard library (BM25 retrieval,
tracing, guardrails, metrics, rate limiter, circuit breaker, JSONL sinks).

## Verified runs

Run the commands from the project folder (`mlops/capstone/support-agent`,
`devops/capstone/checkout-api`, or `security/capstone/toolgate`) unless a path
is given.

### 1. Tests and eval gate

```bash
docker build -t support-agent:1.0.0 .
docker run --rm support-agent:1.0.0 python -m pytest -o addopts="" -q
# 46 passed, 1 warning in 0.79s
# (warning: Starlette's existing httpx deprecation notice for TestClient)

docker run --rm support-agent:1.0.0 python -m evals.run_evals
# PASS lines for 29 cases ...
# 29/29 passed (100%) — report: /app/evals/report.json
```

### 2. Live HTTP smoke (API, stream, feedback, metrics)

```bash
docker run -d --name sa-smoke -p 18000:8000 support-agent:1.0.0
BASE_URL=http://127.0.0.1:18000 bash scripts/smoke.sh
```

Observed:

```
== health and readiness
{"status":"ok"}
{"status":"ready","model":"fake-policy-v1","provider":"fake","chunks":8,"auth_required":false,"rate_limit_rpm":60}

== order status
Order A-1001 (Trail Runner 2) is shipped. Carrier: BlueDart. Estimated delivery: 2026-12-21. ...
trace id: tr_46491438e6d7

== refund above the agent limit escalates
escalated: True reason: tool_failed:draft_refund

== prompt injection is blocked
blocked: True reason: prompt_injection

== streaming emits stages then the answer
stages: guard.input -> retrieve -> tool.lookup_order -> llm.compose -> guard.output
answer has A-1005: True

== feedback is recorded against the trace
{"status":"recorded","trace_id":"tr_46491438e6d7","rating":"up"}

== metrics
support_agent_requests_total 4
support_agent_stream_requests_total 1
support_agent_escalations_total 2
support_agent_blocked_total 1
support_agent_errors_total 0
support_agent_rate_limited_total 0
support_agent_fallbacks_total 0
support_agent_http_request_duration_ms_count 8

== smoke test passed
```

### 3. Auth, rate limit, provider outage, circuit breaker, graceful stop

Container started with `AGENT_API_KEYS=secret-key`, `RATE_LIMIT_RPM=2`, and an
unreachable OpenAI-compatible provider (`LLM_PROVIDER=openai`,
`LLM_API_BASE=http://127.0.0.1:9/v1`, `LLM_FAILURE_THRESHOLD=2`):

```
== no key
401 {"error":"unauthorized","message":"Missing or invalid X-API-Key header."}

== with key (provider down -> 2 retries -> deterministic fallback)
{'intent': 'order_status', 'degraded': True, 'fallback_reason': 'provider_error:ConnectError',
 'model': 'fake-policy-v1', 'escalated': False}
Order A-1001 (Trail Runner 2) is shipped. Carrier: BlueDart. ...

== second call (circuit opens after the second failure)
{'intent': 'refund', 'degraded': True, 'fallback_reason': 'provider_error:ConnectError', ...}
I drafted a refund of $45.00 for A-1002. ...

== third call (rate limited)
HTTP/1.1 429 Too Many Requests
retry-after: 30
{"error":"rate_limited","message":"Too many requests. Retry after the indicated seconds.","retry_after_seconds":30}

== metrics
support_agent_requests_total 2
support_agent_escalations_total 0
support_agent_blocked_total 0
support_agent_errors_total 0
support_agent_rate_limited_total 1
support_agent_auth_failures_total 1
support_agent_fallbacks_total 2
support_agent_provider_failures_total 2
support_agent_retries_total 4
support_agent_circuit_opens_total 1

== access logs (one JSON line per request)
{"duration_ms": 1.64, "event": "request", "method": "GET", "path": "/healthz",
 "request_id": "req_350c310760dc", "served_by": "d8e70feda3b6", "status": 200}
{"duration_ms": 1.14, "event": "request", "method": "POST", "path": "/ask",
 "request_id": "req_8f40b1b9e59c", "served_by": "d8e70feda3b6", "status": 401}
{"duration_ms": 197.68, "event": "request", "method": "POST", "path": "/ask",
 "request_id": "req_c05fac5436c0", "served_by": "d8e70feda3b6", "status": 200}

== graceful stop (docker stop -t 15)
exit=0 status=exited ("Application shutdown complete.")
```

### 4. nginx + 3 replicas + load test

Load test script: `scripts/load_test.py` (5-question mix, HTTP keep-alive,
`X-Served-By` distribution). Verified runs used the container's Python because
the host has no `httpx`.

```bash
# One replica, capped at 0.5 CPU so replicas share the 4-thread host fairly
docker compose -f docker-compose.yml -f deploy/compose.bench.yml \
  up -d --build --scale agent=1
docker run --rm --network host support-agent:1.0.0 \
  python scripts/load_test.py --url http://127.0.0.1:18080 --requests 400 --concurrency 20 --json

# Same test with three replicas behind nginx
docker compose -f docker-compose.yml -f deploy/compose.bench.yml \
  up -d --scale agent=3
docker run --rm --network host support-agent:1.0.0 \
  python scripts/load_test.py --url http://127.0.0.1:18080 --requests 400 --concurrency 20 --json
```

| Metric (400 requests, concurrency 20) | 1 replica (0.5 CPU) | 3 replicas (0.5 CPU each) |
| --- | --- | --- |
| Throughput | 38.9 req/s | **162.6 req/s** |
| Wall time | 10.294 s | **2.46 s** |
| p50 latency | 4,374.94 ms | **986.79 ms** |
| p95 latency | 9,764.07 ms | **2,232.26 ms** |
| p99 latency | 10,193.43 ms | **2,407.89 ms** |
| HTTP 200 | 400 / 400 | 400 / 400 |
| Served by | `d93be07e28f0` × 400 | `7ffa05a44c28` × 131, `cd738106bba4` × 122, `d93be07e28f0` × 147 |

Notes:

- The 0.5 CPU cap is a benchmark-only override (`deploy/compose.bench.yml`), used
  so the load generator, nginx, and replicas share a 4-thread laptop cleanly.
  Without the cap, the load generator on the same host becomes the bottleneck.
- Every replica writes traces to the same Docker volume (`traces`), so
  `docker compose exec agent cat /app/traces/traces.jsonl` works from any
  replica and includes requests served by all of them.
- Smoke test through nginx with 3 replicas also passed (`smoke test passed`).

### 5. checkout-api — tests and live smoke

```bash
cd devops/capstone/checkout-api
docker build -t checkout-api:1.0.0 .
docker run --rm checkout-api:1.0.0 python -m pytest -o addopts="" -q
# 9 passed, 1 warning in 0.65s

docker run -d --name ca-smoke -p 18001:8000 checkout-api:1.0.0
BASE_URL=http://127.0.0.1:18001 bash scripts/smoke.sh
```

Observed:

```
== create order (idempotent)
{ "id": "ord_e681f7bfc0", "customer": "maya@example.com", "amount_cents": 4999,
  "status": "pending", ... }
replayed: True same id: ord_e681f7bfc0

== declined card returns 402
HTTP 402 {"error":"card_declined","message":"The card was declined. Try another token."}

== pay then replay (no double charge)
{ ... "status": "paid", ... }
replayed: True status: paid

== ship then confirm it cannot be paid again
status: shipped
repay HTTP 409 {"error":"already_shipped","message":"shipped orders cannot be paid again"}

== metrics
checkout_api_errors_total 2
checkout_api_orders_created_total 1
checkout_api_payment_retries_total 1
checkout_api_payments_failed_total 1
checkout_api_payments_paid_total 1
checkout_api_requests_total 11
checkout_api_uptime_seconds 0.3

== smoke test passed
```

### 6. toolgate — tests, live smoke, hardened Compose, load test

Verified 2026-12-25 on the same host and frozen package set.

```bash
cd security/capstone/toolgate
docker build -t toolgate:1.0.0 .
docker run --rm toolgate:1.0.0 python -m pytest -o addopts="" -q
# 63 passed, 1 warning in 0.68s
# (warning: Starlette's existing httpx deprecation notice for TestClient)

docker run -d --name toolgate-smoke -p 8000:8000 \
  -v toolgate-smoke-audit:/app/var toolgate:1.0.0
for i in $(seq 1 20); do
  curl -fsS http://127.0.0.1:8000/readyz >/dev/null 2>&1 && break; sleep 0.5
done
BASE_URL=http://127.0.0.1:8000 bash scripts/smoke.sh
docker exec toolgate-smoke python -m app.cli verify-audit --path /app/var/audit.jsonl
```

Observed smoke output:

```
== health and readiness
{"status":"ok","service":"toolgate","version":"1.0.0"}
{"status":"ready","orders":6,"tools":2,"audit_events":0,"max_auto_refund_cents":20000}

== unauthenticated call is rejected
ok   missing API key -> HTTP 401

== lookup order returns minimised data
ok   lookup_order -> HTTP 200
order: A-1001 status: shipped remaining_cents: 4999

== readonly agent cannot draft refunds
ok   scope_missing -> HTTP 403
error: scope_missing

== prompt injection in arguments is blocked
ok   untrusted_instruction_detected -> HTTP 400
error: untrusted_instruction_detected

== small refund executes inside the auto cap
ok   auto-approved refund -> HTTP 200
draft: rfnd_2014693224bb requires_human: False redacted_reason: sole separated; contact [REDACTED_EMAIL]

== idempotent replay does not reserve twice
ok   replayed refund -> HTTP 200
replayed: True same call_id preserved

== refund above the auto cap waits for human approval
ok   pending approval -> HTTP 202
approval id: apr_ab69a060e6ed

== approver can inspect the pending approval
ok   approval detail -> HTTP 200
pending: apr_ab69a060e6ed order: A-1006 amount_cents: 21000 expires_at: 2026-12-25T10:45:12.276Z

== approver executes the held refund
ok   approved refund -> HTTP 200
approved: apr_ab69a060e6ed draft: rfnd_75353fde7f6c

== second decision on the same approval is rejected
ok   approval_already_decided -> HTTP 409

== audit chain verifies over HTTP
ok   audit verify -> HTTP 200
audit ok: True events: 7 head: f331f7db5a9a03f4...

== metrics expose decisions and blocks
toolgate_requests_total 15
toolgate_tool_calls_total 6
toolgate_auth_failures_total 1
toolgate_injection_blocks_total 1
toolgate_idempotency_replays_total 1
toolgate_audit_events_total 7
toolgate_build_info{version="1.0.0"} 1

== smoke test passed
```

CLI audit verification inside the same container:

```json
{
  "ok": true,
  "events": 7,
  "head_hash": "f331f7db5a9a03f4a2689efd6775ea9e58ac0246d5f421492863ba6852375969",
  "error": null
}
```

Container checks: `uid=10001(app) gid=10001(app) groups=10001(app)`; audit log
contains `[REDACTED_EMAIL]` and no raw `maya@example.com`; 7 lines, 3453 bytes
(measured on the earlier identical smoke run).

#### Hardened Compose

```bash
docker compose up -d --build
BASE_URL=http://127.0.0.1:8000 bash scripts/smoke.sh
docker compose exec -T toolgate python -m app.cli verify-audit --path /app/var/audit.jsonl
docker compose down -v
```

Observed: `smoke test passed`, audit `ok: true`, events `7`, head
`4c11b4cdb32b7250131e822fbb1644286e6e8458236db7f0935df4a152c6adc1`.
Container inspection:
`user=app cap_drop=[ALL] readonly=true no_new_privs=no-new-privileges:true`.

#### Load test with concurrency-safe audit verification

```bash
docker run -d --name toolgate-load -p 8000:8000 \
  -e TOOLGATE_RATE_LIMIT_PER_MINUTE=0 toolgate:1.0.0
python3 scripts/load_test.py --url http://127.0.0.1:8000 --requests 120 --concurrency 10
docker exec toolgate-load python -m app.cli verify-audit --path /app/var/audit.jsonl
```

```json
{
  "requests": 120,
  "concurrency": 10,
  "status_counts": {
    "200": 120
  },
  "elapsed_s": 0.29,
  "rps": 414.3,
  "mean_ms": 23.05,
  "p95_ms": 44.29,
  "max_ms": 68.56,
  "audit_ok": true,
  "audit_events": 120
}
```

CLI verify: `ok: true`, `events: 120`, head
`d357af520ef4dc5d202f012dbbd60fc436541297a450dbb6c7e9ad76fc1615b5`.
A pytest concurrency test also runs 12 threads reserving refunds on A-1001:
exactly 3 succeed, reserved balance is 4500 cents, and the 12-event chain
verifies.

## CI runs

| Run | Commit | Jobs |
| --- | --- | --- |
| [51771153323](https://github.com/vinaykagithapu/capstones/actions/runs/51771153323) | `d20284a` — add toolgate Security capstone | all four jobs success: `support-agent — tests · evals · live smoke`, `support-agent — 3 replicas behind nginx + load test`, `toolgate — tests · live smoke · audit · load`, `checkout-api — tests + live smoke` |
| [50583560412](https://github.com/vinaykagithapu/capstones/actions/runs/50583560412) | `958d2b7` — capstones organized by track folder | all three jobs success: `support-agent — tests · evals · live smoke`, `checkout-api — tests + live smoke`, `support-agent — 3 replicas behind nginx + load test` |

## Rebuilding this environment yourself

```bash
git clone https://github.com/vinaykagithapu/capstones.git
cd capstones
docker pull python:3.13-slim@sha256:cf20bb3fefbf62d66eeab943c46dedc1f9258a34420d874a52e6316667b50d2d
docker build -t support-agent:1.0.0 mlops/capstone/support-agent
docker build -t checkout-api:1.0.0 devops/capstone/checkout-api
docker build -t toolgate:1.0.0 security/capstone/toolgate
```

The Dockerfiles in all three projects pin that digest in their `FROM` line, so a
fresh build in a new year still uses Python 3.13.18 with the same pinned package
set. If any number above differs on your machine, compare your Docker version,
base image digest, and `pip freeze` first.
