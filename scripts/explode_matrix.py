#!/usr/bin/env python3
"""Explode the HoloIO Userland ISO matrix: bases (models x quants) x architectures.

Every JSON file in bases/ is a pinned abliterated base.  bases/large/ holds
bases too large for a standard GitHub-hosted runner (35B class, 23-44 GiB
GGUFs) and is only included when --tiers large|all is requested.

Output:
  --format actions  -> prints "matrix=<json>" for $GITHUB_OUTPUT
  --format json     -> full matrix JSON
  --format summary  -> human-readable N x M table
"""
from __future__ import annotations

import argparse
import glob
import json
import pathlib
import sys

ARCHS = [
    {"runner": "ubuntu-24.04", "iso_arch": "amd64", "platform": "linux/amd64"},
    {"runner": "ubuntu-24.04-arm", "iso_arch": "arm64", "platform": "linux/arm64"},
]

LARGE_ARCHS = [
    {"runner": ["self-hosted", "linux", "x64", "large-disk"], "iso_arch": "amd64", "platform": "linux/amd64"},
    {"runner": ["self-hosted", "linux", "arm64", "large-disk"], "iso_arch": "arm64", "platform": "linux/arm64"},
]

STANDARD_MAX_BYTES = 12 * 1024**3
REQUIRED = (
    "base_id", "base_name", "model_url", "model_sha256", "model_size",
    "quant", "source_repo", "source_revision", "license",
)


def load_bases(tiers: str):
    paths = sorted(glob.glob("bases/*.json"))
    if tiers in ("large", "all"):
        paths += sorted(glob.glob("bases/large/*.json"))
    bases = []
    seen = set()
    for path in paths:
        d = json.load(open(path))
        assert d.get("abliterated") is True, f"{path}: abliterated-only gate failed"
        for k in REQUIRED:
            assert k in d, f"{path}: missing {k}"
        assert d["base_id"] not in seen, f"duplicate base_id {d['base_id']}"
        seen.add(d["base_id"])
        d.setdefault("abliterated_by", "HoloIO")
        d.setdefault("upstream_base", "Qwen/Qwen3.5-0.8B")
        tier = d.get("ci_tier", "standard")
        large = int(d["model_size"]) > STANDARD_MAX_BYTES
        if tier == "standard" and large:
            d["ci_tier"] = tier = "large"
        if tier == "large" and tiers == "standard":
            continue
        d["_tier"] = tier
        d["_path"] = path
        bases.append(d)
    return bases


def explode(bases):
    jobs = []
    for b in bases:
        archs = LARGE_ARCHS if b["_tier"] == "large" else ARCHS
        for a in archs:
            j = {k: v for k, v in b.items() if not k.startswith("_")}
            j.update(a)
            j["tier"] = b["_tier"]
            j["artifact"] = f"userland-{b['base_id']}-{a['iso_arch']}"
            j["iso_name"] = f"holoio-userland-{b['base_id']}-{a['iso_arch']}.iso"
            jobs.append(j)
    return jobs


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--tiers", choices=("standard", "large", "all"), default="standard")
    ap.add_argument("--format", choices=("actions", "json", "summary"), default="summary")
    ap.add_argument("--bases", default="", help="optional comma/space separated base_ids to build")
    ap.add_argument("--out", default="")
    args = ap.parse_args()

    bases = load_bases(args.tiers)
    if args.bases.strip():
        wanted = set(args.bases.replace(",", " ").split())
        missing = wanted - {b["base_id"] for b in bases}
        assert not missing, f"unknown base_ids: {sorted(missing)}"
        bases = [b for b in bases if b["base_id"] in wanted]
    jobs = explode(bases)
    if args.format == "actions":
        out = "matrix=" + json.dumps(jobs, separators=(",", ":"))
    elif args.format == "json":
        out = json.dumps({"tiers": args.tiers, "bases": len(bases), "archs": len(ARCHS), "jobs": jobs}, indent=2)
    else:
        lines = [f"tiers={args.tiers} bases={len(bases)} jobs={len(jobs)}"]
        for j in jobs:
            lines.append(
                f"  {j['iso_name']:<72} {j['quant']:<8} {j['tier']:<8} {str(j['runner']):<40} "
                f"model={int(j['model_size']) / 1024**3:.2f}GiB"
            )
        out = "\n".join(lines)
    if args.out:
        pathlib.Path(args.out).write_text(out + "\n")
    else:
        print(out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
