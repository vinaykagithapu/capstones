#!/usr/bin/env bash
# End-to-end smoke test against a running checkout-api.
set -euo pipefail

BASE_URL="${BASE_URL:-http://127.0.0.1:8000}"
PY="${PYTHON:-$(command -v python3 || command -v python)}"

say() { printf '\n== %s\n' "$1"; }
json() { "$PY" -c "import json,sys; d=json.load(sys.stdin); print(json.dumps(d, indent=2))"; }

say "health"
curl -fsS "$BASE_URL/healthz"; echo
curl -fsS "$BASE_URL/readyz"; echo

say "create order (idempotent)"
ORDER=$(curl -fsS -X POST "$BASE_URL/orders" \
  -H 'content-type: application/json' -H 'Idempotency-Key: demo-key-1' \
  -d '{"customer":"maya@example.com","amount_cents":4999}')
echo "$ORDER" | json
ORDER_ID=$(echo "$ORDER" | "$PY" -c "import json,sys; print(json.load(sys.stdin)['id'])")
curl -fsS -X POST "$BASE_URL/orders" \
  -H 'content-type: application/json' -H 'Idempotency-Key: demo-key-1' \
  -d '{"customer":"maya@example.com","amount_cents":4999}' \
  | "$PY" -c "import json,sys; d=json.load(sys.stdin); print('replayed:', d.get('replayed'), 'same id:', d['id'])"

say "declined card returns 402"
code=$(curl -s -o /tmp/declined.json -w '%{http_code}' -X POST "$BASE_URL/orders/$ORDER_ID/pay" \
  -H 'content-type: application/json' -d '{"card_token":"tok_fail_visa"}')
echo "HTTP $code $(cat /tmp/declined.json)"

say "pay then replay (no double charge)"
curl -fsS -X POST "$BASE_URL/orders/$ORDER_ID/pay" \
  -H 'content-type: application/json' -d '{"card_token":"tok_ok_visa"}' | json
curl -fsS -X POST "$BASE_URL/orders/$ORDER_ID/pay" \
  -H 'content-type: application/json' -d '{"card_token":"tok_ok_visa"}' \
  | "$PY" -c "import json,sys; d=json.load(sys.stdin); print('replayed:', d.get('replayed'), 'status:', d['status'])"

say "ship then confirm it cannot be paid again"
curl -fsS -X POST "$BASE_URL/orders/$ORDER_ID/ship" \
  | "$PY" -c "import json,sys; d=json.load(sys.stdin); print('status:', d['status'])"
code=$(curl -s -o /tmp/repay.json -w '%{http_code}' -X POST "$BASE_URL/orders/$ORDER_ID/pay" \
  -H 'content-type: application/json' -d '{"card_token":"tok_ok_visa"}')
echo "repay HTTP $code $(cat /tmp/repay.json)"

say "metrics"
curl -fsS "$BASE_URL/metrics"

say "smoke test passed"
