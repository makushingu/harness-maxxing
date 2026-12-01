"""Local models (the Local models page, config `local_models_feature`, off by default): every AI model that runs on
this server, found by a scan, one address and API keys to use the served ones from anywhere this Harness answers, and
the voice models Harness itself uses (dictation, reading aloud: voice.py, tts.py), shown on the same page.

- Scan: Ollama (`/api/tags`, `/api/ps`, OLLAMA_URL), the usual ports of OpenAI-compatible servers on 127.0.0.1
  (LocalAI / llama.cpp 8080, LM Studio 1234, vLLM 8000...: `/v1/models`), and the servers of `local_models_backends`.
  What a model does (`kind`: text, image, embeddings, voice) comes from `/v1/models/capabilities` when the server has
  it (LocalAI), else from its name.
- Installing an engine, downloading or removing a model is not done here: the page opens a session that does it (skill
  maxxing-local-models), free to pick the engine that suits the machine. This module only reads.
- Gateway (api/local_models.py): /api/local-models/v1/<path>, public, the key is the permission. The request goes to
  the server that has the `model` of its body. The engines' own admin routes (pull, delete) are never exposed.
- Keys: `<state>/local_models.json` keeps only their SHA-256 (0600). The default key is created when the feature is
  first used; its value goes to the Keys vault as LOCAL_MODELS_API_KEY (sessions, crons and scripts read it).
"""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import logging
import os
import platform
import secrets as _rand
import shutil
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
# OpenAI-compatible servers looked for on this machine (127.0.0.1 only): port -> name shown
PROBE_PORTS = {8080: "LocalAI / llama.cpp", 1234: "LM Studio", 9931: "llama.cpp", 8000: "vLLM", 8090: "LocalAI"}
# What a model does, from the capabilities a server reports (LocalAI's /v1/models/capabilities)
KIND_OF_CAP = {"image": "image", "video": "image", "embeddings": "embeddings", "rerank": "embeddings",
               "tts": "voice", "transcript": "voice", "sound_generation": "voice"}
LIST_TTL = 5.0
# The Suggestions card of the page (installed by a session, which may adjust): one list, refreshed with the releases.
# `gb`: download size (weights + encoders), `engine`: the usual one for it, `use`: the label shown.
SUGGESTIONS = [
    {"name": "qwen3:0.6b", "kind": "text", "gb": 0.5, "use": "tiny", "engine": "Ollama"},
    {"name": "llama3.2:3b", "kind": "text", "gb": 2.0, "use": "chat", "engine": "Ollama"},
    {"name": "qwen3:4b", "kind": "text", "gb": 2.5, "use": "chat", "engine": "Ollama"},
    {"name": "qwen2.5-coder:7b", "kind": "text", "gb": 4.7, "use": "code", "engine": "Ollama"},
    {"name": "qwen3:8b", "kind": "text", "gb": 5.2, "use": "chat", "engine": "Ollama"},
    {"name": "nomic-embed-text", "kind": "embeddings", "gb": 0.3, "use": "embeddings", "engine": "Ollama"},
    {"name": "sd-1.5-ggml", "kind": "image", "gb": 1.6, "use": "light", "engine": "LocalAI"},
    {"name": "flux.2-klein-4b", "kind": "image", "gb": 5.3, "use": "quality", "engine": "LocalAI"},
    {"name": "Z-Image-Turbo", "kind": "image", "gb": 6.7, "use": "quality", "engine": "LocalAI"},
]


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
    return {"ram_gb": round(ram, 1), "gpu": gpu, "os": platform.system().lower(), "cpus": os.cpu_count() or 0}


def suggestions(ram_gb: float, have: set[str]) -> list[dict]:
    """SUGGESTIONS with `fits` (the memory holds it: about 1.6x its size + 1 GB) and `installed` (found by the scan)."""
    norm = {h.lower().removesuffix(":latest") for h in have}
    return [{**x, "fits": not ram_gb or x["gb"] * 1.6 + 1 <= ram_gb, "installed": x["name"].lower() in norm}
            for x in SUGGESTIONS]


def kind_of(model_id: str, caps: list[str] | None = None) -> str:
    """text, image, embeddings or voice: from the server's capabilities when it gives them, else from the name."""
    for c in caps or []:
        if c in KIND_OF_CAP:
            return KIND_OF_CAP[c]
    n = model_id.lower()
    if "embed" in n or "rerank" in n:
        return "embeddings"
    if any(w in n for w in ("whisper", "piper", "kokoro", "tts")):
        return "voice"
    if any(w in n for w in ("stable-diffusion", "sd-1.5", "sdxl", "flux", "z-image")):
        return "image"
    return "text"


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
        models.append({"id": m["name"], "server": "ollama", "source": "Ollama", "base": base, "kind": kind_of(m["name"]),
                       "size": m.get("size") or 0, "family": d.get("family", ""),
                       "params": d.get("parameter_size", ""), "quant": d.get("quantization_level", ""),
                       "loaded": m["name"] in loaded})
    return info, models


async def _openai(client: httpx.AsyncClient, base: str, source: str) -> list[dict] | None:
    data, caps = await asyncio.gather(_get(client, f"{base}/v1/models"), _get(client, f"{base}/v1/models/capabilities"))
    if not isinstance(data, dict) or not isinstance(data.get("data"), list):
        return None
    by_id = {c["id"]: c.get("capabilities") or [] for c in (caps or {}).get("data", [])
             if isinstance(caps, dict) and isinstance(c, dict) and isinstance(c.get("id"), str)}
    out = []
    for m in data["data"]:
        if isinstance(m, dict) and isinstance(m.get("id"), str) and m["id"]:
            out.append({"id": m["id"], "server": "openai", "source": source, "base": base, "size": 0,
                        "kind": kind_of(m["id"], by_id.get(m["id"])),
                        "family": "", "params": "", "quant": "", "loaded": None})
    return out


async def discover(fresh: bool = False) -> dict:
    """{ollama: {...}, models: [...], servers: [{source, base, ok, count, added}]} (cached LIST_TTL seconds)."""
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
                "added": False}] if info["installed"] else []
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


# ---- the voice models of Harness (dictation, reading aloud): shown, managed in Settings -> Voice -----------
def harness_voice() -> dict:
    out: dict[str, Any] = {"dictation": None, "reading": None}
    try:
        from . import voice
        v = voice.status()
        loc = v.get("local") or {}
        out["dictation"] = {"engine": (v.get("settings") or {}).get("engine", "off"), "ready": bool(v.get("ready")),
                            "installed": bool(loc.get("installed")), "loaded": loc.get("loaded"),
                            "model": (v.get("settings") or {}).get("model"),
                            "models": loc.get("models") or [], "install": v.get("install")}
    except Exception:  # noqa: BLE001 - the page still shows the rest
        log.exception("voice status")
    try:
        from . import tts
        t = tts.status()
        names = {c["id"]: c for c in t.get("catalogue") or []}
        out["reading"] = {"engine": t.get("engine", "piper"), "ready": bool(t.get("ready")),
                          "voices": [{"id": v, "name": names.get(v, {}).get("name", v), "lang": names.get(v, {}).get("lang", "")}
                                     for v in t.get("voices") or []], "install": t.get("install")}
    except Exception:  # noqa: BLE001
        log.exception("tts status")
    return out


# ---- status (the page) --------------------------------------------------------------------------
async def status() -> dict:
    on = enabled()
    out: dict[str, Any] = {"on": on, **urls(), "vault_key": VAULT_KEY}
    if not on:
        return out
    await asyncio.to_thread(ensure_default_key)
    d = await discover()
    out.update(models=[{k: v for k, v in x.items() if k != "base"} for x in d["models"]],
               servers=d["servers"], backends=backends(), keys=list_keys(), machine=(m := machine()),
               suggestions=suggestions(m["ram_gb"], {x["id"] for x in d["models"]}),
               voice=await asyncio.to_thread(harness_voice))
    return out
