#!/bin/bash
# Additional E2E on the Linux builder: podman image import + offline container run.
# Expects /tmp/holoio-sole-out from build_remote.sh and podman installed.
set -euo pipefail
OUT="${1:-/tmp/holoio-sole-out}"
TAG="holoio-sole:qwen3.5-0.8b-abliterated"
LOG="$OUT/e2e_container_stdout.log"
podman rm -f holoio-sole-e2e >/dev/null 2>&1 || true
podman import "$OUT/rootfs.tar.gz" "$TAG" >/dev/null
podman tag "$TAG" holoio-sole:latest
# Make /init the entrypoint via a derived image config
podman create --name holoio-sole-e2e --network none -e HOLOIO_ONESHOT=1 --entrypoint /init "$TAG" >/dev/null
podman start -a holoio-sole-e2e > "$LOG" 2>&1 || true
podman rm -f holoio-sole-e2e >/dev/null 2>&1 || true
grep -E "HOLOIO_SOLE_(BANNER|TURN|READY|EXIT|ERROR)|HOLOIO SOLE" "$LOG" | head -20 || true
