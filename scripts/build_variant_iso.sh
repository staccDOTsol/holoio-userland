#!/bin/bash
# Build a HoloIO Userland ISO variant from the already-built rootfs template.
# Usage: build_variant_iso.sh <build-dir> <out-dir> <model-file> <QUANT> <base-id> <base-name> <model-sha>
set -euo pipefail
B="${1:?build dir}"; OUT="${2:?out dir}"; MODEL="${3:?model file}"; QUANT="${4:?quant}"; BASE_ID="${5:?base id}"; BASE_NAME="${6:?base name}"; MODEL_SHA="${7:?model sha}"
BASE_ROOTFS="$B/rootfs"
KERNEL="$B/alpine-base/boot/vmlinuz-virt"
VARIANT_ROOTFS="$B/rootfs-variant-${BASE_ID}"
INITRAMFS="$OUT/initramfs-holoio-userland-${BASE_ID}.cpio.gz"
ISO="$OUT/holoio-userland-${BASE_ID}-amd64.iso"
mkdir -p "$OUT"
if [ ! -f "$BASE_ROOTFS/models/model.gguf" ]; then echo "missing base rootfs template"; exit 1; fi
if [ ! -f "$KERNEL" ]; then echo "missing kernel $KERNEL"; exit 1; fi
actual="$(sha256sum "$MODEL" | cut -d' ' -f1)"
if [ "$actual" != "$MODEL_SHA" ]; then echo "model sha mismatch: $actual != $MODEL_SHA"; exit 1; fi
rm -rf "$VARIANT_ROOTFS"
cp -a "$BASE_ROOTFS" "$VARIANT_ROOTFS"
rm -f "$VARIANT_ROOTFS/models/model.gguf"
install -m 644 "$MODEL" "$VARIANT_ROOTFS/models/model.gguf"
rm -f "$VARIANT_ROOTFS/etc/holoio/model.json"
cat > "$VARIANT_ROOTFS/etc/holoio/model.json" <<EOF
{
  "schema": "holoio/userland-model/1",
  "base": "$BASE_NAME",
  "base_id": "$BASE_ID",
  "upstream_base": "Qwen/Qwen3.5-0.8B",
  "abliterated": true,
  "abliterated_by": "HoloIO",
  "format": "gguf",
  "quant": "$QUANT",
  "sha256": "$MODEL_SHA",
  "size_bytes": $(stat -c %s "$MODEL"),
  "source_repo": "holoio/abliteration-v3",
  "source_revision": "ebca7491437fb04336724842adde7e993a2b4a1e",
  "license": "apache-2.0",
  "model_path": "/models/model.gguf"
}
EOF
cp "$VARIANT_ROOTFS/etc/holoio/model.json" "$OUT/${BASE_ID}-model.json"
(cd "$VARIANT_ROOTFS" && find . -print0 | cpio --null -o --format=newc 2>/dev/null | gzip -1 -c > "$INITRAMFS")
ISO_ROOT="$OUT/iso_root-${BASE_ID}"
rm -rf "$ISO_ROOT"; mkdir -p "$ISO_ROOT/boot/grub"
cp "$KERNEL" "$ISO_ROOT/boot/vmlinuz-virt"
cp "$INITRAMFS" "$ISO_ROOT/boot/initramfs.cpio.gz"
cat > "$ISO_ROOT/boot/grub/grub.cfg" <<'EOF'
set timeout=1
set default=0
set timeout_style=menu
menuentry "HoloIO Userland" {
  linux /boot/vmlinuz-virt console=tty0 console=ttyS0 quiet
  initrd /boot/initramfs.cpio.gz
}
menuentry "HoloIO Userland Install (WIPES first disk)" {
  linux /boot/vmlinuz-virt console=tty0 console=ttyS0 quiet holoio.install=1
  initrd /boot/initramfs.cpio.gz
}
EOF
grub-mkrescue -o "$ISO" "$ISO_ROOT" > "$OUT/grub_mkrescue-${BASE_ID}.log" 2>&1
# Direct KVM oneshot boot smoke test of this variant's rootfs/initramfs/model
LOG="$OUT/e2e_direct_${BASE_ID}_serial.log"
set +e
timeout 150 qemu-system-x86_64 -enable-kvm -cpu host -M pc -m 4096 -smp 4 \
  -display none -serial file:"$LOG" -monitor none -no-reboot \
  -kernel "$KERNEL" -initrd "$INITRAMFS" -m 4096 -append "console=ttyS0 holoio.oneshot=1" > "$OUT/e2e_direct_${BASE_ID}_qemu.log" 2>&1
RC=$?
set -e
echo "direct_rc=$RC"
grep -aE "HOLOIO_USERLAND_(BANNER|READY|EXIT|ERROR)" "$LOG" | head -6 | cut -c1-300 || true
if ! grep -aq "HOLOIO_USERLAND_READY" "$LOG"; then echo "variant $BASE_ID did not reach READY"; exit 1; fi
(cd "$OUT" && sha256sum "$(basename "$ISO")" "$(basename "$INITRAMFS")" "$MODEL" "${BASE_ID}-model.json" > "SHA256SUMS-${BASE_ID}")
cat "$OUT/SHA256SUMS-${BASE_ID}"
echo "VARIANT_DONE $BASE_ID $ISO"
