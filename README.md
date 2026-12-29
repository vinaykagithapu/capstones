# capstones

Runnable capstone projects for the tutorials at
**https://vinaykagithapu.github.io/**. One repository, one folder per track and
project. Every project is self-contained: code, tests, a pinned `Dockerfile`,
a smoke test, and its own README. The written walkthrough lives on the site.

## Folder structure

```
capstones/
├── mlops/
│   └── capstone/
│       ├── support-agent/          # LLMOps capstone (7 stages)
│       └── loop-budget/           # MLOps capstone (compute budget per request)
├── devops/
│   └── capstone/
│       └── checkout-api/           # DevOps capstone
├── security/
│   └── capstone/
│       └── toolgate/               # Security capstone (policy gateway)
├── ai-tools/
│   └── capstone/
│       └── modelmux/               # AI Tools capstone (model gateway)
├── ENVIRONMENT.md                  # exact verified platform and outputs
├── LICENSE
└── .github/workflows/ci.yml        # tests, evals, live smoke, 3-replica scale, toolgate + modelmux jobs
```

`<track>/capstone/<project>/` is the convention. To add a project, create its
folder under the matching track's `capstone/` folder and add a CI job. The
site's capstone folder for that track links to the same structure.

## Projects

| Track | Project | Path | Guide | Verified |
| --- | --- | --- | --- | --- |
| MLOps / LLMOps | **support-agent** | [`mlops/capstone/support-agent`](mlops/capstone/support-agent) | [7-stage guide](https://vinaykagithapu.github.io/docs/mlops/capstone/support-agent/) | 46 tests, 29/29 evals, live smoke, auth/rate-limit/outage checks, 3-replica load test |
| MLOps / compute budget | **loop-budget** | [`mlops/capstone/loop-budget`](mlops/capstone/loop-budget) | [4-stage guide](https://vinaykagithapu.github.io/docs/mlops/capstone/loop-budget/) | 29 tests, 96-request loop ladder on a 2-core CPU (1988 s), `k=1` drift re-run, budget gate pass and fail; not containerised, because the numbers are CPU timings |
| DevOps | **checkout-api** | [`devops/capstone/checkout-api`](devops/capstone/checkout-api) | [capstone page](https://vinaykagithapu.github.io/docs/devops/capstone/checkout-api/) | 9 tests, live HTTP smoke (idempotency, 402 retry, no double charge, 409 shipped) |
| Security | **toolgate** | [`security/capstone/toolgate`](security/capstone/toolgate) | [capstone page](https://vinaykagithapu.github.io/docs/security/capstone/toolgate/) | 63 tests, live HTTP smoke (auth, scopes, injection block, PII redaction, $200 cap, human approval, idempotency, audit verify), hardened Compose, 120-request load test at 414 req/s with 120 valid audit events |
| AI Tools | **modelmux** | [`ai-tools/capstone/modelmux`](ai-tools/capstone/modelmux) | [capstone page](https://vinaykagithapu.github.io/docs/ai-tools/capstone/modelmux/) | 129 tests, 15/15 routing/policy evals, live HTTP smoke (hashed keys, scopes, fallbacks, circuit breaker, integer-cent budgets, cache, SSE streaming, prompt-hash traces, metrics), hardened Compose, 120-request load test at 400.9 req/s with 120 cents spent and 120 trace events |

Track capstone landing pages:
[MLOps](https://vinaykagithapu.github.io/docs/mlops/capstone/) ·
[DevOps](https://vinaykagithapu.github.io/docs/devops/capstone/) ·
[Security](https://vinaykagithapu.github.io/docs/security/capstone/) ·
[AI Tools](https://vinaykagithapu.github.io/docs/ai-tools/capstone/)

The source of truth for every number below is [`ENVIRONMENT.md`](ENVIRONMENT.md).

## Quick start: support-agent (LLMOps)

```bash
git clone https://github.com/vinaykagithapu/capstones.git
cd capstones/mlops/capstone/support-agent

docker build -t support-agent:1.0.0 .
docker run --rm support-agent:1.0.0 python -m pytest -o addopts="" -q
docker run --rm support-agent:1.0.0 python -m evals.run_evals
docker run --rm support-agent:1.0.0 python -m app.cli --demo
```

Run the service behind nginx (one replica, or three):

```bash
docker compose up -d --build
curl -fsS http://127.0.0.1:8000/readyz
bash scripts/smoke.sh

# scale out with no code changes
docker compose up -d --scale agent=3
docker run --rm --network host support-agent:1.0.0 \
  python scripts/load_test.py --url http://127.0.0.1:8000 --requests 400 --concurrency 20
```

## Quick start: checkout-api (DevOps)

```bash
cd capstones/devops/capstone/checkout-api

docker build -t checkout-api:1.0.0 .
docker run --rm checkout-api:1.0.0 python -m pytest -o addopts="" -q
docker run -d --name checkout -p 8000:8000 checkout-api:1.0.0
BASE_URL=http://127.0.0.1:8000 bash scripts/smoke.sh
docker rm -f checkout
```

## Quick start: toolgate (Security)

```bash
cd capstones/security/capstone/toolgate

docker build -t toolgate:1.0.0 .
docker run --rm toolgate:1.0.0 python -m pytest -o addopts="" -q
docker run -d --name toolgate-smoke -p 8000:8000 \
  -v toolgate-smoke-audit:/app/var toolgate:1.0.0
for i in $(seq 1 20); do curl -fsS http://127.0.0.1:8000/readyz && break; sleep 0.5; done
BASE_URL=http://127.0.0.1:8000 bash scripts/smoke.sh
docker exec toolgate-smoke python -m app.cli verify-audit --path /app/var/audit.jsonl
docker rm -f toolgate-smoke && docker volume rm toolgate-smoke-audit
```

Hardened Compose (non-root, read-only root filesystem, all capabilities
dropped, `no-new-privileges`):

```bash
docker compose up -d --build
BASE_URL=http://127.0.0.1:8000 bash scripts/smoke.sh
docker compose down -v
```

## Quick start: modelmux (AI Tools)

```bash
cd capstones/ai-tools/capstone/modelmux

docker build -t modelmux:1.0.0 .
docker run --rm modelmux:1.0.0 python -m pytest -o addopts="" -q
docker run --rm modelmux:1.0.0 python -m evals.run_evals
docker run -d --name modelmux-smoke -p 8000:8000 \
  -v modelmux-smoke-traces:/app/var modelmux:1.0.0
for i in $(seq 1 30); do curl -fsS http://127.0.0.1:8000/readyz >/dev/null 2>&1 && break; sleep 0.5; done
BASE_URL=http://127.0.0.1:8000 bash scripts/smoke.sh
docker exec modelmux-smoke python -m app.cli routes
docker exec modelmux-smoke python -m app.cli summary --path /app/var/traces.jsonl
docker rm -f modelmux-smoke && docker volume rm modelmux-smoke-traces
```

Hardened Compose (non-root, read-only root filesystem, all capabilities
dropped, `no-new-privileges`):

```bash
PORT=8001 docker compose up -d --build
BASE_URL=http://127.0.0.1:8001 bash scripts/smoke.sh
docker compose down -v
```

## No Docker?

All four projects include a `Makefile` and pinned `requirements.txt`. With
Python 3.11+ and `python3-venv`:

```bash
cd security/capstone/toolgate   # or mlops/... / devops/... / ai-tools/...
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt
python -m pytest
```

## CI

[`.github/workflows/ci.yml`](.github/workflows/ci.yml) runs on every push and
pull request:

- `support-agent — tests · evals · live smoke`: build the image, run pytest,
  run the 29-case eval gate, start the service, run `scripts/smoke.sh`.
- `support-agent — 3 replicas behind nginx + load test`: start nginx and three
  replicas, assert traffic reaches multiple replicas, smoke test, run a
  120-request load test.
- `checkout-api — tests + live smoke`: build the image, run pytest, start the
  service, run `scripts/smoke.sh`.
- `toolgate — tests · live smoke · audit · load`: build the image, run 63
  pytest checks, run the live smoke and CLI audit verification, run the
  120-request load test with audit verification, then smoke the hardened
  Compose deployment.
- `modelmux — tests · evals · live smoke · load`: build the image, run 129
  pytest checks, run the 15-case routing/policy eval gate, run the live smoke,
  CLI route listing and trace summary, run the 120-request load test with
  ledger/trace verification, then smoke the hardened Compose deployment.

Latest verified run:
[`51812188940`](https://github.com/vinaykagithapu/capstones/actions/runs/51812188940)
— commit `2eb9be1`, all five jobs success (`support-agent — tests · evals · live
smoke`, `support-agent — 3 replicas behind nginx + load test`, `checkout-api —
tests + live smoke`, `toolgate — tests · live smoke · audit · load`, and
`modelmux — tests · evals · live smoke · load`).

## License

MIT — see [`LICENSE`](LICENSE).
