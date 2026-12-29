#!/usr/bin/env bash
# How much does a second tier actually cost?
#
# The assumption under test: two llama-servers over the same .gguf share the file's
# physical pages, so tier two costs its KV cache and buffers rather than another
# 2.7 GB. This script measures it instead of asserting it.
#
# Two things it deliberately does NOT do:
#   * trust `MemAvailable` alone — page cache is reclaimable, so a single sample can
#     show memory *increasing* while a model loads. It reports RSS and HWM as well.
#   * trust a 200 response. A server with reasoning enabled can return an empty
#     `content` and a full `reasoning_content`, which looks like a pass to a script
#     that only checks the status code. Both fields are checked.
set -euo pipefail

BIN="${BIN:-$HOME/src/llama.cpp-dory/build/bin/llama-server}"
MODEL="${MODEL:-$HOME/src/models/NVIDIA-Nemotron-Labs-Dory2.0-4B-Q4_K_M.gguf}"
CTX="${CTX:-2048}"  # two tiers must fit in 7.7 GB together; 4096 was measured to OOM
THREADS="${THREADS:-2}"
OUT="${OUT:-results/tier-cost.txt}"

mkdir -p "$(dirname "$OUT")"
: > "$OUT"

avail_mb() { awk '/^MemAvailable:/ {printf "%.0f", $2/1024}' /proc/meminfo; }
swap_used_mb() { awk '/^SwapTotal:/{t=$2} /^SwapFree:/{f=$2} END {printf "%.0f", (t-f)/1024}' /proc/meminfo; }
rss_mb() { awk '/^VmRSS:/ {printf "%.0f", $2/1024}' "/proc/$1/status" 2>/dev/null || echo 0; }
# RssAnon vs RssFile is the whole mmap question: file-backed pages can be shared by
# two processes through the page cache, anonymous pages cannot be shared at all.
anon_mb() { awk '/^RssAnon:/ {printf "%.0f", $2/1024}' "/proc/$1/status" 2>/dev/null || echo 0; }
file_mb() { awk '/^RssFile:/ {printf "%.0f", $2/1024}' "/proc/$1/status" 2>/dev/null || echo 0; }
hwm_mb() { awk '/^VmHWM:/ {printf "%.0f", $2/1024}' "/proc/$1/status" 2>/dev/null || echo 0; }

start_tier() {
  local k=$1 port=$2
  "$BIN" -m "$MODEL" --alias dory --host 127.0.0.1 --port "$port" \
    -ngl 0 -t "$THREADS" --ctx-size "$CTX" --parallel 1 \
    --batch-size 256 --ubatch-size 256 --cache-type-k f16 --cache-type-v f16 \
    --no-context-shift --jinja \
    --override-kv "dory2.num_loops=int:$k,dory2.recurrent_kv_cache_mode=str:per_loop" \
    > "/tmp/opencode/tier-$k.log" 2>&1 &
  echo $!
}

wait_healthy() {
  local port=$1
  for _ in $(seq 1 240); do
    curl -fsS "http://127.0.0.1:$port/health" >/dev/null 2>&1 && return 0
    sleep 1
  done
  return 1
}

# A tier only counts if it produced text. Empty `content` with a populated
# `reasoning_content` is the failure mode that makes this check worth writing.
ask_tier() {
  local port=$1
  curl -fsS "http://127.0.0.1:$port/v1/chat/completions" \
    -H 'Content-Type: application/json' \
    -d '{"model":"dory","messages":[{"role":"user","content":"Reply with exactly: ok"}],"max_tokens":16,"chat_template_kwargs":{"enable_thinking":false}}' \
    | python3 -c '
import json, sys
d = json.load(sys.stdin)
msg = d["choices"][0]["message"]
text = (msg.get("content") or "").strip()
reasoning = (msg.get("reasoning_content") or "").strip()
print(f"content={text[:24]!r} reasoning={reasoning[:24]!r}")
sys.exit(0 if text else 1)
'
}

{
  echo "# tier cost, ctx=$CTX threads=$THREADS"
  echo "# stage                     avail_mb  swap_used_mb  pid       rss_mb  hwm_mb  rss_anon  rss_file"
} >> "$OUT"

before_avail=$(avail_mb)
PID1=$(start_tier 1 8601); wait_healthy 8601
after1_avail=$(avail_mb)
rss1=$(rss_mb "$PID1"); hwm1=$(hwm_mb "$PID1"); anon1=$(anon_mb "$PID1"); file1=$(file_mb "$PID1")
printf 'one tier                  %8s  %12s  %-8s  %6s  %6s  %8s  %8s\n' \
  "$after1_avail" "$(swap_used_mb)" "$PID1" "$rss1" "$hwm1" "$anon1" "$file1" | tee -a "$OUT"

PID2=$(start_tier 2 8602); wait_healthy 8602
after2_avail=$(avail_mb)
rss2=$(rss_mb "$PID2"); hwm2=$(hwm_mb "$PID2"); anon2=$(anon_mb "$PID2"); file2=$(file_mb "$PID2")
printf 'two tiers                 %8s  %12s  %-8s  %6s  %6s  %8s  %8s\n' \
  "$after2_avail" "$(swap_used_mb)" "$PID2" "$rss2" "$hwm2" "$anon2" "$file2" | tee -a "$OUT"

sum_rss=$((rss1 + rss2))
printf 'marginal: available %s -> %s MB (%+d), swap %s MB, two tiers hold %d MB RSS\n' \
  "$after1_avail" "$after2_avail" "$((after2_avail - after1_avail))" \
  "$(swap_used_mb)" "$sum_rss" | tee -a "$OUT"
printf 'anon vs file: tier1 %s/%s MB, tier2 %s/%s MB (file pages are shareable, anon is not)\n' \
  "$anon1" "$file1" "$anon2" "$file2" | tee -a "$OUT"

# Prove both tiers answer before tearing down, so the numbers are not from a
# half-loaded server.
status=0
for port in 8601 8602; do
  if out=$(ask_tier "$port"); then
    echo "  tier :$port -> $out" | tee -a "$OUT"
  else
    echo "  tier :$port -> NO CONTENT ($out)" | tee -a "$OUT"
    status=1
  fi
done

kill "$PID1" "$PID2" 2>/dev/null || true
wait "$PID1" "$PID2" 2>/dev/null || true
echo "wrote $OUT"
exit "$status"
