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
│       └── support-agent/          # LLMOps capstone (7 stages)
├── devops/
│   └── capstone/
│       └── checkout-api/           # DevOps capstone
├── security/
│   └── capstone/                   # Security capstones live here
├── ai-tools/
│   └── capstone/                   # AI Tools capstones live here
├── ENVIRONMENT.md                  # exact verified platform and outputs
├── LICENSE
└── .github/workflows/ci.yml        # tests, evals, live smoke, 3-replica scale job
```

`<track>/capstone/<project>/` is the convention. To add a project, create its
folder under the matching track's `capstone/` folder and add a CI job. The
site's capstone folder for that track links to the same structure.

## Projects

| Track | Project | Path | Guide | Verified |
| --- | --- | --- | --- | --- |
| MLOps / LLMOps | **support-agent** | [`mlops/capstone/support-agent`](mlops/capstone/support-agent) | [7-stage guide](https://vinaykagithapu.github.io/docs/mlops/capstone/support-agent/) | 46 tests, 29/29 evals, live smoke, auth/rate-limit/outage checks, 3-replica load test |
| DevOps | **checkout-api** | [`devops/capstone/checkout-api`](devops/capstone/checkout-api) | [capstone page](https://vinaykagithapu.github.io/docs/devops/capstone/checkout-api/) | 9 tests, live HTTP smoke (idempotency, 402 retry, no double charge, 409 shipped) |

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

## No Docker?

Both projects include a `Makefile` and pinned `requirements.txt`. With Python
3.11+ and `python3-venv`:

```bash
cd mlops/capstone/support-agent   # or devops/capstone/checkout-api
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
- `checkout-api — tests · live smoke`: build the image, run pytest, start the
  service, run `scripts/smoke.sh`.

Latest verified run:
[`50583560412`](https://github.com/vinaykagithapu/capstones/actions/runs/50583560412)
— commit `958d2b7`, all three jobs success.

## License

MIT — see [`LICENSE`](LICENSE).
