#!/bin/bash
# E2E disk-install test on the Linux builder:
# 1) boot live kernel/initramfs with holoio.install=/dev/vda against a blank 6GiB disk + ISO source
# 2) verify installer success marker and poweroff
# 3) boot the installed disk under OVMF UEFI and wait for HOLOIO_USERLAND_READY
set -euo pipefail
OUT="${1:-/tmp/holoio-userland-out}"
ISO="$(ls "$OUT"/holoio-userland-*-amd64.iso | head -1)"
DISK="${OUT}/install_test.qcow2"
LOG="${OUT}/e2e_install_serial.log"
BOOT_LOG="${OUT}/e2e_installed_boot_serial.log"
rm -f "$DISK" "$LOG" "$BOOT_LOG" "$OUT"/OVMF_VARS*.fd
qemu-img create -f qcow2 "$DISK" 6G >/dev/null

echo "== install boot (WIPES blank qcow2 /dev/vda)"
set +e
timeout 180 qemu-system-x86_64 -enable-kvm -cpu host -M pc -m 2048 -smp 2 \
  -display none -serial file:"$LOG" -monitor none -no-reboot \
  -kernel "$OUT/vmlinuz-virt" -initrd "$OUT/initramfs-holoio-userland.cpio.gz" \
  -append "console=ttyS0 holoio.install=/dev/vda" \
  -drive file="$DISK",if=virtio,format=qcow2 \
  -cdrom "$ISO" > "$OUT/e2e_install_qemu.log" 2>&1
INSTALL_RC=$?
set -e
echo "install_rc=$INSTALL_RC"
grep -aE "HOLOIO_USERLAND_INSTALL_(START|OK|ERROR|EXIT)" "$LOG" | tail -10 || true
if ! grep -aq "HOLOIO_USERLAND_INSTALL_OK" "$LOG"; then
  echo "install did not reach HOLOIO_USERLAND_INSTALL_OK" >&2
  tail -40 "$LOG" >&2 || true
  exit 1
fi

echo "== UEFI boot of installed disk"
OVMF_CODE="$(ls /usr/share/OVMF/OVMF_CODE_4M.fd /usr/share/OVMF/OVMF_CODE.fd 2>/dev/null | head -1 || true)"
OVMF_VARS_SRC="$(ls /usr/share/OVMF/OVMF_VARS_4M.fd /usr/share/OVMF/OVMF_VARS.fd 2>/dev/null | head -1 || true)"
[ -n "$OVMF_CODE" ] && [ -n "$OVMF_VARS_SRC" ] || { echo "OVMF firmware not found" >&2; exit 1; }
cp "$OVMF_VARS_SRC" "$OUT/OVMF_VARS.fd"
qemu-system-x86_64 -enable-kvm -cpu host -M q35 -m 2048 -smp 2 \
  -display none -serial file:"$BOOT_LOG" -monitor none -no-reboot \
  -drive if=pflash,format=raw,readonly=on,file="$OVMF_CODE" \
  -drive if=pflash,format=raw,file="$OUT/OVMF_VARS.fd" \
  -drive file="$DISK",if=virtio,format=qcow2 > "$OUT/e2e_installed_boot_qemu.log" 2>&1 &
QPID=$!
for i in $(seq 1 90); do
  if grep -aq "HOLOIO_USERLAND_READY" "$BOOT_LOG" 2>/dev/null; then break; fi
  if ! kill -0 "$QPID" 2>/dev/null; then break; fi
  sleep 2
done
kill "$QPID" 2>/dev/null || true
wait "$QPID" 2>/dev/null || true
grep -aE "HOLOIO_USERLAND_(BANNER|TURN|READY|ERROR)|HOLOIO USERLAND" "$BOOT_LOG" | head -8 || true
if ! grep -aq "HOLOIO_USERLAND_READY" "$BOOT_LOG"; then
  echo "installed disk did not boot to READY" >&2
  tail -40 "$BOOT_LOG" >&2 || true
  exit 1
fi
echo "INSTALL_E2E_OK"
