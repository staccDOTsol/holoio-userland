#!/bin/bash
# GitHub Actions / Linux Docker artifact builder: one pinned abliterated base, host arch.
# Produces Docker image e2e log, rootfs export, kernel, initramfs, rootfs tar, GRUB ISO, SHA256SUMS.
set -euo pipefail
BASE_JSON="${BASE_JSON:-bases/holoio-qwen3.5-0.8b-abliterated-v3.json}"
OUT="${OUT:-dist}"
eval "$(python3 - "$BASE_JSON" <<'PY'
import json, shlex, sys
d = json.load(open(sys.argv[1]))
assert d.get("abliterated") is True, "abliterated-only gate: base manifest must declare abliterated=true"
for k in ("base_id","base_name","model_url","model_sha256","model_size","quant","source_repo","source_revision","license"):
    print(f"{k.upper()}={shlex.quote(str(d[k]))}")
print(f"ABLITERATED_BY={shlex.quote(str(d.get('abliterated_by', 'HoloIO')))}")
print(f"UPSTREAM_BASE={shlex.quote(str(d.get('upstream_base', 'Qwen/Qwen3.5-0.8B')))}")
PY
)"
ARCH="$(uname -m)"
case "$ARCH" in
  x86_64) ISO_ARCH=amd64; CONSOLE=ttyS0 ;;
  aarch64|arm64) ISO_ARCH=arm64; CONSOLE=ttyAMA0 ;;
  *) echo "unsupported runner arch $ARCH"; exit 1 ;;
esac
TAG="holoio-userland:${BASE_ID}"
ARGS=(--build-arg "BASE_ID=${BASE_ID}" --build-arg "BASE_NAME=${BASE_NAME}" --build-arg "MODEL_URL=${MODEL_URL}" --build-arg "MODEL_SHA256=${MODEL_SHA256}" --build-arg "MODEL_SIZE=${MODEL_SIZE}" --build-arg "QUANT=${QUANT}" --build-arg "SOURCE_REPO=${SOURCE_REPO}" --build-arg "SOURCE_REVISION=${SOURCE_REVISION}" --build-arg "LICENSE=${LICENSE}" --build-arg "ABLITERATED_BY=${ABLITERATED_BY}" --build-arg "UPSTREAM_BASE=${UPSTREAM_BASE}" --build-arg "ABLITERATED=true")
mkdir -p "$OUT"
OUT="$(cd "$OUT" && pwd)"
echo "== docker build $TAG ($ISO_ARCH)"
DOCKER_BUILDKIT=1 docker build -t "$TAG" "${ARGS[@]}" . > "$OUT/docker_build.log" 2>&1 || { tail -60 "$OUT/docker_build.log"; exit 1; }
docker tag "$TAG" holoio-userland:latest
echo "== offline container e2e (--network none)"
docker run --rm --network none -e HOLOIO_ONESHOT=1 "$TAG" > "$OUT/e2e_container_serial.log" 2>&1 || { tail -80 "$OUT/e2e_container_serial.log"; exit 1; }
python3 scripts/verify_receipt.py --log "$OUT/e2e_container_serial.log" > "$OUT/receipt_verify.json"
python3 scripts/e2e_summary.py --log "$OUT/e2e_container_serial.log" --mode container --model-sha "$MODEL_SHA256" --out "$OUT/e2e_container.json"
echo "== export rootfs + kernel"
rm -rf "$OUT/rootfs" "$OUT/iso_root"
mkdir -p "$OUT/rootfs"
CID="$(docker create "$TAG")"
docker export "$CID" | tar -C "$OUT/rootfs" -xf -
docker rm "$CID" >/dev/null 2>&1 || true
docker rmi "$TAG" holoio-userland:latest >/dev/null 2>&1 || true
docker builder prune -af >/dev/null 2>&1 || true
docker run --rm alpine:3.20 sh -c 'apk add --no-cache linux-virt >/dev/null 2>&1; cat /boot/vmlinuz-virt' > "$OUT/vmlinuz-virt"
echo "== initramfs + rootfs tar"
(cd "$OUT/rootfs" && find . -print0 | cpio --null -o --format=newc 2>/dev/null | gzip -1 -c > "$OUT/initramfs-holoio-userland.cpio.gz")
tar -C "$OUT/rootfs" -czf "$OUT/rootfs.tar.gz" .
cp "$OUT/rootfs/etc/holoio/model.json" "$OUT/model.json"
rm -rf "$OUT/rootfs"
echo "== GRUB ISO"
mkdir -p "$OUT/iso_root/boot/grub"
ln "$OUT/vmlinuz-virt" "$OUT/iso_root/boot/vmlinuz-virt" 2>/dev/null || cp "$OUT/vmlinuz-virt" "$OUT/iso_root/boot/vmlinuz-virt"
ln "$OUT/initramfs-holoio-userland.cpio.gz" "$OUT/iso_root/boot/initramfs.cpio.gz" 2>/dev/null || cp "$OUT/initramfs-holoio-userland.cpio.gz" "$OUT/iso_root/boot/initramfs.cpio.gz"
cat > "$OUT/iso_root/boot/grub/grub.cfg" <<EOF
set timeout=1
set default=0
set timeout_style=menu
menuentry "HoloIO Userland" {
  linux /boot/vmlinuz-virt console=tty0 console=${CONSOLE} quiet
  initrd /boot/initramfs.cpio.gz
}
menuentry "HoloIO Userland Install (WIPES first disk)" {
  linux /boot/vmlinuz-virt console=tty0 console=${CONSOLE} quiet holoio.install=1
  initrd /boot/initramfs.cpio.gz
}
EOF
ISO="$OUT/holoio-userland-${BASE_ID}-${ISO_ARCH}.iso"
grub-mkrescue -o "$ISO" "$OUT/iso_root" > "$OUT/grub_mkrescue.log" 2>&1 || { tail -40 "$OUT/grub_mkrescue.log"; exit 1; }
rm -rf "$OUT/iso_root"
(cd "$OUT" && sha256sum vmlinuz-virt initramfs-holoio-userland.cpio.gz rootfs.tar.gz "$(basename "$ISO")" model.json > SHA256SUMS)
cat "$OUT/SHA256SUMS"
echo "CI_BUILD_DONE $ISO"
