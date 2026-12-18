#!/usr/bin/env python3
"""Stage HoloIO Userland build artifacts into uniquely-named release assets.

GitHub release assets are capped at 2 GiB per file, so any artifact larger than
--limit-bytes (default 1.9 GB) is split into .part-NNN files.  A .sha256 file
for the unsplit original is written next to the parts.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import pathlib
import shutil
import sys

LIMIT = 1_900_000_000


def sha256_file(path: pathlib.Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(8 * 1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def stage_file(src: pathlib.Path, dst: pathlib.Path, limit: int):
    if not src.is_file():
        return None
    size = src.stat().st_size
    if size <= limit:
        shutil.copyfile(src, dst)
        return {"name": dst.name, "size": size, "sha256": sha256_file(dst)}
    digest = sha256_file(src)
    parts = []
    with open(src, "rb") as f:
        idx = 0
        while True:
            chunk = f.read(limit)
            if not chunk:
                break
            part = dst.with_name(f"{dst.name}.part-{idx:03d}")
            part.write_bytes(chunk)
            parts.append({"name": part.name, "size": len(chunk)})
            idx += 1
    check = dst.with_name(dst.name + ".sha256")
    check.write_text(f"{digest}  {dst.name}\n")
    parts.append({"name": check.name, "size": check.stat().st_size})
    return {"name": dst.name, "size": size, "sha256": digest, "parts": parts}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="dist")
    ap.add_argument("--stage", default="release")
    ap.add_argument("--base-id", required=True)
    ap.add_argument("--arch", required=True)
    ap.add_argument("--iso-name", required=True)
    ap.add_argument("--limit-bytes", type=int, default=LIMIT)
    ap.add_argument("--report", default="")
    args = ap.parse_args()

    out = pathlib.Path(args.out)
    stage = pathlib.Path(args.stage)
    stage.mkdir(parents=True, exist_ok=True)
    prefix = f"{args.arch}-{args.base_id}"
    records = []

    def add(src: pathlib.Path, dst_name: str):
        rec = stage_file(src, stage / dst_name, args.limit_bytes)
        if rec:
            records.append(rec)

    add(out / args.iso_name, args.iso_name)
    add(out / "initramfs-holoio-userland.cpio.gz", f"{prefix}-initramfs-holoio-userland.cpio.gz")
    add(out / "vmlinuz-virt", f"{prefix}-vmlinuz-virt")
    add(out / "model.json", f"{prefix}-model.json")
    add(out / "SHA256SUMS", f"{prefix}-SHA256SUMS")
    add(out / "e2e_container.json", f"{prefix}-e2e_container.json")
    add(out / "e2e_container_serial.log", f"{prefix}-e2e_container_serial.log")
    add(out / "receipt_verify.json", f"{prefix}-receipt_verify.json")
    rootfs = out / "rootfs.tar.gz"
    if rootfs.is_file() and rootfs.stat().st_size <= 2_000_000_000:
        add(rootfs, f"{prefix}-rootfs.tar.gz")
    if args.report:
        pathlib.Path(args.report).write_text(json.dumps(records, indent=2) + "\n")
    for r in records:
        if "parts" in r:
            print(f"SPLIT {r['name']} ({r['size']} bytes) -> {len(r['parts'])} parts sha256={r['sha256']}")
        else:
            print(f"STAGE {r['name']} ({r['size']} bytes)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
