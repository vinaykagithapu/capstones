# modelmux — an OpenAI-compatible model gateway for agents

`modelmux` sits between AI agents and the model providers they call. It answers
the operational questions that show up the moment more than one agent shares a
model budget: **which model should serve this request, what happens when the
first provider is down, who is allowed to use which alias, how much has this
agent spent today, and what can we prove about the request afterwards without
storing the prompt?**

It is a small, runnable AI Tools capstone: FastAPI + pinned Docker, no external
services, deterministic tests and evals, and a live smoke test that exercises
hashed API keys and alias scopes, ordered fallbacks, a per-provider circuit
breaker, integer-cent daily budgets with atomic reservations, an exact-response
cache for `temperature: 0`, SSE streaming, PII-free traces, metrics, and the
operator CLI.

> Gateways enforce policy in code, not in prompts. Agents ask for an alias like
> `coding` or `fast`; `modelmux` decides which provider/model serves it, enforces
> the budget and scopes, and records a prompt-hash trace — never the prompt.

- Guide: https://vinaykagithapu.github.io/docs/ai-tools/capstone/modelmux/
- Repository: https://github.com/vinaykagithapu/capstones
- Path: `ai-tools/capstone/modelmux/`

## System design at a glance

```
       agent (builder / edge / probe)                     operator
                 │  POST /v1/chat/completions               │ CLI: routes | summary
                 │  Authorization: Bearer <key>             │ GET /metrics · /readyz
                 ▼                                          ▼
      ┌────────────────────────── modelmux ───────────────────────────┐
      │  JSON access log · request-id · fail-closed error handler      │
      │                                                                │
      │  1. authenticate   SHA-256 key digest + hmac.compare_digest    │
      │  2. rate limit     per-identity token bucket -> 429            │
      │  3. parse          body size, JSON, depth, strict parameters   │
      │  4. alias scope    alias must exist AND be allowed for key     │
      │  5. cache lookup   temperature == 0, non-stream, per identity  │
      │  6. budget         reserve worst-case cents atomically         │
      │  7. route          candidates in order: orbit -> tessera ->    │
      │                    local; skip open circuits; try + fallback   │
      │  8. settle         reconcile actual ceilinged cents or release │
      │  9. trace          JSONL metadata + prompt SHA-256 (no text)   │
      │ 10. metrics        Prometheus text counters and gauges         │
      └───────┬──────────────────────┬──────────────────────┬──────────┘
              │                      │                      │
      orbit / tessera / local   var/traces.jsonl      /v1/usage ledger
      (fake providers offline;  (prompt hash only)    (integer cents)
       OpenAI-compatible HTTP
       adapter included)
```

Every spend decision is made in code and recorded with integer-cent math.
Requests fail closed on unexpected errors, unknown aliases and exhausted
budgets. Prompt content is never written to traces.

## What it enforces

| Risk | Control in `modelmux` | Where |
| --- | --- | --- |
| Missing or stolen agent credentials | Bearer / `X-API-Key` keys are compared against SHA-256 digests with `hmac.compare_digest`; plaintext keys never live on `Settings` | `app/config.py`, `app/gateway.py` |
| Agent using a model outside its scope | Each API key has an explicit alias allowlist; `/v1/models` lists only those aliases; calls to other aliases return `403 model_scope_denied` | `app/server.py`, `app/gateway.py` |
| Provider outage or flaky primary | Ordered per-alias fallback candidates; retryable errors skip to the next provider; non-retryable `4xx` does not | `app/gateway.py`, `app/providers.py` |
| Repeated calls to a failing provider | Per-provider circuit breaker (3 failures, 30 s cooldown) with a single half-open trial; open circuits are skipped and reported in traces | `app/circuit.py`, `app/gateway.py` |
| Runaway agent spend | Per-identity daily budget in integer cents; each request reserves the worst-case cost across all route candidates under a lock, then reconciles actual usage (ceil per call) or releases on failure; zero-price calls stay allowed at zero budget | `app/budget.py`, `app/tokens.py` |
| Paying twice for identical deterministic answers | Bounded TTL + LRU cache for non-streaming `temperature: 0` requests, keyed by identity + alias + canonical request; hits cost `0`; `X-ModelMux-No-Cache` bypasses | `app/cache.py`, `app/gateway.py` |
| Prompt or PII leakage into logs | JSONL traces contain metadata and `prompt_sha256` only; prompt text never reaches the trace file, `/v1/requests/{id}`, or access logs | `app/traces.py`, `app/gateway.py` |
| Cross-tenant data leakage | Cache keys and usage/request visibility are scoped per identity; only the admin key may inspect other identities | `app/cache.py`, `app/server.py` |
| Request flooding | Per-identity token-bucket limiter (`429` + `Retry-After`) | `app/ratelimit.py` |
| Oversized or malformed requests | 64 KiB body limit, reject `NaN`/Infinity, nesting depth 8, strict parameter allowlist, no multimodal parts | `app/server.py`, `app/validation.py` |
| Silent failures | Fail-closed exception handler (`500 internal_error`), JSON access logs with `request_id`, Prometheus counters, `/healthz` + `/readyz` | `app/server.py`, `app/metrics.py` |

## API

All responses carry `X-Request-ID`, `X-Content-Type-Options: nosniff` and
`Cache-Control: no-store`. Chat responses add `X-ModelMux-Alias`,
`X-ModelMux-Provider`, `X-ModelMux-Model`, `X-ModelMux-Fallback`,
`X-ModelMux-Cache` (`hit`, `miss`, or `bypass`) and `X-ModelMux-Cost-Cents`.

| Method | Path | Auth | Purpose |
| --- | --- | --- | --- |
| `GET` | `/healthz` | none | Liveness |
| `GET` | `/readyz` | none | Readiness: aliases, providers, model/identity counts, cache entries, trace events, circuit states |
| `GET` | `/metrics` | none | Prometheus text metrics |
| `GET` | `/v1/models` | agent or admin | OpenAI-style model list, scoped to the key's aliases |
| `POST` | `/v1/chat/completions` | agent | OpenAI-compatible chat completions (non-stream and `stream: true` SSE) |
| `GET` | `/v1/usage` | agent or admin | Own daily budget ledger; admin may pass `?identity=<id>` or list all |
| `GET` | `/v1/requests/{id}` | agent or admin | Recent PII-free trace record for a request (agents only see their own) |

Example completion:

```bash
curl -sS -X POST http://127.0.0.1:8000/v1/chat/completions \
  -H 'Content-Type: application/json' \
  -H 'Authorization: Bearer mm_agent_build_demo' \
  -d '{"model":"coding","messages":[{"role":"user","content":"write a parser for csv"}],"temperature":0}'
```

```json
{
  "id": "chatcmpl_...",
  "object": "chat.completion",
  "created": 1798199999,
  "model": "orbit-pro",
  "choices": [
    {
      "index": 0,
      "message": {"role": "assistant", "content": "[orbit/orbit-pro] write a parser for csv"},
      "finish_reason": "stop"
    }
  ],
  "usage": {"prompt_tokens": 10, "completion_tokens": 10, "total_tokens": 20},
  "modelmux": {
    "request_id": "req_...",
    "alias": "coding",
    "provider": "orbit",
    "model": "orbit-pro",
    "fallback_used": false,
    "attempts": 1,
    "cost_cents": 1,
    "cached": false
  }
}
```

Errors use an OpenAI-style envelope plus the request id:

```json
{
  "error": {
    "message": "Daily budget exhausted for this API key.",
    "type": "billing_error",
    "param": null,
    "code": "budget_exceeded"
  },
  "request_id": "req_...",
  "budget": {
    "identity": "probe", "period": "2026-12-25", "budget_cents": 1,
    "spent_cents": 1, "reserved_cents": 0, "remaining_cents": 0
  }
}
```

Streaming responses are SSE `chat.completion.chunk` events ending with a final
usage/modelmux chunk and `data: [DONE]`. Fallback happens only before the first
byte; an interruption afterwards records `stream_error`, releases the budget
reservation, opens the provider circuit, and emits a final error event.

### Demo routing table

| Alias | Ordered candidates (in/out cents per 1M tokens) | Default `max_tokens` |
| --- | --- | --- |
| `coding` | `orbit/orbit-pro` (300/1500) → `tessera/tessera-reason` (500/2500) → `local/local-small` (0/0) | 256 |
| `fast` | `orbit/orbit-lite` (25/125) → `local/local-small` (0/0) | 128 |
| `reasoning` | `tessera/tessera-reason` (500/2500) → `orbit/orbit-pro` (300/1500) | 256 |
| `local` | `local/local-small` (0/0) | 128 |

Demo keys are public test credentials:

| Identity | Key | Aliases | Daily budget |
| --- | --- | --- | --- |
| `builder` | `mm_agent_build_demo` | `coding`, `fast`, `reasoning` | 500 cents ($5.00) |
| `edge` | `mm_agent_local_demo` | `local` | 100 cents ($1.00) |
| `probe` | `mm_agent_probe_demo` | `fast` | 1 cent ($0.01) |
| `admin` | `mm_admin_demo` | all (model list / usage / traces only) | n/a |

The default providers are deterministic fakes so tests, evals, CI, and the
live smoke need no API keys or network. Fake providers fail when a user message
contains `[[fail:<provider>]]` (`[[fail:orbit]]`, `[[fail:tessera]]`,
`[[fail:local]]`). The `openai` provider type in `config/models.json` calls any
OpenAI-compatible `/chat/completions` endpoint through `httpx` with
`api_key_env`; it is covered by unit tests with `httpx.MockTransport`, not a
live third-party provider.

## Verified quick start

These commands were run on 2026-12-25 against the pinned image; exact outputs
are in [`ENVIRONMENT.md`](../../../ENVIRONMENT.md).

```bash
cd ai-tools/capstone/modelmux

# build, test (129 tests), and run the eval gate (15/15)
docker build -t modelmux:1.0.0 .
docker run --rm modelmux:1.0.0 python -m pytest -o addopts="" -q
docker run --rm modelmux:1.0.0 python -m evals.run_evals

# live smoke against the container
docker run -d --name modelmux-smoke -p 8000:8000 \
  -v modelmux-smoke-traces:/app/var modelmux:1.0.0
for i in $(seq 1 30); do curl -fsS http://127.0.0.1:8000/readyz && break; sleep 0.5; done
BASE_URL=http://127.0.0.1:8000 bash scripts/smoke.sh
docker exec modelmux-smoke python -m app.cli routes
docker exec modelmux-smoke python -m app.cli summary --path /app/var/traces.jsonl
docker rm -f modelmux-smoke && docker volume rm modelmux-smoke-traces
```

Or use the Makefile targets:

```bash
make docker-build docker-test docker-evals
make docker-run smoke docker-summary
make compose-up smoke compose-down
```

### Eval gate

`python -m evals.run_evals` boots the app with an isolated trace file and runs
15 routing/policy cases as CI: primary routing for each alias, free local
routing, fallback on primary failure, all-providers-failed, scope denial,
unknown alias, budget exhaustion, cache hit, cache isolation by identity,
non-zero-temperature cache bypass, trace privacy (`trace_excludes` prompt text
and requires `prompt_sha256`), circuit opening, and SSE streaming. It writes
`evals/report.json` and exits non-zero if the pass rate drops below
`--min-pass-rate` (default `1.0`).

### Hardened Compose deployment

`docker-compose.yml` runs the service non-root (`uid 10001`), with a read-only
root filesystem, all Linux capabilities dropped, `no-new-privileges`, an `init`
process, a named volume for traces, and a `/tmp` tmpfs. Verified with:

```bash
PORT=8001 docker compose up -d --build
BASE_URL=http://127.0.0.1:8001 bash scripts/smoke.sh
docker compose exec -T modelmux python -m app.cli summary --path /app/var/traces.jsonl
docker compose down -v
```

### Load and concurrency check

```bash
docker run -d --name modelmux-load -p 8000:8000 \
  -e MODELMUX_RATE_LIMIT_PER_MINUTE=0 modelmux:1.0.0
python3 scripts/load_test.py --url http://127.0.0.1:8000 --requests 120 --concurrency 10
docker exec modelmux-load python -m app.cli summary --path /app/var/traces.jsonl
docker rm -f modelmux-load
```

The load test sends 120 unique `fast`-alias requests (1 cent each) at
concurrency 10, then checks every response was `200`, the budget ledger spent
exactly 120 cents, reservations returned to 0, and at least 120 trace events
were recorded. Observed: 120/120 HTTP 200, 400.9 req/s (0.299 s wall, mean
23.58 ms, p95 39.25 ms, max 54.35 ms), spent 120/500 cents, reserved 0, and
120 valid trace events. Pytest also includes a 40-thread budget reservation
test asserting exactly 10 one-cent reservations succeed against a 10-cent
budget.

## Configuration

| Environment variable | Default | Meaning |
| --- | --- | --- |
| `MODELMUX_CONFIG` | `config/models.json` | Providers, model prices, and alias route table |
| `MODELMUX_API_KEYS` | demo map | JSON object: `{"identity":{"key":"...","aliases":["fast"],"budget_cents":10}}`; when set, demo keys are not accepted |
| `MODELMUX_ADMIN_KEY` | `mm_admin_demo` | Admin API key (must differ from every agent key) |
| `MODELMUX_TRACE_LOG` | `/app/var/traces.jsonl` (local: `var/traces.jsonl`) | Append-only metadata trace path |
| `MODELMUX_RATE_LIMIT_PER_MINUTE` | `60` | Token refill rate per identity (`0` disables limiting) |
| `MODELMUX_RATE_LIMIT_BURST` | `10` (Compose: `30`) | Token bucket capacity |
| `MODELMUX_PROVIDER_TIMEOUT_MS` | `10000` | Per-attempt provider timeout |
| `MODELMUX_CIRCUIT_FAILURE_THRESHOLD` | `3` | Consecutive retryable failures before opening a provider circuit |
| `MODELMUX_CIRCUIT_COOLDOWN_SECONDS` | `30` | Open-circuit cooldown before one half-open trial |
| `MODELMUX_CACHE_TTL_SECONDS` | `300` | Deterministic response cache TTL (`0` disables caching) |
| `MODELMUX_CACHE_MAX_ENTRIES` | `256` | Response cache LRU capacity |
| `MODELMUX_MAX_BODY_BYTES` | `65536` | Maximum request body |

**Demo keys and admin key are public test credentials.** Production
deployments must inject `MODELMUX_API_KEYS` and `MODELMUX_ADMIN_KEY` as
secrets; when `MODELMUX_API_KEYS` is set, the demo keys are rejected. Provider
secrets are read from the environment variable named by each `openai`
provider's `api_key_env`, never from the JSON config.

## Cost model

- Prices are integer cents per million tokens per model.
- Each call's cost is `ceil((prompt_tokens * input_price + completion_tokens *
  output_price) / 1_000_000)` in whole cents; free models cost 0.
- Token counts come from provider-reported usage when present, otherwise a
  deterministic ~4-chars/token estimate for offline fake providers.
- Before a provider call, `modelmux` reserves the worst-case cost of the alias's
  route using the most expensive candidate's input/output prices and `max_tokens`
  (or the largest candidate default). Concurrent requests are serialized on the
  reservation under a lock, so they cannot spend past the daily budget.
- On success the reservation is reconciled to actual cost; on failure or
  stream interruption it is released. Cache hits reserve nothing and cost 0.
- Budgets reset at UTC midnight. State is in-process; see the boundary below.

## Security model and production boundary

`modelmux` is honest about what the single-container capstone does not solve:

- **In-memory state.** Daily budget ledgers, cache entries, circuit state,
  rate-limit buckets, and recent trace records live in the process. Run one
  uvicorn worker per container (as the Dockerfile does). Restarting resets
  budgets and cache; replicas do not share them. Production requires a
  transactional ledger (e.g. Postgres) for budgets/reservations, a shared cache
  and limiter (e.g. Redis), and shared circuit state, or sticky routing.
- **Trace sink.** The JSONL trace file is a local append-only metadata log with
  no shipped retention/rotation. Production should ship traces to a central
  log store with retention limits. `prompt_sha256` is a hash, not anonymization
  of the response or of provider-side logs; providers still see prompt text.
- **Prompt content in memory.** Prompts are validated, sent to the provider,
  and discarded; the response cache stores response text (not prompts) for
  `temperature: 0`, so treat the cache as sensitive data and scope/expire it
  accordingly (it is identity-scoped and bounded here).
- **Cache correctness.** Only non-streaming `temperature: 0` requests are
  cached, keyed by identity, alias, and the normalized request fields. This
  assumes a deterministic upstream for `temperature: 0`; providers that ignore
  the parameter or change models behind the same name can return stale answers
  until TTL expiry. `X-ModelMux-No-Cache` bypasses it.
- **Auth and transport.** One static key per identity, no key rotation, expiry,
  or per-key revocation API. TLS, mTLS, network policy, and WAF/edge rate
  limits belong to the platform. `--proxy-headers --forwarded-allow-ips=*`
  trusts proxy headers only because the container is expected behind a trusted
  proxy; restrict it otherwise.
- **Provider adapters.** Fake providers are for deterministic verification. The
  OpenAI-compatible HTTP adapter supports non-stream and SSE chat completions
  with bearer auth and usage parsing, and is unit-tested with a mock transport;
  verify it against your chosen live provider before relying on it. Tool calls
  are accepted and forwarded in requests, but the fake provider never emits
  tool-call deltas.
- **Metrics and health.** `/healthz`, `/readyz`, and `/metrics` are
  unauthenticated so orchestrators and Prometheus can scrape them; restrict
  them at the network layer in production. Metrics expose provider/model
  labels only, no identities or prompts.
- **Data.** `config/models.json` contains synthetic providers, aliases, and
  prices. Do not put real API keys or customer records in the repository.

## Project layout

```
modelmux/
├── app/
│   ├── budget.py      # integer-cent daily budget ledger + atomic reservations
│   ├── cache.py       # bounded TTL/LRU deterministic response cache
│   ├── circuit.py     # per-provider circuit breaker with half-open trial
│   ├── cli.py         # python -m app.cli routes | summary
│   ├── config.py      # env/JSON settings, hashed key digests, strict config
│   ├── errors.py      # OpenAI-compatible error envelopes
│   ├── gateway.py     # auth, scopes, routing/fallback, cache/budget/trace orchestration
│   ├── metrics.py     # Prometheus text counters and gauges
│   ├── providers.py   # deterministic fake + OpenAI-compatible httpx adapters
│   ├── ratelimit.py   # per-identity token bucket
│   ├── server.py      # FastAPI routes, middleware, fail-closed handler
│   ├── tokens.py      # deterministic token estimate + integer-cent cost math
│   ├── traces.py      # JSONL metadata traces + bounded recent-request index
│   └── validation.py  # strict chat request validation
├── config/models.json # synthetic providers, prices, alias routes
├── evals/             # 15 routing/policy eval cases + CI runner
├── tests/             # 129 tests: config, cost, budget, cache, circuit, API, providers, CLI
├── scripts/
│   ├── smoke.sh       # live end-to-end smoke against a running gateway
│   └── load_test.py   # stdlib concurrency/throughput + budget/trace check
├── Dockerfile         # python:3.13-slim pinned by digest, non-root uid 10001
├── docker-compose.yml # hardened single service + trace volume
├── Makefile
└── requirements.txt   # frozen packages shared with the other capstones
```
