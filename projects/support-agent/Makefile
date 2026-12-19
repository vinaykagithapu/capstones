IMAGE ?= support-agent:1.0.0
PORT ?= 8000

.PHONY: help install test evals demo run docker-build docker-test docker-evals docker-demo

help:
	@echo "install       pip install -r requirements.txt"
	@echo "test          run pytest"
	@echo "evals         run the golden eval set (fails the build on regression)"
	@echo "demo          print seven scripted answers"
	@echo "run           serve the HTTP API on :$(PORT)"
	@echo "docker-build  build $(IMAGE)"
	@echo "docker-test   run pytest inside the image"
	@echo "docker-evals  run the eval gate inside the image"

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
	docker run --rm $(IMAGE) python -m pytest

docker-evals:
	docker run --rm $(IMAGE) python -m evals.run_evals

docker-demo:
	docker run --rm $(IMAGE) python -m app.cli --demo
