"""Local models (the Local models page, config `local_models_feature`, off by default): every AI model that runs on
this server, found by a scan, with one address and API keys to use them from anywhere this Harness answers: the
models of the engines (Ollama, LocalAI, any OpenAI-compatible server) and the voice models of Harness itself
(dictation: voice.py, reading aloud: tts.py), served the same way.

- Scan: Ollama (`/api/tags`, `/api/ps`, OLLAMA_URL), the usual ports of OpenAI-compatible servers on 127.0.0.1
  (LocalAI / llama.cpp 8080, LM Studio 1234, vLLM 8000...: `/v1/models`), and the servers of `local_models_backends`.
  What a model does (`kind`, one of KINDS) comes from the capabilities the server reports (LocalAI's
  `/v1/models/capabilities`, Ollama's `/api/show`), else from its name.
- Installing an engine, downloading or removing a model is not done here: the page opens a session that does it (skill
  maxxing-local-models), free to pick the engine that suits the machine. This module only reads.
- Gateway (api/local_models.py): /api/local-models/v1/<path>, public, the key is the permission. The request goes to
  the server that has the `model` of its body; `harness/...` models (audio/transcriptions, audio/speech) are run
  here. The engines' own admin routes (pull, delete) are never exposed.
- Keys: `<state>/local_models.json` keeps only their SHA-256 (0600). The default key is created when the feature is
  first used; its value goes to the Keys vault as LOCAL_MODELS_API_KEY (sessions, crons and scripts read it).
"""
from __future__ import annotations

import asyncio
import contextlib
import fcntl
import hashlib
import hmac
import logging
import os
import platform
import re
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
PROBE_PORTS = {8080: "LocalAI / llama.cpp", 1234: "LM Studio", 9931: "llama.cpp", 8000: "vLLM / Speaches", 8090: "LocalAI"}
# What a model does (`kind`), from the capabilities a server reports (LocalAI's /v1/models/capabilities, Ollama's
# /api/show): the first match wins, a model with capabilities but none of these is a text model.
KINDS = ("text", "vision", "embeddings", "image", "transcript", "tts", "video")
CAP_KIND = (("video", "video"), ("image", "image"), ("upscale", "image"), ("transcript", "transcript"),
            ("tts", "tts"), ("sound_generation", "tts"), ("embeddings", "embeddings"), ("embedding", "embeddings"),
            ("rerank", "embeddings"), ("vision", "vision"))
# Speech models by name, for servers that do not say what a model does (vLLM, Speaches, LM Studio...).
STT_WORDS = ("whisper", "parakeet", "canary", "voxtral", "moonshine", "sensevoice", "granite-speech", "transcribe",
             "stt-", "-stt", "asr-", "-asr")
TTS_WORDS = ("piper", "kokoro", "tts", "bark", "chatterbox", "orpheus", "vibevoice")
CODE_WORDS = ("coder", "code", "codestral", "devstral", "starcoder")
LIST_TTL = 5.0
HARNESS = "harness/"                 # the voice models of Harness itself (voice.py, tts.py), served by the gateway too
# Names some clients send whatever the server: served by the voice of Harness when no engine has a model of that name
AUDIO_ALIASES = {"whisper-1": "transcript", "gpt-4o-transcribe": "transcript", "gpt-4o-mini-transcribe": "transcript",
                 "tts-1": "tts", "tts-1-hd": "tts", "gpt-4o-mini-tts": "tts"}
AUDIO_TYPES = {"mp3": "audio/mpeg", "opus": "audio/ogg", "aac": "audio/aac", "flac": "audio/flac", "wav": "audio/wav",
               "pcm": "audio/pcm"}
# The Suggestions cards of the page (installed by a session, which may adjust): one list, refreshed with the releases.
# `gb`: download size (weights + encoders), `engine`: the usual one for it, `use`: the label shown.
SUGGESTIONS = [
    {"name": "qwen3:0.6b", "kind": "text", "gb": 0.5, "use": "tiny", "engine": "Ollama"},
    {"name": "llama3.2:3b", "kind": "text", "gb": 2.0, "use": "chat", "engine": "Ollama"},
    {"name": "qwen3:4b", "kind": "text", "gb": 2.5, "use": "chat", "engine": "Ollama"},
    {"name": "qwen2.5-coder:7b", "kind": "text", "gb": 4.7, "use": "code", "engine": "Ollama"},
    {"name": "qwen3:8b", "kind": "text", "gb": 5.2, "use": "chat", "engine": "Ollama"},
    {"name": "moondream", "kind": "vision", "gb": 1.7, "use": "tiny", "engine": "Ollama"},
    {"name": "qwen2.5vl:3b", "kind": "vision", "gb": 3.2, "use": "vision", "engine": "Ollama"},
    {"name": "gemma3:4b", "kind": "vision", "gb": 3.3, "use": "vision", "engine": "Ollama"},
    {"name": "nomic-embed-text", "kind": "embeddings", "gb": 0.3, "use": "embeddings", "engine": "Ollama"},
    {"name": "bge-m3", "kind": "embeddings", "gb": 1.2, "use": "multilingual", "engine": "Ollama"},
    {"name": "bge-reranker-v2-m3", "kind": "embeddings", "gb": 0.6, "use": "rerank", "engine": "LocalAI"},
    {"name": "sd-1.5-ggml", "kind": "image", "gb": 1.6, "use": "light", "engine": "LocalAI"},
    {"name": "flux.2-klein-4b", "kind": "image", "gb": 5.3, "use": "quality", "engine": "LocalAI"},
    {"name": "Z-Image-Turbo", "kind": "image", "gb": 6.7, "use": "quality", "engine": "LocalAI"},
    {"name": "harness/whisper-small", "kind": "transcript", "gb": 0.5, "use": "fast", "engine": "Harness"},
    {"name": "harness/whisper-medium", "kind": "transcript", "gb": 1.5, "use": "accurate", "engine": "Harness"},
    {"name": "harness/piper", "kind": "tts", "gb": 0.2, "use": "fast", "engine": "Harness"},
    {"name": "kokoro", "kind": "tts", "gb": 0.4, "use": "quality", "engine": "LocalAI"},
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
_lock = threading.RLock()            # reentrant: ensure_default_key holds it around create_key
_held = 0                            # (under _lock) depth of _locked(): the file lock is taken once per thread
_used: dict[str, float] = {}          # key id -> last use (written to the file at most once a minute)
_used_saved = 0.0


def _path() -> Path:
    return config.STATE / "local_models.json"


@contextlib.contextmanager
def _locked():
    """Every read-modify-write of the keys file: _lock for this process's threads, a file lock for the others
    (`maxxing local-models create / revoke` runs in another process than the server)."""
    global _held
    with _lock:
        if _held:
            _held += 1
            try:
                yield
            finally:
                _held -= 1
            return
        _path().parent.mkdir(parents=True, exist_ok=True)
        with open(_path().with_suffix(".lock"), "a") as lk:
            fcntl.flock(lk, fcntl.LOCK_EX)
            _held = 1
            try:
                yield
            finally:
                _held = 0


def _load() -> dict:
    data = config.read_json(_path(), {}) or {}
    if not isinstance(data, dict):
        data = {}
    keys = data.get("keys")              # edited by hand or an old format: an odd entry never breaks the gateway
    data["keys"] = [k for k in keys if isinstance(k, dict) and isinstance(k.get("id"), str)] \
        if isinstance(keys, list) else []
    for k in data["keys"]:
        if not isinstance(k.get("hash"), str) or not re.fullmatch(r"[0-9a-f]{64}", k["hash"]):
            k["hash"] = ""                   # a hash typed by hand (non-ASCII...) never makes a check fail
        for f, empty in (("created", 0), ("last_used", None)):       # a date written as text never breaks the list
            if isinstance(k.get(f), bool) or not isinstance(k.get(f), (int, float)):
                k[f] = empty
    return data


def _save(data: dict) -> None:
    global _seen
    config.keep_damaged(_path())         # a file that did not parse was read as empty: keep its keys first
    config.write_json(_path(), data, mode=0o600)
    _seen = (None, [])


_seen: tuple = (None, [])            # (signature of the keys file, [(hash, id)]): the gateway checks a key per request


def _key_hashes() -> list[tuple[str, str]]:
    """The keys' hashes, read again only when the file changed (here or by the CLI, another process)."""
    global _seen
    try:
        st = _path().stat()
    except OSError:
        return []
    sig = (st.st_mtime_ns, st.st_size, st.st_ino)
    if sig != _seen[0]:
        _seen = (sig, [(k.get("hash", ""), k["id"]) for k in _load()["keys"]])
    return _seen[1]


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
    with _locked():
        data = _load()
        before = list(data["keys"])
        if default:                      # the new default key takes the place of the old one: never too many
            data["keys"] = [k for k in data["keys"] if not k.get("default")]
        if len(data["keys"]) >= MAX_KEYS:
            raise ValueError("too_many_keys")
        k = {"id": _rand.token_hex(4), "name": name, "hash": _hash(value), "hint": value[-4:],
             "default": default, "created": int(time.time()), "last_used": None}
        data["keys"].append(k)
        _save(data)
        if default:                      # under the lock: the vault and the stored hash always match
            try:
                config.set_secret(VAULT_KEY, value)
            except BaseException:
                data["keys"] = before    # the vault kept the old value: so does the file
                _save(data)
                raise
    return _public_key(k), value


def ensure_default_key() -> None:
    """The default key exists once the feature is used (and its value is in the vault)."""
    with _locked():                      # two first uses at once (page + CLI) make one default key
        if not any(k.get("default") and k["hash"] for k in _load()["keys"]):     # no hash: no key, made again
            with contextlib.suppress(ValueError):       # MAX_KEYS other keys: none until one is revoked
                create_key("default", default=True)


def default_key_value() -> str:
    """The default key from the vault, if it still matches (empty when it was changed or removed there)."""
    value = config.get_secret(VAULT_KEY, "")
    d = next((k for k in _load()["keys"] if k.get("default")), None)
    return value if d and value and hmac.compare_digest(_hash(value), d["hash"]) else ""


def revoke_key(kid: str) -> bool:
    with _locked():
        data = _load()
        gone = [k for k in data["keys"] if k["id"] == kid]
        if not gone:
            return False
        data["keys"] = [k for k in data["keys"] if k["id"] != kid]
        _save(data)
        value = config.get_secret(VAULT_KEY, "")     # under the lock, and only its own value: never a newer default key
        if gone[0].get("default") and value and hmac.compare_digest(_hash(value), gone[0]["hash"]):
            config.set_secret(VAULT_KEY, "")
    return True


def check_key(value: str) -> str | None:
    """The id of the key `value`, or None."""
    global _used_saved
    if not value or not value.startswith(KEY_PREFIX) or len(value) > 200:
        return None
    h = _hash(value)
    for kh, kid in _key_hashes():
        if hmac.compare_digest(h, kh):
            now = time.time()
            _used[kid] = now
            if now - _used_saved > 60:
                _used_saved = now
                _flush_used()
            return kid
    return None


def _flush_used() -> None:
    try:
        with _locked():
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
    if isinstance(raw, str):                 # one address written by hand as text, not a list
        raw = [raw]
    return [u for u in raw if isinstance(u, str)][:MAX_BACKENDS] if isinstance(raw, list) else []


def clean_backend(url: str) -> str:
    """An OpenAI-compatible base URL (http(s)://host[:port][/path], without the final /v1)."""
    u = (url or "").strip().rstrip("/")
    if not u.startswith(("http://", "https://")) or len(u) > 300 or any(c in u for c in " \t\r\n\"'<>"):
        raise ValueError("bad_url")
    from urllib.parse import urlsplit
    try:
        host = urlsplit(u).hostname
    except ValueError:
        host = None
    if not host:                             # http:///x: saved, then never reachable
        raise ValueError("bad_url")
    if u.endswith("/v1"):
        u = u[:-3]
    return u


def _shown(url: str) -> str:
    """An engine's address without the login written in it (`http://user:pass@host`): what key holders may see."""
    from urllib.parse import urlsplit, urlunsplit
    p = urlsplit(url)
    return urlunsplit(p._replace(netloc=p.netloc.rsplit("@", 1)[1])) if "@" in p.netloc else url


def _where(url: str) -> tuple[str, int]:
    """(host, port) of an address: lower case, without a login or a final dot, the scheme's port when none."""
    from urllib.parse import urlsplit
    p = urlsplit(url)
    try:
        port = p.port or (443 if p.scheme == "https" else 80)
    except ValueError:
        port = -1
    return (p.hostname or "").rstrip(".").lower(), port


def _loopback(host: str) -> bool:
    """`host` is this machine (127.x, ::1, 0.0.0.0, an IPv4 written short or mapped in IPv6, a name that resolves so)."""
    import ipaddress
    import socket
    if not host:
        return False
    try:
        addrs = {ai[4][0] for ai in socket.getaddrinfo(host, None)}
    except (OSError, UnicodeError):
        return False
    for a in addrs:
        ip = ipaddress.ip_address(a.split("%", 1)[0])
        ip = getattr(ip, "ipv4_mapped", None) or ip
        if ip.is_loopback or ip.is_unspecified:
            return True
    return False


def _is_own(url: str) -> bool:
    """An engine at this address would be the gateway calling itself (this server's port here, or its public URL)."""
    host, port = _where(url)
    public = (config.load_config().get("public_url") or "").strip()
    if public and (host, port) == _where(public):
        return True
    return port == config.local_port() and (host == config.local_host().lower() or _loopback(host))


def set_backends(items: list[str]) -> list[str]:
    out: list[str] = []
    saved = set()
    for b in backends():
        try:
            saved.add(clean_backend(b))
        except ValueError:
            pass
    for u in items[:MAX_BACKENDS]:
        c = clean_backend(u)
        if c not in saved and _is_own(c):   # kept as it was saved: only a new address is refused
            raise ValueError("bad_url")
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
    """One of KINDS: from the server's capabilities when it gives them, else from the name."""
    if caps and isinstance(caps, list):
        return next((k for c, k in CAP_KIND if c in caps), "text")
    n = model_id.lower()
    if any(w in n for w in ("embed", "rerank", "bge-", "e5-")):
        return "embeddings"
    if any(w in n for w in STT_WORDS):
        return "transcript"
    if any(w in n for w in TTS_WORDS):
        return "tts"
    if any(w in n for w in ("video", "ltx-", "wan2")):
        return "video"
    if any(w in n for w in ("stable-diffusion", "sd-1.5", "sdxl", "flux", "z-image")):
        return "image"
    if any(w in n for w in ("llava", "-vl", "vl:", "vision", "moondream", "minicpm-v")):
        return "vision"
    return "text"


def _model(mid: str, source: str, base: str, server: str, kind: str, **kw: Any) -> dict:
    out = {"id": mid, "server": server, "source": source, "base": base, "kind": kind, "size": 0, "family": "",
           "params": "", "quant": "", "loaded": None, "used": False,
           "code": kind in ("text", "vision") and any(w in mid.lower() for w in CODE_WORDS)}
    out.update(kw)
    return out


# ---- discovery ---------------------------------------------------------------------------------
_cache: dict[str, Any] = {"at": 0.0, "data": None}


async def _get(client: httpx.AsyncClient, url: str) -> Any:
    try:
        r = await client.get(url)
        data = r.json() if r.status_code == 200 else None
    except (httpx.HTTPError, ValueError):
        return None
    return data if isinstance(data, dict) else None    # every answer read here is an object: [1] or "x" is none


async def _caps(client: httpx.AsyncClient, base: str, name: str) -> list[str]:
    try:
        r = await client.post(f"{base}/api/show", json={"model": name})
        caps = r.json().get("capabilities") if r.status_code == 200 else None
    except (httpx.HTTPError, ValueError, AttributeError):
        caps = None
    return [c for c in caps if isinstance(c, str)] if isinstance(caps, list) else []


async def device_servers() -> list[dict]:
    """The model servers of the person's computers (Devices, Models function on): devices/models.py."""
    from . import devices
    if not devices.feature_on():
        return []
    from .devices import models as dm, store as dstore
    return dm.servers(await asyncio.to_thread(dstore.devices))


def client(timeout: httpx.Timeout, found: list[dict] | None = None) -> httpx.AsyncClient:
    """An httpx client that also reaches the model servers of devices (`found`: device_servers())."""
    if not found:
        return httpx.AsyncClient(timeout=timeout)
    from .devices import models as dm
    return httpx.AsyncClient(timeout=timeout, mounts=dm.mounts(found))


async def _ollama(client: httpx.AsyncClient, base: str | None = None, source: str = "Ollama",
                  prefix: str = "", **extra: Any) -> tuple[dict, list[dict]]:
    base = base or ollama_url()
    ver, tags, ps = await asyncio.gather(_get(client, f"{base}/api/version"), _get(client, f"{base}/api/tags"),
                                         _get(client, f"{base}/api/ps"))
    installed = bool(ver) or (not prefix and bool(shutil.which("ollama")))
    info = {"installed": installed, "running": bool(ver), "version": (ver or {}).get("version", ""),
            "url": base}
    running = (ps or {}).get("models")
    loaded = {m.get("name") for m in (running if isinstance(running, list) else []) if isinstance(m, dict)}
    listed = tags.get("models") if isinstance(tags, dict) else None
    found = [m for m in (listed if isinstance(listed, list) else [])
             if isinstance(m, dict) and isinstance(m.get("name"), str) and m["name"]]
    caps = await asyncio.gather(*[_caps(client, base, m["name"]) for m in found])
    models = []
    for m, c in zip(found, caps):
        d = m.get("details") if isinstance(m.get("details"), dict) else {}
        models.append(_model(prefix + m["name"], source, base, "ollama", kind_of(m["name"], c), size=m.get("size") or 0,
                             family=d.get("family", ""), params=d.get("parameter_size", ""),
                             quant=d.get("quantization_level", ""), loaded=m["name"] in loaded,
                             upstream=m["name"], **extra))
    return info, models


async def _openai(client: httpx.AsyncClient, base: str, source: str, prefix: str = "",
                  **extra: Any) -> list[dict] | None:
    data, caps = await asyncio.gather(_get(client, f"{base}/v1/models"), _get(client, f"{base}/v1/models/capabilities"))
    if not isinstance(data, dict) or not isinstance(data.get("data"), list):
        return None
    listed = caps.get("data") if isinstance(caps, dict) else None   # odd JSON (null, a number): names decide
    by_id = {c["id"]: [x for x in c["capabilities"] if isinstance(x, str)] if isinstance(c.get("capabilities"), list)
             else [] for c in (listed if isinstance(listed, list) else [])
             if isinstance(c, dict) and isinstance(c.get("id"), str)}
    out = []
    for m in data["data"]:
        if isinstance(m, dict) and isinstance(m.get("id"), str) and m["id"]:
            out.append(_model(prefix + m["id"], source, base, "openai", kind_of(m["id"], by_id.get(m["id"])),
                              upstream=m["id"], **extra))
    return out


async def _device(client: httpx.AsyncClient, srv: dict) -> list[dict] | None:
    """The models of one model server of a device, named `<device name>/<model>`."""
    prefix, extra = f"{srv['name']}/", {"device": srv["device"]}
    if srv["server"] == "ollama":
        info, models = await _ollama(client, srv["base"], srv["source"], prefix, **extra)
        return models if info["running"] else None
    return await _openai(client, srv["base"], srv["source"], prefix, **extra)


async def discover(fresh: bool = False) -> dict:
    """{ollama: {...}, models: [...], servers: [{source, base, ok, count, added}]} (cached LIST_TTL seconds). Calls
    at once share one scan (pages, gateway requests when the cache runs out)."""
    if not fresh and _cache["data"] and time.monotonic() - _cache["at"] < LIST_TTL:
        return _cache["data"]
    loop = asyncio.get_running_loop()
    task = _scans.get(loop)
    if task is None:
        task = _scans[loop] = loop.create_task(_scan(_gen))
        task.add_done_callback(lambda t: _scans.pop(loop, None) if _scans.get(loop) is t else None)
    return await asyncio.shield(task)        # one caller gone (a closed page) never stops the scan of the others


_scans: dict[asyncio.AbstractEventLoop, asyncio.Task] = {}
_gen = 0                             # forget() bumps it: a scan started before never fills the cache


async def _scan(gen: int) -> dict:
    own = config.local_port()
    probes = [(f"http://127.0.0.1:{p}", f"{n} (port {p})") for p, n in PROBE_PORTS.items() if p != own]
    added = [(u, _shown(u)) for u in backends()]     # source: shown to every key holder (owned_by, errors)
    devs = await device_servers()
    async with client(httpx.Timeout(4.0, connect=0.8), devs) as cl:
        results, on_devices = await asyncio.gather(            # engines and devices at the same time
            asyncio.gather(_ollama(cl), *[_openai(cl, b, s) for b, s in probes + added]),
            asyncio.gather(*[_device(cl, d) for d in devs], return_exceptions=True))
    for i, (srv, found) in enumerate(zip(devs, on_devices)):    # one odd device never hides every other model
        if isinstance(found, BaseException):
            log.warning("local models: device %s: %r", srv.get("device"), found)
            on_devices[i] = None
    own_voice = await asyncio.to_thread(harness_models)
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
    for srv, found in zip(devs, on_devices):
        for m in found or []:
            if m["id"] not in seen:
                seen.add(m["id"])
                models.append(m)
        servers.append({"source": srv["source"], "base": srv["base"], "ok": found is not None,
                        "count": len(found or []), "added": False, "device": srv["device"]})
    if own_voice:
        models += own_voice
        servers.append({"source": "Harness", "base": "", "ok": True, "count": len(own_voice), "added": False})
    data = {"ollama": info, "models": models, "servers": servers}
    if gen == _gen:
        _cache.update(at=time.monotonic(), data=data)
    return data


def forget() -> None:
    global _rescanned, _gen
    _cache.update(at=0.0, data=None)
    _scans.clear()
    _gen += 1
    _rescanned = 0.0


RESCAN_EVERY = 10.0                  # an unknown model looks again at most this often (a loop on a wrong name)
_rescanned = 0.0


async def route(model: str) -> dict | None:
    """The model `model` (with its server's base URL), looked up again once when it is not known; the usual OpenAI
    audio names (AUDIO_ALIASES) go to the voice of Harness when no engine has them."""
    global _rescanned
    for fresh in (False, True):
        if fresh:
            if time.monotonic() - _rescanned < RESCAN_EVERY:
                break
            _rescanned = time.monotonic()
        models = (await discover(fresh))["models"]
        for m in models:
            if m["id"] == model:
                return m
    if model in AUDIO_ALIASES:
        own = [m for m in models if m["server"] == "harness" and m["kind"] == AUDIO_ALIASES[model]]
        return next((m for m in own if m["used"]), own[-1] if own else None)
    return None


# ---- the voice models of Harness (dictation: voice.py, reading aloud: tts.py), listed and served like the others ----
def harness_models() -> list[dict]:
    """The Whisper models downloaded for dictation (once faster-whisper is installed) and Piper (once a voice is)."""
    out: list[dict] = []
    try:
        from . import voice
        if voice.local_installed():
            s = voice.settings()
            for name in voice.MODELS:
                if voice.model_present(name):
                    out.append(_model(f"{HARNESS}whisper-{name}", "Harness", "", "harness", "transcript",
                                      size=voice.MODEL_SIZE_MB[name] * 1_000_000, family="whisper",
                                      loaded=voice._model_name == name and voice._model is not None,
                                      used=s.get("engine") == "local" and s.get("model") == name))
    except Exception:  # noqa: BLE001 - the page still shows the rest
        log.exception("voice models")
    try:
        from . import tts
        voices = tts.installed_voices() if tts.piper_bin().is_file() else []
        if voices:
            out.append(_model(f"{HARNESS}piper", "Harness", "", "harness", "tts", family="piper", used=True,
                              voices=voices))
    except Exception:  # noqa: BLE001
        log.exception("tts voices")
    return out


def harness_transcribe(src: Path, model_id: str, language: str | None, fmt: str) -> tuple[str | dict, str]:
    """Blocking: /v1/audio/transcriptions with a Whisper model of Harness -> (body, media type). Raises VoiceError."""
    from . import voice
    out = voice.transcribe_file(src, language or None, engine="local", model=model_id.removeprefix(f"{HARNESS}whisper-"))
    if fmt == "text":
        return out["text"], "text/plain"
    if fmt == "verbose_json":
        return {"task": "transcribe", "text": out["text"], "language": out.get("language") or "",
                "duration": out.get("duration_s") or 0}, "application/json"
    return {"text": out["text"]}, "application/json"


def harness_speech(text: str, voice_id: str | None, speed: float, fmt: str) -> bytes:
    """Blocking: /v1/audio/speech with Piper -> the audio in `fmt` (AUDIO_TYPES). Raises VoiceError."""
    import subprocess

    from . import tts, voice
    r = tts.synth(text, voice_id if voice_id in tts.installed_voices() else None, speed)
    wav = tts.out_dir() / r["file"]
    try:
        if fmt == "wav":
            return wav.read_bytes()
        args = {"mp3": ["-f", "mp3"], "opus": ["-c:a", "libopus", "-f", "ogg"], "aac": ["-c:a", "aac", "-f", "adts"],
                "flac": ["-f", "flac"], "pcm": ["-f", "s16le", "-ac", "1", "-ar", "24000"]}[fmt]
        p = subprocess.run([voice.ffmpeg_bin() or "ffmpeg", "-nostdin", "-loglevel", "error", "-i", str(wav), *args,
                            "pipe:1"], capture_output=True, timeout=120)
        if p.returncode != 0 or not p.stdout:
            raise voice.VoiceError(500, "encode_failed", f"ffmpeg could not make {fmt}: ask for wav")
        return p.stdout
    except (OSError, subprocess.SubprocessError) as e:
        raise voice.VoiceError(500, "encode_failed", str(e)[:200]) from None
    finally:
        wav.unlink(missing_ok=True)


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
               suggestions=suggestions(m["ram_gb"], {x["id"] for x in d["models"]}))
    return out
