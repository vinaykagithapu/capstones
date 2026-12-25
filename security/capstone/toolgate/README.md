# toolgate — a policy enforcement gateway for agent tool calls

`toolgate` sits between an AI agent and the tools it wants to call. It answers
one question for every call: **is this specific agent allowed to run this
specific tool with these exact arguments right now — and can we prove what
happened afterwards?**

It is a small, runnable Security capstone: FastAPI + pinned Docker, no
external services, deterministic tests, and a live smoke test that exercises
authentication, authorization, prompt-injection blocking, PII redaction, the
$200 automatic refund cap, human approval, idempotency, rate limiting, audit
verification, and metrics.

> Security writes the policies in code, not in prompts. The agent asks the
> gateway; the gateway enforces. The LLM never decides whether a tool call is
> allowed.

- Guide: https://vinaykagithapu.github.io/docs/security/capstone/toolgate/
- Repository: https://github.com/vinaykagithapu/capstones
- Path: `security/capstone/toolgate/`

## System design at a glance

```
          agent (untrusted caller)                human approver
                    │                                   │
                    │  POST /v1/tool-calls              │ POST /v1/approvals/{id}
                    │  X-API-Key + Idempotency-Key      │ X-Approver-Key
                    ▼                                   ▼
        ┌───────────────────────── toolgate ──────────────────────────┐
        │  JSON access log · request-id · fail-closed error handler   │
        │                                                             │
        │  1. authenticate  hashed X-API-Key -> agent identity/scopes │
        │  2. rate limit    token bucket per identity -> 429          │
        │  3. parse         body size, JSON, depth, exact keys        │
        │  4. idempotency   (agent, key, payload fingerprint)         │
        │  5. injection     scan every string argument recursively    │
        │  6. policy        default-deny allowlist + required scope   │
        │  7. schema        strict types, ranges, no extra keys       │
        │  8. business cap  <= $200 auto; above -> human approval     │
        │                   reserve refundable balance atomically     │
        │  9. audit         PII-redacted, hash-chained JSONL append   │
        │ 10. metrics       Prometheus text counters                  │
        └───────────────┬──────────────────────────────┬──────────────┘
                        │                              │
             data/orders.json                 var/audit.jsonl
             (minimised outputs only)        (seq + prev_hash + hash)
```

Every decision is made in code and recorded in an append-only audit chain.
Errors fail closed. Customer PII is never returned and never written to the
audit log.

## What it enforces

| Risk | Control in `toolgate` | Where |
| --- | --- | --- |
| Stolen or missing agent credentials | `X-API-Key` compared against SHA-256 digests with `hmac.compare_digest`; plaintext keys are not stored on `Settings` | `app/config.py`, `app/policy.py` |
| Agent calling a tool it should not use | Default-deny allowlist (`lookup_order`, `draft_refund`) + per-agent scopes (`orders:read`, `refunds:draft`) | `app/policy.py` |
| Confused-deputy refunds | Business cap enforced in code: amounts ≤ `$200` auto-draft, above wait for a human approver with a separate key; `final_sale` and refundable balance cannot be exceeded | `app/store.py`, `app/policy.py` |
| Prompt injection smuggled in tool arguments or approval notes | Recursive regex scan for instruction-override patterns before any policy/approval action | `app/security.py` |
| Replay and double-refund | `Idempotency-Key` scoped per agent; same payload replays stored response, different payload returns `409 idempotency_conflict` | `app/store.py`, `app/policy.py` |
| PII leaking into responses, logs or audit | `lookup_order` returns only ordered items/status/refundable amounts; emails, cards, SSNs and phone numbers are redacted from refund reasons and audit args | `app/security.py`, `app/store.py` |
| Audit log tampering | JSONL hash chain (`prev_hash` + `hash`); every append includes `seq`; startup refuses to extend a broken chain; CLI and HTTP verify endpoints | `app/audit.py`, `app/cli.py` |
| Request flooding / brute force | Per-identity token-bucket rate limiter (`429` + `Retry-After`) | `app/ratelimit.py` |
| Oversized / malformed input | 8 KiB body limit, reject `NaN`/Infinity, max nesting depth 4, exact top-level keys, strict argument schemas | `app/server.py`, `app/policy.py` |
| Silent failures | Fail-closed exception handler (`500 internal_error`), JSON access logs with `request_id`, Prometheus counters, `/healthz` + `/readyz` | `app/server.py`, `app/metrics.py` |

## API

All responses carry `X-Request-ID`, `X-Content-Type-Options: nosniff` and
`Cache-Control: no-store`.

| Method | Path | Auth | Purpose |
| --- | --- | --- | --- |
| `GET` | `/healthz` | none | Liveness |
| `GET` | `/readyz` | none | Readiness: order count, tool count, audit events, auto-cap |
| `GET` | `/metrics` | none | Prometheus text metrics |
| `POST` | `/v1/tool-calls` | `X-API-Key` + `Idempotency-Key` | Policy-enforced tool call |
| `GET` | `/v1/approvals/{id}` | `X-Approver-Key` | Inspect a pending/decided approval (PII-redacted) |
| `POST` | `/v1/approvals/{id}` | `X-Approver-Key` | `approve` or `deny`; `approve` executes the held draft |
| `GET` | `/v1/audit/verify` | `X-Approver-Key` | Verify the audit hash chain |

Example tool call:

```bash
curl -sS -X POST http://127.0.0.1:8000/v1/tool-calls \
  -H 'Content-Type: application/json' \
  -H 'X-API-Key: tg_agent_support_demo' \
  -H 'Idempotency-Key: demo-1' \
  -d '{"tool":"draft_refund","arguments":{"order_id":"A-1001","amount_cents":1500,"reason":"sole separated; contact maya@example.com"}}'
```

```json
{
  "request_id": "req_...",
  "call_id": "call_...",
  "status": "executed",
  "decision": "allowed",
  "replayed": false,
  "result": {
    "draft_id": "rfnd_...",
    "order_id": "A-1001",
    "amount_cents": 1500,
    "reason": "sole separated; contact [REDACTED_EMAIL]",
    "status": "draft",
    "requires_human": false,
    "remaining_refundable_cents": 3499
  }
}
```

Above `$200` the gateway returns `202 pending_approval` with an `approval_id`
after reserving the refundable balance. The approver inspects and decides:

```bash
curl -sS http://127.0.0.1:8000/v1/approvals/apr_... \
  -H 'X-Approver-Key: tg_approver_demo'

curl -sS -X POST http://127.0.0.1:8000/v1/approvals/apr_... \
  -H 'Content-Type: application/json' \
  -H 'X-Approver-Key: tg_approver_demo' \
  -d '{"decision":"approve","reason":"verified damage with customer"}'
```

Denying or letting the approval TTL (default 900 s) elapse releases the
reservation. A second decision returns `409 approval_already_decided`.

## Verified quick start

These commands were run on 2026-12-25 against the pinned image; exact outputs
are in [`ENVIRONMENT.md`](../../../ENVIRONMENT.md).

```bash
cd security/capstone/toolgate

# build and test (63 tests)
docker build -t toolgate:1.0.0 .
docker run --rm toolgate:1.0.0 python -m pytest -o addopts="" -q

# live smoke against the container
docker run -d --name toolgate-smoke -p 8000:8000 \
  -v toolgate-smoke-audit:/app/var toolgate:1.0.0
for i in $(seq 1 20); do curl -fsS http://127.0.0.1:8000/readyz && break; sleep 0.5; done
BASE_URL=http://127.0.0.1:8000 bash scripts/smoke.sh

# verify the audit chain with the CLI inside the container
docker exec toolgate-smoke python -m app.cli verify-audit --path /app/var/audit.jsonl
docker rm -f toolgate-smoke && docker volume rm toolgate-smoke-audit
```

Or use the Makefile targets:

```bash
make docker-build docker-test
make docker-run smoke audit-verify docker-stop
make compose-up && make smoke && make compose-down
```

### Hardened Compose deployment

`docker-compose.yml` runs the service non-root (`uid 10001`), with a read-only
root filesystem, all Linux capabilities dropped, `no-new-privileges`, an `init`
process, a named volume for the audit log, and a `/tmp` tmpfs. Verified with:

```bash
docker compose up -d --build
make smoke CONTAINER=toolgate-toolgate-1
docker compose down -v
```

### Load and concurrency check

```bash
docker run -d --name toolgate-load -p 8000:8000 \
  -e TOOLGATE_RATE_LIMIT_PER_MINUTE=0 toolgate:1.0.0
python3 scripts/load_test.py --url http://127.0.0.1:8000 --requests 120 --concurrency 10
docker exec toolgate-load python -m app.cli verify-audit --path /app/var/audit.jsonl
docker rm -f toolgate-load
```

The load test sends 120 unique-idempotency-key calls and then verifies the
audit chain: 120/120 HTTP 200, 414.3 req/s (0.29 s wall, mean 23.05 ms, p95
44.29 ms, max 68.56 ms), and 120 valid audit events. A pytest concurrency test
also runs 12 threads reserving refunds on the same order and asserts exactly
three succeed and the chain verifies.

## Configuration

| Environment variable | Default | Meaning |
| --- | --- | --- |
| `TOOLGATE_AGENT_KEYS` | demo map | JSON object: `{"agent-id":{"key":"...","scopes":["orders:read"]}}` |
| `TOOLGATE_APPROVER_KEY` | `tg_approver_demo` | Approver API key (must differ from every agent key) |
| `TOOLGATE_AUDIT_LOG` | `/app/var/audit.jsonl` (local: `var/audit.jsonl`) | Hash-chained JSONL audit path |
| `TOOLGATE_ORDERS_PATH` | `data/orders.json` | Grounding data for orders |
| `TOOLGATE_RATE_LIMIT_PER_MINUTE` | `60` | Token refill rate per identity (`0` disables limiting) |
| `TOOLGATE_RATE_LIMIT_BURST` | `10` | Token bucket capacity |
| `TOOLGATE_MAX_AUTO_REFUND_CENTS` | `20000` | Auto-approved refund cap ($200) |
| `TOOLGATE_HARD_MAX_REFUND_CENTS` | `1000000` | Rejected above this amount |
| `TOOLGATE_APPROVAL_TTL_SECONDS` | `900` | Human approval window before reservation release |
| `TOOLGATE_MAX_IDEMPOTENCY_ENTRIES` | `2048` | Bounded LRU cache size |
| `TOOLGATE_MAX_BODY_BYTES` | `8192` | Maximum request body |

**Demo keys are public test credentials** (`tg_agent_support_demo`,
`tg_agent_readonly_demo`, `tg_approver_demo`). Production deployments must
inject `TOOLGATE_AGENT_KEYS` and `TOOLGATE_APPROVER_KEY` as secrets; when
`TOOLGATE_AGENT_KEYS` is set, the demo keys are not accepted.

## Security model and production boundary

`toolgate` is honest about what the single-container capstone does not solve:

- **In-memory state.** Orders' refund reservations, approvals, idempotency
  entries and rate-limit buckets live in the process. Run one uvicorn worker per
  container (as the Dockerfile does). Restarting the container resets them, and
  replicas do not share them. Production requires a transactional store
  (e.g. Postgres) for reservations/approvals/idempotency and a shared limiter
  (e.g. Redis), plus sticky or stateless handling of approvals.
- **Audit tamper evidence, not tamper proofing.** A hash chain detects edits,
  deletions, reordering and breaks if someone rewrites the whole chain. Ship
  the log to an append-only/WORM external store, forward each entry, and anchor
  or sign the head hash outside the host. Startup and verification fail closed
  on a broken chain, but keeping the file on a writable single volume is not
  sufficient for regulated audit.
- **Approval identity.** One static approver key with no expiry or per-approver
  identity. Production should use short-lived approver credentials, RBAC, and
  an approval UI/queue. The agent learns `approval_id` from its `202` response
  and must route it to a human; the approver can fetch the redacted detail with
  `GET /v1/approvals/{id}`.
- **Injection scanning is defence in depth.** Pattern matching catches known
  instruction-override markers; it is not a general prompt-injection classifier.
  The real boundary is the allowlist, scopes, strict schemas, caps and human
  approval — never trusting the model.
- **Transport and network.** TLS, mTLS between agent and gateway, network
  policy, secret rotation and WAF/edge rate limits belong to the platform.
  `--proxy-headers --forwarded-allow-ips=*` trusts proxy headers only because
  the container is expected behind a trusted proxy; restrict it otherwise.
- **Data.** `data/orders.json` is synthetic demo data. Do not put real customer
  records in the repository.
- **Metrics and health.** `/healthz`, `/readyz` and `/metrics` are
  unauthenticated so orchestrators and Prometheus can scrape them; restrict
  them at the network layer in production.

## Project layout

```
toolgate/
├── app/
│   ├── audit.py       # append-only hash-chained JSONL + verifier
│   ├── cli.py         # python -m app.cli verify-audit
│   ├── config.py      # env/JSON settings, hashed key digests, validation
│   ├── metrics.py     # Prometheus text counters
│   ├── policy.py      # auth, policy, approvals, idempotency orchestration
│   ├── ratelimit.py   # per-identity token bucket
│   ├── security.py    # injection scan + PII redaction
│   ├── server.py      # FastAPI routes, middleware, fail-closed handler
│   └── store.py       # orders, approvals, bounded idempotency cache
├── data/orders.json   # six synthetic orders (no real PII)
├── tests/             # 63 tests: config, injection, PII, audit, policy, API, concurrency
├── scripts/
│   ├── smoke.sh       # live end-to-end smoke against a running gateway
│   └── load_test.py   # stdlib concurrency/throughput check + audit verification
├── Dockerfile         # python:3.13-slim pinned by digest, non-root uid 10001
├── docker-compose.yml # hardened single service + audit volume
├── Makefile
└── requirements.txt   # frozen packages shared with the other capstones
```
