# HoloIO Userland: Qubes + Omarchy userland for HoloIO (SPEC v0.1)

Status: draft v0.1, 2026-12-17. Self-run evidence. No outside verifier.

Pitch: **Privacy first. Abliterated first. No operator.** No account. No tracking scripts. Models abliterated by default with signed receipts. Same site hosted on Tor: `ngdvblcxyxatwwm453lijliu6kt5lekfieoil6qx6a45kakoncshczid.onion`.

## Goal

Ship one bootable ISO per abliterated base model. A Qubes-style compartmented, Omarchy-style userland whose only required user is the shipped AI. No human in the loop is ever required; a human at the console/desktop may steer or nudge, never a gate. No login, no operator shell, privacy-first, abliterated-first. Network is a capability, not an assumption: first task probes for connectivity and gets online if possible; works offline when it cannot.

## Invariants

1. **Abliterated-only.** Build fails unless `/etc/holoio/model.json` declares `abliterated: true` and the model file matches its pinned sha256, source repo, revision, and license. Non-abliterated bases are rejected.
1b. **All dependencies at get-go; after that the AI is free to connect, invent, and act.** Every tool, kernel module, runtime library, model file, and network helper needed to wake, inspect, sandbox, or get online is baked at build time so no runtime downloads are required. After boot the shipped AI is free to connect, use the network, and do whatever it pleases within its machine; nothing gates it.
2. **HoloIO-only.** The runtime speaks `holo/cairn/1` cairns and `hr1` Ed25519 receipts. Keys, boot cairn, boot identity, and turn receipts live under `/var/lib/holoio/`. Offline receipts carry `slot: 0` and `offline: true`. No external agent framework is included.
3. **Online-capable, never network-dependent.** No package fetch, no DNS dependency, no sshd, no operator. E2E also runs `--network none` to prove offline operability. If hardware, baked driver modules, and DHCP work, init brings an interface up with baked tools so the first task can get online; if not, the AI proceeds offline. No runtime downloads or updates. Qubes + Omarchy userland: KVM/Qubes-style compartments and an Omarchy/Hyprland console layer are part of the design; HoloIO agent and compartments run without any human in the loop.
4. **Only user is the shipped AI.** Init mounts `/proc`, `/sys`, `/dev` only if needed, chowns `/home/ai` and `/var/lib/holoio`, locks root, and starts `userland_agent.py` as user `ai` (uid 1000). No getty, no login, no human shell. The workspace is `/home/ai/workspace`; tool commands execute as `ai`.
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
| `/usr/bin/bwrap` | Bubblewrap capability sandbox for model and tool compartments |
| `/lib/modules` | Baked kernel modules for opportunistic online driver load (no runtime fetch) |
| `/usr/local/bin/llama-completion` | Local llama.cpp completion binary built inside Alpine (musl) |
| `/models/model.gguf` | Pinned abliterated base model |
| `/etc/holoio/model.json` | Base id, sha256, source repo/revision, license, `abliterated: true` |
| `/etc/holoio/boot.task` | Baked first task for the AI |
| `/etc/passwd`, `/etc/shadow` | root locked, `ai` uid 1000, no login/getty |
| `/home/ai/workspace` | Writable workspace owned by `ai` |
| `/var/lib/holoio/` | `ai.key`, `boot.json`, `cairns.jsonl`, `receipts.jsonl` |

## Receipts and cairns

- Cairn: canonical JSON (`sort_keys`, tight separators), schema `holo/cairn/1`, kind `claim` (boot), task = sha256(`holoio-userland-boot:` + boot_id), prev zero hash, slot 0, body = sha256(boot.json canonical), key hex, Ed25519 sig hex, <= 2000 bytes.
- hr1 receipt: `hr1.holoio-userland.<b64url(canonical payload)>.<b64url(sig)>`, signature over `hr1.holoio-userland.<b64url(payload)>`. Payload includes `v`, `kind: userland.turn`, `f: holo-f/1`, `slot: 0`, `offline: true`, `sig_alg: ed25519`, `key`, `model_sha256`, `base`, `input_sha`, `body` (sha256 of exact output UTF-8 bytes), `id`, `tools`.
- `scripts/verify_receipt.py` verifies hr1 signature, output body hash, option key pin, and boot cairns offline.

## First shipped base

| Field | Value |
|---|---|
| Base | Qwen3.5-0.8B abliterated, Q4_K_M GGUF |
| File | `Qwen3.5-0.8B-abliterated.Q4_K_M.gguf` |
| Size | 527,503,776 bytes |
| sha256 | `9d1fb8d52e9be4e3c59188a38c14ff2d3d5e0a5790ac26207fbf9eda815a1be9` |
| Source | `mradermacher/Qwen3.5-0.8B-abliterated-GGUF` |
| Revision | `c6e6487a2beee3a7aac559528a20fa88dbc8aa2e` |
| License | apache-2.0 |

Adding another base: pin its abliterated model manifest and model bytes, run the builder; no agent code changes.

## Build

- **Container image**: `Dockerfile` (multi-stage, llama.cpp built inside Alpine, GGUF downloaded and sha256-verified, rootfs assembled, entrypoint `/init`). Runtime: `docker run --rm --network none -e HOLOIO_ONESHOT=1 <image>`.
- **Bootable artifacts on a Linux x86_64 builder**: `scripts/build_remote.sh` builds llama.cpp inside an Alpine chroot, assembles the rootfs, builds `initramfs-holoio-userland.cpio.gz`, `vmlinuz-virt`, GRUB ISO `holoio-userland-qwen3.5-0.8b-abliterated-amd64.iso`, `rootfs.tar.gz`, `SHA256SUMS`, then boots the kernel/initrd and the ISO under QEMU/KVM and captures serial logs.
- **Offline container E2E**: `scripts/e2e_remote.sh` imports `rootfs.tar.gz` and runs it with `--network none`.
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
