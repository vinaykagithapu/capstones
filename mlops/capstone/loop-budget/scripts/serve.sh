#!/usr/bin/env bash
# Start llama-server with a given loop count.
#
# K=1..4 sets dory2.num_loops. KV=per_loop|last_loop sets the cache mode.
# Both arrive as GGUF metadata overrides, which is why changing either one
# requires a restart: this build has no per-request loop field.
set -euo pipefail

K="${K:-2}"
KV="${KV:-per_loop}"
PORT="${PORT:-8080}"
CTX="${CTX:-4096}"
THREADS="${THREADS:-2}"
BIN="${BIN:-$HOME/src/llama.cpp-dory/build/bin/llama-server}"
MODEL="${MODEL:-$HOME/src/models/NVIDIA-Nemotron-Labs-Dory2.0-4B-Q4_K_M.gguf}"

[[ -x "$BIN" ]] || { echo "no server binary at $BIN — run scripts/build_llama.sh" >&2; exit 1; }
[[ -f "$MODEL" ]] || { echo "no model at $MODEL — run scripts/fetch_model.sh" >&2; exit 1; }

echo "loops=$K kv=$KV ctx=$CTX threads=$THREADS port=$PORT"
exec "$BIN" \
  -m "$MODEL" \
  --alias dory \
  --host 127.0.0.1 --port "$PORT" \
  -ngl 0 \
  -t "$THREADS" \
  --ctx-size "$CTX" \
  --parallel 1 \
  --batch-size 256 --ubatch-size 256 \
  --cache-type-k f16 --cache-type-v f16 \
  --no-context-shift \
  --jinja \
  --metrics \
  --override-kv "dory2.num_loops=int:$K,dory2.recurrent_kv_cache_mode=str:$KV"
