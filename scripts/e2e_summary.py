#!/usr/bin/env python3
"""Build verifiable E2E summary JSON from a HoloIO Userland serial/container log."""
from __future__ import annotations

import argparse
import hashlib
import json
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from verify_receipt import verify_hr1  # noqa: E402


def sha256_hex(data: bytes | str) -> str:
    if isinstance(data, str):
        data = data.encode("utf-8")
    return hashlib.sha256(data).hexdigest()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--log", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--model-sha", default="98329d119591b3932b8f7095e28be423690fd2c5e3c7a225d6a208747fc0e99b")
    ap.add_argument("--mode", default="container")
    ap.add_argument("--serial-log", default="")
    a = ap.parse_args()
    text = pathlib.Path(a.log).read_text(errors="replace")
    lines = text.splitlines()
    banners = [json.loads(x.split(" ", 1)[1]) for x in lines if x.startswith("HOLOIO_USERLAND_BANNER ")]
    turns = [json.loads(x.split(" ", 1)[1]) for x in lines if x.startswith("HOLOIO_USERLAND_TURN ")]
    ready = any(x.startswith("HOLOIO_USERLAND_READY") for x in lines)
    errors = [x for x in lines if x.startswith("HOLOIO_USERLAND_ERROR ")]
    banner = banners[0] if banners else {}
    checks = {
        "banner_present": bool(banners),
        "banner_offline_true": banner.get("offline") is True,
        "banner_abliterated_true": banner.get("abliterated") is True,
        "banner_user_ai_uid_ok": banner.get("user") == "ai" and banner.get("uid") in (0, 1000),
        "banner_model_sha_matches": banner.get("model_sha256") == a.model_sha,
        "banner_compartments": banner.get("compartments") == ["model", "tools", "signer"],
        "boot_has_compartment_sandbox": (banner.get("sandbox") in ("bwrap", "uid-compartment")) if a.mode == "boot" else True,
        "boot_cairn_valid": banner.get("boot_cairn_valid") is True and bool(banner.get("boot_cairn")),
        "turn_present": bool(turns),
        "turn_output_nonempty": bool(turns and str(turns[0].get("output", "")).strip()),
        "turn_user_ai_offline": bool(turns and turns[0].get("user") == "ai" and turns[0].get("offline") is True),
        "no_login_prompt": "login:" not in text.lower(),
        "no_errors": not errors,
        "ready_marker": ready,
    }
    turn_checks = []
    for t in turns:
        v = verify_hr1(t.get("receipt", ""), expected_pub=banner.get("pubkey"), output=t.get("output"))
        body_hash = sha256_hex(str(t.get("output", "")))
        ok = bool(v.get("ok") and t.get("output_sha") == body_hash and t.get("model_sha256") == a.model_sha)
        turn_checks.append({"turn": t.get("turn"), "ok": ok, "receipt_ok": bool(v.get("ok")), "body_sha": body_hash, "error": v.get("error")})
    checks["turn_receipts_valid"] = bool(turn_checks and all(x["ok"] for x in turn_checks))
    out = {
        "schema": "holoio/userland-e2e/1",
        "mode": a.mode,
        "checks": checks,
        "turns": turn_checks,
        "banner": banner,
        "sample_output": str(turns[0].get("output", ""))[:400] if turns else "",
        "receipt_prefix": str(turns[0].get("receipt", ""))[:120] if turns else "",
        "serial_log_present": bool(a.serial_log),
        "all_checks_true": all(checks.values()),
    }
    pathlib.Path(a.out).write_text(json.dumps(out, indent=2, sort_keys=True) + "\n")
    print(json.dumps({"mode": a.mode, "checks": checks, "all_checks_true": out["all_checks_true"], "sample_output": out["sample_output"]}, indent=2))
    return 0 if out["all_checks_true"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
