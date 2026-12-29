# Verified environment

This file records the exact platform, runtime, images, packages, commands, and
outputs behind the verified runs of the capstone projects in this repository
(`mlops/capstone/support-agent`, `devops/capstone/checkout-api`,
`security/capstone/toolgate`, `ai-tools/capstone/modelmux`, and
`mlops/capstone/loop-budget`). If you
reproduce the commands from this file, you should get the same results.

Captured: 2026-12-19 (UTC), on the machine where the capstone was built,
tested, smoke-tested, and load-tested. `toolgate` and `modelmux` were verified
on the same host and runtime on 2026-12-25 (UTC). `loop-budget` is the one project
that is not containerised: it measures wall-clock inference on a CPU, so it was
verified natively on the same host on 2026-12-29 (UTC) and records its own platform
in section 8.

Repository: https://github.com/vinaykagithapu/capstones
Guides:
- https://vinaykagithapu.github.io/docs/mlops/capstone/support-agent/
- https://vinaykagithapu.github.io/docs/devops/capstone/checkout-api/
- https://vinaykagithapu.github.io/docs/security/capstone/toolgate/
- https://vinaykagithapu.github.io/docs/ai-tools/capstone/modelmux/
- https://vinaykagithapu.github.io/docs/mlops/capstone/loop-budget/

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
| App images | `support-agent:1.0.0` · `checkout-api:1.0.0` · `toolgate:1.0.0` · `modelmux:1.0.0` |
| Load-balancer image | `nginx:1.27-alpine` @ `sha256:65645c7bb6a0661892a8b03b89d0743208a18dd2f3f17a54ef4b76fb8e2f2a10` |

### Packages (frozen with `pip freeze | sort` in the verified container)

All four projects use the same pinned base image and the same frozen package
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
`devops/capstone/checkout-api`, `security/capstone/toolgate`,
`ai-tools/capstone/modelmux`, or `mlops/capstone/loop-budget`) unless a path is
given.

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

### 7. modelmux — tests, evals, live smoke, hardened Compose, load test

Verified 2026-12-25 on the same host and frozen package set.

```bash
cd ai-tools/capstone/modelmux
docker build -t modelmux:1.0.0 .
docker run --rm modelmux:1.0.0 python -m pytest -o addopts="" -q
# 129 passed, 1 warning in 1.13s
# (warning: Starlette's existing httpx deprecation notice for TestClient)

docker run --rm modelmux:1.0.0 python -m evals.run_evals
# PASS for all 15 routing/policy cases
# 15/15 passed (100%) — report: /app/evals/report.json

docker run -d --name modelmux-smoke -p 8000:8000 \
  -v modelmux-smoke-traces:/app/var modelmux:1.0.0
for i in $(seq 1 30); do
  curl -fsS http://127.0.0.1:8000/readyz >/dev/null 2>&1 && break; sleep 0.5
done
BASE_URL=http://127.0.0.1:8000 bash scripts/smoke.sh
docker exec modelmux-smoke python -m app.cli routes
docker exec modelmux-smoke python -m app.cli summary --path /app/var/traces.jsonl
```

Observed smoke output (trimmed to the assertions and key lines):

```
== health and readiness
{"status":"ok","service":"modelmux","version":"1.0.0"}
ready: ['coding', 'fast', 'reasoning', 'local'] providers: ['orbit', 'tessera', 'local'] identities: 3

== unauthenticated call is rejected with an OpenAI-style envelope
ok   missing API key -> HTTP 401
error: unauthorized request_id: req_aec3cbddff73

== models lists only the aliases scoped to the key
ok   edge models -> HTTP 200
edge aliases: ['local']

== coding alias routes to the primary provider
ok   coding primary -> HTTP 200
route: orbit/orbit-pro cost_cents: 1 attempts: 1

== identical temperature-0 request is served from cache at zero cost
ok   coding cache hit -> HTTP 200
cache hit: cached: True cost_cents: 0

== X-ModelMux-No-Cache bypasses the cache
ok   coding cache bypass -> HTTP 200
cache bypass: cached: False cost_cents: 1

== primary failure falls back along the alias route
ok   fallback to local -> HTTP 200
fallback: local/local-small attempts: 2 cost_cents: 0

== streaming returns SSE chunks and a final usage chunk
ok   streaming SSE -> HTTP 200
stream: chunks: 6 content: [orbit/orbit-lite] stream a tiny poem cost_cents: 1

== reasoning alias routes to tessera
ok   reasoning primary -> HTTP 200
route: tessera/tessera-reason

== scope denial is explicit
ok   model_scope_denied -> HTTP 403

== validation rejects unsupported parameters
ok   unsupported parameter -> HTTP 400
error: invalid_request

== daily budget rejects the probe after its one-cent budget
ok   probe within budget -> HTTP 200
ok   budget_exceeded -> HTTP 402
budget: 1 / 1 remaining: 0

== usage and request traces are visible to the owning identity
ok   probe usage -> HTTP 200
usage: probe spent_cents: 1 remaining_cents: 0
ok   trace detail -> HTTP 200
trace: smoke-coding-primary outcome: success prompt_sha256: 7e5eec0470d34be1...
ok   cross-identity usage denied -> HTTP 403
ok   admin usage -> HTTP 200
admin identities: ['builder', 'edge', 'probe']

== circuit breaker opens after repeated provider failures
ok   local provider failure 1 -> HTTP 503
ok   local provider failure 2 -> HTTP 503
ok   local provider failure 3 -> HTTP 503
ok   circuit open rejects fast -> HTTP 503
circuit: all_providers_unavailable

== metrics expose counters and circuit state
modelmux_requests_total 25
modelmux_chat_requests_total{outcome="all_providers_failed"} 3
modelmux_chat_requests_total{outcome="all_providers_unavailable"} 1
modelmux_chat_requests_total{outcome="budget_exceeded"} 1
modelmux_chat_requests_total{outcome="cached"} 1
modelmux_chat_requests_total{outcome="invalid_request"} 1
modelmux_chat_requests_total{outcome="model_scope_denied"} 1
modelmux_chat_requests_total{outcome="success"} 6
modelmux_auth_failures_total 1
modelmux_budget_rejections_total 1
modelmux_cache_hits_total 1
modelmux_fallbacks_total 1
modelmux_provider_circuit_open{provider="local"} 1
modelmux_provider_circuit_open{provider="orbit"} 0
modelmux_provider_circuit_open{provider="tessera"} 0
modelmux_build_info{version="1.0.0"} 1

== smoke test passed
```

CLI routes in the same container:

```
ALIAS          ROUTES (in/out $ per 1M tokens, default max_tokens)
coding         orbit/orbit-pro ($3.00/$15.00 per M, max 256) -> tessera/tessera-reason ($5.00/$25.00 per M, max 256) -> local/local-small ($0.00/$0.00 per M, max 128)
fast           orbit/orbit-lite ($0.25/$1.25 per M, max 128) -> local/local-small ($0.00/$0.00 per M, max 128)
reasoning      tessera/tessera-reason ($5.00/$25.00 per M, max 256) -> orbit/orbit-pro ($3.00/$15.00 per M, max 256)
local          local/local-small ($0.00/$0.00 per M, max 128)
```

CLI trace summary:

```
trace: /app/var/traces.jsonl
requests: 13 (cached: 1, fallbacks: 1, errors: 6)
tokens: prompt 67 · completion 71 · total 138
cost: 5 cents ($0.05)
outcomes: all_providers_failed=3 all_providers_unavailable=1 budget_exceeded=1 cached=1 model_scope_denied=1 success=6
by alias:
  coding         requests=4 cost_cents=2 errors=1
  fast           requests=4 cost_cents=2 errors=1
  local          requests=4 cost_cents=0 errors=4
  reasoning      requests=1 cost_cents=1 errors=0
by provider:
  local          requests=1 cost_cents=0 errors=0
  none           requests=6 cost_cents=0 errors=6
  orbit          requests=5 cost_cents=4 errors=0
  tessera        requests=1 cost_cents=1 errors=0
```

Container and trace checks: `uid=10001(app) gid=10001(app) groups=10001(app)`;
trace file has 13 lines / 6958 bytes; keys include `prompt_sha256`,
`prompt_tokens`, `completion_tokens`, `cost_cents`, `attempts`, `outcome`; none
of the prompt strings (`parser`, `poem`, `probe one`, `local healthy`) appear
anywhere in the JSONL.

#### Hardened Compose

```bash
PORT=8001 docker compose up -d --build
BASE_URL=http://127.0.0.1:8001 bash scripts/smoke.sh
docker compose exec -T modelmux python -m app.cli summary --path /app/var/traces.jsonl
docker compose down -v
```

Observed: `smoke test passed`; CLI summary `requests: 13 (cached: 1, fallbacks:
1, errors: 6)`, `cost: 5 cents ($0.05)`; container inspection
`user=app cap_drop=[ALL] readonly=true no_new_privs=[no-new-privileges:true] init=true`.

#### Load test with ledger and trace verification

```bash
docker run -d --name modelmux-load -p 8000:8000 \
  -e MODELMUX_RATE_LIMIT_PER_MINUTE=0 modelmux:1.0.0
python3 scripts/load_test.py --url http://127.0.0.1:8000 --requests 120 --concurrency 10
docker exec modelmux-load python -m app.cli summary --path /app/var/traces.jsonl
docker rm -f modelmux-load
```

```json
{
  "requests": 120,
  "concurrency": 10,
  "status_counts": {
    "200": 120
  },
  "elapsed_s": 0.299,
  "rps": 400.9,
  "mean_ms": 23.58,
  "p95_ms": 39.25,
  "max_ms": 54.35,
  "spent_cents": 120,
  "budget_cents": 500,
  "reserved_cents": 0,
  "trace_events": 120
}
```

Load test printed `load test passed`; CLI summary: `requests: 120 (cached: 0,
fallbacks: 0, errors: 0)`, `tokens: prompt 960 · completion 1080 · total 2040`,
`cost: 120 cents ($1.20)`, `outcomes: success=120`. A pytest concurrency test
also runs 40 threads reserving one cent against a 10-cent budget: exactly 10
succeed, spent is 10 cents, reserved is 0.

### 8. loop-budget — native build, tests, ladder, gate

Not containerised, and deliberately so: this project measures wall-clock seconds of
CPU inference. Inside Docker it would pay the same cost plus a virtualised timer, and
its numbers would stop being comparable to the ones on the docs page. Everything else
is pinned.

| Item | Value |
| --- | --- |
| Host | Intel Core i5-7200U, 2 cores / 4 threads, 2.50 GHz base, 7.7 GB RAM, no GPU |
| OS / kernel | Ubuntu 26.04.1 LTS, `Linux 7.0.0-44-generic` |
| Build tool | `cmake 3.31.6`, installed locally under `~/opt/cmake` (no sudo on this host) |
| Inference fork | `shan18/llama.cpp` @ `c7a2009584dce855eb7dece379010e89f1ceb521` (`ggml 1.1.1`) |
| Build flags | `-DCMAKE_BUILD_TYPE=Release -DGGML_NATIVE=ON -DLLAMA_CURL=OFF -DLLAMA_BUILD_SERVER=ON` |
| Build time | 19 min wall (15:52 → 16:11), `BUILD_EXIT=0`, CPU only |
| Model | `NVIDIA-Nemotron-Labs-Dory2.0-4B-Q4_K_M.gguf`, 2,763,124,960 bytes |
| Model source | `maternion/Nemotron-Labs-Dory2.0-4B-GGUF` on Hugging Face |
| Python | `3.14.4` with `fastapi 0.170.1`, `uvicorn 0.58.0`, `httpx 0.29.0`, `pytest 9.2.0` |
| Serving flags | `-t 2 --ctx-size 4096 --jinja --no-context-shift --metrics` |
| Loop count | `--override-kv llama.dory2.num_loops=int:<k>`, a load-time setting |

Two of those values were measured rather than assumed. The quant is a hardware fact:
BF16 is 8.24 GB and does not fit in 7.7 GB of RAM, `Q4_K_M` is 2.69 GB and does. The
thread count is a measurement: `-t 4` on two physical cores decodes 28% slower than
`-t 2` (1.87 vs 2.59 tok/s), so every run below uses `-t 2`.

**Tests.**

```bash
.venv/bin/python -m pytest tests/ -q
# 29 passed
```

**One verified answer, cold and warm start.**

```bash
.venv/bin/python bench/server.py
# {"text": "115", "prompt_tokens": 32, "completion_tokens": 4,
#  "prompt_per_second": 3.39, "predicted_per_second": 1.01, "wall_s": 12.46}
# boot_s 28.6   (3.5 s once the 2.76 GB file is in page cache)
```

**The loop ladder.** 24 items × four loop counts, 96 requests, 1988 s measured:

```text
loops    acc   easy   hard  out_tok   wall_s    t/s  cost/solved  vs k=1
    1  0.542  0.750  0.125      3.8    171.9   2.30         13.2    1.00
    2  0.750  0.875  0.500      3.7    335.3   1.36         18.6    1.41
    3  0.708  0.812  0.500      3.6    616.4   0.77         36.3    2.74
    4  0.750  0.875  0.500      3.7    864.1   0.56         48.0    3.63
```

The `k=1` rung was re-run immediately after `k=4` finished, to test the obvious
confound: 2.34 tok/s against 2.30 tok/s the first time (+1.8%) and the same 13 of 24
solved. The `k=4` penalty is intrinsic, not thermal. During that rung the host was at
its memory ceiling — server RSS 3.56 GB, 3.5 GB of swap in use, 2.46 GB re-read from
the model file — which is why a 2.38× increase in layer visits appeared as a 4.1×
decode slowdown.

**The gate, passing and failing on the same measurement.**

```bash
.venv/bin/python bench/gate.py --summary results/ladder-summary.json --baseline results/baseline.json
# [PASS] accuracy 0.750 ≥ 0.700 · [PASS] cost 18.6 s ≤ 21.4 s · [PASS] truncation 0
# exit 0
```

Against a deliberately unreachable baseline (0.95 accuracy, 12.0 s per solved task)
the same committed numbers fail two checks independently and exit `1`:

```text
[FAIL] accuracy         accuracy at k=2 is 0.750, floor 0.900
[FAIL] cost_per_solved  cost per solved task at k=2 is 18.6s, ceiling 13.8s
```

## CI runs

| Run | Commit | Jobs |
| --- | --- | --- |
| [51812188940](https://github.com/vinaykagithapu/capstones/actions/runs/51812188940) | `2eb9be1` — merge AI Tools modelmux capstone | all five jobs success: `support-agent — tests · evals · live smoke`, `support-agent — 3 replicas behind nginx + load test`, `checkout-api — tests + live smoke`, `toolgate — tests · live smoke · audit · load`, `modelmux — tests · evals · live smoke · load` |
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
docker build -t modelmux:1.0.0 ai-tools/capstone/modelmux
```

The Dockerfiles in all four projects pin that digest in their `FROM` line, so a
fresh build in a new year still uses Python 3.13.18 with the same pinned package
set. If any number above differs on your machine, compare your Docker version,
base image digest, and `pip freeze` first.
