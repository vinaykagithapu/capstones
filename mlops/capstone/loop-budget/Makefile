PY   ?= .venv/bin/python
SITE ?= ../../../vinaykagithapu.github.io
K    ?= 2
KV   ?= per_loop
PORT ?= 8099
BASE_URL ?= http://127.0.0.1:$(PORT)

.PHONY: help venv build model test ladder kv-probe routing routing-live gate serve router smoke tiers all clean

help:
	@echo "venv        create .venv and install requirements"
	@echo "build       build the Dory2.0-capable llama.cpp fork (CPU)"
	@echo "model       download the Q4_K_M quant (2.69 GB)"
	@echo "test        run pytest (no model needed)"
	@echo "ladder      run the eval set at k=1,2,3,4 and write results/ladder-summary.csv"
	@echo "kv-probe    peak RSS, per_loop vs last_loop at k=4"
	@echo "routing     compare floor / ceiling / rule / escalate from the measured ladder"
	@echo "routing-live same comparison against two live warm tiers (needs the RAM)"
	@echo "gate        fail if the pinned budget regressed"
	@echo "serve       run llama-server at K=$(K) KV=$(KV) on :8080"
	@echo "router      run the loop-budget proxy on :$(PORT)"
	@echo "smoke       live assertions against $(BASE_URL)"
	@echo "tiers       measure what a second warm tier costs in RAM"

venv:
	python3 -m venv .venv
	./.venv/bin/python -m pip install -q -r requirements.txt

build:
	bash scripts/build_llama.sh

model:
	bash scripts/fetch_model.sh

test:
	$(PY) -m pytest

ladder:
	$(PY) bench/ladder.py --loops 1 2 3 4 --ctx-size 4096 --threads 2

kv-probe:
	$(PY) bench/ladder.py --kv-probe --loops 4 --ctx-size 8192 --threads 2

routing:
	$(PY) bench/compare.py --from-ladder results/ladder.jsonl --tiers 1 2

routing-live:
	@echo "needs two warm tiers; on a 7.7 GB box with a desktop open this OOMs"
	$(PY) bench/compare.py --threads 2 --ctx-size 2048 --tiers 1 2

gate:
	$(PY) bench/gate.py

serve:
	K=$(K) KV=$(KV) PORT=8080 bash scripts/serve.sh

router:
	LOOP_STRATEGY=rule LOOP_TIERS=1,2 $(PY) -m uvicorn app.server:app --host 127.0.0.1 --port $(PORT)

smoke:
	BASE_URL=$(BASE_URL) bash scripts/smoke.sh

tiers:
	bash scripts/measure_tiers.sh

chart:
	$(PY) scripts/plot.py --summary results/ladder-summary.json --out results/ladder-chart.svg
	@if [ -d "$(SITE)" ]; then cp results/ladder-chart.svg "$(SITE)/static/img/capstone/loop-budget-measured.svg"; echo "copied to site"; else echo "site not found at $(SITE); chart stays in results/"; fi

all: test ladder gate
