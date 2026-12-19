# capstones

Runnable capstone projects for the tutorials at
**https://vinaykagithapu.github.io/docs/capstone/**.

One repository, many projects. Each folder under `projects/` is a complete,
self-contained service you can build, test, and run on your own machine.

| Project | Path | Track it completes | Verified with |
| --- | --- | --- | --- |
| **support-agent** | [`projects/support-agent`](projects/support-agent) | MLOps / LLMOps | 29 tests, 16/16 evals, live HTTP smoke |
| **checkout-api** | [`projects/checkout-api`](projects/checkout-api) | DevOps | 9 tests, live HTTP smoke |

Both projects run **offline**. `support-agent` uses a deterministic fake model
so there is no API key to supply; swap in any OpenAI-compatible endpoint when
you want a real model.

## Quick start

```bash
git clone https://github.com/vinaykagithapu/capstones.git
cd capstones

# 1. support-agent — LLMOps capstone
cd projects/support-agent
docker build -t support-agent:1.0.0 .
docker run --rm support-agent:1.0.0 python -m pytest -o addopts="" -q
docker run --rm support-agent:1.0.0 python -m evals.run_evals
docker run --rm support-agent:1.0.0 python -m app.cli --demo

# 2. checkout-api — DevOps capstone
cd ../checkout-api
docker build -t checkout-api:1.0.0 .
docker run --rm checkout-api:1.0.0 python -m pytest -o addopts="" -q
docker run -d --name checkout -p 8000:8000 checkout-api:1.0.0
BASE_URL=http://127.0.0.1:8000 bash scripts/smoke.sh
docker rm -f checkout
```

No Docker? Both folders have a `Makefile` and `requirements.txt`; use a local
virtual environment with Python 3.11+ instead:

```bash
cd projects/support-agent
python -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt
python -m pytest
python -m evals.run_evals
```

## The exact environment used for the verified runs

See [`ENVIRONMENT.md`](ENVIRONMENT.md) for the full record: OS, kernel, Docker
version, pinned base image digest, interpreter version, every package version,
and the commands and outputs captured from the real runs.

Short version:

| Component | Value |
| --- | --- |
| Host OS | Ubuntu 26.04.1 LTS (Resolute Raccoon), x86_64 |
| Host kernel | 7.0.0-44-generic |
| Container runtime | Docker 29.1.3 |
| Base image | `python:3.13-slim` @ `sha256:cf20bb3f…0d2d` |
| Python inside container | 3.13.18 |
| Web framework | FastAPI 0.168.3 + Uvicorn 0.58.0 + Starlette 1.11.1 |
| Tests | pytest 9.2.0 |

## Layout

```
capstones/
├── ENVIRONMENT.md          # exact platform + package record from the verified runs
├── .github/workflows/ci.yml
└── projects/
    ├── support-agent/       # LLMOps capstone: agent, guardrails, traces, evals, API
    │   ├── app/ data/ evals/ tests/ scripts/
    │   ├── Dockerfile  docker-compose.yml  Makefile  requirements.txt
    │   └── README.md
    └── checkout-api/        # DevOps capstone: idempotent checkout service
        ├── app/ tests/ scripts/
        ├── Dockerfile  docker-compose.yml  Makefile  requirements.txt
        └── README.md
```

## CI

`.github/workflows/ci.yml` runs on every push and pull request:

- `support-agent`: build image → `pytest` → `evals.run_evals` (fails on any regression)
- `checkout-api`: build image → `pytest` → start service → `scripts/smoke.sh`

## License

MIT — see [`LICENSE`](LICENSE).
