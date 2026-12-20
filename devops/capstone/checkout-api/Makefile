IMAGE ?= checkout-api:1.0.0
PORT ?= 8000

.PHONY: help install test run docker-build docker-test docker-up smoke

help:
	@echo "install       pip install -r requirements.txt"
	@echo "test          run pytest"
	@echo "run           serve the API on :$(PORT)"
	@echo "docker-build  build $(IMAGE)"
	@echo "docker-test   run pytest inside the image"
	@echo "smoke         curl the running service end to end"

install:
	python -m pip install -r requirements.txt

test:
	python -m pytest

run:
	uvicorn app.main:app --host 0.0.0.0 --port $(PORT)

docker-build:
	docker build -t $(IMAGE) .

docker-test:
	docker run --rm $(IMAGE) python -m pytest

smoke:
	BASE_URL=http://127.0.0.1:$(PORT) bash scripts/smoke.sh
