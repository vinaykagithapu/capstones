IMAGE ?= toolgate:1.0.0
PORT ?= 8000
CONTAINER ?= toolgate

.PHONY: help install test verify-cli docker-build docker-test docker-run docker-stop audit-verify compose-up compose-down smoke load-test

help:
	@echo "install       pip install -r requirements.txt"
	@echo "test          run pytest"
	@echo "verify-cli    verify the default on-disk audit chain"
	@echo "docker-build  build $(IMAGE)"
	@echo "docker-test   run pytest inside the image"
	@echo "docker-run    run $(IMAGE) on :$(PORT) as container $(CONTAINER)"
	@echo "docker-stop   remove container $(CONTAINER)"
	@echo "audit-verify  verify the container's audit chain with the CLI"
	@echo "compose-up    start hardened compose service on :$(PORT)"
	@echo "compose-down  stop compose service and remove its volume"
	@echo "smoke         run scripts/smoke.sh against :$(PORT)"
	@echo "load-test     run scripts/load_test.py against :$(PORT) (rate limit 0)"

install:
	python -m pip install -r requirements.txt

test:
	python -m pytest

verify-cli:
	python -m app.cli verify-audit

docker-build:
	docker build -t $(IMAGE) .

docker-test:
	docker run --rm $(IMAGE) python -m pytest -o addopts="" -q

docker-run:
	docker run -d --name $(CONTAINER) -p $(PORT):8000 -v toolgate-audit:/app/var $(IMAGE)

docker-stop:
	docker rm -f $(CONTAINER) || true

audit-verify:
	docker exec $(CONTAINER) python -m app.cli verify-audit --path /app/var/audit.jsonl

compose-up:
	docker compose up -d --build

compose-down:
	docker compose down -v

smoke:
	BASE_URL=http://127.0.0.1:$(PORT) bash scripts/smoke.sh

load-test:
	python scripts/load_test.py --url http://127.0.0.1:$(PORT) --requests 120 --concurrency 10
