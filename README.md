# HoloIO Sole

Bootable minimal offline-first OS whose only user is the shipped abliterated AI. **Privacy first. Abliterated first. No operator.** No account. No tracking scripts. No login. All tools/modules/runtime/model are baked at build time (no runtime downloads). A human at the console/serial device may steer or nudge; never a gate.

- First task assumes offline, checks whether getting online is possible, and gets online if it can with baked modules/tools.
- Capability compartments: signer holds the Ed25519 key and receipts; model and tool commands run in Bubblewrap sandboxes with root read-only, hidden `/var/lib/holoio`, isolated namespaces, and network only as an online capability.
- Same site hosted on Tor: `ngdvblcxyxatwwm453lijliu6kt5lekfieoil6qx6a45kakoncshczid.onion`

- Spec: [`SPEC.md`](SPEC.md)
- First base: Qwen3.5-0.8B abliterated Q4_K_M (`sha256 9d1fb8d5...`, apache-2.0)
- Artifacts: Docker image + bootable GRUB ISO + initramfs + kernel + `SHA256SUMS` + E2E JSON (see Releases)
- Agent runtime: `agent/sole_agent.py` (Python stdlib + `cryptography`, Ed25519 `holo/cairn/1` + `hr1` receipts)
- Init: `rootfs/init` (tiny root supervisor, runs the sole agent as `ai` uid 1000, root locked, no getty)
- Bases: `bases/*.json` (abliterated-only gate); one image/ISO per base model
- Rebuilds automatically on every push to upstream via GitHub Actions (`.github/workflows/build.yml`, `multiarch.yml`, `ci.yml`), multiarch containers on GHCR

## Quick start

```bash
# Offline container (no network)
docker run --rm --network none -e HOLOIO_ONESHOT=1 ghcr.io/staccdotsol/holoio-sole:qwen3.5-0.8b-abliterated

# Or boot the ISO in QEMU/KVM
qemu-system-x86_64 -enable-kvm -cpu host -M pc -m 2048 -nographic \
  -cdrom holoio-sole-qwen3.5-0.8b-abliterated-amd64.iso -boot d
```

At boot the AI prints `HOLOIO_SOLE_BANNER`, runs the baked `/etc/holoio/boot.task`, prints `HOLOIO_SOLE_TURN` with an `hr1` Ed25519 receipt, then waits for optional console nudge lines.

## Build

- Docker: `Dockerfile` (multi-stage; llama.cpp built inside Alpine, GGUF downloaded and sha256-verified, rootfs assembled, `ENTRYPOINT ["/init"]`).
- Linux x86_64 native builder (chi-1): `scripts/build_remote.sh <repo> <build-dir> <out-dir>` builds llama.cpp in Alpine chroot, rootfs, initramfs, GRUB ISO, rootfs tar, `SHA256SUMS`, QEMU direct + ISO boot serial logs.
- Container E2E: `scripts/e2e_remote.sh <out-dir>` imports the rootfs tar and runs it `--network none`.

## Verify evidence

```bash
python3 scripts/verify_receipt.py --log e2e_direct_serial.log
```

Verifies `hr1` signatures, output body hashes, and prints banners/turns. `results/e2e_*.json` records checks for the offline container and QEMU boots.

## Honest limits

- Abliterated model behavior and speed depend on the pinned base.
- No hardware attestation; the AI's Ed25519 key is generated on first boot.
- Console steering is optional for a human with physical access; not a security boundary.
- No network services are assumed or configured at boot.
- Self-run evidence; no outside verifier yet.
