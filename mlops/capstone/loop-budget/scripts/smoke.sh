#!/usr/bin/env bash
# Live smoke test against the router. Every check is an assertion, not a print.
set -euo pipefail

BASE_URL="${BASE_URL:-http://127.0.0.1:8099}"
PY_ONE="${PY_ONE:-python3}"
fail=0

check() { if eval "$2"; then echo "  PASS $1"; else echo "  FAIL $1"; fail=$((fail + 1)); fi; }

echo "smoke: $BASE_URL"

health=$(curl -fsS "$BASE_URL/healthz")
check "healthz reports 2 tiers" "echo '$health' | grep -q '\"tiers\":\[1,2\]'"

models=$(curl -fsS "$BASE_URL/v1/models")
check "models lists dory" "echo '$models' | grep -q dory"

easy=$(curl -fsS "$BASE_URL/v1/chat/completions" -H 'Content-Type: application/json' \
  -d '{"model":"dory","messages":[{"role":"user","content":"Reply with exactly: ready"}],"max_tokens":16}')
# content must be non-empty: a reply can arrive with the text in reasoning_content
# and an empty content field, which a naive grep for "content" would call a pass
check "easy request answers with text" "echo '$easy' | ${PY_ONE} -c 'import json,sys; m=json.load(sys.stdin)[\"choices\"][0][\"message\"]; sys.exit(0 if (m.get(\"content\") or \"\").strip() else 1)'"
check "easy request routed to 1 loop" "echo '$easy' | grep -q '\"loops_used\":\[1\]'"

hard=$(curl -fsS "$BASE_URL/v1/chat/completions" -H 'Content-Type: application/json' \
  -d '{"model":"dory","messages":[{"role":"user","content":"A shirt costs $24, is discounted 25%, then 8% tax. What is the final price?"}],"max_tokens":96}')
check "hard request routed to 2 loops" "echo '$hard' | grep -q '\"loops_used\":\[2\]'"

stats=$(curl -fsS "$BASE_URL/stats")
# JSON is compact ("served":2), so match on the parsed value, not on spacing
check "stats counters moved" "echo '$stats' | ${PY_ONE} -c 'import json,sys; t=json.load(sys.stdin)[\"tiers\"]; sys.exit(0 if sum(x[\"served\"] for x in t) >= 2 else 1)'"

metrics=$(curl -fsS "$BASE_URL/metrics")
check "prometheus metrics expose tier counters" "echo '$metrics' | grep -q 'loopbudget_tier_requests{loops=\"2\"}'"

if [[ $fail -gt 0 ]]; then
  echo "smoke: $fail check(s) failed"
  exit 1
fi
echo "smoke: all checks passed"
