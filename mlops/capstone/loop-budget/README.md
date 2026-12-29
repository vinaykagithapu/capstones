# loop-budget

A capstone about one question: **when a model's accuracy depends on how much
compute you hand it per token, what does operating that model look like?**

[NVIDIA's Nemotron-Labs Dory2.0 4B](https://research.nvidia.com/labs/nemotron/dory2.0/)
is a looped language model. A shared 24-layer block runs `k` times per token,
`k ∈ {1,2,3,4}`, chosen per request from one checkpoint. Effective depth is
`28 + 24k`: 52 layer visits at one loop, 124 at four, with the same 4B
parameters every time.

That turns inference compute from a deployment decision into a request parameter,
and a request parameter into a policy. This project runs the model, measures the
ladder on real hardware, routes between two warm tiers, and gates CI on a pinned
budget.

Every number in the docs came from `results/`, on the machine described in
[`../../../ENVIRONMENT.md`](../../../ENVIRONMENT.md).

## The four stages

| Stage | Question it answers | Artifact |
|---|---|---|
| **1. Serve it** | Can this model run at all on a CPU? | pinned build + quant, one verified answer |
| **2. Measure the ladder** | What does each loop count actually buy and cost? | `results/ladder-summary.csv`, the chart |
| **3. Route by budget** | Which policy spends loops best? | `results/routing.json` |
| **4. Gate it** | How does a budget regression fail a build? | `bench/gate.py` + CI job |

## Measured results

24 items, k=1..4, Q4_K_M, 2 threads, one machine. Full output in
`results/ladder-summary.csv`; the chart on the docs page is generated from it.

| `k` | layer visits | solved | accuracy | decode | wall/item | cost/solved | vs k=1 |
|---|---|---|---|---|---|---|---|
| 1 | 52 | 13/24 | 54.2% | 2.30 t/s | 7.2 s | 13.2 s | 1.00× |
| **2** | **76** | **18/24** | **75.0%** | **1.36 t/s** | **14.0 s** | **18.6 s** | **1.41×** |
| 3 | 100 | 17/24 | 70.8% | 0.77 t/s | 25.7 s | 36.3 s | 2.74× |
| 4 | 124 | 18/24 | 75.0% | 0.56 t/s | 36.0 s | 48.0 s | 3.63× |

Three findings that only exist because this ran on a CPU:

1. **The second loop is the whole gain, and the fourth buys nothing.** `k=2` fixes
   five items; `k=4` ties it at 2.58× the cost per solved task. `k=3` is *worse*
   than `k=2` — the ladder is not monotone.
2. **The published cost curve inverts.** NVIDIA reports cost per solved task
   falling at two loops. Here it rises 1.41×, because the saving comes from
   emitting fewer thinking tokens and these answers were already 2–6 tokens.
3. **Some failures no loop count fixes.** Five items are wrong at every rung,
   including `7²−3³`, answered 151 / −66 / 48 / 137.

## Routing, measured

| Policy | solved | mean `k` | mean latency | p95 | cost/solved |
|---|---|---|---|---|---|
| `always1` | 13/24 | 1.00 | 7.2 s | 9.4 s | 13.2 s |
| `escalate` | 13/24 | 1.00 | 7.2 s | 9.4 s | 13.2 s |
| **`rule`** | **18/24** | **1.79** | **9.8 s** | **15.7 s** | **13.0 s** |
| `always2` | 18/24 | 2.00 | 14.0 s | 33.2 s | 18.6 s |

`rule` matches the ceiling's accuracy 30% cheaper because it sends only the
arithmetic-shaped prompts to `k=2`. `escalate` fires **zero** times out of 24: every
wrong answer at `k=1` is a confident number, so the structural check never triggers.
The comparison is a replay over `results/ladder.jsonl` — two warm tiers cannot be
sustained on this host — but the proxy is validated live by `make smoke` (7/7).

## What is actually being measured

- **accuracy** — deterministic graders over a 24-item eval set, no judge model
- **decode throughput** — tokens per second, from the server's own timer
- **cost per solved task** — `total wall seconds for all attempts / items solved`,
  the CPU analogue of NVIDIA's dollars per solved task
- **peak RSS** — kernel high-water mark, for the KV-cache modes and for a second tier

## Hardware reality check

This is run on a two-core laptop CPU with no GPU. Consequences, stated up front:

- The BF16 GGUF NVIDIA publishes is **8.24 GB** and does not fit in 7.7 GB of RAM.
  `Q4_K_M` is **2.69 GB** and does.
- Dory 2.0 support is **not in a llama.cpp release** (`ggml-org/llama.cpp#32766` is
  open), so the build pins `shan18/llama.cpp@c7a2009` — the commit NVIDIA's own
  model card uses.
- `dory2.num_loops` is a **load-time** GGUF override here, not a per-request field.
  Four loop counts mean four cold starts. The vLLM path does have per-request
  `num_loops`, and it needs a GPU.
- Self-speculative decoding and 256K contexts are therefore out of scope, and the
  docs say so rather than pretending otherwise.

## Quick start

```bash
cd mlops/capstone/loop-budget

make venv          # .venv + router deps
make build         # llama.cpp fork, CPU only (~20 min on two cores)
make model         # Q4_K_M quant, 2.69 GB
make test          # 29 tests, no model needed

make ladder        # 24 items at k=1,2,3,4  (33 min measured)
make kv-probe      # peak RSS, per_loop vs last_loop
make routing       # four policies, replayed over the measured ladder
make gate          # fail if the pinned budget regressed
```

Serve and route by hand:

```bash
make serve K=2                 # llama-server on :8080, two loops
make router                    # the proxy on :8099, tiers k=1 and k=2
make smoke                     # live assertions against :8099 (7/7)
```

## Layout

```text
loop-budget/
├── app/
│   ├── policy.py     # classify + decide: the routing policy, pure functions
│   ├── tiers.py      # one warm llama-server per loop count
│   └── server.py     # OpenAI-compatible proxy, /stats, /metrics
├── bench/
│   ├── evals.jsonl   # 24 items, easy and hard tiers
│   ├── grade.py      # deterministic graders
│   ├── ladder.py     # the loop ladder + KV probe
│   ├── compare.py    # four routing policies on the same items
│   └── gate.py       # budget regression gate
├── scripts/          # build, fetch, serve, smoke, tier-cost, plot
├── results/          # measured evidence, committed
├── tests/            # 29 tests: graders, policy, eval-set shape
└── budget.yaml       # the pinned budget, single source of truth
```

## Why the benchmark has no dependencies

`bench/` uses only the standard library. A measurement harness that needs a
package index to run is a harness that stops working at the worst moment, and the
numbers it produces are only comparable while its dependencies do not move.
The router is FastAPI because it is a service; the instrument is not.
