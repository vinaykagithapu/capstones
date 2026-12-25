#!/usr/bin/env bash
# End-to-end smoke test against a running modelmux.
# Uses the documented demo keys unless overridden with environment variables.
# Requires the server to run with rate limiting disabled or a high burst so the
# smoke calls are not throttled (the default Compose burst of 30 is enough).
set -euo pipefail

BASE_URL="${BASE_URL:-http://127.0.0.1:8000}"
PY="${PYTHON:-$(command -v python3 || command -v python)}"
BUILD_KEY="${BUILD_KEY:-mm_agent_build_demo}"
LOCAL_KEY="${LOCAL_KEY:-mm_agent_local_demo}"
PROBE_KEY="${PROBE_KEY:-mm_agent_probe_demo}"
ADMIN_KEY="${ADMIN_KEY:-mm_admin_demo}"

say() { printf '\n== %s\n' "$1"; }

call() {
  local status_var="$1" body_var="$2"
  shift 2
  local out status
  out=$(mktemp)
  status=$(curl -sS -o "$out" -w '%{http_code}' "$@")
  printf -v "$status_var" '%s' "$status"
  printf -v "$body_var" '%s' "$(cat "$out")"
  rm -f "$out"
}

expect_status() {
  local actual="$1" expected="$2" label="$3" body="${4:-}"
  if [ "$actual" != "$expected" ]; then
    printf 'FAIL %s: expected HTTP %s, got %s\n%s\n' "$label" "$expected" "$actual" "$body" >&2
    exit 1
  fi
  printf 'ok   %s -> HTTP %s\n' "$label" "$actual"
}

say "health and readiness"
curl -fsS "$BASE_URL/healthz"; echo
ready=$(curl -fsS "$BASE_URL/readyz")
printf '%s\n' "$ready" | "$PY" -c '
import json, sys
d = json.load(sys.stdin)
assert d["status"] == "ready", d
assert d["aliases"] == ["coding", "fast", "reasoning", "local"], d["aliases"]
assert d["providers"] == ["orbit", "tessera", "local"], d["providers"]
assert d["models"] == 5 and d["identities"] == 3, d
print("ready:", d["aliases"], "providers:", d["providers"], "identities:", d["identities"])
'

say "unauthenticated call is rejected with an OpenAI-style envelope"
call code body -X POST "$BASE_URL/v1/chat/completions" \
  -H 'Content-Type: application/json' \
  -d '{"model":"fast","messages":[{"role":"user","content":"hello"}]}'
expect_status "$code" 401 "missing API key" "$body"
printf '%s' "$body" | "$PY" -c '
import json, sys
d = json.load(sys.stdin)
assert d["error"]["type"] == "authentication_error", d
assert d["error"]["code"] == "unauthorized", d
assert d["request_id"], d
print("error:", d["error"]["code"], "request_id:", d["request_id"])
'

say "models lists only the aliases scoped to the key"
call code body "$BASE_URL/v1/models" -H "Authorization: Bearer $LOCAL_KEY"
expect_status "$code" 200 "edge models" "$body"
printf '%s' "$body" | "$PY" -c '
import json, sys
ids = [item["id"] for item in json.load(sys.stdin)["data"]]
assert ids == ["local"], ids
print("edge aliases:", ids)
'

say "coding alias routes to the primary provider"
call code body -X POST "$BASE_URL/v1/chat/completions" \
  -H 'Content-Type: application/json' \
  -H "Authorization: Bearer $BUILD_KEY" \
  -H 'X-Request-ID: smoke-coding-primary' \
  -d '{"model":"coding","messages":[{"role":"user","content":"write a parser for csv"}],"temperature":0}'
expect_status "$code" 200 "coding primary" "$body"
printf '%s' "$body" | "$PY" -c '
import json, sys
d = json.load(sys.stdin)
assert d["model"] == "orbit-pro", d
m = d["modelmux"]
assert m["alias"] == "coding" and m["provider"] == "orbit" and m["model"] == "orbit-pro", m
assert m["fallback_used"] is False and m["cached"] is False, m
assert m["cost_cents"] == 1, m
assert d["choices"][0]["message"]["content"].startswith("[orbit/orbit-pro]"), d
assert d["usage"]["total_tokens"] > 0, d
assert m["request_id"] == "smoke-coding-primary", m
print("route:", m["provider"] + "/" + m["model"], "cost_cents:", m["cost_cents"], "attempts:", m["attempts"])
'

say "identical temperature-0 request is served from cache at zero cost"
call code body -X POST "$BASE_URL/v1/chat/completions" \
  -H 'Content-Type: application/json' \
  -H "Authorization: Bearer $BUILD_KEY" \
  -d '{"model":"coding","messages":[{"role":"user","content":"write a parser for csv"}],"temperature":0}'
expect_status "$code" 200 "coding cache hit" "$body"
printf '%s' "$body" | "$PY" -c '
import json, sys
d = json.load(sys.stdin)
m = d["modelmux"]
assert m["cached"] is True and m["cost_cents"] == 0 and m["attempts"] == 0, m
assert d["choices"][0]["message"]["content"].startswith("[orbit/orbit-pro]"), d
print("cache hit: cached:", m["cached"], "cost_cents:", m["cost_cents"])
'

say "X-ModelMux-No-Cache bypasses the cache"
call code body -X POST "$BASE_URL/v1/chat/completions" \
  -H 'Content-Type: application/json' \
  -H "Authorization: Bearer $BUILD_KEY" \
  -H 'X-ModelMux-No-Cache: true' \
  -d '{"model":"coding","messages":[{"role":"user","content":"write a parser for csv"}],"temperature":0}'
expect_status "$code" 200 "coding cache bypass" "$body"
printf '%s' "$body" | "$PY" -c '
import json, sys
m = json.load(sys.stdin)["modelmux"]
assert m["cached"] is False and m["cost_cents"] == 1, m
print("cache bypass: cached:", m["cached"], "cost_cents:", m["cost_cents"])
'

say "primary failure falls back along the alias route"
call code body -X POST "$BASE_URL/v1/chat/completions" \
  -H 'Content-Type: application/json' \
  -H "Authorization: Bearer $BUILD_KEY" \
  -d '{"model":"fast","messages":[{"role":"user","content":"summarize [[fail:orbit]] this"}],"temperature":0.2}'
expect_status "$code" 200 "fallback to local" "$body"
printf '%s' "$body" | "$PY" -c '
import json, sys
d = json.load(sys.stdin)
m = d["modelmux"]
assert m["provider"] == "local" and m["model"] == "local-small", m
assert m["fallback_used"] is True and m["attempts"] == 2 and m["cost_cents"] == 0, m
assert d["choices"][0]["message"]["content"].startswith("[local/local-small]"), d
print("fallback:", m["provider"] + "/" + m["model"], "attempts:", m["attempts"], "cost_cents:", m["cost_cents"])
'

say "streaming returns SSE chunks and a final usage chunk"
stream_out=$(mktemp)
stream_code=$(curl -sS -N -o "$stream_out" -w '%{http_code}' -X POST \
  "$BASE_URL/v1/chat/completions" \
  -H 'Content-Type: application/json' \
  -H "Authorization: Bearer $BUILD_KEY" \
  -d '{"model":"fast","messages":[{"role":"user","content":"stream a tiny poem"}],"stream":true}')
expect_status "$stream_code" 200 "streaming SSE" "$(cat "$stream_out")"
"$PY" - "$stream_out" <<'PY'
import json, sys
raw = open(sys.argv[1], encoding="utf-8").read()
assert raw.rstrip().endswith("data: [DONE]"), raw[-80:]
events = [json.loads(line[5:].strip()) for line in raw.splitlines()
          if line.startswith("data:") and line[5:].strip() != "[DONE]"]
assert all(e.get("object") == "chat.completion.chunk" for e in events), events
content = "".join(
    e["choices"][0]["delta"].get("content", "")
    for e in events
    if e.get("choices") and e["choices"][0].get("delta", {}).get("content")
)
assert "[orbit/orbit-lite]" in content, content
final = next(e for e in reversed(events) if isinstance(e.get("modelmux"), dict))
assert final["modelmux"]["provider"] == "orbit", final
assert final["modelmux"]["cost_cents"] == 1, final
assert final["usage"]["total_tokens"] > 0, final
print("stream: chunks:", len(events), "content:", content[:52], "cost_cents:", final["modelmux"]["cost_cents"])
PY
rm -f "$stream_out"

say "reasoning alias routes to tessera"
call code body -X POST "$BASE_URL/v1/chat/completions" \
  -H 'Content-Type: application/json' \
  -H "Authorization: Bearer $BUILD_KEY" \
  -d '{"model":"reasoning","messages":[{"role":"user","content":"explain invariants"}],"temperature":0.3}'
expect_status "$code" 200 "reasoning primary" "$body"
printf '%s' "$body" | "$PY" -c '
import json, sys
m = json.load(sys.stdin)["modelmux"]
assert m["provider"] == "tessera" and m["model"] == "tessera-reason", m
print("route:", m["provider"] + "/" + m["model"])
'

say "scope denial is explicit"
call code body -X POST "$BASE_URL/v1/chat/completions" \
  -H 'Content-Type: application/json' \
  -H "Authorization: Bearer $LOCAL_KEY" \
  -d '{"model":"coding","messages":[{"role":"user","content":"not mine"}]}'
expect_status "$code" 403 "model_scope_denied" "$body"

say "validation rejects unsupported parameters"
call code body -X POST "$BASE_URL/v1/chat/completions" \
  -H 'Content-Type: application/json' \
  -H "Authorization: Bearer $BUILD_KEY" \
  -d '{"model":"fast","messages":[{"role":"user","content":"hi"}],"logprobs":true}'
expect_status "$code" 400 "unsupported parameter" "$body"
printf '%s' "$body" | "$PY" -c '
import json, sys
d = json.load(sys.stdin)
assert d["error"]["code"] == "invalid_request", d
assert "logprobs" in d["error"]["message"], d
print("error:", d["error"]["code"])
'

say "daily budget rejects the probe after its one-cent budget"
call code body -X POST "$BASE_URL/v1/chat/completions" \
  -H 'Content-Type: application/json' \
  -H "Authorization: Bearer $PROBE_KEY" \
  -d '{"model":"fast","messages":[{"role":"user","content":"probe one"}],"temperature":0.5}'
expect_status "$code" 200 "probe within budget" "$body"
call code body -X POST "$BASE_URL/v1/chat/completions" \
  -H 'Content-Type: application/json' \
  -H "Authorization: Bearer $PROBE_KEY" \
  -d '{"model":"fast","messages":[{"role":"user","content":"probe two"}],"temperature":0.5}'
expect_status "$code" 402 "budget_exceeded" "$body"
printf '%s' "$body" | "$PY" -c '
import json, sys
d = json.load(sys.stdin)
assert d["error"]["code"] == "budget_exceeded", d
assert d["budget"]["spent_cents"] == 1 and d["budget"]["remaining_cents"] == 0, d["budget"]
print("budget:", d["budget"]["spent_cents"], "/", d["budget"]["budget_cents"], "remaining:", d["budget"]["remaining_cents"])
'

say "usage and request traces are visible to the owning identity"
call code body "$BASE_URL/v1/usage" -H "Authorization: Bearer $PROBE_KEY"
expect_status "$code" 200 "probe usage" "$body"
printf '%s' "$body" | "$PY" -c '
import json, sys
d = json.load(sys.stdin)
assert d["identity"] == "probe" and d["spent_cents"] == 1, d
print("usage:", d["identity"], "spent_cents:", d["spent_cents"], "remaining_cents:", d["remaining_cents"])
'
call code body "$BASE_URL/v1/requests/smoke-coding-primary" -H "Authorization: Bearer $BUILD_KEY"
expect_status "$code" 200 "trace detail" "$body"
printf '%s' "$body" | "$PY" -c '
import json, sys
d = json.load(sys.stdin)
assert d["request_id"] == "smoke-coding-primary" and d["provider"] == "orbit", d
assert len(d["prompt_sha256"]) == 64, d
assert "parser" not in json.dumps(d).lower(), "prompt text leaked into trace"
print("trace:", d["request_id"], "outcome:", d["outcome"], "prompt_sha256:", d["prompt_sha256"][:16] + "...")
'
call code body "$BASE_URL/v1/usage?identity=builder" -H "Authorization: Bearer $PROBE_KEY"
expect_status "$code" 403 "cross-identity usage denied" "$body"
call code body "$BASE_URL/v1/usage" -H "Authorization: Bearer $ADMIN_KEY"
expect_status "$code" 200 "admin usage" "$body"
printf '%s' "$body" | "$PY" -c '
import json, sys
d = json.load(sys.stdin)
assert {entry["identity"] for entry in d["identities"]} == {"builder", "edge", "probe"}, d
print("admin identities:", sorted(entry["identity"] for entry in d["identities"]))
'

say "circuit breaker opens after repeated provider failures"
for i in 1 2 3; do
  call code body -X POST "$BASE_URL/v1/chat/completions" \
    -H 'Content-Type: application/json' \
    -H "Authorization: Bearer $LOCAL_KEY" \
    -d '{"model":"local","messages":[{"role":"user","content":"local [[fail:local]]"}],"temperature":0.5}'
  expect_status "$code" 503 "local provider failure $i" "$body"
done
call code body -X POST "$BASE_URL/v1/chat/completions" \
  -H 'Content-Type: application/json' \
  -H "Authorization: Bearer $LOCAL_KEY" \
  -d '{"model":"local","messages":[{"role":"user","content":"local healthy now"}],"temperature":0.5}'
expect_status "$code" 503 "circuit open rejects fast" "$body"
printf '%s' "$body" | "$PY" -c '
import json, sys
d = json.load(sys.stdin)
assert d["error"]["code"] == "all_providers_unavailable", d
assert d["error"]["message"].startswith("All route candidates"), d
print("circuit:", d["error"]["code"])
'

say "metrics expose counters and circuit state"
metrics=$(curl -fsS "$BASE_URL/metrics")
printf '%s\n' "$metrics" | grep -E \
  '^(modelmux_(requests_total|chat_requests_total|auth_failures_total|budget_rejections_total|cache_hits_total|fallbacks_total|build_info|provider_circuit_open))'
printf '%s\n' "$metrics" | grep -q 'modelmux_auth_failures_total 1'
printf '%s\n' "$metrics" | grep -q 'modelmux_cache_hits_total 1'
printf '%s\n' "$metrics" | grep -q 'modelmux_fallbacks_total 1'
printf '%s\n' "$metrics" | grep -q 'modelmux_budget_rejections_total 1'
printf '%s\n' "$metrics" | grep -q 'modelmux_provider_circuit_open{provider="local"} 1'

say "smoke test passed"
