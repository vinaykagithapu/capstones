# checkout-api — DevOps capstone

A small, real checkout service with the behaviors that make a service safe to
operate: idempotent order creation, idempotent payment (no double charge),
declined-card handling you can retry, a ship step that enforces state, JSON
access logs, and Prometheus-style metrics.

Part of the [capstones repository](https://github.com/vinaykagithapu/capstones) at
`devops/capstone/checkout-api`.
Walkthrough: https://vinaykagithapu.github.io/docs/devops/capstone/checkout-api/

## Run it

Docker:

```bash
docker build -t checkout-api:1.0.0 .
docker run --rm checkout-api:1.0.0 python -m pytest
docker run -d --name checkout -p 8000:8000 checkout-api:1.0.0
BASE_URL=http://127.0.0.1:8000 bash scripts/smoke.sh
```

Local Python (3.11+):

```bash
python -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt
python -m pytest
uvicorn app.main:app --port 8000
```

## API

| Method | Path | Behavior |
| --- | --- | --- |
| `POST` | `/orders` | Create a pending order. `Idempotency-Key` replays the same order. 201 or 200 |
| `GET` | `/orders/{id}` | Read an order |
| `POST` | `/orders/{id}/pay` | `card_token` `tok_fail*` → 402; paying a paid order is a no-op |
| `POST` | `/orders/{id}/ship` | Only paid orders can ship; shipped orders cannot be paid |
| `GET` | `/healthz` | Liveness |
| `GET` | `/readyz` | Readiness |
| `GET` | `/metrics` | Prometheus-style counters + uptime |

## State machine

```
pending --pay ok--> paid --ship--> shipped
pending --pay tok_fail--> failed --pay ok--> paid
```

## License

MIT
