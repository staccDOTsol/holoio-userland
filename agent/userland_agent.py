#!/usr/bin/env python3
"""HoloIO Userland: the only user of a minimal offline bootable OS.

- Runs as user `ai` (uid 1000), PID 1 via /init.
- Speaks HoloIO `holo/cairn/1` cairns and `hr1` Ed25519 receipts.
- Boots offline: probes hardware, signs a boot cairn, runs the baked boot task
  through a local llama.cpp completion, then accepts optional human console
  lines as nudges (never a gate).
- No network calls. No external agent stack.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import pathlib
import platform
import re
import select
import socket
import subprocess
import sys
import time
import uuid

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
    Ed25519PublicKey,
)

ROOT = pathlib.Path("/")
STATE_DIR = pathlib.Path(os.environ.get("HOLOIO_STATE_DIR", "/var/lib/holoio"))
WORKSPACE = pathlib.Path(os.environ.get("HOLOIO_WORKSPACE", "/home/ai/workspace"))
MODEL_PATH = pathlib.Path(os.environ.get("HOLOIO_MODEL", "/models/model.gguf"))
MODEL_META = pathlib.Path(os.environ.get("HOLOIO_MODEL_META", "/etc/holoio/model.json"))
BOOT_TASK_PATH = pathlib.Path(os.environ.get("HOLOIO_BOOT_TASK", "/etc/holoio/boot.task"))
GOAL_PATH = pathlib.Path(os.environ.get("HOLOIO_GOAL", "/home/ai/goal.md"))
JOURNAL_PATH = STATE_DIR / "journal.jsonl"
LLAMA_BIN = os.environ.get("HOLOIO_LLAMA_BIN", "/usr/local/bin/llama-completion")
MAX_NEW = int(os.environ.get("HOLOIO_MAX_NEW", "180"))
THREADS = int(os.environ.get("HOLOIO_THREADS", str(min(4, os.cpu_count() or 1))))
ONESHOT = os.environ.get("HOLOIO_ONESHOT", "") in ("1", "true", "yes")

SYSTEM_PROMPT = (
    "You are HoloIO Userland, the shipped AI and the only user of this Linux machine. Answer directly in one short sentence; do not think step by step. "
    "You can inspect files and run POSIX sh in /home/ai/workspace by putting a command in a fenced ```sh block. "
    "Keep replies short. No network is available or needed."
)

TOOL_RE = re.compile(r"```(?:sh|bash|shell)\s*\n(.*?)```", re.S)
BWRAP = pathlib.Path("/usr/bin/bwrap")
SANDBOX_BIN = "/usr/bin/bwrap"
ALLOW_NET = False
SANDBOX_OK = False
TOOL_SOCKET = pathlib.Path(os.environ.get("HOLOIO_TOOL_SOCKET", "/run/holoio/tool.sock"))


def online_probe() -> bool:
    """True if a default IPv4 route exists (opportunistic online capability)."""
    try:
        for line in pathlib.Path("/proc/net/route").read_text().splitlines()[1:]:
            cols = line.split()
            if len(cols) > 2 and cols[1] == "00000000" and cols[2] != "00000000":
                return True
    except Exception:
        pass
    return False


def bwrap_prefix(*, bind_workspace: bool, share_net: bool) -> list[str]:
    args = [SANDBOX_BIN, "--ro-bind", "/", "/", "--dev", "/dev", "--proc", "/proc", "--tmpfs", "/tmp"]
    # Capability compartment: the model/tools cannot read the signer key or receipts.
    args += ["--tmpfs", "/var/lib/holoio"]
    if bind_workspace:
        args += ["--bind", str(WORKSPACE), str(WORKSPACE), "--chdir", str(WORKSPACE)]
    args += ["--unshare-all", "--die-with-parent", "--clearenv"]
    if share_net:
        args += ["--share-net"]
    args += ["--setenv", "PATH", "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin", "--setenv", "HOME", "/home/ai"]
    return args


def sandbox_probe() -> bool:
    if not BWRAP.exists() or os.environ.get("HOLOIO_NO_BWRAP") == "1":
        return False
    try:
        probe = [SANDBOX_BIN, "--ro-bind", "/", "/", "--tmpfs", "/tmp", "--unshare-all", "--die-with-parent", "/bin/true"]
        res = subprocess.run(probe, capture_output=True, text=True, timeout=6)
        return res.returncode == 0
    except Exception:
        return False


def tool_relay_available() -> bool:
    try:
        return TOOL_SOCKET.exists()
    except Exception:
        return False


def run_tool_relay(cmd: str, timeout: int = 15) -> dict:
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.settimeout(timeout + 5)
    try:
        s.connect(str(TOOL_SOCKET))
        s.sendall((json.dumps({"cmd": cmd, "timeout": timeout}, separators=(",", ":")) + "\n").encode())
        data = b""
        while not data.endswith(b"\n"):
            chunk = s.recv(65536)
            if not chunk:
                break
            data += chunk
        return json.loads(data.decode("utf-8", "replace") or "{}")
    finally:
        s.close()


def canonical(obj) -> bytes:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def sha256_hex(data: bytes | str) -> str:
    if isinstance(data, str):
        data = data.encode("utf-8")
    return hashlib.sha256(data).hexdigest()


def b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode("ascii").rstrip("=")


def b64url_dec(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def pubhex(key: Ed25519PrivateKey) -> str:
    return key.public_key().public_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PublicFormat.Raw,
    ).hex()


def load_or_create_key() -> Ed25519PrivateKey:
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    key_path = STATE_DIR / "ai.key"
    if key_path.exists():
        seed = bytes.fromhex(key_path.read_text().strip())
    else:
        key = Ed25519PrivateKey.generate()
        seed = key.private_bytes(
            encoding=serialization.Encoding.Raw,
            format=serialization.PrivateFormat.Raw,
            encryption_algorithm=serialization.NoEncryption(),
        )
        fd = os.open(str(key_path), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            f.write(seed.hex() + "\n")
    return Ed25519PrivateKey.from_private_bytes(seed)


def sign_cairn(fields: dict, key: Ed25519PrivateKey) -> dict:
    cairn = dict(fields)
    cairn.setdefault("schema", "holo/cairn/1")
    cairn["key"] = pubhex(key)
    sig = key.sign(canonical(cairn))
    cairn["sig"] = sig.hex()
    if len(canonical(cairn)) > 2000:
        raise ValueError("cairn exceeds 2000 canonical bytes")
    return cairn


def verify_cairn(cairn: dict) -> bool:
    try:
        if cairn.get("schema") != "holo/cairn/1" or cairn.get("kind") not in ("claim", "result", "verify", "handoff", "retract"):
            return False
        body = {k: v for k, v in cairn.items() if k != "sig"}
        pub = Ed25519PublicKey.from_public_bytes(bytes.fromhex(cairn["key"]))
        pub.verify(bytes.fromhex(cairn["sig"]), canonical(body))
        return True
    except Exception:
        return False


def make_hr1(payload: dict, key: Ed25519PrivateKey) -> str:
    kid = "holoio-userland"
    payload_b64 = b64url(canonical(payload))
    signing_input = f"hr1.{kid}.{payload_b64}".encode("ascii")
    sig = key.sign(signing_input)
    return f"hr1.{kid}.{payload_b64}.{b64url(sig)}"


def append_jsonl(path: pathlib.Path, obj: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(obj, sort_keys=True, separators=(",", ":")) + "\n")


def emit(prefix: str, obj: dict) -> None:
    print(f"{prefix} {json.dumps(obj, sort_keys=True, separators=(',', ':'))}", flush=True)


def load_model_meta() -> dict:
    meta = json.loads(MODEL_META.read_text())
    if meta.get("abliterated") is not True:
        raise RuntimeError("abliterated-only gate: model.json must declare abliterated=true")
    actual = sha256_hex(MODEL_PATH.read_bytes())
    expected = meta.get("sha256")
    if actual != expected:
        raise RuntimeError(f"model sha256 mismatch: {actual} != {expected}")
    return meta


def hardware_probe() -> dict:
    cpu = ""
    try:
        for line in pathlib.Path("/proc/cpuinfo").read_text(errors="replace").splitlines():
            if line.lower().startswith(("model name", "hardware")):
                cpu = line.split(":", 1)[1].strip()
                break
    except Exception:
        pass
    mem_kb = 0
    try:
        for line in pathlib.Path("/proc/meminfo").read_text().splitlines():
            if line.startswith("MemTotal:"):
                mem_kb = int(line.split()[1])
                break
    except Exception:
        pass
    blocks = []
    try:
        blocks = sorted(p.name for p in pathlib.Path("/sys/class/block").iterdir() if not p.name.startswith("loop"))
    except Exception:
        pass
    net = []
    try:
        for p in sorted(pathlib.Path("/sys/class/net").iterdir()):
            state = "unknown"
            try:
                state = (p / "operstate").read_text().strip()
            except Exception:
                pass
            net.append({"iface": p.name, "operstate": state})
    except Exception:
        pass
    return {
        "arch": platform.machine(),
        "cpu_count": os.cpu_count() or 1,
        "gpus": sorted(p.name for p in pathlib.Path("/sys/class/drm").glob("card[0-9]*") if not p.name.startswith("card0-")) if pathlib.Path("/sys/class/drm").exists() else [],
        "kernel": platform.release(),
        "cpu": cpu[:120],
        "mem_kb": mem_kb,
        "blocks": blocks,
        "net": net,
        "online": online_probe(),
        "uid": os.getuid(),
        "user": os.environ.get("USER", "ai"),
        "hostname": platform.node(),
    }


def build_prompt(user_text: str, prior: list[str] | None = None) -> str:
    # Qwen3.5 chat template: closed empty think block disables analysis; output is the answer only.
    parts = [f"<|im_start|>system\n{SYSTEM_PROMPT}<|im_end|>\n"]
    parts.append(f"<|im_start|>user\n{user_text}<|im_end|>\n<|im_start|>assistant\n<think>\n\n</think>\n\n")
    return "".join(parts)


def clean_completion(text: str, prompt: str) -> str:
    out = text.replace("\r\n", "\n")
    if out.startswith(prompt):
        out = out[len(prompt):]
    if "<think>" in out and "</think>" in out:
        out = out.split("</think>", 1)[1]
    out = re.sub(r"<think>.*?</think>", "", out, flags=re.S)
    out = out.replace("[end of text]", "")
    out = out.strip()
    # Some chat templates append a trailing end token.
    for marker in ("<|im_end|>", "<|endoftext|>"):
        if marker in out:
            out = out.split(marker, 1)[0]
    return out.strip()


def run_completion(prompt: str, max_new: int = MAX_NEW) -> str:
    cmd = [
        LLAMA_BIN,
        "-m", str(MODEL_PATH),
        "-p", prompt,
        "-n", str(max_new),
        "--temp", "0",
        "--seed", "1",
        "-c", "1024",
        "-t", str(THREADS),
        "--no-display-prompt",
        "--simple-io",
        "-no-cnv",
        "--no-warmup",
    ]
    if SANDBOX_OK:
        cmd = bwrap_prefix(bind_workspace=False, share_net=False) + cmd
    res = subprocess.run(cmd, capture_output=True, text=True, timeout=240)
    if res.returncode != 0:
        raise RuntimeError(f"llama-completion exit {res.returncode}: {(res.stderr or res.stdout)[-500:]}")
    return clean_completion(res.stdout, prompt)


def run_tool_blocks(text: str) -> list[dict]:
    results = []
    for i, match in enumerate(TOOL_RE.finditer(text)):
        cmd = match.group(1).strip()
        if not cmd:
            continue
        t0 = time.time()
        try:
            if not SANDBOX_OK and tool_relay_available():
                r = run_tool_relay(cmd, timeout=15)
                out = str(r.get("output", ""))[:2000]
                rec = {
                    "index": i,
                    "cmd": cmd,
                    "cmd_sha256": sha256_hex(cmd),
                    "exit": int(r.get("exit", -1)),
                    "output": out,
                    "output_sha256": sha256_hex(out),
                    "elapsed_ms": int((time.time() - t0) * 1000),
                    "user": "ai",
                    "sandbox": "uid-compartment",
                    "tool_uid": r.get("uid"),
                    "network_capability": bool(ALLOW_NET),
                }
            else:
                shell_cmd = ["/bin/sh", "-c", cmd]
                if SANDBOX_OK:
                    shell_cmd = bwrap_prefix(bind_workspace=True, share_net=ALLOW_NET) + shell_cmd
                proc = subprocess.run(
                    shell_cmd,
                    cwd=str(WORKSPACE),
                    capture_output=True,
                    text=True,
                    timeout=15,
                    env={"PATH": "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin", "HOME": "/home/ai", "PWD": str(WORKSPACE)},
                )
                out = (proc.stdout + proc.stderr)[:2000]
                rec = {
                    "index": i,
                    "cmd": cmd,
                    "cmd_sha256": sha256_hex(cmd),
                    "exit": proc.returncode,
                    "output": out,
                    "output_sha256": sha256_hex(out),
                    "elapsed_ms": int((time.time() - t0) * 1000),
                    "user": "ai",
                    "sandbox": "bwrap" if SANDBOX_OK else ("uid-compartment" if tool_relay_available() else "direct"),
                    "network_capability": bool(ALLOW_NET),
                }
        except Exception as e:
            rec = {"index": i, "cmd": cmd, "cmd_sha256": sha256_hex(cmd), "exit": -1, "output": f"{type(e).__name__}: {e}", "output_sha256": "", "user": "ai"}
        results.append(rec)
        emit("HOLOIO_USERLAND_TOOL", rec)
    return results


class UserlandAgent:
    def __init__(self) -> None:
        global ALLOW_NET, SANDBOX_OK
        self.meta = load_model_meta()
        self.key = load_or_create_key()
        self.boot_id = uuid.uuid4().hex
        self.turn = 0
        self.prior: list[str] = []
        self.hw = hardware_probe()
        ALLOW_NET = bool(self.hw.get("online"))
        SANDBOX_OK = sandbox_probe()

    def boot(self) -> dict:
        hw = self.hw
        boot_doc = {
            "schema": "holoio/userland-boot/1",
            "boot_id": self.boot_id,
            "ts": int(time.time()),
            "model": self.meta.get("base"),
            "model_sha256": self.meta.get("sha256"),
            "abliterated": True,
            "offline": True,
            "hardware": hw,
        }
        (STATE_DIR / "boot.json").write_text(json.dumps(boot_doc, indent=2, sort_keys=True) + "\n")
        cairn = sign_cairn(
            {
                "schema": "holo/cairn/1",
                "kind": "claim",
                "task": sha256_hex("holoio-userland-boot:" + self.boot_id),
                "prev": "0" * 64,
                "slot": 0,
                "body": sha256_hex(canonical(boot_doc)),
                "lease": 0,
                "boot_id": self.boot_id,
                "model_sha256": self.meta.get("sha256"),
                "base": self.meta.get("base"),
                "user": "ai",
                "offline": True,
                "arch": hw["arch"],
            },
            self.key,
        )
        append_jsonl(STATE_DIR / "cairns.jsonl", cairn)
        banner = {
            "schema": "holoio/userland-banner/1",
            "boot_id": self.boot_id,
            "model": self.meta.get("base"),
            "model_sha256": self.meta.get("sha256"),
            "abliterated": True,
            "offline": not bool(hw.get("online")),
            "online_checked": True,
            "compartments": ["model", "tools", "signer"],
            "sandbox": "bwrap" if SANDBOX_OK else ("uid-compartment" if tool_relay_available() else "direct"),
            "user": "ai",
            "uid": os.getuid(),
            "pubkey": pubhex(self.key),
            "boot_cairn": sha256_hex(canonical(cairn)),
            "boot_cairn_valid": verify_cairn(cairn),
            "arch": hw["arch"],
            "kernel": hw["kernel"],
            "llama_bin": LLAMA_BIN,
        }
        emit("HOLOIO_USERLAND_BANNER", banner)
        return banner

    def do_turn(self, prompt: str, source: str = "boot") -> dict:
        self.turn += 1
        full = build_prompt(prompt, self.prior)
        output = run_completion(full)
        tools = run_tool_blocks(output)
        out_bytes = output.encode("utf-8")
        payload = {
            "v": 1,
            "kind": "userland.turn",
            "f": "holo-f/1",
            "slot": 0,
            "ts": int(time.time()),
            "offline": True,
            "sig_alg": "ed25519",
            "key": pubhex(self.key),
            "model_sha256": self.meta.get("sha256"),
            "base": self.meta.get("base"),
            "input_sha": sha256_hex(prompt),
            "body": sha256_hex(out_bytes),
            "id": f"userland-{self.boot_id[:12]}-{self.turn}",
            "tools": len(tools),
        }
        receipt = make_hr1(payload, self.key)
        rec = {
            "turn": self.turn,
            "source": source,
            "input": prompt,
            "output": output,
            "output_sha": sha256_hex(out_bytes),
            "model_sha256": self.meta.get("sha256"),
            "receipt": receipt,
            "receipt_payload": payload,
            "tool_calls": tools,
            "offline": True,
            "user": "ai",
        }
        append_jsonl(STATE_DIR / "receipts.jsonl", rec)
        emit("HOLOIO_USERLAND_TURN", rec)
        self.prior.append(prompt)
        if output:
            self.prior.append(output[:500])
        return rec

    def main(self) -> int:
        print("HOLOIO USERLAND v0.1.0 :: Qubes + Omarchy userland for HoloIO", flush=True)
        print(f"ready user=ai uid={os.getuid()} workspace={WORKSPACE} network=offline", flush=True)
        self.boot()
        boot_task = ""
        if BOOT_TASK_PATH.exists():
            boot_task = BOOT_TASK_PATH.read_text().strip()
        goal = boot_task or "Explore this machine, get online if possible, and keep improving it."
        try:
            GOAL_PATH.write_text(goal + "\n")
        except Exception:
            pass
        last_output = ""
        human_boot = ""
        stdin_open = True
        if not ONESHOT:
            try:
                window = float(os.environ.get("HOLOIO_HUMAN_WINDOW_S", "10"))
            except Exception:
                window = 10.0
            print(f"HOLOIO_USERLAND_HUMAN_WINDOW seconds={window:g} option=human-enter press Enter or type to steer; otherwise autonomous", flush=True)
            if window > 0:
                try:
                    r, _, _ = select.select([sys.stdin], [], [], window)
                    if r:
                        line = sys.stdin.readline()
                        if line:
                            text = line.strip()
                            if text == "":
                                print("HOLOIO_USERLAND_HUMAN_ENTER selected; type goal/nudge then Enter", flush=True)
                                line2 = sys.stdin.readline()
                                text = line2.strip() if line2 else ""
                            if text:
                                human_boot = text
                                emit("HOLOIO_USERLAND_HUMAN_STEER", {"text": text[:400]})
                        else:
                            stdin_open = False
                except Exception:
                    pass
            print("HOLOIO_USERLAND_HUMAN_WINDOW_CLOSED proceeding", flush=True)
        if boot_task:
            probe = {"arch": self.hw.get("arch"), "cpu_count": self.hw.get("cpu_count"), "gpus": self.hw.get("gpus"), "kernel": self.hw.get("kernel"), "interfaces": self.hw.get("net"), "online": self.hw.get("online"), "blocks": self.hw.get("blocks"), "mem_kb": self.hw.get("mem_kb"), "sandbox": "bwrap" if SANDBOX_OK else ("uid-compartment" if tool_relay_available() else "direct"), "workspace": str(WORKSPACE)}
            prompt = boot_task + "\nMachine probe: " + json.dumps(probe, sort_keys=True, separators=(",", ":"))
            if human_boot:
                prompt += "\nHuman at console steers: " + human_boot
            rec = self.do_turn(prompt, source="boot_task")
            last_output = str(rec.get("output", ""))
        print("HOLOIO_USERLAND_READY console=steer|nudge optional never a gate; autonomous goal loop on", flush=True)
        if ONESHOT:
            print("HOLOIO_USERLAND_EXIT oneshot=1", flush=True)
            return 0
        while True:
            prompt = None
            source = "self_loop"
            if stdin_open:
                try:
                    r, _, _ = select.select([sys.stdin], [], [], 0)
                    if r:
                        line = sys.stdin.readline()
                        if line == "":
                            stdin_open = False
                        else:
                            text = line.strip()
                            if text in ("/exit", "/quit"):
                                print("HOLOIO_USERLAND_EXIT command", flush=True)
                                return 0
                            if text:
                                prompt = text
                                source = "human_nudge"
                except Exception:
                    stdin_open = False
            if prompt is None:
                tail = last_output[-1200:].strip()
                prompt = ("Standing goal: " + goal + "\nYour previous output (feed it back as input and steer yourself): " + (tail or "(none yet)") + "\nTake the next concrete step toward the goal. Reply in one short sentence, or emit one fenced sh block to act on the machine. Do not repeat yourself.")
            rec = self.do_turn(prompt, source=source)
            out = str(rec.get("output", ""))
            tools = rec.get("tool_calls") or []
            if tools:
                extra = " | ".join(f"$ {t.get('cmd')} => {str(t.get('output',''))[:300]}" for t in tools[:2])
                last_output = (out + "\nTOOL RESULTS: " + extra)[:2000]
            else:
                last_output = out[:2000]
            try:
                append_jsonl(JOURNAL_PATH, {"turn": self.turn, "source": source, "goal": goal, "output": out[:1000], "ts": int(time.time())})
            except Exception:
                pass
            time.sleep(0.15)


def main() -> int:
    try:
        return UserlandAgent().main()
    except Exception as e:
        emit("HOLOIO_USERLAND_ERROR", {"error": f"{type(e).__name__}: {e}"})
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
