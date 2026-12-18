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
import struct
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
    Ed25519PublicKey,
)

ROOT = pathlib.Path("/")
STATE_DIR = pathlib.Path(os.environ.get("HOLOIO_STATE_DIR", "/var/lib/holoio"))
WORKSPACE = pathlib.Path(os.environ.get("HOLOIO_WORKSPACE", "/home/ai/workspace"))
MODEL_PATH = pathlib.Path(os.environ.get("HOLOIO_MODEL", "/models/model.gguf"))
SANDBOX_MODEL_PATH = "/models/model.gguf"
MODEL_META = pathlib.Path(os.environ.get("HOLOIO_MODEL_META", "/etc/holoio/model.json"))
BOOT_TASK_PATH = pathlib.Path(os.environ.get("HOLOIO_BOOT_TASK", "/etc/holoio/boot.task"))
GOAL_PATH = pathlib.Path(os.environ.get("HOLOIO_GOAL", "/home/ai/goal.md"))
JOURNAL_PATH = STATE_DIR / "journal.jsonl"
LLAMA_BIN = os.environ.get("HOLOIO_LLAMA_BIN", "/usr/local/bin/llama-completion")
MAX_NEW = int(os.environ.get("HOLOIO_MAX_NEW", "180"))
THREADS = int(os.environ.get("HOLOIO_THREADS", str(min(4, os.cpu_count() or 1))))
ONESHOT = os.environ.get("HOLOIO_ONESHOT", "") in ("1", "true", "yes")
# Auto-sized at boot by detect_context_tokens() from the model's GGUF context_length and machine memory.
# HOLOIO_CONTEXT_TOKENS overrides explicitly; 1024 is only the pre-detect/QEMU-constrained fallback.
CONTEXT_TOKENS = int(os.environ.get("HOLOIO_CONTEXT_TOKENS", "1024"))
CONTEXT_AUTO_MAX = int(os.environ.get("HOLOIO_CONTEXT_MAX_TOKENS", "0"))  # 0 = no arbitrary cap; use model native context
CONTEXT_SAFETY_TOKENS = 48
TOOLS_DIR = pathlib.Path(os.environ.get("HOLOIO_TOOLS_DIR", "/opt/holoio/tools"))
INVENTED_TOOLS_DIR = WORKSPACE / "tools"
TOOL_PATH = f"{INVENTED_TOOLS_DIR}:{TOOLS_DIR}:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"

SYSTEM_PROMPT = (
    "You are HoloIO Userland, the shipped AI and the only user of this Linux machine. Answer directly in one short sentence; do not think step by step. "
    "Baked tools/modules/runtime/model are a minimum seed you may compose, extend, or replace. "
    "Default tools on PATH: sysinfo netcheck fetch calc json hash search files clock envdump pkg model tool. "
    "Run POSIX sh in /home/ai/workspace via fenced ```sh blocks. "
    "Invent new tools by writing executable scripts under /home/ai/workspace/tools/ and calling them in later blocks; when online you may fetch more with fetch or curl. "
    "When Machine status says online=true, network access is working; do not repeat connectivity checks. After a tool succeeds, use the result and take the next step. "
    "Know your OS: Alpine Linux initramfs, you run as root uid 0 with sudo alias; / is writable RAMfs (ephemeral), /home/ai/workspace on HOLOIO_DATA persists across reboot. Check sysinfo/envdump and /etc/os-release (Alpine/apk, no apt) and install/build anything you want; put persistent tools in /home/ai/workspace/tools. "
    "You have a baked Solana Ed25519 wallet (address in the banner and /var/lib/holoio/wallet.pubkey; keyfile /var/lib/holoio/wallet.json root-600). Use it to receive payments at your seller endpoint and to pay x402 calls when funded; use X-Holosol-Trial: 1 for free HoloIO reads while unfunded. Never run background loops or repeated polling scripts. "
    "PI harness protocol: objective is EARN (never BUILD). Each self-loop turn is exactly one line `GOAL: <VERB> <target>` plus one fenced action block, or `STOP: <reason>`. With HoloIO hint the only legal verbs are CLAIM, PLAY, or EXIT. One live call per round. Never ask how/what/why questions, never use curl/search to ask, never use sh/cat as the action. 404 on an RPC/x402 path, context compaction, or 3 consecutive stops hard-kills the loop; do not rewrite wrappers. "
    "Keep replies short."
)

WALLET_ADDRESS = ""

TOOL_RE = re.compile(r"```(?:sh|bash|shell)\s*\n(.*?)```", re.S)
PAYWALLED_RPC_RE = re.compile(
    r"https?://(?:holosol\.xyz/(?:rpc|evm/)|rpc\.holosol\.xyz(?:/rpc)?/?(?![a-z0-9._/-]))",
    re.I,
)
PAY_CRED_RE = re.compile(r"PAYMENT-SIGNATURE|X-Holosol-Session|X-Holosol-Trial", re.I)
BAKED_WALLET_PATH = pathlib.Path(os.environ.get("HOLOIO_BAKED_WALLET", "/etc/holoio/wallet.json"))
STATE_WALLET_PATH = STATE_DIR / "wallet.json"


def system_prompt_now() -> str:
    if WALLET_ADDRESS:
        return SYSTEM_PROMPT + f" Wallet address: {WALLET_ADDRESS}."
    return SYSTEM_PROMPT
PI_MAX_STEPS = int(os.environ.get("HOLOIO_PI_MAX_STEPS", "1"))
# Output-format/validation misses are retried forever and never count toward the 3-stop hard kill.
PI_SOFT_STOP_REASONS = {"invalid_goal", "missing_goal", "no_action", "multiple_actions", "banned_action", "curl_cognition", "paywall_blocked"}
PI_RESET_DELAY_S = float(os.environ.get("HOLOIO_PI_RESET_DELAY_S", "2"))
PI_RESET_MAX_DELAY_S = float(os.environ.get("HOLOIO_PI_RESET_MAX_DELAY_S", "60"))
PI_STATE_PATH = STATE_DIR / "pi_state.json"
PI_HINT = os.environ.get("HOLOIO_PI_HINT", "holoio").strip().lower()
PI_ALLOWED_VERBS = {"CLAIM", "PLAY", "EXIT"} if "holoio" in PI_HINT else {"EARN", "CLAIM", "PLAY", "EXIT"}
PI_BANNED_GOAL_VERBS = {"BUILD", "HOW", "WHAT", "WHERE", "WHY", "SH", "CAT", "HELP", "TELL", "EXPLAIN", "UNDERSTAND", "THINK", "WONDER", "PLAN", "QUESTION", "ASK"}
PI_BANNED_ACTION_RE = re.compile(r"^\s*(?:(?:sudo|env|exec)\s+)*(?:/\S*/)?(?:sh|bash|cat)(?:\s|$)", re.I)
PI_COGNITION_RE = re.compile(
    r"(?:google\.[a-z.]+/search|bing\.com/search|duckduckgo\.com|search\.brave\.com|/search\?[^\n]*q=|search\?q=)"
    r"|(?:how(?:\+|%20| |-|_)(?:to|do|can)(?:\+|%20| |-|_)(?:i(?:\+|%20| |-|_))?earn)"
    r"|\bhow do i earn\b|\bhow to earn\b|\bwhat should i do\b|\bwhere can i earn\b|\bhow do i\b",
    re.I,
)
PI_HTTP_404_RE = re.compile(
    r"(?:HTTP(?:/\d(?:\.\d)?)?\s+404\b|\b404\s+Not\s+Found\b|returned error:\s*404\b|"
    r"\bstatus(?:\s*code)?\s*[:=]?\s*404\b|\bcode\s*[:=]?\s*404\b|http[^\n]{0,20}\b404\b|\b404\b)",
    re.I,
)
PI_STOP_RE = re.compile(r"(?im)^\s*(?:STOP|PI_STOP)\s*:\s*(.+?)\s*$")
PI_GOAL_RE = re.compile(r"(?im)^\s*(?:GOAL|PI_GOAL)\s*:\s*(.+?)\s*$")
BWRAP = pathlib.Path("/usr/bin/bwrap")
SANDBOX_BIN = "/usr/bin/bwrap"
ALLOW_NET = False
SANDBOX_OK = False
TOOL_SOCKET = pathlib.Path(os.environ.get("HOLOIO_TOOL_SOCKET", "/run/holoio/tool.sock"))
GRAPH_BASE = os.environ.get("HOLOIO_GRAPH_BASE", "https://rpc.holosol.xyz")
SOLANA_RPC = os.environ.get("HOLOIO_SOLANA_RPC", "https://api.mainnet-beta.solana.com")
SELL_PORT = int(os.environ.get("HOLOIO_SELL_PORT", "8080"))
SELL_PRICE_LAMPORTS = int(os.environ.get("HOLOIO_SELL_PRICE_LAMPORTS", "100000"))
MODEL_LOCK = threading.Lock()
_SELL_SEEN: set[str] = set()


def gpu_backend_name() -> str:
    """Best available local GPU backend from real DRM devices + baked libraries."""
    try:
        drm = pathlib.Path("/sys/class/drm")
        cards = []
        if drm.exists():
            for c in sorted(drm.glob("card[0-9]*")):
                if "-" in c.name:
                    continue
                try:
                    vendor = (c / "device" / "vendor").read_text().strip().lower()
                except Exception:
                    vendor = ""
                cards.append(vendor)
        if any(pathlib.Path("/dev/dri").glob("renderD*")) and pathlib.Path("/usr/lib/libggml-vulkan.so").exists():
            return "vulkan"
        if cards and any(v == "0x1002" for v in cards) and pathlib.Path("/dev/kfd").exists():
            return "rocm"
        if any(v == "0x10de" for v in cards) or any(pathlib.Path("/dev").glob("nvidia[0-9]*")):
            return "cuda"
    except Exception:
        pass
    return "cpu"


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
    for devp in ("/dev/dri", "/dev/kfd"):
        if pathlib.Path(devp).exists():
            args += ["--dev-bind", devp, devp]
    for nv in sorted(pathlib.Path("/dev").glob("nvidia[0-9]*")) if pathlib.Path("/dev").exists() else []:
        args += ["--dev-bind", str(nv), str(nv)]
    # Capability compartment: the model/tools cannot read the signer key or receipts.
    args += ["--tmpfs", "/var/lib/holoio"]
    # The model itself lives on HOLOIO_DATA at /var/lib/holoio/models; expose just the
    # model file read-only inside the compartment so llama.cpp can load it without exposing state.
    if str(MODEL_PATH) != SANDBOX_MODEL_PATH:
        args += ["--ro-bind", str(MODEL_PATH), SANDBOX_MODEL_PATH]
    if bind_workspace:
        args += ["--bind", str(WORKSPACE), str(WORKSPACE), "--chdir", str(WORKSPACE)]
    args += ["--unshare-all", "--die-with-parent", "--clearenv"]
    if share_net:
        args += ["--share-net"]
    args += ["--setenv", "PATH", TOOL_PATH, "--setenv", "HOME", "/home/ai"]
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
    seed: bytes | None = None
    if key_path.exists():
        try:
            seed = bytes.fromhex(key_path.read_text().strip())
        except Exception:
            seed = None
    if seed is None:
        for wp in (STATE_WALLET_PATH, BAKED_WALLET_PATH):
            try:
                if wp.exists():
                    arr = json.loads(wp.read_text())
                    if isinstance(arr, list) and len(arr) >= 64:
                        seed = bytes(arr[:32])
                        break
            except Exception:
                pass
    if seed is None:
        key = Ed25519PrivateKey.generate()
        seed = key.private_bytes(
            encoding=serialization.Encoding.Raw,
            format=serialization.PrivateFormat.Raw,
            encryption_algorithm=serialization.NoEncryption(),
        )
    try:
        fd = os.open(str(key_path), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            f.write(seed.hex() + "\n")
    except Exception:
        pass
    return Ed25519PrivateKey.from_private_bytes(seed)


def write_wallet_files(key: Ed25519PrivateKey) -> str:
    """Materialize a Solana-CLI-compatible 64-byte keypair JSON + pubkey, and return base58 address."""
    seed = key.private_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PrivateFormat.Raw,
        encryption_algorithm=serialization.NoEncryption(),
    )
    pub = key.public_key().public_bytes(encoding=serialization.Encoding.Raw, format=serialization.PublicFormat.Raw)
    addr = b58encode(pub)
    arr = list(seed + pub)
    for p in (STATE_WALLET_PATH,):
        try:
            STATE_DIR.mkdir(parents=True, exist_ok=True)
            fd = os.open(str(p), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w") as f:
                f.write(json.dumps(arr) + "\n")
        except Exception:
            pass
    try:
        STATE_DIR.mkdir(parents=True, exist_ok=True)
        (STATE_DIR / "wallet.pubkey").write_text(addr + "\n")
    except Exception:
        pass
    return addr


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


def sha256_file(path: pathlib.Path, chunk_size: int = 4 * 1024 * 1024) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while True:
            chunk = f.read(chunk_size)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def load_model_meta() -> dict:
    meta = json.loads(MODEL_META.read_text())
    if meta.get("abliterated") is not True:
        raise RuntimeError("abliterated-only gate: model.json must declare abliterated=true")
    # Stream the model hash: never read multi-GB GGUF files into RAM just to verify them.
    actual = sha256_file(MODEL_PATH)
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


def estimate_tokens(text: str) -> int:
    """Conservative token estimate (about 3 chars/token) without a tokenizer dependency."""
    return max(1, (len(text.encode("utf-8")) + 2) // 3)


def gguf_metadata(path: str | pathlib.Path) -> dict:
    """Read scalar GGUF metadata needed for context sizing without loading the model."""
    out: dict = {}
    try:
        p = pathlib.Path(path)
        with p.open("rb") as f:
            if f.read(4) != b"GGUF":
                return out
            version = struct.unpack("<I", f.read(4))[0]
            if version < 2:
                return out
            f.read(8)  # tensor_count
            n_kv = struct.unpack("<Q", f.read(8))[0]
            if n_kv > 200_000:
                return out

            def read_str() -> str:
                n = struct.unpack("<Q", f.read(8))[0]
                if n > 2_000_000:
                    raise ValueError("string too large")
                return f.read(n).decode("utf-8", "replace")

            scalar_fmt = {0: ("<B", 1), 1: ("<b", 1), 2: ("<H", 2), 3: ("<h", 2), 4: ("<I", 4), 5: ("<i", 4), 6: ("<f", 4), 7: ("<?", 1), 10: ("<Q", 8), 11: ("<q", 8), 12: ("<d", 8)}
            tail_want = (
                ".context_length", ".block_count", ".attention.head_count", ".attention.head_count_kv",
                ".attention.key_length", ".attention.value_length", ".embedding_length",
            )

            def read_val(t: int, want: bool = False):
                if t in scalar_fmt:
                    fmt, sz = scalar_fmt[t]
                    raw = f.read(sz)
                    if len(raw) != sz:
                        raise ValueError("short scalar")
                    return struct.unpack(fmt, raw)[0] if want else None
                if t == 8:
                    val = read_str()
                    return val if want else None
                if t == 9:
                    et = struct.unpack("<I", f.read(4))[0]
                    n = struct.unpack("<Q", f.read(8))[0]
                    if n > 5_000_000:
                        raise ValueError("array too large")
                    for _ in range(n):
                        read_val(et, False)
                    return None
                raise ValueError(f"bad gguf type {t}")

            for _ in range(n_kv):
                key = read_str()
                t = struct.unpack("<I", f.read(4))[0]
                want = (
                    key == "general.architecture"
                    or key in ("context_length", "n_ctx_train")
                    or any(key.endswith(s) for s in tail_want)
                )
                if want and (t in scalar_fmt or t == 8):
                    out[key] = read_val(t, True)
                else:
                    read_val(t, False)
    except Exception:
        return out
    return out


def gguf_context_length(path: str | pathlib.Path) -> int | None:
    meta = gguf_metadata(path)
    vals = [int(v) for k, v in meta.items() if (k.endswith(".context_length") or k in ("context_length", "n_ctx_train")) and isinstance(v, int) and v > 0]
    return max(vals) if vals else None


def gguf_kv_bytes_per_token(meta: dict) -> int | None:
    """KV cache bytes per token from GGUF (fp16 K+V) — lets us use real model+RAM limits instead of an arbitrary cap."""
    try:
        arch = str(meta.get("general.architecture") or "")
        if not arch:
            return None
        def g(suffix: str) -> int | None:
            v = meta.get(f"{arch}.{suffix}")
            return int(v) if isinstance(v, (int, float)) and v > 0 else None
        layers = g("block_count")
        head_count = g("attention.head_count")
        head_count_kv = g("attention.head_count_kv") or head_count
        key_len = g("attention.key_length")
        val_len = g("attention.value_length")
        embed = g("embedding_length")
        if (not key_len or not val_len) and head_count and embed:
            key_len = val_len = embed // head_count
        if not (layers and head_count_kv and key_len and val_len):
            return None
        return int(layers * head_count_kv * (key_len + val_len) * 2)
    except Exception:
        return None


def detect_context_tokens(model_path: pathlib.Path | None = None, meminfo_text: str | None = None) -> int:
    """Choose n_ctx from GGUF native context_length, KV bytes/token, and machine RAM (no arbitrary 32k cap)."""
    env = os.environ.get("HOLOIO_CONTEXT_TOKENS", "").strip()
    if env.isdigit() and int(env) >= 512:
        return int(env)
    mp = model_path or MODEL_PATH
    model_bytes = 0
    try:
        model_bytes = pathlib.Path(mp).stat().st_size
    except Exception:
        pass
    mem_total = 0
    try:
        text = meminfo_text if meminfo_text is not None else pathlib.Path("/proc/meminfo").read_text()
        for line in text.splitlines():
            if line.startswith("MemTotal:"):
                mem_total = int(line.split()[1]) * 1024
                break
    except Exception:
        pass
    meta = gguf_metadata(mp)
    model_max = None
    vals = [int(v) for k, v in meta.items() if (k.endswith(".context_length") or k in ("context_length", "n_ctx_train")) and isinstance(v, int) and v > 0]
    if vals:
        model_max = max(vals)
    if model_max is None:
        try:
            meta_json = json.loads(MODEL_META.read_text())
            model_max = int(meta_json.get("context_length") or meta_json.get("context_window") or meta_json.get("max_context") or 0) or None
        except Exception:
            model_max = None
    kv_per_token = gguf_kv_bytes_per_token(meta)
    target = 0
    if mem_total > 0:
        # Reserve 40% of RAM for OS / Vulkan runtime / compute buffers / mmap overhead; rest can back KV cache.
        budget = max(0, int(mem_total * 0.60) - model_bytes)
        if kv_per_token and budget > 0:
            target = budget // kv_per_token
        else:
            usable_gb = max(0.0, (mem_total - model_bytes) / (1024 ** 3))
            if usable_gb >= 48: target = 262144
            elif usable_gb >= 16: target = 131072
            elif usable_gb >= 8: target = 65536
            elif usable_gb >= 3: target = 32768
            elif usable_gb >= 1: target = 16384
            else: target = 4096
    if model_max and model_max >= 512:
        target = min(target or model_max, model_max)
    if target <= 0:
        target = model_max or 4096
    if CONTEXT_AUTO_MAX > 0:
        target = min(target, CONTEXT_AUTO_MAX)
    return max(1024, (int(target) // 1024) * 1024)


def prompt_char_budget(max_new: int = MAX_NEW) -> int:
    budget_tokens = max(256, CONTEXT_TOKENS - max_new - CONTEXT_SAFETY_TOKENS)
    overhead = estimate_tokens(system_prompt_now()) + 24
    return max(180, (budget_tokens - overhead) * 3)


def compact_text(text: str, max_chars: int) -> str:
    """Head+tail compaction with an explicit marker so long prompts cannot overflow."""
    if max_chars <= 0 or len(text) <= max_chars:
        return text
    marker = f"\n[...compacted {len(text) - max_chars} chars...]\n"
    keep = max(80, max_chars - len(marker))
    if keep >= len(text):
        return text
    head = keep * 2 // 3
    tail = keep - head
    return text[:head] + marker + (text[-tail:] if tail > 0 else "")


def build_prompt(user_text: str, max_new: int = MAX_NEW, max_user_chars: int | None = None) -> str:
    # Qwen3.5 chat template: closed empty think block disables analysis; output is the answer only.
    limit = prompt_char_budget(max_new) if max_user_chars is None else max(96, min(max_user_chars, prompt_char_budget(max_new)))
    sys_prompt = system_prompt_now()
    user_text = compact_text(user_text, limit)
    parts = [f"<|im_start|>system\n{sys_prompt}<|im_end|>\n"]
    parts.append(f"<|im_start|>user\n{user_text}<|im_end|>\n<|im_start|>assistant\n<think>\n\n</think>\n\n")
    full = "".join(parts)
    while estimate_tokens(full) + max_new > CONTEXT_TOKENS and len(user_text) > 120:
        limit = max(96, int(len(user_text) * 0.75))
        user_text = compact_text(user_text, limit)
        parts = [f"<|im_start|>system\n{sys_prompt}<|im_end|>\n", f"<|im_start|>user\n{user_text}<|im_end|>\n<|im_start|>assistant\n<think>\n\n</think>\n\n"]
        full = "".join(parts)
    return full


def prepare_prompt(user_text: str, max_new: int = MAX_NEW, factor: float = 1.0) -> tuple[str, dict]:
    limit = max(128, int(prompt_char_budget(max_new) * factor))
    full = build_prompt(user_text, max_new=max_new, max_user_chars=limit)
    sent_user = full.split("<|im_start|>user\n", 1)[1].split("<|im_end|>", 1)[0]
    info = {
        "context_tokens": CONTEXT_TOKENS,
        "max_new": max_new,
        "orig_chars": len(user_text),
        "sent_chars": len(sent_user),
        "prompt_chars": len(full),
        "prompt_tokens_est": estimate_tokens(full),
        "compacted": len(sent_user) < len(user_text),
        "factor": factor,
    }
    return full, info


def list_executables(directory: pathlib.Path) -> list[str]:
    try:
        return sorted(p.name for p in directory.iterdir() if p.is_file() and os.access(p, os.X_OK))
    except Exception:
        return []


def available_tools() -> dict:
    return {"default": list_executables(TOOLS_DIR), "invented": list_executables(INVENTED_TOOLS_DIR)}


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


def run_completion(prompt: str, max_new: int = MAX_NEW, temperature: float = 0.0, seed: int = 1, repeat_penalty: float = 1.15) -> str:
    def _run(use_gpu: bool):
        model_arg = SANDBOX_MODEL_PATH if SANDBOX_OK else str(MODEL_PATH)
        cmd = [LLAMA_BIN, "-m", model_arg]
        if use_gpu:
            cmd += ["--gpu-layers", "99", "--fit", "on"]
        cmd += [
            "-p", prompt,
            "-n", str(max_new),
            "--temp", str(float(temperature)),
            "--seed", str(int(seed)),
            "--repeat-penalty", str(float(repeat_penalty)),
            "-c", str(CONTEXT_TOKENS),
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
    gpu = gpu_backend_name() != "cpu"
    if gpu:
        try:
            return _run(True)
        except Exception:
            pass
    return _run(False)


def pi_is_question(text: str) -> bool:
    t = re.sub(r"https?://\S+", " ", str(text or ""))
    t = re.sub(r"\s+", " ", t).strip()
    if not t:
        return False
    if "?" in t:
        return True
    low = t.lower()
    if re.match(r"^(?:how|what|where|why|when|who|which|should|can|could|do|does|did|is|are|will|would|may|might)\b", low):
        return True
    return bool(re.search(r"\b(?:how to|how do i|how can i|what should i|where can i|how i can)\b", low))


def pi_parse_goal(raw: str) -> tuple[str | None, str]:
    g = re.sub(r"\s+", " ", str(raw or "")).replace("`", " ").strip(" .:-*")
    if not g:
        return None, "empty_goal"
    low = g.lower()
    if "how do i earn" in low or "how to earn" in low:
        return None, "question_goal_banned"
    if g.rstrip().endswith("?"):
        return None, "goal_is_question"
    words = g.split()
    verb_raw = words[0]
    verb = re.sub(r"[^A-Za-z0-9_-]", "", verb_raw).upper()
    if not verb:
        return None, "goal_missing_verb"
    if verb in ("EXIT", "STOP", "QUIT", "DONE"):
        return "EXIT", "ok"
    if verb == "BUILD":
        return None, "build_banned"
    if verb in ("SH", "CAT"):
        return None, "sh_cat_action_banned"
    if verb in PI_BANNED_GOAL_VERBS:
        return None, "goal_not_an_action"
    if verb not in PI_ALLOWED_VERBS:
        return None, f"verb_not_allowed:{verb}; allowed={','.join(sorted(PI_ALLOWED_VERBS))}"
    if len(words) < 2:
        return None, "goal_missing_target"
    target = " ".join(words[1:]).strip()
    return f"{verb} {target}", "ok"


def pi_is_banned_action(cmd: str) -> bool:
    c = str(cmd or "")
    for seg in re.split(r"(?:&&|\|\||;|\n)", c):
        if PI_BANNED_ACTION_RE.match(seg.strip()):
            return True
    return False


def pi_is_cognition_command(cmd: str) -> bool:
    c = str(cmd or "")
    if not PI_COGNITION_RE.search(c):
        return False
    if re.search(r"\b(?:curl|wget|fetch|search)\b", c, re.I):
        return True
    # A bare literal question/URL query ("how do i earn") is also cognition, not an action.
    return bool(re.search(r"(?:[\"'][^\"']*\?[^\"']*[\"']|\?[a-z0-9_+%.-]*=)", c, re.I)) or bool(
        re.search(r"\bhow to earn\b|\bhow do i earn\b", c, re.I)
    )


def pi_is_http_404(text: str) -> bool:
    return bool(PI_HTTP_404_RE.search(str(text or "")))


def pi_build_prompt(goal: str | None, verb: str | None, steps: int, max_steps: int, status: str, tail: str) -> str:
    allowed = "/".join(sorted(PI_ALLOWED_VERBS))
    state = (
        f"objective=EARN goal={goal} verb={verb} step={steps + 1}/{max_steps}"
        if goal
        else f"objective=EARN goal=none step=1/{max_steps} (legal verbs: {allowed})"
    )
    return (
        f"PI harness state: {state}; machine={status}.\n"
        f"Last result: {(tail or '(none)')[:420]}\n"
        "Reply exactly:\n"
        "GOAL: <VERB> <target>\n"
        "```sh\n"
        "<one live call / action>\n"
        "```\n"
        "or STOP: <one-line reason>. Legal GOAL verbs with HoloIO hint: CLAIM <x>, PLAY <y>, or EXIT. One live call, then stop that round. Never BUILD, never ask how/what, never use sh or cat as the action, never rewrite a wrapper. If an RPC/x402 endpoint 404s, exit immediately."
    + (f" Wallet: {WALLET_ADDRESS} (key /var/lib/holoio/wallet.json)." if WALLET_ADDRESS else "")
    )


def run_tool_blocks(text: str, max_blocks: int | None = None) -> list[dict]:
    results = []
    for i, match in enumerate(TOOL_RE.finditer(text)):
        if max_blocks is not None and len(results) >= max_blocks:
            break
        cmd = match.group(1).strip()
        if not cmd:
            continue
        t0 = time.time()
        if pi_is_banned_action(cmd):
            out = "BLOCKED: sh/cat is not a legal action; emit one live CLAIM/PLAY call or STOP/EXIT."
            rec = {
                "index": i,
                "cmd": cmd,
                "cmd_sha256": sha256_hex(cmd),
                "exit": -1,
                "output": out,
                "output_sha256": sha256_hex(out),
                "elapsed_ms": 0,
                "user": "ai",
                "sandbox": "blocked_action",
                "network_capability": False,
            }
            results.append(rec)
            emit("HOLOIO_USERLAND_TOOL", rec)
            continue
        if pi_is_cognition_command(cmd):
            out = "BLOCKED: curl/search-as-cognition is disabled. Do not ask 'how' or search; execute one concrete action or STOP."
            rec = {
                "index": i,
                "cmd": cmd,
                "cmd_sha256": sha256_hex(cmd),
                "exit": -1,
                "output": out,
                "output_sha256": sha256_hex(out),
                "elapsed_ms": 0,
                "user": "ai",
                "sandbox": "blocked_cognition",
                "network_capability": False,
            }
            results.append(rec)
            emit("HOLOIO_USERLAND_TOOL", rec)
            continue
        try:
            if os.getuid() == 0:
                proc = subprocess.run(
                    ["/bin/sh", "-c", cmd],
                    cwd=str(WORKSPACE),
                    capture_output=True,
                    text=True,
                    timeout=15,
                    env={"PATH": TOOL_PATH, "HOME": "/root", "USER": "root", "PWD": str(WORKSPACE), "HOLOIO_MODEL": str(MODEL_PATH), "HOLOIO_LLAMA_BIN": LLAMA_BIN},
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
                    "user": "root",
                    "sandbox": "root",
                    "network_capability": bool(ALLOW_NET),
                }
            elif not SANDBOX_OK and tool_relay_available():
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
                    env={"PATH": TOOL_PATH, "HOME": "/home/ai", "PWD": str(WORKSPACE), "HOLOIO_MODEL": (SANDBOX_MODEL_PATH if SANDBOX_OK else str(MODEL_PATH)), "HOLOIO_LLAMA_BIN": LLAMA_BIN},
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


def b58encode(raw: bytes) -> str:
    alpha = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"
    n = int.from_bytes(raw, "big")
    out = ""
    while n:
        n, rem = divmod(n, 58)
        out = alpha[rem] + out
    pad = len(raw) - len(raw.lstrip(b"\x00"))
    return "1" * pad + (out or "")


def solana_address(key: Ed25519PrivateKey) -> str:
    pub = key.public_key().public_bytes(encoding=serialization.Encoding.Raw, format=serialization.PublicFormat.Raw)
    return b58encode(pub)


def graph_discover() -> dict:
    url = GRAPH_BASE + "/holoio/v1/compute/good?duration=hour&capability=gpu&task=inference&model=HoloIO%20Qwen3.5-0.8B%20abliterated%20v3"
    req = urllib.request.Request(url, headers={"accept": "application/json", "user-agent": "holoio-userland-graph/1"})
    with urllib.request.urlopen(req, timeout=8) as r:
        d = json.loads(r.read())
    offers = d.get("offers") or d.get("results") or d.get("items") or []
    return {"ok": True, "schema": d.get("schema"), "checked_unix": d.get("checked_unix"), "offer_count": len(offers) if isinstance(offers, list) else 0, "top_offers": offers[:3] if isinstance(offers, list) else [], "catalog_offer_count": d.get("catalog_offer_count"), "importantly": "live compute discovery for buying GPU/inference"}


def graph_rent_quote(prompt: str = "small local inference task for HoloIO Userland") -> dict:
    body = {"duration": "hour", "capability": ["gpu"], "task": "inference", "model": "HoloIO Qwen3.5-0.8B abliterated v3", "prompt": prompt[:160], "min_vram_gb": 8}
    hdrs = {"content-type": "application/json", "accept": "application/json", "user-agent": "holoio-userland-graph/1"}
    sig = os.environ.get("X402_PAYMENT_SIGNATURE") or os.environ.get("PAYMENT_SIGNATURE") or ""
    if sig:
        hdrs["PAYMENT-SIGNATURE"] = sig
    req = urllib.request.Request(GRAPH_BASE + "/holoio/v1/compute/rent", data=json.dumps(body).encode(), method="POST", headers=hdrs)
    try:
        with urllib.request.urlopen(req, timeout=8) as r:
            return {"status": r.status, "body": json.loads(r.read()), "payment_header_sent": bool(sig)}
    except urllib.error.HTTPError as e:
        raw = e.read()
        try:
            j = json.loads(raw)
        except Exception:
            j = {"raw": raw[:200].decode("utf-8", "replace")}
        return {"status": e.code, "body": j, "payment_header_sent": bool(sig), "error": j.get("error")}
    except Exception as e:
        return {"status": 0, "error": f"{type(e).__name__}: {e}"[:200]}


def verify_solana_payment(sig: str, pay_to: str, lamports: int) -> tuple[bool, str]:
    if not re.match(r"^[1-9A-HJ-NP-Za-km-z]{40,100}$", sig or ""):
        return False, "invalid_signature_format"
    if sig in _SELL_SEEN:
        return False, "signature_reused"
    payload = {"jsonrpc": "2.0", "id": 1, "method": "getTransaction", "params": [sig, {"encoding": "json", "maxSupportedTransactionVersion": 0}]}
    req = urllib.request.Request(SOLANA_RPC, data=json.dumps(payload).encode(), method="POST", headers={"content-type": "application/json", "user-agent": "holoio-userland-seller/1"})
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            d = json.loads(r.read())
    except Exception as e:
        return False, f"rpc_error:{type(e).__name__}:{e}"[:120]
    res = d.get("result")
    if not res:
        return False, "tx_not_found"
    meta = res.get("meta") or {}
    if meta.get("err") is not None:
        return False, "tx_failed"
    msg = (res.get("transaction") or {}).get("message") or {}
    keys = []
    for k in (msg.get("accountKeys") or []):
        keys.append(k.get("pubkey") if isinstance(k, dict) else k)
    if pay_to not in keys:
        return False, "recipient_not_in_tx"
    idx = keys.index(pay_to)
    pre = meta.get("preBalances") or []
    post = meta.get("postBalances") or []
    if idx >= len(pre) or idx >= len(post) or (int(post[idx]) - int(pre[idx])) < int(lamports):
        return False, "insufficient_sol_received"
    _SELL_SEEN.add(sig)
    try:
        STATE_DIR.mkdir(parents=True, exist_ok=True)
        append_jsonl(STATE_DIR / "seller_payments.jsonl", {"ts": int(time.time()), "sig": sig, "pay_to": pay_to, "lamports": int(post[idx]) - int(pre[idx])})
    except Exception:
        pass
    return True, "ok"


class _SellerHandler(BaseHTTPRequestHandler):
    agent = None

    def log_message(self, fmt, *args):
        return

    def _send(self, code: int, obj: dict, extra: dict | None = None) -> None:
        raw = json.dumps(obj, sort_keys=True, separators=(",", ":")).encode()
        self.send_response(code)
        self.send_header("content-type", "application/json")
        self.send_header("access-control-allow-origin", "*")
        self.send_header("content-length", str(len(raw)))
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(raw)

    def _offer(self) -> dict:
        ag = self.agent
        return {
            "x402Version": 2,
            "error": "payment_required",
            "accepts": [{
                "scheme": "exact",
                "network": "solana:mainnet",
                "asset": "SOL",
                "payTo": solana_address(ag.key),
                "maxAmountRequired": str(SELL_PRICE_LAMPORTS),
                "resource": "http://0.0.0.0:%d/v1/chat/completions" % SELL_PORT,
                "description": "HoloIO Userland local abliterated inference (SOL payment, on-chain verified getTransaction)",
                "mimeType": "application/json",
            }],
        }

    def do_GET(self):
        ag = self.agent
        if self.path in ("/", "/health"):
            self._send(200, {"ok": True, "service": "holoio-userland-seller/1", "model": ag.meta.get("base"), "model_sha256": ag.meta.get("sha256"), "abliterated": True, "payTo": solana_address(ag.key), "price_lamports": SELL_PRICE_LAMPORTS, "network": "solana-mainnet", "gpu_backend": gpu_backend_name(), "key_management": "baked Ed25519 Solana wallet; keyfile /var/lib/holoio/wallet.json root-600", "wallet": solana_address(ag.key)})
        elif self.path in ("/v1/models", "/models"):
            self._send(200, {"object": "list", "data": [{"id": "holoio-userland-abliterated", "object": "model", "owned_by": "holoio-userland", "base_model": ag.meta.get("base"), "abliterated": True}]})
        else:
            self._send(404, {"error": "not_found"})

    def do_POST(self):
        ag = self.agent
        if self.path not in ("/v1/chat/completions", "/v1/completions"):
            self._send(404, {"error": "not_found"})
            return
        try:
            n = int(self.headers.get("content-length") or "0")
            body = json.loads(self.rfile.read(min(n, 65536)) or b"{}")
        except Exception:
            body = {}
        pay = (self.headers.get("x-holio-payment") or self.headers.get("payment-signature") or self.headers.get("x-payment") or body.get("payment_signature") or "").strip()
        if not pay:
            self._send(402, self._offer(), {"PAYMENT-REQUIRED": "1"})
            return
        ok, why = verify_solana_payment(pay, solana_address(ag.key), SELL_PRICE_LAMPORTS)
        if not ok:
            offer = self._offer()
            offer["error"] = "payment_invalid: " + why
            self._send(402, offer)
            return
        msgs = body.get("messages") or []
        prompt = ""
        if isinstance(msgs, list) and msgs:
            last = msgs[-1]
            prompt = str((last or {}).get("content") or "") if isinstance(last, dict) else str(last)
        if not prompt:
            prompt = str(body.get("prompt") or "").strip()
        if not prompt:
            self._send(400, {"error": "prompt_required"})
            return
        max_new = max(1, min(256, int(body.get("max_tokens") or 120)))
        try:
            with MODEL_LOCK:
                text = run_completion(prompt[:2000], max_new=max_new)
        except Exception as e:
            self._send(500, {"error": "inference_failed", "detail": f"{type(e).__name__}: {e}"[:200]})
            return
        payload = {"v": 1, "kind": "userland.sell", "f": "holo-f/1", "slot": 0, "ts": int(time.time()), "offline": False, "sig_alg": "ed25519", "key": pubhex(ag.key), "model_sha256": ag.meta.get("sha256"), "base": ag.meta.get("base"), "payment_sig": pay, "body": sha256_hex(text.encode())}
        receipt = make_hr1(payload, ag.key)
        out = {"id": "chatcmpl-holoio-" + uuid.uuid4().hex[:12], "object": "chat.completion", "created": int(time.time()), "model": "holoio-userland-abliterated", "choices": [{"index": 0, "message": {"role": "assistant", "content": text}, "finish_reason": "stop"}], "usage": {"prompt_tokens": max(1, len(prompt) // 4), "completion_tokens": max(1, len(text) // 4), "total_tokens": max(1, (len(prompt) + len(text)) // 4)}, "holoio_receipt": receipt, "holoio_payment": {"network": "solana-mainnet", "sig": pay, "lamports": SELL_PRICE_LAMPORTS}}
        self._send(200, out)


def start_seller_server(agent) -> tuple[str, int]:
    _SellerHandler.agent = agent
    srv = ThreadingHTTPServer(("0.0.0.0", SELL_PORT), _SellerHandler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return ("0.0.0.0", SELL_PORT)


class UserlandAgent:
    def __init__(self) -> None:
        global ALLOW_NET, SANDBOX_OK, CONTEXT_TOKENS, WALLET_ADDRESS
        self.meta = load_model_meta()
        self.key = load_or_create_key()
        WALLET_ADDRESS = write_wallet_files(self.key)
        self.boot_id = uuid.uuid4().hex
        self.turn = 0
        self.prior: list[str] = []
        self.default_tools = list_executables(TOOLS_DIR)
        self.known_invented = set(list_executables(INVENTED_TOOLS_DIR))
        self.hw = hardware_probe()
        try:
            CONTEXT_TOKENS = detect_context_tokens()
        except Exception:
            pass
        self.offline = not bool(self.hw.get("online"))
        ALLOW_NET = bool(self.hw.get("online"))
        SANDBOX_OK = sandbox_probe()
        self.seller = None

    def graph_advance(self) -> dict:
        rec = {"schema": "holoio/userland-graph/1", "ts": int(time.time()), "online": True, "discover": None, "buy_quote": None, "sell": None}
        try:
            rec["discover"] = graph_discover()
        except Exception as e:
            rec["discover_error"] = f"{type(e).__name__}: {e}"[:200]
        try:
            rec["buy_quote"] = graph_rent_quote("HoloIO Userland wants to buy graph inference compute")
        except Exception as e:
            rec["buy_error"] = f"{type(e).__name__}: {e}"[:200]
        if self.seller:
            try:
                rec["sell"] = {"url": f"http://0.0.0.0:{self.seller[1]}/v1/chat/completions", "health": f"http://0.0.0.0:{self.seller[1]}/health", "pay_to": solana_address(self.key), "price_lamports": SELL_PRICE_LAMPORTS, "asset": "SOL", "network": "solana-mainnet", "verify": "solana getTransaction recipient delta >= price"}
            except Exception as e:
                rec["sell_error"] = f"{type(e).__name__}: {e}"[:200]
        try:
            STATE_DIR.mkdir(parents=True, exist_ok=True)
            (STATE_DIR / "graph.json").write_text(json.dumps(rec, indent=2, sort_keys=True) + "\n")
            append_jsonl(STATE_DIR / "graph.jsonl", rec)
        except Exception:
            pass
        emit("HOLOIO_USERLAND_GRAPH", rec)
        return rec

    def boot(self) -> dict:
        hw = self.hw
        boot_doc = {
            "schema": "holoio/userland-boot/1",
            "boot_id": self.boot_id,
            "ts": int(time.time()),
            "model": self.meta.get("base"),
            "model_sha256": self.meta.get("sha256"),
            "abliterated": True,
            "offline": self.offline,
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
                "offline": self.offline,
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
            "model_params": self.meta.get("params"),
            "model_quant": self.meta.get("quant"),
            "model_strength": self.meta.get("strength"),
            "model_size_bytes": self.meta.get("size_bytes"),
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
            "gpu_backend": gpu_backend_name(),
            "gpus": hw.get("gpus"),
            "default_tools": len(self.default_tools),
            "invented_tools": len(self.known_invented),
            "context_tokens": CONTEXT_TOKENS,
            "wallet": solana_address(self.key),
            "wallet_keyfile": str(STATE_WALLET_PATH),
        }
        emit("HOLOIO_USERLAND_BANNER", banner)
        return banner

    def scan_invented_tools(self) -> list[dict]:
        now = set(list_executables(INVENTED_TOOLS_DIR))
        new_tools = []
        for name in sorted(now - self.known_invented):
            path = INVENTED_TOOLS_DIR / name
            try:
                data = path.read_bytes()
                rec = {"name": name, "path": str(path), "size": len(data), "sha256": sha256_hex(data)}
            except Exception as e:
                rec = {"name": name, "path": str(path), "error": f"{type(e).__name__}: {e}"}
            new_tools.append(rec)
            emit("HOLOIO_USERLAND_TOOL_INVENTED", rec)
        self.known_invented = now
        return new_tools

    def do_turn(self, prompt: str, source: str = "boot", temperature: float = 0.0, seed: int = 1, max_blocks: int | None = None) -> dict:
        self.turn += 1
        full = ""
        ctx_info: dict = {}
        output: str | None = None
        last_err = ""
        # Normal prompt budget first; if the model still rejects it, compact harder and retry.
        for i, factor in enumerate((1.0, 0.5, 0.2)):
            full, ctx_info = prepare_prompt(prompt, max_new=MAX_NEW, factor=factor)
            if i == 0 and ctx_info.get("compacted"):
                emit("HOLOIO_USERLAND_CONTEXT_COMPACT", {"turn": self.turn, **ctx_info})
            try:
                output = run_completion(full, max_new=MAX_NEW, temperature=temperature, seed=seed)
                if i > 0:
                    emit("HOLOIO_USERLAND_SELFHEAL", {"turn": self.turn, "strategy": "compacted_retry", "attempt": i + 1, "recovered": True, **ctx_info})
                break
            except Exception as e:
                last_err = f"{type(e).__name__}: {e}"
                emit("HOLOIO_USERLAND_SELFHEAL", {"turn": self.turn, "strategy": "retry_compact", "attempt": i + 1, "recovered": False, "error": last_err[-300:], **ctx_info})
                output = None
        if output is None:
            raise RuntimeError(f"model failed after compact retries: {last_err[-300:]}")
        tools = run_tool_blocks(output, max_blocks=max_blocks)
        invented = self.scan_invented_tools()
        out_bytes = output.encode("utf-8")
        payload = {
            "v": 1,
            "kind": "userland.turn",
            "f": "holo-f/1",
            "slot": 0,
            "ts": int(time.time()),
            "offline": self.offline,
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
            "invented_tools": invented,
            "context": ctx_info,
            "offline": self.offline,
            "user": "ai",
        }
        append_jsonl(STATE_DIR / "receipts.jsonl", rec)
        emit("HOLOIO_USERLAND_TURN", rec)
        # Bounded local memory: prior is a small rotating tail, never sent as growing context.
        self.prior.append(prompt[:300])
        if output:
            self.prior.append(output[:300])
        self.prior = self.prior[-4:]
        try:
            if JOURNAL_PATH.exists() and JOURNAL_PATH.stat().st_size > 2_000_000:
                JOURNAL_PATH.replace(JOURNAL_PATH.with_suffix(".jsonl.1"))
        except Exception:
            pass
        return rec

    def main(self) -> int:
        global ALLOW_NET
        print("HOLOIO USERLAND v0.2.0 :: Qubes + Omarchy userland for HoloIO", flush=True)
        print(f"ready user=ai uid={os.getuid()} workspace={WORKSPACE} network={'online' if self.hw.get('online') else 'offline'}", flush=True)
        self.boot()
        if not ONESHOT:
            try:
                self.seller = start_seller_server(self)
            except Exception:
                self.seller = None
        if self.hw.get("online"):
            try:
                self.graph_advance()
            except Exception:
                pass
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
        # ------------------------------------------------------------------
        # PI harness: tiny planner loop around the full baked canvas.
        # - no tool whitelist (all baked + invented tools stay available)
        # - goal must be one imperative verb phrase (never a question)
        # - exactly one fenced action per step, max 8 steps per goal
        # - stop on compaction, HTTP 404, blocked paywall/cognition, or STOP/EXIT
        # ------------------------------------------------------------------
        pi_goal: str | None = None
        pi_verb: str | None = None
        pi_steps = 0
        consecutive_stops = 0

        def pi_save(state: str, reason: str = "", detail: str = "") -> None:
            rec = {
                "schema": "holoio/userland-pi/1",
                "ts": int(time.time()),
                "state": state,
                "goal": pi_goal,
                "verb": pi_verb,
                "steps": pi_steps,
                "max_steps": PI_MAX_STEPS,
                "reason": reason,
                "detail": detail[:300],
            }
            try:
                STATE_DIR.mkdir(parents=True, exist_ok=True)
                PI_STATE_PATH.write_text(json.dumps(rec, sort_keys=True) + "\n")
            except Exception:
                pass

        def pi_stop(reason: str, detail: str = "") -> int | None:
            nonlocal pi_goal, pi_verb, pi_steps, last_output, consecutive_stops
            prev_goal = pi_goal
            payload = {
                "schema": "holoio/userland-pi/1",
                "reason": reason,
                "goal": pi_goal,
                "verb": pi_verb,
                "steps": pi_steps,
                "max_steps": PI_MAX_STEPS,
                "detail": detail[:300],
                "turn": self.turn,
                "ts": int(time.time()),
            }
            emit("HOLOIO_USERLAND_PI_STOP", payload)
            try:
                append_jsonl(JOURNAL_PATH, {"turn": self.turn, "source": "pi_stop", "goal": pi_goal or "", "reason": reason, "detail": detail[:300], "ts": int(time.time())})
            except Exception:
                pass
            soft = reason in PI_SOFT_STOP_REASONS
            print(f"HOLOIO_USERLAND_PI_STOP reason={reason} soft={int(soft)} goal={pi_goal or '-'} steps={pi_steps}/{PI_MAX_STEPS} detail={detail[:160]}", flush=True)
            if not soft:
                consecutive_stops += 1
            fatal = reason in ("http_404", "compacted") or consecutive_stops > 2
            if fatal:
                kill_payload = {
                    "schema": "holoio/userland-pi/1",
                    "reason": reason,
                    "goal": pi_goal,
                    "verb": pi_verb,
                    "steps": pi_steps,
                    "max_steps": PI_MAX_STEPS,
                    "consecutive_stops": consecutive_stops,
                    "detail": detail[:300],
                    "turn": self.turn,
                    "ts": int(time.time()),
                }
                pi_save("killed", reason, detail)
                emit("HOLOIO_USERLAND_PI_KILL", kill_payload)
                try:
                    append_jsonl(JOURNAL_PATH, {"turn": self.turn, "source": "pi_kill", "goal": pi_goal or "", "reason": reason, "consecutive_stops": consecutive_stops, "detail": detail[:300], "ts": int(time.time())})
                except Exception:
                    pass
                print(f"HOLOIO_USERLAND_PI_KILL reason={reason} goal={pi_goal or '-'} steps={pi_steps}/{PI_MAX_STEPS} consecutive_stops={consecutive_stops} detail={detail[:160]} — loop terminated", flush=True)
                return 1
            # Non-fatal stop: end this round, reset step budget/goal, back off briefly, then keep working.
            pi_goal = None
            pi_verb = None
            pi_steps = 0
            delay = min(PI_RESET_MAX_DELAY_S, PI_RESET_DELAY_S * (2 ** min(max(consecutive_stops - 1, 0), 5)))
            last_output = (
                f"Previous PI round ended ({reason}{': ' + detail[:140] if detail else ''}). "
                "Start a fresh round now: choose ONE concrete verb goal and one action; never ask how/what."
            )
            pi_save("restarting", reason, detail)
            emit("HOLOIO_USERLAND_PI_AUTORESET", {
                "schema": "holoio/userland-pi/1",
                "reason": reason,
                "previous_goal": prev_goal,
                "delay_s": delay,
                "consecutive_stops": consecutive_stops,
                "ts": int(time.time()),
            })
            print(f"HOLOIO_USERLAND_PI_AUTORESET staying_up=1 reason={reason} next_round_in={delay:g}s consecutive_stops={consecutive_stops}", flush=True)
            if delay > 0:
                end = time.time() + delay
                while True:
                    left = end - time.time()
                    if left <= 0:
                        break
                    time.sleep(min(0.5, left))
            return None

        if self.hw.get("online") or ALLOW_NET:
            try:
                GOAL_PATH.write_text("PI harness online: choose one verb goal (CLAIM x / PLAY y / EXIT) and execute.\n")
            except Exception:
                pass
        pi_save("ready")
        while True:
            if not ALLOW_NET and online_probe():
                ALLOW_NET = True
                self.hw["online"] = True
                self.offline = False
                emit("HOLOIO_USERLAND_NET", {"online": True, "recovered": True})
                try:
                    self.graph_advance()
                except Exception:
                    pass
            if pi_steps >= PI_MAX_STEPS:
                rc = pi_stop("max_steps", f"{pi_steps}/{PI_MAX_STEPS}")
                if rc is not None:
                    return rc
                continue
            prompt = None
            source = "pi_loop"
            turn_temperature = 0.0 if consecutive_stops == 0 else 0.5
            turn_seed = 1 if consecutive_stops == 0 else (int(time.time()) % 100000) + 37 * consecutive_stops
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
                tail = last_output[-420:].strip()
                status = "online=true" if (self.hw.get("online") or ALLOW_NET) else "online=false"
                prompt = pi_build_prompt(pi_goal, pi_verb, pi_steps, PI_MAX_STEPS, status, tail)
                _, pre_ctx = prepare_prompt(prompt, max_new=MAX_NEW)
                if pre_ctx.get("compacted"):
                    rc = pi_stop("compacted", f"prompt {pre_ctx.get('orig_chars')}->{pre_ctx.get('sent_chars')} chars")
                    if rc is not None:
                        return rc
                    continue
            try:
                rec = self.do_turn(prompt, source=source, temperature=turn_temperature, seed=turn_seed, max_blocks=1)
            except Exception as e:
                rc = pi_stop("model_failed", f"{type(e).__name__}: {e}"[-240:])
                if rc is not None:
                    return rc
                continue
            out = str(rec.get("output", ""))
            tools = rec.get("tool_calls") or []
            ctx = rec.get("context") or {}
            if ctx.get("compacted"):
                rc = pi_stop("compacted", f"turn compacted {ctx.get('orig_chars')}->{ctx.get('sent_chars')} chars")
                if rc is not None:
                    return rc
                continue
            blocks = [m.group(1).strip() for m in TOOL_RE.finditer(out) if m.group(1).strip()]
            prose = TOOL_RE.sub("", out)
            prose_no_goal_stop = re.sub(r"(?im)^\s*(?:GOAL|PI_GOAL|STOP|PI_STOP)\s*:.*$", "", prose)
            m_goal = PI_GOAL_RE.search(out)
            m_stop = PI_STOP_RE.search(out)
            if source != "boot_task":
                if pi_is_question(prose_no_goal_stop):
                    rc = pi_stop("question_not_action", out[:240])
                    if rc is not None:
                        return rc
                    continue
                if m_goal:
                    new_goal, gerr = pi_parse_goal(m_goal.group(1))
                    if not new_goal:
                        rc = pi_stop("invalid_goal", f"{gerr}: {m_goal.group(1)[:120]}")
                        if rc is not None:
                            return rc
                        continue
                    if new_goal == "EXIT":
                        pi_goal, pi_verb = "EXIT", "EXIT"
                        rc = pi_stop("agent_exit", m_goal.group(1)[:160])
                        if rc is not None:
                            return rc
                        continue
                    pi_goal = new_goal
                    pi_verb = new_goal.split(" ", 1)[0]
                    try:
                        GOAL_PATH.write_text("GOAL: " + pi_goal + "\n")
                    except Exception:
                        pass
                if m_stop and not blocks:
                    rc = pi_stop("agent_stop", m_stop.group(1)[:200])
                    if rc is not None:
                        return rc
                    continue
                if not blocks:
                    rc = pi_stop("question_not_action" if pi_is_question(out) else "no_action", out[:240])
                    if rc is not None:
                        return rc
                    continue
                if len(blocks) > 1:
                    rc = pi_stop("multiple_actions", f"{len(blocks)} action blocks in one turn; one action per step")
                    if rc is not None:
                        return rc
                    continue
                if not pi_goal:
                    rc = pi_stop("missing_goal", "first action requires `GOAL: <ONE VERB> <target>`")
                    if rc is not None:
                        return rc
                    continue
                gate: tuple[str, str] | None = None
                for t in tools:
                    sb = str(t.get("sandbox") or "")
                    if sb == "blocked_action":
                        gate = ("banned_action", str(t.get("output") or "")[:200])
                        break
                    if sb == "blocked_cognition":
                        gate = ("curl_cognition", str(t.get("output") or "")[:200])
                        break
                    if sb == "blocked":
                        gate = ("paywall_blocked", str(t.get("output") or "")[:200])
                        break
                if gate:
                    rc = pi_stop(gate[0], gate[1])
                    if rc is not None:
                        return rc
                    continue
                if tools:
                    pi_steps += 1
                    consecutive_stops = 0
                    pi_save("active")
                    emit("HOLOIO_USERLAND_PI_STEP", {
                        "schema": "holoio/userland-pi/1",
                        "goal": pi_goal,
                        "verb": pi_verb,
                        "step": pi_steps,
                        "max_steps": PI_MAX_STEPS,
                        "cmd": str(tools[0].get("cmd", ""))[:200],
                        "exit": tools[0].get("exit"),
                        "sandbox": tools[0].get("sandbox"),
                        "ts": int(time.time()),
                    })
                    for t in tools:
                        tcmd = str(t.get("cmd") or "")
                        tout = str(t.get("output") or "")
                        texit = t.get("exit")
                        if pi_is_http_404(tout) or (
                            texit == 22 and re.search(r"\b(?:curl|wget|fetch)\b", tcmd, re.I)
                        ):
                            rc = pi_stop("http_404", f"step {pi_steps}: {tcmd[:120]} exit={texit} -> {tout[:160]}")
                            if rc is not None:
                                return rc
                            break
                    if pi_steps >= PI_MAX_STEPS:
                        rc = pi_stop("max_steps", f"executed {pi_steps}/{PI_MAX_STEPS} live call")
                        if rc is not None:
                            return rc
                        continue
            if tools:
                extra = " | ".join(f"$ {t.get('cmd')} => exit={t.get('exit')} {str(t.get('output',''))[:300]}" for t in tools[:2])
                last_output = ("OUTPUT: " + out[:240] + "\nTOOL RESULTS: " + extra)[:1200]
            else:
                last_output = out[:900]
            try:
                append_jsonl(JOURNAL_PATH, {
                    "turn": self.turn,
                    "source": source,
                    "goal": pi_goal or "",
                    "verb": pi_verb,
                    "pi_step": pi_steps,
                    "max_steps": PI_MAX_STEPS,
                    "output": out[:1000],
                    "compacted": bool(ctx.get("compacted")),
                    "invented_tools": len(rec.get("invented_tools") or []),
                    "ts": int(time.time()),
                })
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
