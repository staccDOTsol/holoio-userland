#!/bin/bash
# Additional E2E on the Linux builder: podman image import + offline container run.
# Expects /tmp/holoio-userland-out from build_remote.sh and podman installed.
set -euo pipefail
OUT="${1:-/tmp/holoio-userland-out}"
TAG="holoio-userland:holoio-qwen3.5-0.8b-abliterated-v3"
LOG="$OUT/e2e_container_stdout.log"
podman rm -f holoio-userland-e2e >/dev/null 2>&1 || true
podman import "$OUT/rootfs.tar.gz" "$TAG" >/dev/null
podman tag "$TAG" holoio-userland:latest
# Make /init the entrypoint via a derived image config
podman create --name holoio-userland-e2e --network none -e HOLOIO_ONESHOT=1 --entrypoint /init "$TAG" >/dev/null
podman start -a holoio-userland-e2e > "$LOG" 2>&1 || true
podman rm -f holoio-userland-e2e >/dev/null 2>&1 || true
grep -E "HOLOIO_USERLAND_(BANNER|TURN|READY|EXIT|ERROR)|HOLOIO USERLAND" "$LOG" | head -20 || true
