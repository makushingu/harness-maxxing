"""Providers (maxxing/providers.py): who the models are paid to - Settings -> Providers.

  GET /api/providers         every provider of the registry: kind, the engines that use it, the vault entry selected
                             for it (key providers) and whether it is still there; `keys`: the names of the vault
                             entries (to pick from, never taken without being chosen); `usage` when it has one
  PUT /api/providers/{id}    {key: "<vault entry>" | ""} select (or clear) the key of a key provider
"""
from __future__ import annotations

import asyncio

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from .. import bus, config, providers
from ..security import require_auth

router = APIRouter(prefix="/api/providers", tags=["providers"], dependencies=[Depends(require_auth)])


def _state(with_usage: bool = False) -> dict:
    from .. import vault
    cfg = config.load_config()
    names = [s["name"] for s in vault.list_secrets() if s.get("name")]
    out = []
    for p in providers.PROVIDERS:
        row = {k: p.get(k) for k in ("id", "label", "kind", "engines", "env", "url")}
        row["plan"] = bool(p.get("plan"))
        if p["kind"] == "key":
            row["key"] = providers.chosen_key(cfg, p["id"])
            row["connected"] = providers.connected(cfg, p["id"])
            row["suggested"] = p["env"] if p["env"] in names and not row["key"] \
                and vault.get_in_scope(p["env"], "") is not None else ""   # one limited to some topics is refused
            if with_usage and row["connected"] and p.get("quota") == "openrouter":
                row["usage"] = providers.openrouter_usage(providers.key_value(cfg, p["id"]))
        out.append(row)
    return {"providers": out, "keys": names}


@router.get("")
async def get_providers(usage: bool = False):
    return await asyncio.to_thread(_state, usage)


class ProviderIn(BaseModel):
    key: str = Field("", max_length=120)


def select_key(pid: str, name: str) -> dict:
    """Select (or clear, "") the vault entry of a key provider - the API and `maxxing engines provider`.
    ValueError(code, message): bad_provider (unknown or not a key provider), no_key (no such vault entry),
    scoped_key (an entry limited to some topics)."""
    from .. import vault
    p = providers.get(pid)
    if not p or p["kind"] != "key":
        raise ValueError("bad_provider", "Unknown key provider: " + pid + " ("
                         + ", ".join(x["id"] for x in providers.PROVIDERS if x["kind"] == "key") + ")")
    name = name.strip()
    if name and vault.get(name) is None:
        raise ValueError("no_key", f"No key named {name} in Settings -> Keys")
    if name and vault.get_in_scope(name, "") is None:      # a provider's key reaches every session using it
        raise ValueError("scoped_key", f"{name} is limited to some topics in Settings -> Keys: a provider's key "
                                       "is given to every session using that provider")
    config.update_config(providers={pid: {"key": name}})   # merged under the config lock: only this entry changes
    bus.invalidate("engines")
    return p


@router.put("/{pid}")
async def put_provider(pid: str, body: ProviderIn):
    def run() -> dict:
        try:
            select_key(pid, body.key)
        except ValueError as e:
            code, msg = e.args
            raise HTTPException(404 if code == "bad_provider" else 400, detail={"error": code, "message": msg}) \
                from None
        return _state()
    return await asyncio.to_thread(run)
