#!/usr/bin/env bash
# UIAgent M4 pre-start port occupancy & local base image preflight check (§11.1)
set -euo pipefail

PORTS=(
  "${UIAGENT_FRONTEND_PUBLISH_PORT:-5188}"
  "${UIAGENT_HTTP_PUBLISH_PORT:-8188}"
  "${UIAGENT_TCP_PUBLISH_PORT:-15088}"
)

echo "=== 1. Checking host TCP port availability (ss -H -tlnp) ==="
conflict=0
for port in "${PORTS[@]}"; do
  if ss -H -tlnp | awk '{print $4}' | grep -qE "(:|\\])${port}$"; then
    echo "ERROR: Port ${port} is already in use:"
    ss -H -tlnp | grep -E "(:|\\])${port}(\\s|$)" || true
    conflict=1
  else
    echo "OK: Port ${port} is available"
  fi
done
if [[ "${conflict}" -ne 0 ]]; then
  echo "Preflight failed: resolve port conflicts before starting UIAgent."
  exit 1
fi

echo ""
echo "=== 2. Checking reusable local Docker base images ==="
BASE_IMAGES=(
  "python:3.12-slim"
  "node:22-bookworm-slim"
  "nginx:1.27-alpine"
)
for img in "${BASE_IMAGES[@]}"; do
  if id=$(docker image inspect --format '{{.Id}} ({{.Architecture}})' "${img}" 2>/dev/null); then
    echo "OK: Local image ${img} -> ${id}"
  else
    echo "WARN: Local image ${img} not found; docker build will need to pull it."
  fi
done

echo ""
echo "Preflight check passed."
