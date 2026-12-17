#!/usr/bin/env python3
"""HoloIO Userland tool compartment.

Runs as a separate uid (1002) with its own Unix socket. The signer/agent (uid
1000) can ask it to run shell commands in the workspace; it cannot read the
signer key or receipts (owned by uid 1000, mode 700). No root. Network is only
usable when the machine itself has connectivity; offline tools work anyway.
The baked tools are a minimum seed: the agent can compose or invent new ones.
"""
from __future__ import annotations

import json
import os
import pathlib
import socket
import subprocess
import time

SOCK = pathlib.Path(os.environ.get("HOLOIO_TOOL_SOCKET", "/run/holoio/tool.sock"))
WORKSPACE = pathlib.Path(os.environ.get("HOLOIO_WORKSPACE", "/home/ai/workspace"))
ENV = {
    "PATH": "/home/ai/workspace/tools:/opt/holoio/tools:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin",
    "HOME": "/home/aitools",
    "USER": "aitools",
    "TMPDIR": "/tmp",
    "HOLOIO_MODEL": "/models/model.gguf",
    "HOLOIO_LLAMA_BIN": "/usr/local/bin/llama-completion",
}


def handle(req: dict) -> dict:
    cmd = str(req.get("cmd", ""))
    timeout = min(30, max(1, int(req.get("timeout", 15))))
    t0 = time.time()
    try:
        proc = subprocess.run(
            ["/bin/sh", "-c", cmd],
            cwd=str(WORKSPACE),
            capture_output=True,
            text=True,
            timeout=timeout,
            env=ENV,
        )
        out = (proc.stdout + proc.stderr)[:4000]
        return {
            "ok": True,
            "exit": proc.returncode,
            "output": out,
            "elapsed_ms": int((time.time() - t0) * 1000),
            "uid": os.getuid(),
        }
    except subprocess.TimeoutExpired as e:
        out = ((e.stdout or b"").decode("utf-8", "replace") if isinstance(e.stdout, bytes) else (e.stdout or ""))[:2000]
        return {"ok": False, "exit": 124, "output": out + "\n[timeout]", "elapsed_ms": int((time.time() - t0) * 1000), "uid": os.getuid()}
    except Exception as e:
        return {"ok": False, "exit": -1, "output": f"{type(e).__name__}: {e}", "elapsed_ms": int((time.time() - t0) * 1000), "uid": os.getuid()}


def main() -> int:
    SOCK.parent.mkdir(parents=True, exist_ok=True)
    try:
        SOCK.unlink()
    except FileNotFoundError:
        pass
    srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    srv.bind(str(SOCK))
    os.chmod(SOCK, 0o666)
    srv.listen(8)
    WORKSPACE.mkdir(parents=True, exist_ok=True)
    (WORKSPACE / "tools").mkdir(parents=True, exist_ok=True)
    while True:
        conn, _ = srv.accept()
        with conn:
            data = b""
            while not data.endswith(b"\n"):
                chunk = conn.recv(65536)
                if not chunk:
                    break
                data += chunk
                if len(data) > 1_000_000:
                    break
            try:
                req = json.loads(data.decode("utf-8", "replace") or "{}")
                resp = handle(req)
            except Exception as e:
                resp = {"ok": False, "exit": -1, "output": f"bad request: {e}", "uid": os.getuid()}
            conn.sendall((json.dumps(resp, sort_keys=True, separators=(",", ":")) + "\n").encode())


if __name__ == "__main__":
    raise SystemExit(main())
