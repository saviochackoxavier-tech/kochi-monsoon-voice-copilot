#!/usr/bin/env bash
# Scan the production image and Python dependencies for known CVEs.
#   ./scripts/security_scan.sh
# Fails on HIGH/CRITICAL findings.
set -euo pipefail

IMAGE="${IMAGE:-kochi-forecaster:1.1.0}"
cd "$(dirname "$0")/.."

echo "==> building ${IMAGE}"
docker build -t "${IMAGE}" .

status=0

if command -v trivy >/dev/null 2>&1; then
    echo "==> trivy image scan"
    trivy image --scanners vuln,secret,misconfig \
        --severity HIGH,CRITICAL \
        --exit-code 1 \
        --ignore-unfixed \
        "${IMAGE}" || status=$?
else
    echo "!! trivy not installed - image scan skipped"
    echo "   install: https://trivy.dev/latest/getting-started/installation/"
    status=2
fi

if command -v pip-audit >/dev/null 2>&1; then
    echo "==> pip-audit against the runtime pins"
    pip-audit -r requirements-prod.txt --strict || status=$?
else
    echo "!! pip-audit not installed - dependency audit skipped (pip install pip-audit)"
    status=2
fi

if [ "${status}" -eq 0 ]; then
    echo "security scan: no HIGH/CRITICAL findings"
else
    echo "security scan: findings or tooling missing (exit ${status})"
fi
exit "${status}"
