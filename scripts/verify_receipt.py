#!/usr/bin/env python3
"""Verify HoloIO Userland hr1 receipts and holo/cairn/1 boot cairns offline."""
from __future__ import annotations

import argparse
import base64
import hashlib
import json
import pathlib
import sys

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey


def b64d(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def canonical(obj) -> bytes:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def sha256_hex(data: bytes | str) -> str:
    if isinstance(data, str):
        data = data.encode("utf-8")
    return hashlib.sha256(data).hexdigest()


def verify_hr1(receipt: str, expected_pub: str | None = None, output: str | None = None) -> dict:
    out = {"ok": False}
    if not receipt or not receipt.startswith("hr1."):
        out["error"] = "not hr1"
        return out
    try:
        _, kid, pb64, sb64 = receipt.split(".", 3)
        payload = json.loads(b64d(pb64))
        sig = b64d(sb64)
        pubhex = payload.get("key")
        if expected_pub and pubhex != expected_pub:
            out["error"] = "pubkey mismatch"
            return out
        pub = Ed25519PublicKey.from_public_bytes(bytes.fromhex(pubhex))
        pub.verify(sig, f"hr1.{kid}.{pb64}".encode("ascii"))
        out.update({"ok": True, "kid": kid, "payload": payload, "sig_len": len(sig)})
        if output is not None:
            want = sha256_hex(output.encode("utf-8"))
            out["body_ok"] = payload.get("body") == want
            out["output_sha"] = want
            out["ok"] = bool(out["ok"] and out["body_ok"])
        return out
    except Exception as e:
        out["error"] = f"{type(e).__name__}: {e}"
        return out


def verify_cairn(cairn: dict) -> dict:
    try:
        if cairn.get("schema") != "holo/cairn/1":
            return {"ok": False, "error": "bad schema"}
        if cairn.get("kind") not in ("claim", "result", "verify", "handoff", "retract"):
            return {"ok": False, "error": "bad kind"}
        body = {k: v for k, v in cairn.items() if k != "sig"}
        if len(canonical(cairn)) > 2000:
            return {"ok": False, "error": "too large"}
        pub = Ed25519PublicKey.from_public_bytes(bytes.fromhex(cairn["key"]))
        pub.verify(bytes.fromhex(cairn["sig"]), canonical(body))
        return {"ok": True, "kind": cairn.get("kind"), "task": cairn.get("task"), "key": cairn.get("key")}
    except Exception as e:
        return {"ok": False, "error": f"{type(e).__name__}: {e}"}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--receipt")
    ap.add_argument("--output")
    ap.add_argument("--pubkey")
    ap.add_argument("--cairn-file")
    ap.add_argument("--log")
    a = ap.parse_args()
    if a.log:
        res = {"banners": [], "turns": [], "all_ok": True}
        for line in pathlib.Path(a.log).read_text(errors="replace").splitlines():
            if line.startswith("HOLOIO_USERLAND_BANNER "):
                res["banners"].append(json.loads(line.split(" ", 1)[1]))
            elif line.startswith("HOLOIO_USERLAND_TURN "):
                t = json.loads(line.split(" ", 1)[1])
                v = verify_hr1(t.get("receipt", ""), output=t.get("output"))
                t["receipt_valid"] = bool(v.get("ok"))
                t["receipt_check"] = v
                res["turns"].append(t)
        res["all_ok"] = bool(res["banners"] and res["turns"] and all(x["receipt_valid"] for x in res["turns"]))
        print(json.dumps(res, indent=2))
        return 0 if res["all_ok"] else 1
    if a.cairn_file:
        cairn = json.loads(pathlib.Path(a.cairn_file).read_text())
        r = verify_cairn(cairn)
        print(json.dumps(r, indent=2))
        return 0 if r["ok"] else 1
    if a.receipt:
        r = verify_hr1(a.receipt, expected_pub=a.pubkey, output=a.output)
        print(json.dumps(r, indent=2))
        return 0 if r.get("ok") else 1
    ap.print_help()
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
