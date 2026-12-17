# Omarchy + Qubes crossover evaluation (2026-12-17)

User asked to evaluate two community Qubes-style Omarchy projects and either use one or roll our own HoloIO userland.

## Evaluated

| Repo | License | Stars | Last push | What it is | Verdict |
|---|---|---:|---|---|---|
| `achevalier-dev/omarchy-qubes` | MIT | 0 | 2026-09-24 | QEMU/KVM "qube" CLI, templates, disposables, Hyprland border rules, QML bar widget + manager; waypipe windows over SSH. README says VM path not run end to end yet; host stays full networked desktop; clipboard crosses qubes; guest can reach host loopback; title text spoofable; no sys-net/sys-vpn. | Not usable as foundation. Borrow CLI names/UX ideas and Hyprland border pattern only. |
| `jampick/omarchy-dispvm` | MIT | 0 | 2026-12-08 | Disposable browser micro VM via podman + krun, per-window internal podman network, VPN/Tor per window, colored border, in-memory home, removed on close; tested on Omarchy/Hyprland; 49K shell test suite. Explicitly not a Qubes replacement: host is trusted base; browser-only. | Strong reference for disposable microVM + per-window VPN/Tor + honest threat model. Not a full userland; borrow patterns, do not fork as the OS. |

## Decision

Roll our own **HoloIO Userland** (renamed from holo-sole) combining:
- Qubes-style capability compartments: dedicated compartments for model, tools, online/network, signer/receipts; least privilege; key never visible to model/tools; network is a capability, not an assumption.
- Omarchy-style userland: Arch/Hyprland desktop available for optional human steering at the console; never required and never a gate; no human in the loop ever required.
- HoloIO-only stack: abliterated-only pinned model, Ed25519 `holo/cairn/1` + `hr1` receipts, boot cairn, local workspace, privacy-first/no-operator/no-account/no-tracking-scripts.
- All dependencies at get-go: every binary, module, runtime library, model, and network helper baked at build time; no runtime downloads or package updates.
- Online-capable, never network-dependent: first task probes whether connectivity exists and gets online if possible; works offline when it cannot.

We do not vendor either repo. We credit both MIT projects (ideas and UX patterns only).
