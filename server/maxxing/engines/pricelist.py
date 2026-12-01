"""List prices of models, for an engine that reports tokens and no dollars (docs/dev/ENGINES.md, "Cost").

OpenRouter's public catalogue gives a price per token for most models of most vendors: an engine whose turn says its
tokens gets an estimate from it (`cost: "estimated"`). Kept a day in <state>/engines/prices.json; offline and never
fetched: no price, the cost is then "none" for that turn (helper.Turn.cost_kind). Stdlib only.
"""
from __future__ import annotations

import json
import os
import time
from pathlib import Path

URL = os.environ.get("MAXXING_PRICES_URL") or "https://openrouter.ai/api/v1/models"      # tests: a file:// URL
MAX_AGE_S = 86400
RETRY_S = 600                               # after a failed fetch (a turn asks at each model call)
_mem: dict = {"at": 0.0, "models": None, "failed": 0.0}


def _file() -> Path:
    from maxxing import config
    return config.state_dir("engines") / "prices.json"


def table() -> dict[str, dict]:
    """{model id: {prompt, completion, cache_read} dollars per token}; {} when unknown."""
    if _mem["models"] is not None and time.time() - _mem["at"] < RETRY_S:
        return _mem["models"]
    f = _file()
    try:
        hit = json.loads(f.read_text())
    except (OSError, ValueError):
        hit = {}
    got = hit.get("models") or {}
    fresh = time.time() - float(hit.get("at") or 0) < MAX_AGE_S
    if not fresh and time.time() - _mem["failed"] >= RETRY_S:
        try:
            import urllib.request
            with urllib.request.urlopen(urllib.request.Request(URL, headers={"User-Agent": "harness"}),
                                        timeout=10) as r:
                data = (json.loads(r.read()) or {}).get("data") or []
            new: dict[str, dict] = {}
            for m in data:
                p = (m or {}).get("pricing") or {}
                try:
                    new[str(m["id"])] = {"prompt": float(p.get("prompt") or 0),
                                         "completion": float(p.get("completion") or 0),
                                         "cache_read": float(p.get("input_cache_read") or p.get("prompt") or 0)}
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
            _mem["failed"] = time.time()
    _mem.update(at=time.time(), models=got)
    return got


def cost(model: str, usage: dict) -> float:
    """Tokens (contract.usage: fresh input, cached input, output) of the catalogue's model `model` at list prices;
    0.0 = unknown model."""
    p = table().get(model)
    if not p:
        return 0.0
    return round(int(usage.get("input") or 0) * p["prompt"] + int(usage.get("cache_read") or 0) * p["cache_read"]
                 + int(usage.get("output") or 0) * p["completion"], 6)
