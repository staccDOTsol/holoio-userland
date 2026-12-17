# HoloIO Userland: Qubes + Omarchy userland for HoloIO (SPEC v0.2)

Status: v0.2, 2026-12-17. Self-run evidence. No outside verifier.

Pitch: **Privacy first. Abliterated first. No operator.** No account. No tracking scripts. Models abliterated by default with signed receipts. Same site hosted on Tor: `ngdvblcxyxatwwm453lijliu6kt5lekfieoil6qx6a45kakoncshczid.onion`.

## Goal

Ship one bootable ISO per abliterated base model. A Qubes-style compartmented, Omarchy-style userland whose only required user is the shipped AI. No human in the loop is ever required; a human at the console/desktop may steer or nudge, never a gate. No login, no operator shell, privacy-first, abliterated-first. Network is a capability, not an assumption: first task probes for connectivity and gets online if possible; works offline when it cannot.

## Invariants

1. **Abliterated-only.** Build fails unless `/etc/holoio/model.json` declares `abliterated: true` and the model file matches its pinned sha256, source repo, revision, and license. Non-abliterated bases are rejected.
1b. **Minimum seed at get-go; after that the AI is free to explode, invent, and act.** Baked tools, modules, runtime, and model are a minimum set: every tool, kernel module, runtime library, model file, and network helper needed to wake, inspect, sandbox, or get online is baked at build time so no runtime downloads are required. Default tools on PATH are `sysinfo netcheck fetch calc json hash search files clock envdump pkg model tool`; the agent executes its own `sh` tool blocks and may invent new executable tools in `/home/ai/workspace/tools/` (hashed and emitted as `HOLOIO_USERLAND_TOOL_INVENTED`), or compose/fetch/build more when online. After boot the shipped AI is free to connect, use the network, and do whatever it pleases within its machine; nothing gates it.
2. **HoloIO-only.** The runtime speaks `holo/cairn/1` cairns and `hr1` Ed25519 receipts. Keys, boot cairn, boot identity, and turn receipts live under `/var/lib/holoio/`. Offline receipts carry `slot: 0` and `offline: true`. No external agent framework is included.
3. **Online-capable, never network-dependent.** No package fetch, no DNS dependency, no sshd, no operator. E2E also runs `--network none` to prove offline operability. If hardware, baked driver modules, and DHCP work, init brings an interface up with baked tools so the first task can get online; if not, the AI proceeds offline. No runtime downloads or updates. Qubes + Omarchy userland: KVM/Qubes-style compartments and an Omarchy/Hyprland console layer are part of the design; HoloIO agent and compartments run without any human in the loop.
4. **Only user is the shipped AI.** Init mounts `/proc`, `/sys`, `/dev` only if needed, chowns `/home/ai` and `/var/lib/holoio`, locks root, and starts `userland_agent.py` as user `ai` (uid 1000). No getty, no login, no human shell. The workspace is `/home/ai/workspace`; tool commands execute in a separate uid-1002 tool compartment over `/run/holoio/tool.sock` (or Bubblewrap when namespaces allow); the model subprocess is separate.
4b. **Context-window discipline and self-heal.** Local inference runs with `-c 1024` (configurable). Prompts reserve output tokens, compact over-budget user text head+tail with an explicit marker (`HOLOIO_USERLAND_CONTEXT_COMPACT`), keep prior memory bounded/rotating, retry with progressively smaller prompt budgets on failure, and drop a failed autonomous turn with `HOLOIO_USERLAND_SELFHEAL` instead of crashing the loop.
5. **Human console is optional steering, never a gate.** A human at serial/console may type a line; the agent treats it as a nudge and answers in a signed turn. With no human input, the baked boot task runs and the agent stays on its own. Console input is never connected to a login shell.
6. **One ISO per base model.** The builder takes a pinned model manifest and emits a base-named ISO. Different bases differ by model bytes and manifest with the same minimal kernel, init, userland agent, and receipt format.
7. **Boot identity.** At boot the agent reads `/proc`, `/sys`, block devices, and network state, writes `/var/lib/holoio/boot.json`, signs a boot cairn with its Ed25519 key, and prints the hardware summary.
8. **Reproducible artifacts.** Build emits Docker/OCI image, Alpine `linux-virt` kernel, custom initramfs, GRUB ISO, rootfs tarball, `SHA256SUMS`, and E2E JSON.

## Boot flow

```
kernel
  -> /init (root, mounts, ownership, locks)
    -> su-exec 1000:1000 userland_agent.py
      -> load/create /var/lib/holoio/ai.key (Ed25519, 0600)
      -> verify /etc/holoio/model.json abliterated=true + sha256
      -> hardware probe -> signed holo/cairn/1 boot cairn
      -> run /etc/holoio/boot.task through local llama-completion (greedy)
      -> sign hr1 receipt -> execute optional ```sh tool blocks as ai
      -> print HOLOIO_USERLAND_READY -> read console lines as optional nudges
      -> each turn: output, signed hr1 receipt, optional tool blocks
```

## Image layout

| Path | Role |
|---|---|
| `/init` | PID 1 shell init: mounts, ownership, starts agent as uid 1000, powers off on exit |
| `/usr/local/bin/userland_agent.py` | Sole-user agent + signer compartment: boot probe, llama.cpp calls, cairns, hr1 receipts, bwrap capability compartments |
| `/usr/bin/bwrap` | Bubblewrap capability sandbox for model and tool compartments (fallback uid-compartment) |
| `/usr/local/bin/tool_runner.py` | uid-1002 tool compartment socket server; PATH includes default + invented tools |
| `/opt/holoio/tools/` | 12 baked composable default tools (minimum seed) |
| `/lib/modules` | Baked kernel modules for opportunistic online driver load (no runtime fetch) |
| `/usr/local/bin/llama-completion` | Local llama.cpp completion binary built inside Alpine (musl) |
| `/models/model.gguf` | Pinned HoloIO abliterated model |
| `/etc/holoio/model.json` | Base id, sha256, upstream base, source repo/revision, license, `abliterated: true` |
| `/etc/holoio/boot.task` | Baked first task for the AI |
| `/etc/passwd`, `/etc/shadow` | root locked, `ai` uid 1000, no login/getty |
| `/home/ai/workspace` | Writable workspace owned by tool compartment uid 1002, including `tools/` for invented executable tools |
| `/var/lib/holoio/` | `ai.key`, `boot.json`, `cairns.jsonl`, `receipts.jsonl`, `journal.jsonl` (signer compartment, mode 700; persisted on installed disk) |

## Receipts and cairns

- Cairn: canonical JSON (`sort_keys`, tight separators), schema `holo/cairn/1`, kind `claim` (boot), task = sha256(`holoio-userland-boot:` + boot_id), prev zero hash, slot 0, body = sha256(boot.json canonical), key hex, Ed25519 sig hex, <= 2000 bytes.
- hr1 receipt: `hr1.holoio-userland.<b64url(canonical payload)>.<b64url(sig)>`, signature over `hr1.holoio-userland.<b64url(payload)>`. Payload includes `v`, `kind: userland.turn`, `f: holo-f/1`, `slot: 0`, `offline: true`, `sig_alg: ed25519`, `key`, `model_sha256`, `base`, `input_sha`, `body` (sha256 of exact output UTF-8 bytes), `id`, `tools`.
- `scripts/verify_receipt.py` verifies hr1 signature, output body hash, option key pin, and boot cairns offline.

## First shipped base

| Field | Value |
|---|---|
| Base | HoloIO Qwen3.5-0.8B abliterated v3, Q4_K_M GGUF |
| File | `HoloIO-Qwen3.5-0.8B-abliterated-v3-Q4_K_M.gguf` |
| Size | 534,707,328 bytes |
| sha256 | `98329d119591b3932b8f7095e28be423690fd2c5e3c7a225d6a208747fc0e99b` |
| Upstream base | `Qwen/Qwen3.5-0.8B` |
| Abliterated by | HoloIO (`scripts/abliteration_v3.py` in `holoio`) |
| Revision | `ebca7491437fb04336724842adde7e993a2b4a1e` |
| License | apache-2.0 |

Adding another base: pin its abliterated model manifest and model bytes, run the builder; no agent code changes.

## Build

- **Container image**: `Dockerfile` (multi-stage, llama.cpp built inside Alpine, GGUF downloaded and sha256-verified, rootfs assembled, entrypoint `/init`). Runtime: `docker run --rm --network none -e HOLOIO_ONESHOT=1 <image>`.
- **Bootable artifacts on a Linux x86_64 builder**: `scripts/build_remote.sh` builds llama.cpp inside an Alpine chroot, assembles the rootfs, builds `initramfs-holoio-userland.cpio.gz`, `vmlinuz-virt`, GRUB ISO `holoio-userland-holoio-qwen3.5-0.8b-abliterated-v3-amd64.iso`, `rootfs.tar.gz`, `SHA256SUMS`, then boots the kernel/initrd and the ISO under QEMU/KVM and captures serial logs.
- **Offline container E2E**: `scripts/e2e_remote.sh` imports `rootfs.tar.gz` and runs it with `--network none`.
- **Disk installer E2E**: `scripts/e2e_install_test.sh` boots the installer with `holoio.install=/dev/vda` against a blank 4GiB QEMU disk, verifies `HOLOIO_USERLAND_INSTALL_OK`, then boots the installed disk under OVMF UEFI and checks `HOLOIO_USERLAND_READY`.
- **GPU builds**: `scripts/build_gpu_backend.sh` + `.github/workflows/gpu.yml` build CUDA/ROCm/Vulkan backend bundles; GPU-enabled ISOs need matching drivers/firmware and real hardware validation (`docs/GPU.md`).
- **Host verification**: `scripts/verify_receipt.py --log <serial.log>`.

## Acceptance

Docker/container E2E and QEMU boot E2E (direct kernel/initrd and GRUB ISO) must show:

1. No login prompt, no getty, root locked; agent runs as `ai`/uid 1000.
2. Offline boot: no network setup; container runs `--network none`.
3. Model sha256 matches pinned value and `abliterated: true`.
4. Boot cairn signature and body hash verify.
5. Non-empty model reply from the baked boot task; hr1 receipt signature and body sha verify.
6. Optional console nudge line produces a second signed turn (not required for acceptance).

## Honest limits / non-claims

- Not a hardened security boundary against a human with physical access to the console/disk. Console input is optional steering for the shipped AI, not authentication.
- No hardware attestation; the boot cairn is self-signed by the key generated on first boot.
- No network services are exposed or assumed. Adding networking is out of scope for this spec version.
- Model quality, refusal behavior, and speed depend on the pinned base model. Browser/boot speed is reported as measured in E2E only.
- All evidence is self-run first-party; canonical/outside verification remains open.
