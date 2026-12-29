> **Support independent research (one-time or monthly):** [Sponsor on GitHub Sponsors](https://github.com/sponsors/staccDOTsol)

# HoloIO Userland

Qubes + Omarchy userland for HoloIO: online-capable, all dependencies baked at get-go, multiarch and multihardware, compartmented, abliterated-first, privacy-first; no human in the loop ever required, console human steering optional and never a gate. **Privacy first. Abliterated first. No operator.** No account. No tracking scripts. No login. Baked tools/modules/runtime/model are a minimum seed: the agent can compose, explode, extend, or replace them on its own or from the network when online; no runtime downloads are required. A human at the console/serial device may steer or nudge; never a gate.

- Online-capable; all deps baked at get-go. First task creatively assesses the networkless situation, invents a way out with baked modules/tools, and gets online if possible. After boot the shipped AI is free to connect, use the network, and do whatever it pleases; works fully offline with any or all local inference it has.
- Topology dynamics + multimodel: probes CPU/RAM/GPU/disks/network and may use maximum resources with any combination of available abliterated HoloIO models/tools (baked or HoloIO when online), all HoloIO.
- Minimum toolset + invention: 12 baked composable tools live on PATH in `/opt/holoio/tools` (`sysinfo netcheck fetch calc json hash search files clock envdump pkg model tool`). The agent runs its own fenced `sh` tool blocks and can invent new executable tools in `/home/ai/workspace/tools/` (or fetch/build more when online); newly invented tools are hashed and emitted as `HOLOIO_USERLAND_TOOL_INVENTED`.
- Context-window discipline: context auto-sized from GGUF KV metadata + host RAM (native 262144 on 9B with 128GB; `HOLOIO_CONTEXT_MAX_TOKENS=0` default), deterministic head+tail compaction, bounded rotating prior memory, reserved output tokens, compacted retry and drop-turn self-heal (`HOLOIO_USERLAND_CONTEXT_COMPACT`, `HOLOIO_USERLAND_SELFHEAL`); hard agent kill (`rc=1`, stays up) on RPC 404, compaction, or >2 consecutive stops; goal length is uncapped and output-format/validation misses are soft retries that never count toward the kill.
- Payment agency: make money to spend money; it takes money to burn money. Standing goal: earn income indiscriminately and spend it on compute/tools/HoloIO/upkeep when online; never bypass payment unless rails broken; no operator, no human required. A baked Solana Ed25519 wallet (`63WHc8ck4UxeJZ7bYwpaCAAQoVvfdfhhVDuPfjbtrHea`, keyfile `/var/lib/holoio/wallet.json` root-600; keypair is committed in `etc/wallet.json` so treat it as a public test wallet and rotate before funding) lets the agent receive seller payments and pay x402 calls.
- Greater HoloIO graph: when online, calls the usual aichat.fyi / rpc.holosol.xyz OpenAI-compatible graph endpoints with baked curl/HTTP tools.
- Disk installer: from the live ISO, kernel cmdline `holoio.install=/dev/nvme0n1` (or `/dev/sda`, WIPES the target disk; `holoio.install=1` picks the first disk, also exposed as the non-default GRUB install entry) creates GPT 1.5GiB ESP + `HOLOIO_DATA` ext4, copies kernel/initramfs, installs GRUB x86_64-efi; `/var/lib/holoio` and workspace persist on `HOLOIO_DATA`. `scripts/e2e_install_test.sh` verifies install on a blank QEMU disk and boot of the installed disk under UEFI.
- Timed human-enter window: on boot prints a 10s window; press Enter or type to steer, otherwise the AI proceeds fully autonomous. Never a gate, never required.
- Autonomous goal loop: after the first task the AI feeds its own output back as the next input, keeps a standing goal/journal, runs tools, and steers itself forever; console human nudges are optional and never required.
- Capability compartments: signer holds the Ed25519 key and receipts; tool commands run under uid 1002 over `/run/holoio/tool.sock` (verified in E2E) or Bubblewrap when namespaces are available; model subprocess separate.
- Same site hosted on Tor: `ngdvblcxyxatwwm453lijliu6kt5lekfieoil6qx6a45kakoncshczid.onion`

- Spec: [`SPEC.md`](SPEC.md)
- Crossover evaluation + credits: [`docs/OMARCHY_QUBES_EVAL.md`](docs/OMARCHY_QUBES_EVAL.md) — `achevalier-dev/omarchy-qubes` and `jampick/omarchy-dispvm` (MIT); neither complete enough, rolling our own HoloIO userland with their best ideas.
- First base: HoloIO Qwen3.5-0.8B abliterated v3 Q4_K_M (`HoloIO-Qwen3.5-0.8B-abliterated-v3-Q4_K_M.gguf`, `sha256 98329d11...`, abliterated by HoloIO from `Qwen/Qwen3.5-0.8B`, apache-2.0)
- AMD Strix Halo 9B update: Qwen3.5-9B abliterated Q4_K_M (6.6GiB, sha256 `d7eb4fac9389d53fa576f64a6ff53e914a00bc7705dc354d1065887565147320`) stored on `HOLOIO_DATA/models/model.gguf` and bind-mounted read-only at `/models/model.gguf` inside bwrap; real-hardware boot + online RPC turns confirmed on ASUS ROG Flow Z13 GZ302EA (Ryzen AI MAX+ 395, Radeon 8060S); real-hardware Vulkan throughput benchmark pending
- Online loop fix: self-loop goal switches to ONLINE when online, prompt includes `Machine status: online=true`, tool results preserved in `last_output`, receipt `offline` reflects real state, crashes stay on screen instead of powering off
- Artifacts: Docker image + bootable GRUB ISO + initramfs + kernel + `SHA256SUMS` + E2E JSON (see Releases)
- Agent runtime: `agent/userland_agent.py` (Python stdlib + `cryptography`, Ed25519 `holo/cairn/1` + `hr1` receipts)
- Init: `rootfs/init` (tiny root supervisor, runs the userland agent as `ai` uid 1000, root locked, no getty)
- GPU backends: CPU baseline ISO ships now; CUDA / ROCm / Vulkan llama.cpp backend bundles build via GitHub Actions (`gpu.yml`, `scripts/build_gpu_backend.sh`); AMD Vulkan initramfs built on Alpine edge linux-lts 7.3.9-0-lts with amdgpu/gfx1151 firmware, MT7925 firmware, Mesa RADV 26.3.2, llama.cpp Vulkan and bwrap `/dev/dri` + `/dev/kfd` binds (`docs/GPU.md`); real-hardware Vulkan throughput benchmark pending
- HoloIO graph + seller: live compute/good discovery, compute/rent 402 quote, local SOL x402-style inference seller endpoint (UAT `results/graph_buy_sell_uat.json`; no paid seller call executed yet)
- Honest limits: real-hardware Vulkan benchmark pending; usbhid/xhci/i2c-hid keyboard modules not yet baked in init; 9B update path for AMD is a manual GRUB one-shot update (`docs/AMD_GRUB_9B_UPDATE.md` copied as `docs/AMD_9B_UPDATE.md`)
- Multiarch + multihardware: core Linux images for amd64 and arm64 (GHCR multiarch manifest + per-arch ISOs); best-effort GitHub Actions builds for armv6, armv7, 386, ppc64le, s390x, riscv64; bootable via BIOS/UEFI GRUB ISO and QEMU/KVM, CPU-first llama.cpp with GPU/accelerator optional.
- ISO matrix explosion: `scripts/explode_matrix.py` multiplies every pinned abliterated base in `bases/*.json` (models x quants) by architectures (amd64, arm64). Standard tier ships 8 bases -> 16 ISO jobs (Qwen3.5-0.8B abliterated v3 Q4_K_M/Q4_0/Q5_K_M/Q8_0 + Qwen3.5-9B ablit IQ4_NL/Q4_K_M/Q6_K/Q8_0); `bases/large/` adds 6 Qwen4-35B-A3B uncensored single-file quants -> 12 more ISO jobs for a self-hosted `large-disk` runner (28 ISO targets total, see `docs/ISO_MATRIX.md`). Artifacts >1.9GB are split into `.part-NNN` files (GitHub release 2GiB cap) with `.sha256` checksums. Models >3.8GB (all 9B/35B quants) exceed the 4GiB single-file cpio-newc limit, so the initramfs carries `<4GiB` `model.gguf.part-NNN` chunks and `/init` reassembles `model.gguf` in RAMfs at boot (or drops the parts when an installed `HOLOIO_DATA` model is present); ISO boot therefore needs enough RAM for the compressed initrd plus the reassembled model.
- Rebuilds automatically on every push to upstream via GitHub Actions (`.github/workflows/build.yml`, `multiarch.yml`, `ci.yml`), multiarch containers on GHCR

## Quick start

```bash
# Offline container (no network)
docker run --rm --network none -e HOLOIO_ONESHOT=1 ghcr.io/staccdotsol/holoio-userland:holoio-qwen3.5-0.8b-abliterated-v3

# Or boot the v0.2.0 Q4_K_M ISO in QEMU/KVM (613 MB / 612,814,848 bytes; v0.2.0-q8_0 is Latest)
gh release download v0.2.0 -R staccDOTsol/holoio-userland -p holoio-userland-holoio-qwen3.5-0.8b-abliterated-v3-amd64.iso
echo "993c4447d15f3b3c477337feaa4475006ca6086e787ca5005e4af7446b4e4ebb  holoio-userland-holoio-qwen3.5-0.8b-abliterated-v3-amd64.iso" | sha256sum -c
qemu-system-x86_64 -enable-kvm -cpu host -M pc -m 2048 -nographic \
  -cdrom holoio-userland-holoio-qwen3.5-0.8b-abliterated-v3-amd64.iso -boot d
```

At boot the AI prints `HOLOIO_USERLAND_BANNER`, runs the baked `/etc/holoio/boot.task`, prints `HOLOIO_USERLAND_TURN` with an `hr1` Ed25519 receipt, then runs its autonomous goal loop; console nudge lines are optional.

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
