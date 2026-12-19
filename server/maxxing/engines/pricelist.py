"""List prices of models, for an engine that reports tokens and no dollars (docs/dev/ENGINES.md, "Cost").

OpenRouter's public catalogue gives a price per token for most models of most vendors: an engine whose turn says its
tokens gets an estimate from it (`cost: "estimated"`). Kept a day in <state>/engines/prices.json; offline and never
fetched: no price, the cost is then "none" for that turn (helper.Turn.cost_kind).

A vendor's own API (Mistral, xAI, DeepSeek...: providers.KEY_PROVIDERS with `catalog: "models.dev"`) has its models
and their prices in the public models.dev catalogue: `direct()` keeps the part Harness uses, a day, in
<state>/engines/direct.json. Stdlib only.
"""
from __future__ import annotations

import json
import math
import os
import time
from pathlib import Path
from typing import Any

URL = os.environ.get("MAXXING_PRICES_URL") or "https://openrouter.ai/api/v1/models"      # tests: a file:// URL
MAX_AGE_S = 86400
RETRY_S = 600                               # after a failed fetch (a turn asks at each model call)
DIRECT_URL = os.environ.get("MAXXING_MODELS_DEV_URL") or "https://models.dev/api.json"    # tests: a file:// URL
_mem: dict = {"at": 0.0, "models": None, "failed": 0.0}
_dmem: dict = {"at": 0.0, "providers": None, "failed": 0.0}


def _file() -> Path:
    from maxxing import config
    return config.state_dir("engines") / "prices.json"


def _failed(f: Path, hit: dict, mem: dict, key: str) -> dict:
    """A failed fetch, kept in the file too: every process (a turn, a CLI) waits RETRY_S, not only this one. The file is
    read again first: a fresh list another process wrote during the fetch is kept (and returned), never replaced by
    the old one read before it."""
    mem["failed"] = time.time()
    try:
        now = json.loads(f.read_text())
        now = now if isinstance(now, dict) else {}
    except (OSError, ValueError):
        now = {}
    got, at = _kept(now, key)
    if got and time.time() - at < MAX_AGE_S:
        return got
    try:
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(json.dumps({**hit, "failed": mem["failed"]}))
    except OSError:
        pass
    return {}


def _kept(hit: dict, key: str) -> tuple[dict, float]:
    """(the list, when it was fetched) of a kept file; a list or a date that is not readable (a file written by hand) =
    no list, out of date."""
    got = hit.get(key)
    if not isinstance(got, dict):
        return {}, 0.0
    try:
        return got, float(hit.get("at") or 0)
    except (TypeError, ValueError):
        return got, 0.0


def _last_failure(hit: dict, mem: dict) -> float:
    try:
        return max(mem["failed"], float(hit.get("failed") or 0))
    except (TypeError, ValueError):
        return mem["failed"]


def table() -> dict[str, dict]:
    """{model id: {prompt, completion, cache_read, cache_write} dollars per token}; {} when unknown."""
    if _mem["models"] is not None and time.time() - _mem["at"] < RETRY_S:
        return _mem["models"]
    f = _file()
    try:
        hit = json.loads(f.read_text())
        hit = hit if isinstance(hit, dict) else {}
    except (OSError, ValueError):
        hit = {}
    got, at = _kept(hit, "models")
    fresh = time.time() - at < MAX_AGE_S
    if not fresh and time.time() - _last_failure(hit, _mem) >= RETRY_S:
        try:
            import urllib.request
            with urllib.request.urlopen(urllib.request.Request(URL, headers={"User-Agent": "harness"}),
                                        timeout=10) as r:
                data = (json.loads(r.read()) or {}).get("data") or []
            new: dict[str, dict] = {}
            for m in data:
                p = m.get("pricing") if isinstance(m, dict) else None
                if not isinstance(p, dict):       # missing, null or odd ("free"): no list price
                    continue
                try:
                    row = {"prompt": _price(p.get("prompt") or 0),
                           "completion": _price(p.get("completion") or 0),
                           "cache_read": _price(p.get("input_cache_read") or p.get("prompt") or 0),
                           "cache_write": _price(p.get("input_cache_write") or p.get("prompt") or 0)}
                    # (a negative price: "-1" = no fixed price, a router: openrouter/auto; NaN, inf: no price either)
                    new[str(m["id"])] = row
                except (KeyError, TypeError, ValueError):
                    continue
            if new:
                got = new
                try:
                    f.parent.mkdir(parents=True, exist_ok=True)
                    f.write_text(json.dumps({"at": time.time(), "models": got}))
                except OSError:
                    pass
        except Exception:  # noqa: BLE001 - offline: the last list, else no estimate; asked again in RETRY_S
            got = _failed(f, hit, _mem, "models") or got
    _mem.update(at=time.time(), models=got)
    return got


def cost(model: str, usage: dict) -> float:
    """Tokens (contract.usage: fresh input, cached input, cache writes, output) of the catalogue's model `model` at list prices;
    0.0 = unknown model."""
    return _priced(table().get(model), usage)


def _price(v: Any) -> float:
    """A price as a number of dollars; ValueError for anything that is not a finite price >= 0 (NaN, inf, 1e400,
    a boolean, a negative price): such a cost would never reach a budget."""
    if isinstance(v, bool):
        raise ValueError("a boolean is not a price")
    f = float(v)
    if not math.isfinite(f) or f < 0:
        raise ValueError("not a finite price >= 0")
    return f


def _prices(p: Any) -> dict:
    """{prompt, completion, cache_read, cache_write} of a price row as numbers; {} when it is not one (edited by
    hand, damaged: missing keys, null, text, a list)."""
    if not isinstance(p, dict) or not p:
        return {}
    try:
        prompt, completion, read = _price(p["prompt"]), _price(p["completion"]), _price(p["cache_read"])
        write = _price(p.get("cache_write", prompt))                                       # (a list kept before it)
    except (KeyError, TypeError, ValueError):
        return {}
    return {**p, "prompt": prompt, "completion": completion, "cache_read": read, "cache_write": write}


def _priced(row: Any, usage: dict) -> float:
    """Tokens of `usage` at the prices of `row`; 0.0 = no price (unknown model, damaged row): never an error."""
    p = _prices(row)
    if not p:
        return 0.0
    return round(int(usage.get("input") or 0) * p["prompt"] + int(usage.get("cache_read") or 0) * p["cache_read"]
                 + int(usage.get("cache_write") or 0) * p["cache_write"] + int(usage.get("output") or 0) * p["completion"], 6)


def _direct_ids() -> list[str]:
    from maxxing import providers
    return [p["id"] for p in providers.KEY_PROVIDERS if p.get("catalog") == "models.dev"]


def direct() -> dict[str, dict[str, dict]]:
    """{provider id: {model id: {name, prompt, completion, cache_read, cache_write}}} of the vendors' own APIs (models.dev: the
    models that write text and call tools; dollars per token); {} when unknown."""
    if _dmem["providers"] is not None and time.time() - _dmem["at"] < RETRY_S:
        return _dmem["providers"]
    f = _file().with_name("direct.json")
    try:
        hit = json.loads(f.read_text())
        hit = hit if isinstance(hit, dict) else {}
    except (OSError, ValueError):
        hit = {}
    got, at = _kept(hit, "providers")
    want = _direct_ids()
    fresh = time.time() - at < MAX_AGE_S and all(p in got for p in want)
    if not fresh and time.time() - _last_failure(hit, _dmem) >= RETRY_S:
        try:
            import urllib.request
            with urllib.request.urlopen(urllib.request.Request(DIRECT_URL, headers={"User-Agent": "harness"}),
                                        timeout=20) as r:
                data = json.loads(r.read()) or {}
            new: dict[str, dict] = {}
            for pid in want:
                models = {}
                for mid, m in ((data.get(pid) or {}).get("models") or {}).items():
                    if not isinstance(m, dict) or not m.get("tool_call"):
                        continue
                    if "text" not in ((m.get("modalities") or {}).get("output") or ["text"]):
                        continue
                    c = m.get("cost") if isinstance(m.get("cost"), dict) else {}
                    try:
                        models[str(mid)] = {
                            "name": str(m.get("name") or mid)[:120],
                            "prompt": _price(c.get("input") or 0) / 1e6, "completion": _price(c.get("output") or 0) / 1e6,
                            "cache_read": _price(c["cache_read"] if c.get("cache_read") is not None    # 0 = free
                                                 else c.get("input") or 0) / 1e6,
                            "cache_write": _price(c["cache_write"] if c.get("cache_write") is not None
                                                  else c.get("input") or 0) / 1e6}
                    except (TypeError, ValueError):
                        continue
                new[pid] = models
            if any(new.values()):                 # a vendor missing from this answer keeps its last list
                got = {**got, **{pid: m for pid, m in new.items() if m or pid not in got}}
                try:
                    f.parent.mkdir(parents=True, exist_ok=True)
                    f.write_text(json.dumps({"at": time.time(), "providers": got}))
                except OSError:
                    pass
        except Exception:  # noqa: BLE001 - offline: the last list, else none; asked again in RETRY_S
            got = _failed(f, hit, _dmem, "providers") or got
    _dmem.update(at=time.time(), providers=got)
    return got


def name(model: str) -> str:
    """The id a provider knows a Harness model by (`openrouter/x-ai/grok-4.3` -> `x-ai/grok-4.3`, `xai/grok-4.3` ->
    `grok-4.3`); an id without a known provider is kept."""
    pid, _, rest = model.partition("/")
    return rest if rest and (pid == "openrouter" or pid in _direct_ids()) else model


def price_of(model: str) -> dict:
    """{prompt, completion, cache_read, cache_write} of a Harness model (`provider/model`), {} when unknown: a vendor's own API
    at its own prices, anything else at the catalogue's."""
    pid, _, rest = model.partition("/")
    if rest and pid in _direct_ids():
        return _prices((direct().get(pid) or {}).get(rest))
    return _prices(table().get(rest if pid == "openrouter" and rest else model))


def cost_of(model: str, usage: dict) -> float:
    """`cost` for a Harness model (`provider/model`); 0.0 = unknown model or a damaged price row."""
    return _priced(price_of(model), usage)
