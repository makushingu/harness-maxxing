"""Local models (Settings -> Local models, config `local_models_feature`, off by default): the AI models that run on
this server (Ollama, and any OpenAI-compatible server on this machine or added by hand), one address and API keys to
use them from anywhere this Harness answers.

- Discovery: Ollama (`/api/tags`, `/api/ps`, OLLAMA_URL), the usual ports of LM Studio / llama.cpp / vLLM on
  127.0.0.1 (`/v1/models`), and the servers of `local_models_backends` (OpenAI-compatible base URLs).
- Gateway (api/local_models.py): /api/local-models/v1/<path>, public, the key is the permission. The request goes to
  the server that has the `model` of its body. Ollama's own admin routes (pull, delete) are never exposed.
- Keys: `<state>/local_models.json` keeps only their SHA-256 (0600). The default key is created when the feature is
  first used; its value goes to the Keys vault as LOCAL_MODELS_API_KEY (sessions, crons and scripts read it).
- Install (Linux, root): Ollama's official script in a transient unit; else the command to run by hand.
"""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
import os
import platform
import secrets as _rand
import shutil
import subprocess
import threading
import time
from pathlib import Path
from typing import Any

import httpx

from . import config

log = logging.getLogger("maxxing.local_models")

VAULT_KEY = "LOCAL_MODELS_API_KEY"
KEY_PREFIX = "hm-local-"
MAX_KEYS = 50
MAX_BACKENDS = 20
GATEWAY = "/api/local-models/v1"
INSTALL_UNIT = "maxxing-ollama-install"
INSTALL_CMD = "curl -fsSL https://ollama.com/install.sh | sh"
MAC_DOWNLOAD = "https://ollama.com/download"
LIBRARY = "https://ollama.com/library"
# OpenAI-compatible servers looked for on this machine (127.0.0.1 only): port -> name shown
PROBE_PORTS = {1234: "LM Studio", 8080: "llama.cpp", 9931: "llama.cpp", 8000: "vLLM"}
# Models offered in "Add a model" (Ollama library names), with their download size in GB
SUGGESTIONS = [
    {"name": "qwen3:0.6b", "gb": 0.5, "use": "tiny"},
    {"name": "llama3.2:3b", "gb": 2.0, "use": "chat"},
    {"name": "qwen3:4b", "gb": 2.5, "use": "chat"},
    {"name": "gemma3:4b", "gb": 3.3, "use": "images"},
    {"name": "qwen2.5-coder:7b", "gb": 4.7, "use": "code"},
    {"name": "qwen3:8b", "gb": 5.2, "use": "chat"},
    {"name": "nomic-embed-text", "gb": 0.3, "use": "embeddings"},
]
LIST_TTL = 5.0


def enabled() -> bool:
    return bool(config.load_config().get("local_models_feature", False))


def ollama_url() -> str:
    url = os.environ.get("MAXXING_OLLAMA_URL") or os.environ.get("OLLAMA_HOST") or "http://127.0.0.1:11434"
    if "://" not in url:
        url = "http://" + url
    host = url.split("://", 1)[1]
    if host.startswith("0.0.0.0"):
        url = url.replace("0.0.0.0", "127.0.0.1", 1)
    if ":" not in host.split("/")[0]:
        url = url.rstrip("/") + ":11434"
    return url.rstrip("/")


# ---- addresses --------------------------------------------------------------------------------
def urls() -> dict:
    """`url`: the public address (Settings -> General public URL), `local_url`: the one sessions on this server use."""
    base = (config.load_config().get("public_url") or "").rstrip("/")
    return {"url": f"{base}{GATEWAY}" if base else "",
            "local_url": f"http://{config.local_host()}:{config.local_port()}{GATEWAY}"}


# ---- keys ---------------------------------------------------------------------------------------
_lock = threading.Lock()
_used: dict[str, float] = {}          # key id -> last use (written to the file at most once a minute)
_used_saved = 0.0


def _path() -> Path:
    return config.STATE / "local_models.json"


def _load() -> dict:
    data = config.read_json(_path(), {}) or {}
    if not isinstance(data, dict):
        data = {}
    data.setdefault("keys", [])
    return data


def _save(data: dict) -> None:
    config.write_json(_path(), data, mode=0o600)


def _hash(key: str) -> str:
    return hashlib.sha256(key.encode()).hexdigest()


def _public_key(k: dict) -> dict:
    return {"id": k["id"], "name": k.get("name", ""), "hint": k.get("hint", ""), "default": bool(k.get("default")),
            "created": k.get("created", 0), "last_used": max(k.get("last_used") or 0, _used.get(k["id"], 0)) or None}


def list_keys() -> list[dict]:
    return [_public_key(k) for k in _load()["keys"]]


def _new_value() -> str:
    return KEY_PREFIX + _rand.token_urlsafe(32)


def create_key(name: str, default: bool = False) -> tuple[dict, str]:
    """A new key: (its public record, its value: shown once, except the default key kept in the vault)."""
    name = (name or "").strip()[:60] or ("default" if default else "key")
    value = _new_value()
    with _lock:
        data = _load()
        if len(data["keys"]) >= MAX_KEYS:
            raise ValueError("too_many_keys")
        if default:
            data["keys"] = [k for k in data["keys"] if not k.get("default")]
        k = {"id": _rand.token_hex(4), "name": name, "hash": _hash(value), "hint": value[-4:],
             "default": default, "created": int(time.time()), "last_used": None}
        data["keys"].append(k)
        _save(data)
    if default:
        config.set_secret(VAULT_KEY, value)
    return _public_key(k), value


def ensure_default_key() -> None:
    """The default key exists once the feature is used (and its value is in the vault)."""
    data = _load()
    if not any(k.get("default") for k in data["keys"]):
        create_key("default", default=True)


def default_key_value() -> str:
    """The default key from the vault, if it still matches (empty when it was changed or removed there)."""
    value = config.get_secret(VAULT_KEY, "")
    d = next((k for k in _load()["keys"] if k.get("default")), None)
    return value if d and value and hmac.compare_digest(_hash(value), d["hash"]) else ""


def revoke_key(kid: str) -> bool:
    with _lock:
        data = _load()
        gone = [k for k in data["keys"] if k["id"] == kid]
        if not gone:
            return False
        data["keys"] = [k for k in data["keys"] if k["id"] != kid]
        _save(data)
    if gone[0].get("default") and config.get_secret(VAULT_KEY, ""):
        config.set_secret(VAULT_KEY, "")
    return True


def check_key(value: str) -> str | None:
    """The id of the key `value`, or None."""
    global _used_saved
    if not value or not value.startswith(KEY_PREFIX) or len(value) > 200:
        return None
    h = _hash(value)
    for k in _load()["keys"]:
        if hmac.compare_digest(h, k.get("hash", "")):
            now = time.time()
            _used[k["id"]] = now
            if now - _used_saved > 60:
                _used_saved = now
                _flush_used()
            return k["id"]
    return None


def _flush_used() -> None:
    try:
        with _lock:
            data = _load()
            for k in data["keys"]:
                if k["id"] in _used:
                    k["last_used"] = int(_used[k["id"]])
            _save(data)
    except Exception:  # noqa: BLE001 - a last-use date is not worth failing a request
        log.exception("could not save the last use of the local model keys")


# ---- other servers ------------------------------------------------------------------------------
def backends() -> list[str]:
    raw = config.load_config().get("local_models_backends") or []
    return [str(u) for u in raw if isinstance(u, str)][:MAX_BACKENDS]


def clean_backend(url: str) -> str:
    """An OpenAI-compatible base URL (http(s)://host[:port][/path], without the final /v1)."""
    u = (url or "").strip().rstrip("/")
    if not u.startswith(("http://", "https://")) or len(u) > 300 or any(c in u for c in " \t\r\n\"'<>"):
        raise ValueError("bad_url")
    if u.endswith("/v1"):
        u = u[:-3]
    return u


def set_backends(items: list[str]) -> list[str]:
    out: list[str] = []
    for u in items[:MAX_BACKENDS]:
        c = clean_backend(u)
        if c not in out:
            out.append(c)
    config.update_config(local_models_backends=out)
    return out


# ---- machine -----------------------------------------------------------------------------------
def machine() -> dict:
    ram = 0.0
    try:
        ram = os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES") / 1e9
    except (ValueError, OSError, AttributeError):
        pass
    gpu = bool(shutil.which("nvidia-smi") or os.path.exists("/dev/kfd")) or (
        platform.system() == "Darwin" and platform.machine() == "arm64")
    return {"ram_gb": round(ram, 1), "gpu": gpu, "os": platform.system().lower()}


def suggestions(ram_gb: float) -> list[dict]:
    return [{**s, "fits": not ram_gb or s["gb"] * 1.6 + 1 <= ram_gb} for s in SUGGESTIONS]


# ---- discovery ---------------------------------------------------------------------------------
_cache: dict[str, Any] = {"at": 0.0, "data": None}


async def _get(client: httpx.AsyncClient, url: str) -> Any:
    try:
        r = await client.get(url)
        return r.json() if r.status_code == 200 else None
    except (httpx.HTTPError, ValueError):
        return None


async def _ollama(client: httpx.AsyncClient) -> tuple[dict, list[dict]]:
    base = ollama_url()
    ver, tags, ps = await asyncio.gather(_get(client, f"{base}/api/version"), _get(client, f"{base}/api/tags"),
                                         _get(client, f"{base}/api/ps"))
    installed = bool(ver) or bool(shutil.which("ollama"))
    info = {"installed": installed, "running": bool(ver), "version": (ver or {}).get("version", ""),
            "url": base}
    loaded = {m.get("name") for m in (ps or {}).get("models", []) if isinstance(m, dict)}
    models = []
    for m in (tags or {}).get("models", []) if isinstance(tags, dict) else []:
        if not isinstance(m, dict) or not m.get("name"):
            continue
        d = m.get("details") or {}
        models.append({"id": m["name"], "server": "ollama", "source": "Ollama", "base": base,
                       "size": m.get("size") or 0, "family": d.get("family", ""),
                       "params": d.get("parameter_size", ""), "quant": d.get("quantization_level", ""),
                       "loaded": m["name"] in loaded, "removable": True})
    return info, models


async def _openai(client: httpx.AsyncClient, base: str, source: str) -> list[dict] | None:
    data = await _get(client, f"{base}/v1/models")
    if not isinstance(data, dict) or not isinstance(data.get("data"), list):
        return None
    out = []
    for m in data["data"]:
        if isinstance(m, dict) and isinstance(m.get("id"), str) and m["id"]:
            out.append({"id": m["id"], "server": "openai", "source": source, "base": base, "size": 0,
                        "family": "", "params": "", "quant": "", "loaded": None, "removable": False})
    return out


async def discover(fresh: bool = False) -> dict:
    """{ollama: {...}, models: [...], servers: [{source, base, ok, count}]} (cached LIST_TTL seconds)."""
    if not fresh and _cache["data"] and time.monotonic() - _cache["at"] < LIST_TTL:
        return _cache["data"]
    own = config.local_port()
    probes = [(f"http://127.0.0.1:{p}", f"{n} (port {p})") for p, n in PROBE_PORTS.items() if p != own]
    added = [(u, u) for u in backends()]
    async with httpx.AsyncClient(timeout=httpx.Timeout(2.5, connect=0.8)) as client:
        results = await asyncio.gather(_ollama(client), *[_openai(client, b, s) for b, s in probes + added])
    info, models = results[0]
    seen = {m["id"] for m in models}
    servers = [{"source": "Ollama", "base": info["url"], "ok": info["running"], "count": len(models),
                "added": False}]
    for (base, source), found in zip(probes + added, results[1:]):
        is_added = (base, source) in added
        if found is None and not is_added:
            continue                                 # nothing on that port
        for m in found or []:
            if m["id"] not in seen:
                seen.add(m["id"])
                models.append(m)
        servers.append({"source": source, "base": base, "ok": found is not None, "count": len(found or []),
                        "added": is_added})
    data = {"ollama": info, "models": models, "servers": servers}
    _cache.update(at=time.monotonic(), data=data)
    return data


def forget() -> None:
    _cache.update(at=0.0, data=None)


async def route(model: str) -> dict | None:
    """The model `model` (with its server's base URL), looked up again once when it is not known."""
    for fresh in (False, True):
        for m in (await discover(fresh))["models"]:
            if m["id"] == model:
                return m
    return None


# ---- Ollama: install, pull, delete -------------------------------------------------------------
_pulls: dict[str, dict] = {}
_install: dict[str, Any] = {"proc": None, "started": 0.0, "error": ""}


def install_log() -> Path:
    return config.STATE / "local_models_install.log"


def install_state() -> dict:
    """{running, error, log (last lines), command (to run by hand when we cannot)}."""
    running = False
    p = _install.get("proc")
    if p is not None:
        running = p.poll() is None
    elif _install["started"] and shutil.which("systemctl"):
        r = subprocess.run(["systemctl", "is-active", INSTALL_UNIT], capture_output=True, text=True)
        running = r.stdout.strip() in ("active", "activating")
    tail = ""
    try:
        tail = "\n".join(install_log().read_text(errors="replace").splitlines()[-8:])
    except OSError:
        pass
    return {"running": running, "error": _install["error"], "log": tail, "command": INSTALL_CMD,
            "download": MAC_DOWNLOAD}


def start_install() -> dict:
    """Ollama's official install script (Linux, root). Else {"manual": True}: the user runs the command."""
    if platform.system() != "Linux" or not hasattr(os, "geteuid") or os.geteuid() != 0 \
            or os.environ.get("MAXXING_SPAWN") == "direct":
        return {"manual": True, **install_state()}
    if install_state()["running"]:
        return install_state()
    _install.update(error="", started=time.time(), proc=None)
    shell = f"{INSTALL_CMD} > {install_log()} 2>&1"
    if shutil.which("systemd-run"):
        r = subprocess.run(["systemd-run", "--collect", "--quiet", "--unit", INSTALL_UNIT, "sh", "-c", shell],
                           capture_output=True, text=True)
        if r.returncode != 0:
            _install["error"] = (r.stderr or "systemd-run failed").strip()[:300]
    else:
        _install["proc"] = subprocess.Popen(["sh", "-c", shell], start_new_session=True)
    forget()
    return install_state()


def pulls() -> dict:
    return {k: dict(v) for k, v in _pulls.items()}


def clean_model_name(name: str) -> str:
    n = (name or "").strip()
    if not n or len(n) > 200 or not all(c.isalnum() or c in "._-:/@" for c in n):
        raise ValueError("bad_model")
    return n


async def pull(name: str) -> None:
    """Download `name` with Ollama; progress in pulls() (kept 10 minutes after the end)."""
    st = _pulls[name] = {"status": "starting", "completed": 0, "total": 0, "error": "", "done": False,
                         "at": time.time()}
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(None, connect=5)) as client:
            async with client.stream("POST", f"{ollama_url()}/api/pull", json={"model": name, "stream": True}) as r:
                if r.status_code != 200:
                    st["error"] = (await r.aread()).decode(errors="replace")[:300] or f"HTTP {r.status_code}"
                    return
                async for line in r.aiter_lines():
                    try:
                        ev = json.loads(line)
                    except ValueError:
                        continue
                    if ev.get("error"):
                        st["error"] = str(ev["error"])[:300]
                        return
                    st["status"] = str(ev.get("status", ""))[:80]
                    if ev.get("total"):
                        st["total"], st["completed"] = ev["total"], ev.get("completed", 0)
    except httpx.HTTPError as e:
        st["error"] = f"Ollama is not answering ({e.__class__.__name__})"
    finally:
        st["done"], st["at"] = True, time.time()
        forget()
        for k in [k for k, v in _pulls.items() if v["done"] and time.time() - v["at"] > 600]:
            _pulls.pop(k, None)


async def delete(name: str) -> bool:
    async with httpx.AsyncClient(timeout=30) as client:
        try:
            r = await client.request("DELETE", f"{ollama_url()}/api/delete", json={"model": name})
        except httpx.HTTPError:
            return False
    forget()
    return r.status_code == 200


# ---- status (the page) --------------------------------------------------------------------------
async def status() -> dict:
    on = enabled()
    out: dict[str, Any] = {"on": on, **urls(), "vault_key": VAULT_KEY, "library": LIBRARY}
    if not on:
        return out
    await asyncio.to_thread(ensure_default_key)
    d = await discover()
    m = machine()
    out.update(ollama=d["ollama"], models=[{k: v for k, v in x.items() if k != "base"} for x in d["models"]],
               servers=d["servers"], backends=backends(), keys=list_keys(), machine=m,
               suggestions=suggestions(m["ram_gb"]), pulls=pulls(), install=install_state())
    return out
