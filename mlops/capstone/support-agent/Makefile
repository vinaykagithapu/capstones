IMAGE ?= support-agent:1.0.0
PORT ?= 8000

.PHONY: help install test evals demo run docker-build docker-test docker-evals docker-demo docker-shell compose-up compose-down scale load-test smoke

help:
	@echo "install       pip install -r requirements.txt"
	@echo "test          run pytest"
	@echo "evals         run the 29-case golden eval set (fails the build on regression)"
	@echo "demo          print scripted answers from the CLI"
	@echo "run           serve the HTTP API on :$(PORT)"
	@echo "docker-build  build $(IMAGE)"
	@echo "docker-test   run pytest inside the image"
	@echo "docker-evals  run the eval gate inside the image"
	@echo "docker-demo   run the demo inside the image"
	@echo "compose-up    start nginx + 1 agent replica on :8000"
	@echo "scale         start nginx + 3 agent replicas on :8000"
	@echo "load-test     run scripts/load_test.py against :8000"
	@echo "smoke         run scripts/smoke.sh against :8000"

install:
	python -m pip install -r requirements.txt

test:
	python -m pytest

evals:
	python -m evals.run_evals

demo:
	python -m app.cli --demo

run:
	uvicorn app.server:app --host 0.0.0.0 --port $(PORT)

docker-build:
	docker build -t $(IMAGE) .

docker-test:
	docker run --rm $(IMAGE) python -m pytest -o addopts="" -q

docker-evals:
	docker run --rm $(IMAGE) python -m evals.run_evals

docker-demo:
	docker run --rm $(IMAGE) python -m app.cli --demo

compose-up:
	docker compose up -d --build

compose-down:
	docker compose down -v

scale:
	docker compose up -d --build --scale agent=3

load-test:
	python scripts/load_test.py --url http://127.0.0.1:$(PORT) --requests 300 --concurrency 20

smoke:
	BASE_URL=http://127.0.0.1:$(PORT) bash scripts/smoke.sh
