#!/bin/bash
# Build HoloIO Userland on a Linux x86_64 builder (chi-1): Alpine rootfs, llama.cpp
# (built inside Alpine/musl), pinned abliterated model, initramfs, GRUB ISO,
# container rootfs tar, and E2E QEMU boot logs.
set -euo pipefail

REPO="${1:-/tmp/holoio-userland-src}"
B="${2:-/tmp/holoio-userland-build}"
OUT="${3:-/tmp/holoio-userland-out}"
BASE_ID="holoio-qwen3.5-0.8b-abliterated-v3"
BASE_NAME="HoloIO Qwen3.5-0.8B abliterated v3"
MODEL_FILE="$B/HoloIO-Qwen3.5-0.8B-abliterated-v3-Q4_K_M.gguf"
MODEL_SHA="98329d119591b3932b8f7095e28be423690fd2c5e3c7a225d6a208747fc0e99b"
MODEL_REPO="holoio/abliteration-v3 (derived from Qwen/Qwen3.5-0.8B)"
MODEL_REV="ebca7491437fb04336724842adde7e993a2b4a1e"
ALPINE="$B/alpine-base"
ROOTFS="$B/rootfs"

echo "== verifying model"
echo "$MODEL_SHA  $MODEL_FILE" | sha256sum -c -
echo "== preparing Alpine chroot build tools"
[ -e "$ALPINE/dev/null" ] || mknod -m 666 "$ALPINE/dev/null" c 1 3
cp /etc/resolv.conf "$ALPINE/etc/resolv.conf"
chroot "$ALPINE" /sbin/apk add --no-cache build-base cmake linux-headers bubblewrap iproute2 dhcpcd kmod curl ethtool parted e2fsprogs dosfstools grub grub-efi mtools pciutils usbutils ca-certificates wipefs partx blkid >/tmp/holoio-userland-chroot-apk.log 2>&1 || true
for b in /sbin/ip /sbin/dhcpcd /sbin/blkid /sbin/wipefs /sbin/blockdev /usr/bin/curl /usr/bin/grub-mkrescue /usr/bin/grub-mkstandalone /usr/sbin/parted /usr/sbin/partprobe /usr/sbin/partx /sbin/mkfs.fat /sbin/mkfs.ext4; do
  [ -e "$ALPINE$b" ] || { echo "missing required baked tool $b"; exit 1; }
done
mkdir -p "$ALPINE/src/llama.cpp"
if [ ! -d "$B/llama.cpp/.git" ]; then
  git clone --depth 1 -q https://github.com/ggml-org/llama.cpp.git "$B/llama.cpp"
fi
if [ ! -x "$ALPINE/src/llama.cpp/build/bin/llama-completion" ]; then
  rm -rf "$ALPINE/src/llama.cpp"
  mkdir -p "$ALPINE/src/llama.cpp"
  tar -C "$B/llama.cpp" --exclude=build --exclude=.git -cf - . | tar -C "$ALPINE/src/llama.cpp" -xf -
  echo "== building llama-completion inside Alpine (musl)"
  chroot "$ALPINE" /bin/sh -c 'cd /src/llama.cpp && cmake -B build -DCMAKE_BUILD_TYPE=Release -DGGML_NATIVE=OFF -DLLAMA_CURL=OFF -DBUILD_SHARED_LIBS=OFF -DLLAMA_BUILD_TESTS=OFF -DLLAMA_BUILD_EXAMPLES=OFF -DLLAMA_BUILD_SERVER=OFF -DLLAMA_BUILD_TOOLS=ON && cmake --build build --target llama-completion -j8' > "$OUT/llama_chroot_build.log" 2>&1 || { tail -40 "$OUT/llama_chroot_build.log"; exit 1; }
else
  echo "== reusing built llama-completion inside Alpine chroot"
fi
ls -lh "$ALPINE/src/llama.cpp/build/bin/llama-completion"

echo "== assembling rootfs"
mkdir -p "$OUT"
rm -rf "$ROOTFS"
cp -a "$ALPINE" "$ROOTFS"
rm -rf "$ROOTFS/src" "$ROOTFS/boot" "$ROOTFS/var/cache/apk"/* "$ROOTFS/tmp"/* "$ROOTFS/root/.cache" 2>/dev/null || true
# prune build tools, keep runtime libs the binary needs
cp /etc/resolv.conf "$ROOTFS/etc/resolv.conf"
chroot "$ROOTFS" /sbin/apk del --no-cache build-base cmake linux-headers 2>/dev/null >/dev/null || true
chroot "$ROOTFS" /sbin/apk add --no-cache libstdc++ libgcc libgomp >/dev/null 2>&1 || true
chroot "$ROOTFS" /sbin/depmod -a >/dev/null 2>&1 || true
rm -rf "$ROOTFS/var/cache/apk"/* "$ROOTFS/tmp"/* 2>/dev/null || true
mkdir -p "$ROOTFS/models" "$ROOTFS/etc/holoio" "$ROOTFS/usr/local/bin" "$ROOTFS/opt/holoio/tools" "$ROOTFS/var/lib/holoio" "$ROOTFS/home/ai/workspace/tools" "$ROOTFS/tmp" "$ROOTFS/run" "$ROOTFS/dev" "$ROOTFS/proc" "$ROOTFS/sys"
install -m 755 "$ALPINE/src/llama.cpp/build/bin/llama-completion" "$ROOTFS/usr/local/bin/llama-completion"
install -m 644 "$MODEL_FILE" "$ROOTFS/models/model.gguf"
install -m 755 "$REPO/agent/userland_agent.py" "$ROOTFS/usr/local/bin/userland_agent.py"
install -m 755 "$REPO/agent/tool_runner.py" "$ROOTFS/usr/local/bin/tool_runner.py"
install -m 755 "$REPO/agent/installer.py" "$ROOTFS/usr/local/bin/installer.py"
install -m 755 "$REPO/rootfs/init" "$ROOTFS/init"
install -m 755 "$REPO"/rootfs/tools/* "$ROOTFS/opt/holoio/tools/"
install -m 644 "$REPO/etc/boot.task" "$ROOTFS/etc/holoio/boot.task"
install -m 644 "$REPO/etc/passwd" "$ROOTFS/etc/passwd"
install -m 644 "$REPO/etc/group" "$ROOTFS/etc/group"
install -m 600 "$REPO/etc/shadow" "$ROOTFS/etc/shadow"
install -m 600 "$REPO/etc/wallet.json" "$ROOTFS/etc/holoio/wallet.json"
rm -f "$ROOTFS/sbin/getty" "$ROOTFS/bin/login" "$ROOTFS/etc/securetty" 2>/dev/null || true
cat > "$ROOTFS/etc/holoio/model.json" <<EOF
{
  "schema": "holoio/userland-model/1",
  "base": "$BASE_NAME",
  "base_id": "$BASE_ID",
  "upstream_base": "Qwen/Qwen3.5-0.8B",
  "abliterated": true,
  "abliterated_by": "HoloIO",
  "format": "gguf",
  "quant": "Q4_K_M",
  "sha256": "$MODEL_SHA",
  "size_bytes": $(stat -c %s "$MODEL_FILE"),
  "source_repo": "$MODEL_REPO",
  "source_revision": "$MODEL_REV",
  "license": "apache-2.0",
  "model_path": "/models/model.gguf"
}
EOF
cp "$ROOTFS/etc/holoio/model.json" "$OUT/model.json"
mkdir -p "$ROOTFS/home/ai/workspace/tools" "$ROOTFS/var/lib/holoio" "$ROOTFS/home/aitools" "$ROOTFS/home/ai/.toolhome"
chown -R 1000:1000 "$ROOTFS/home/ai" "$ROOTFS/var/lib/holoio"
chown -R 1002:1002 "$ROOTFS/home/ai/workspace" "$ROOTFS/home/aitools" "$ROOTFS/home/ai/.toolhome"
chmod 700 "$ROOTFS/var/lib/holoio" "$ROOTFS/home/ai/.toolhome"
chmod 755 "$ROOTFS/init" "$ROOTFS/usr/local/bin/userland_agent.py" "$ROOTFS/usr/local/bin/llama-completion"
chmod 755 "$ROOTFS"/opt/holoio/tools/*
chmod 4755 "$ROOTFS/usr/bin/bwrap" 2>/dev/null || true
# verify binary runtime deps inside the rootfs
chroot "$ROOTFS" /usr/bin/ldd /usr/local/bin/llama-completion > "$OUT/llama_ldd.txt" 2>&1 || true
if chroot "$ROOTFS" /bin/sh -c '/usr/local/bin/llama-completion --version' >/dev/null 2>&1; then echo "LLAMA_CHROOT_RUN_OK"; else echo "WARN: llama-completion --version failed in chroot"; cat "$OUT/llama_ldd.txt"; fi

echo "== kernel + initramfs + rootfs tar"
cp "$ALPINE/boot/vmlinuz-virt" "$OUT/vmlinuz-virt"
(cd "$ROOTFS" && find . -print0 | cpio --null -o --format=newc 2>/dev/null | gzip -1 -c > "$OUT/initramfs-holoio-userland.cpio.gz")
tar -C "$ROOTFS" -czf "$OUT/rootfs.tar.gz" .

echo "== GRUB ISO"
ISO_ROOT="$OUT/iso_root"
rm -rf "$ISO_ROOT"
mkdir -p "$ISO_ROOT/boot/grub"
cp "$OUT/vmlinuz-virt" "$ISO_ROOT/boot/vmlinuz-virt"
cp "$OUT/initramfs-holoio-userland.cpio.gz" "$ISO_ROOT/boot/initramfs.cpio.gz"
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
ISO="$OUT/holoio-userland-${BASE_ID}-amd64.iso"
grub-mkrescue -o "$ISO" "$ISO_ROOT" > "$OUT/grub_mkrescue.log" 2>&1
ls -lh "$OUT" "$ISO"

echo "== E2E boot: direct kernel/initrd (KVM, oneshot)"
DIRECT_LOG="$OUT/e2e_direct_serial.log"
set +e
timeout 180 qemu-system-x86_64 -enable-kvm -cpu host -M pc -m 2048 -smp 4 \
  -display none -serial file:"$DIRECT_LOG" -monitor none -no-reboot \
  -kernel "$OUT/vmlinuz-virt" -initrd "$OUT/initramfs-holoio-userland.cpio.gz" \
  -append "console=ttyS0 holoio.oneshot=1" > "$OUT/e2e_direct_qemu.log" 2>&1
DIRECT_RC=$?
set -e
echo "direct_rc=$DIRECT_RC"
grep -E "HOLOIO_USERLAND_(BANNER|TURN|READY|EXIT|ERROR)|HOLOIO USERLAND" "$DIRECT_LOG" | head -20 || true

echo "== E2E boot: ISO via GRUB + SeaBIOS (KVM)"
ISO_LOG="$OUT/e2e_iso_serial.log"
rm -f "$ISO_LOG"
qemu-system-x86_64 -enable-kvm -cpu host -M pc -m 2048 -smp 4 \
  -display none -serial file:"$ISO_LOG" -monitor none -no-reboot \
  -cdrom "$ISO" -boot d > "$OUT/e2e_iso_qemu.log" 2>&1 &
QEMU_PID=$!
for i in $(seq 1 90); do
  if grep -q "HOLOIO_USERLAND_READY" "$ISO_LOG" 2>/dev/null; then break; fi
  if ! kill -0 $QEMU_PID 2>/dev/null; then break; fi
  sleep 2
done
kill $QEMU_PID 2>/dev/null || true
wait $QEMU_PID 2>/dev/null || true
grep -E "HOLOIO_USERLAND_(BANNER|TURN|READY|EXIT|ERROR)|HOLOIO USERLAND" "$ISO_LOG" | head -20 || true

echo "== checksums"
(cd "$OUT" && sha256sum vmlinuz-virt initramfs-holoio-userland.cpio.gz rootfs.tar.gz "holoio-userland-${BASE_ID}-amd64.iso" model.json > SHA256SUMS)
cat "$OUT/SHA256SUMS"
echo "BUILD_DONE"
