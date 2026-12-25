#!/usr/bin/env bash
# UIAgent M4 targeted image & build cache cleanup helper (§11.4)
# Usage: scripts/cleanup_images.sh <old_image_ref_or_id> [...]
set -euo pipefail

if [[ "$#" -gt 0 ]]; then
  echo "=== 1. Removing replaced old images (only if unreferenced) ==="
  for img in "$@"; do
    if docker image inspect "${img}" >/dev/null 2>&1; then
      docker rmi "${img}" || echo "SKIP: ${img} is still referenced by a container or another tag."
    else
      echo "SKIP: ${img} not found."
    fi
  done
fi

echo ""
echo "=== 2. Removing dangling (<none>) images ==="
dangling=$(docker images -f "dangling=true" -q)
if [[ -n "${dangling}" ]]; then
  # shellcheck disable=SC2086
  docker rmi ${dangling} || true
else
  echo "No dangling images found."
fi

echo ""
echo "=== 3. Pruning idle build cache (until=24h) ==="
docker builder prune -f --filter "until=24h"

echo ""
echo "=== 4. Post-cleanup verification ==="
docker images --format "table {{.Repository}}\t{{.Tag}}\t{{.ID}}\t{{.Size}}"
echo ""
docker system df
