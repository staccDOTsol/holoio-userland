#!/usr/bin/env python3
"""HoloIO Userland disk installer.

Wipes one explicit target disk (GPT): 1.5GiB EFI System Partition + ext4
HOLOIO_DATA partition. Copies kernel + initramfs from the live ISO/USB source
to the ESP, installs a GRUB x86_64-efi bootloader, and prepares persistent
state/workspace on HOLOIO_DATA. Run only from the live HoloIO Userland image.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import pathlib
import re
import shutil
import subprocess
import sys
import time


def run(cmd: list[str], *, check: bool = True, timeout: int = 120) -> subprocess.CompletedProcess:
    print("+", " ".join(cmd), flush=True)
    p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    if p.stdout:
        print(p.stdout[-2000:], flush=True)
    if p.stderr:
        print(p.stderr[-2000:], file=sys.stderr, flush=True)
    if check and p.returncode != 0:
        raise RuntimeError(f"command failed ({p.returncode}): {' '.join(cmd)}")
    return p


def sha256_file(path: pathlib.Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def part_names(disk: str) -> tuple[str, str]:
    if re.search(r"\d$", disk):
        return disk + "p1", disk + "p2"
    return disk + "1", disk + "2"


def find_source_iso() -> tuple[pathlib.Path, pathlib.Path, pathlib.Path, pathlib.Path | None, pathlib.Path | None]:
    """Find mounted source ISO/USB and return (mountpoint, kernel, initramfs, optional model, optional model.json)."""
    candidates: list[str] = []
    for tool in (["blkid", "-t", "TYPE=iso9660", "-o", "device"], ["blkid", "-o", "device", "-t", "TYPE=iso9660"]):
        try:
            p = subprocess.run(tool, capture_output=True, text=True, timeout=10)
            if p.returncode == 0:
                candidates += [x.strip() for x in p.stdout.splitlines() if x.strip()]
        except Exception:
            pass
    candidates += ["/dev/sr0", "/dev/cdrom", "/dev/sda", "/dev/sdb", "/dev/vda"]
    seen = set()
    for dev in candidates:
        if dev in seen or not os.path.exists(dev):
            continue
        seen.add(dev)
        mp = pathlib.Path("/mnt/holoio-source")
        mp.mkdir(parents=True, exist_ok=True)
        mnt = subprocess.run(["mount", "-o", "ro", dev, str(mp)], capture_output=True, text=True, timeout=15)
        if mnt.returncode != 0:
            continue
        for kname, iname in (("vmlinuz-virt", "initramfs.cpio.gz"), ("boot/vmlinuz-virt", "boot/initramfs.cpio.gz"), ("boot/vmlinuz-virt", "boot/initramfs-holoio-userland.cpio.gz")):
            k = mp / kname
            i = mp / iname
            if k.exists() and i.exists():
                m = mp / "holoio/model.gguf"
                meta = mp / "holoio/model.json"
                return mp, k, i, (m if m.exists() else None), (meta if meta.exists() else None)
        subprocess.run(["umount", str(mp)], capture_output=True, text=True, timeout=15)
    raise RuntimeError("source boot media not found (need /boot/vmlinuz-virt and initramfs.cpio.gz on mounted ISO/USB)")


def find_local_boot_source_copy(target_disk: str = "") -> tuple[pathlib.Path, pathlib.Path, pathlib.Path, pathlib.Path | None, pathlib.Path | None]:
    """Copy kernel+initramfs (+ optional model) from a local /holoio or /boot partition into /tmp before wiping target disk. Prefer non-target partitions; allow target only as fallback (same-disk initial install)."""
    dest = pathlib.Path("/tmp/holoio-install-src")
    dest.mkdir(parents=True, exist_ok=True)
    mp = pathlib.Path("/mnt/holoio-local-src")
    mp.mkdir(parents=True, exist_ok=True)
    tgt_prefix = target_disk + ("p" if target_disk and target_disk[-1].isdigit() else "")
    other: list[str] = []
    target: list[str] = []
    try:
        p = subprocess.run(["blkid", "-L", "HOLOIOBOOT"], capture_output=True, text=True, timeout=5)
        if p.returncode == 0 and p.stdout.strip():
            dev = p.stdout.strip().splitlines()[0].strip()
            (target if tgt_prefix and dev.startswith(tgt_prefix) else other).append(dev)
    except Exception:
        pass
    for entry in sorted(pathlib.Path("/sys/class/block").glob("*")):
        n = entry.name
        if re.match(r"^(sd[a-z]+\d+|vd[a-z]+\d+|nvme\d+n\d+p\d+|xvd[a-z]+\d+|mmcblk\d+p\d+)$", n):
            dev = "/dev/" + n
            (target if tgt_prefix and dev.startswith(tgt_prefix) else other).append(dev)
    seen = set()
    for dev in other + target:
        if dev in seen or not os.path.exists(dev):
            continue
        seen.add(dev)
        r = subprocess.run(["mount", "-o", "ro", dev, str(mp)], capture_output=True, text=True, timeout=15)
        if r.returncode != 0:
            continue
        try:
            for kname, iname in (
                ("holoio/vmlinuz-virt", "holoio/initramfs-holoio-userland.cpio.gz"),
                ("holoio/vmlinuz-gpu", "holoio/initramfs-holoio-gpu.cpio.gz"),
                ("boot/vmlinuz-virt", "boot/initramfs.cpio.gz"),
                ("boot/vmlinuz-virt", "boot/initramfs-holoio-userland.cpio.gz"),
                ("boot/vmlinuz-virt", "boot/initramfs-holoio-gpu.cpio.gz"),
            ):
                k = mp / kname
                i = mp / iname
                if k.exists() and i.exists():
                    kc = dest / "vmlinuz-virt"
                    ic = dest / "initramfs.cpio.gz"
                    shutil.copy2(k, kc)
                    shutil.copy2(i, ic)
                    mc = dest / "model.gguf"
                    metac = dest / "model.json"
                    for cand in (mp / "holoio/model.gguf", mp / "model.gguf"):
                        if cand.exists():
                            shutil.copy2(cand, mc)
                            break
                    for cand in (mp / "holoio/model.json", mp / "model.json"):
                        if cand.exists():
                            shutil.copy2(cand, metac)
                            break
                    return dest, kc, ic, (mc if mc.exists() else None), (metac if metac.exists() else None)
        finally:
            subprocess.run(["umount", str(mp)], capture_output=True, text=True, timeout=15)
    raise RuntimeError("source boot media not found (tried ISO/USB and local /holoio or /boot partitions)")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--disk", required=True, help="target block device to WIPE, e.g. /dev/vda or /dev/nvme0n1")
    ap.add_argument("--yes", action="store_true", help="confirm full disk wipe")
    ap.add_argument("--state", default="/var/lib/holoio", help="runtime state dir (for key/receipt marker only)")
    a = ap.parse_args()
    if not a.yes:
        print("refusing to wipe without --yes", file=sys.stderr)
        return 2
    disk = a.disk.strip()
    if not re.match(r"^/dev/(sd[a-z]+|vd[a-z]+|nvme\d+n\d+|xvd[a-z]+)$", disk):
        print(f"refusing unsupported or unsafe disk path: {disk}", file=sys.stderr)
        return 2
    if not pathlib.Path(disk).exists() or not pathlib.Path(disk).is_block_device():
        print(f"not a block device: {disk}", file=sys.stderr)
        return 2
    if os.environ.get("HOLOIO_INSTALL_CONFIRM", "") != "WIPE":
        # Require explicit env confirmation OR kernel-cmdline install (init sets env). Extra guard.
        print("set HOLOIO_INSTALL_CONFIRM=WIPE to confirm", file=sys.stderr)
        return 2
    esp, rootp = part_names(disk)
    result = {"schema": "holoio/userland-install/1", "disk": disk, "esp": esp, "root": rootp, "started_unix": int(time.time())}
    try:
        src_mp, kernel, initramfs, src_model, src_meta = find_source_iso()
    except Exception:
        src_mp, kernel, initramfs, src_model, src_meta = find_local_boot_source_copy(disk)
    result["source"] = {"kernel": sha256_file(kernel), "initramfs": sha256_file(initramfs)}
    model_meta_obj = None
    if src_meta and src_meta.exists():
        try:
            model_meta_obj = json.loads(src_meta.read_text())
            if model_meta_obj.get("abliterated") is not True:
                raise RuntimeError("abliterated-only gate: source model.json must declare abliterated=true")
        except Exception as e:
            raise RuntimeError(f"invalid source model.json: {e}")
    result["steps"] = []
    # Wipe and partition GPT: ESP 1.5GiB + HOLOIO_DATA rest.
    run(["umount", esp], check=False)
    run(["umount", rootp], check=False)
    run(["wipefs", "-a", "-f", disk], check=False)
    run(["parted", "-s", disk, "mklabel", "gpt"])
    run(["parted", "-s", disk, "mkpart", "ESP", "fat32", "1MiB", "1537MiB"])
    run(["parted", "-s", disk, "set", "1", "esp", "on"])
    run(["parted", "-s", disk, "mkpart", "HOLOIO", "ext4", "1537MiB", "100%"])
    for cmd in (["blockdev", "--rereadpt", disk], ["partprobe", disk], ["partx", "-a", disk]):
        run(cmd, check=False)
    for _ in range(20):
        if pathlib.Path(esp).exists() and pathlib.Path(rootp).exists():
            break
        time.sleep(0.5)
    if not pathlib.Path(esp).exists() or not pathlib.Path(rootp).exists():
        raise RuntimeError(f"partitions did not appear: {esp} {rootp}")
    run(["mkfs.fat", "-F32", "-n", "HOLOIO_ESP", esp])
    run(["mkfs.ext4", "-F", "-L", "HOLOIO_DATA", rootp])
    esp_mp = pathlib.Path("/mnt/holoio-esp")
    root_mp = pathlib.Path("/mnt/holoio-root")
    esp_mp.mkdir(parents=True, exist_ok=True)
    root_mp.mkdir(parents=True, exist_ok=True)
    run(["mount", esp, str(esp_mp)])
    run(["mount", rootp, str(root_mp)])
    try:
        (esp_mp / "boot").mkdir(parents=True, exist_ok=True)
        (esp_mp / "boot" / "grub").mkdir(parents=True, exist_ok=True)
        (esp_mp / "EFI" / "BOOT").mkdir(parents=True, exist_ok=True)
        shutil.copy2(kernel, esp_mp / "boot" / "vmlinuz-virt")
        shutil.copy2(initramfs, esp_mp / "boot" / "initramfs.cpio.gz")
        model_label = "HoloIO Userland"
        if model_meta_obj:
            model_label = "HoloIO Userland - " + str(model_meta_obj.get("base") or "model") + " (" + str(model_meta_obj.get("params") or "?") + " " + str(model_meta_obj.get("quant") or "?") + " abliterated)"
        model_label = model_label.replace('"', "")
        grub_cfg = "set timeout=2\nset default=0\nset timeout_style=menu\nsearch --no-floppy --label --set=root HOLOIO_ESP\nmenuentry \"" + model_label + "\" {\n  search --no-floppy --label --set=root HOLOIO_ESP\n  echo Loading HoloIO kernel...\n  linux /boot/vmlinuz-virt console=tty0 loglevel=7 ignore_loglevel\n  echo Loading HoloIO initramfs...\n  initrd /boot/initramfs.cpio.gz\n  echo Booting HoloIO...\n}\n"
        (esp_mp / "boot" / "grub" / "grub.cfg").write_text(grub_cfg)
        if src_model and src_model.exists():
            models_dir = root_mp / "models"
            models_dir.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src_model, models_dir / "model.gguf")
            if src_meta and src_meta.exists():
                shutil.copy2(src_meta, models_dir / "model.json")
            result["model"] = {"file": "models/model.gguf", "sha256": sha256_file(models_dir / "model.gguf"), "size_bytes": (models_dir / "model.gguf").stat().st_size, "meta": model_meta_obj}
        # Standalone GRUB x86_64-efi executable with embedded config; no NVRAM needed.
        run([
            "grub-mkstandalone", "-O", "x86_64-efi",
            "-o", str(esp_mp / "EFI" / "BOOT" / "BOOTX64.EFI"),
            "--modules=part_gpt part_msdos fat search search_fs_file search_label normal linux configfile echo",
            f"boot/grub/grub.cfg={esp_mp / 'boot' / 'grub' / 'grub.cfg'}",
        ])
        # Also expose the same GRUB EFI at EFI/holoio/grubx64.efi so existing firmware entries keep booting after wipe.
        (esp_mp / "EFI" / "holoio").mkdir(parents=True, exist_ok=True)
        shutil.copy2(esp_mp / "EFI" / "BOOT" / "BOOTX64.EFI", esp_mp / "EFI" / "holoio" / "grubx64.efi")
        # Also copy a fallback grub.cfg at ESP root and kernel/initrd hashes.
        shutil.copy2(esp_mp / "boot" / "grub" / "grub.cfg", esp_mp / "grub.cfg")
        (root_mp / "workspace").mkdir(parents=True, exist_ok=True)
        result.update({
            "finished_unix": int(time.time()),
            "esp_files": sorted(str(p.relative_to(esp_mp)) for p in esp_mp.rglob("*") if p.is_file())[:60],
            "bootloader": "EFI/BOOT/BOOTX64.EFI (GRUB standalone x86_64-efi)",
            "label_esp": "HOLOIO_ESP",
            "label_data": "HOLOIO_DATA",
        })
        (root_mp / "installed.json").write_text(json.dumps(result, indent=2, sort_keys=True) + "\n")
        sums = []
        for name, p in (("vmlinuz-virt", esp_mp / "boot" / "vmlinuz-virt"), ("initramfs.cpio.gz", esp_mp / "boot" / "initramfs.cpio.gz"), ("BOOTX64.EFI", esp_mp / "EFI" / "BOOT" / "BOOTX64.EFI")):
            sums.append(f"{sha256_file(p)}  {name}")
        (esp_mp / "SHA256SUMS").write_text("\n".join(sums) + "\n")
        run(["sync"])
    finally:
        run(["umount", str(root_mp)], check=False)
        run(["umount", str(esp_mp)], check=False)
        run(["umount", str(src_mp)], check=False)
    print("HOLOIO_USERLAND_INSTALL_OK " + json.dumps({k: result[k] for k in ("disk", "esp", "root", "bootloader", "source")}, sort_keys=True), flush=True)
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as e:
        print("HOLOIO_USERLAND_INSTALL_ERROR " + json.dumps({"error": f"{type(e).__name__}: {e}"}), flush=True)
        raise SystemExit(1)
