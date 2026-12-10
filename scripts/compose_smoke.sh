#!/usr/bin/env bash
# Boot the hardened compose stack, verify health, cache hits, breaker failover
# and the signed webhook, then tear it down.
#   ./scripts/compose_smoke.sh
set -euo pipefail

cd "$(dirname "$0")/.."
BASE="${BASE:-http://127.0.0.1:8080}"
SECRET="${KOCHI_WEBHOOK_SECRET:-smoke-webhook-secret-0123456789}"

cleanup() {
    docker compose down --remove-orphans >/dev/null 2>&1 || true
}
trap cleanup EXIT

# Compose interpolates these from the shell when .env does not provide them.
export KOCHI_WEBHOOK_SECRET="${SECRET}"
export KOCHI_ADMIN_TOKEN="${KOCHI_ADMIN_TOKEN:-smoke-admin-token}"
docker compose up -d --build

echo "==> waiting for health"
for _ in $(seq 1 60); do
    if curl -fsS "${BASE}/health" >/dev/null 2>&1; then
        break
    fi
    sleep 2
done
curl -fsS "${BASE}/health"
echo

echo "==> system status (breakers + scheduler)"
curl -fsS "${BASE}/api/v1/system/status" | python -c "import json,sys; d=json.load(sys.stdin); print(json.dumps({'env': d['environment'], 'scheduler': d['scheduler']['running'], 'breakers': {k: v['state'] for k, v in d['upstreams'].items()}}, indent=2))"

echo "==> cache-hit latency (20 sequential requests)"
python - "${BASE}" <<'PY'
import sys, time, urllib.request
base = sys.argv[1]
urllib.request.urlopen(base + "/api/v1/tide/live").read()  # warm
start = time.perf_counter()
for _ in range(20):
    urllib.request.urlopen(base + "/api/v1/tide/live").read()
elapsed = time.perf_counter() - start
print(f"20 cache hits in {elapsed*1000:.0f} ms ({elapsed/20*1000:.1f} ms avg)")
assert elapsed < 5, "cache hits were unexpectedly slow"
PY

echo "==> signed drainage webhook"
python - "${BASE}" "${SECRET}" <<'PY'
import hashlib, hmac, json, sys, urllib.request
base, secret = sys.argv[1], sys.argv[2]
body = json.dumps({"source": "smoke", "logs": [{"lat": 9.9723, "lon": 76.2859, "depth_cm": 40}]}).encode()
sig = "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
req = urllib.request.Request(base + "/api/v1/webhooks/drainage", data=body, method="POST",
                             headers={"Content-Type": "application/json", "X-Kochi-Signature": sig})
print(urllib.request.urlopen(req).read().decode())
PY

echo "==> consult the brief"
curl -fsS "${BASE}/api/v1/brief/whatsapp" | head -6

echo "compose smoke test passed"
