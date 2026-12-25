IMAGE ?= modelmux:1.0.0
PORT ?= 8000
CONTAINER ?= modelmux

.PHONY: help install test evals routes summary docker-build docker-test docker-evals docker-run docker-stop docker-summary compose-up compose-down smoke load-test

help:
	@echo "install       pip install -r requirements.txt"
	@echo "test          run pytest"
	@echo "evals         run routing/quality eval gate"
	@echo "routes        print the alias routing table"
	@echo "summary       summarize var/traces.jsonl"
	@echo "docker-build  build $(IMAGE)"
	@echo "docker-test   run pytest inside the image"
	@echo "docker-evals  run evals inside the image"
	@echo "docker-run    run $(IMAGE) on :$(PORT) as container $(CONTAINER)"
	@echo "docker-stop   remove container $(CONTAINER)"
	@echo "docker-summary summarize the container trace log with the CLI"
	@echo "compose-up    start hardened compose service on :$(PORT)"
	@echo "compose-down  stop compose service and remove its volume"
	@echo "smoke         run scripts/smoke.sh against :$(PORT)"
	@echo "load-test     run scripts/load_test.py against :$(PORT) (rate limit 0)"

install:
	python -m pip install -r requirements.txt

test:
	python -m pytest

evals:
	python -m evals.run_evals

routes:
	python -m app.cli routes

summary:
	python -m app.cli summary --path var/traces.jsonl

docker-build:
	docker build -t $(IMAGE) .

docker-test:
	docker run --rm $(IMAGE) python -m pytest -o addopts="" -q

docker-evals:
	docker run --rm $(IMAGE) python -m evals.run_evals

docker-run:
	docker run -d --name $(CONTAINER) -p $(PORT):8000 -v modelmux-traces:/app/var $(IMAGE)

docker-stop:
	docker rm -f $(CONTAINER) || true

docker-summary:
	docker exec $(CONTAINER) python -m app.cli summary --path /app/var/traces.jsonl

compose-up:
	docker compose up -d --build

compose-down:
	docker compose down -v

smoke:
	BASE_URL=http://127.0.0.1:$(PORT) bash scripts/smoke.sh

load-test:
	python scripts/load_test.py --url http://127.0.0.1:$(PORT) --requests 120 --concurrency 10
