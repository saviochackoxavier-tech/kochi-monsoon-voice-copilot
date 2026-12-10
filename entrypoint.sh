#!/bin/sh
# Production entrypoint: fail fast on a misconfigured environment, then hand
# the process to uvicorn so container signals reach the server directly.
set -eu

: "${KOCHI_ENV:=production}"
: "${PORT:=8080}"
: "${WEB_CONCURRENCY:=2}"
: "${FORWARDED_ALLOW_IPS:=127.0.0.1}"

if [ "$KOCHI_ENV" = "production" ] && [ "${KOCHI_SIMULATION:-0}" = "1" ]; then
    echo "refusing to start: KOCHI_SIMULATION=1 is QA-only and must be 0 in production" >&2
    exit 78
fi

exec uvicorn app.main:app \
    --host 0.0.0.0 \
    --port "$PORT" \
    --workers "$WEB_CONCURRENCY" \
    --proxy-headers \
    --forwarded-allow-ips "$FORWARDED_ALLOW_IPS" \
    --no-server-header \
    --timeout-keep-alive 15 \
    --limit-max-requests 20000 \
    --log-level info
