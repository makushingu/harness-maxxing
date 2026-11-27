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
        if p["kind"] == "key":
            row["key"] = providers.chosen_key(cfg, p["id"])
            row["connected"] = providers.connected(cfg, p["id"])
            row["suggested"] = p["env"] if p["env"] in names and not row["key"] else ""
            if with_usage and row["connected"] and p.get("quota") == "openrouter":
                row["usage"] = providers.openrouter_usage(providers.key_value(cfg, p["id"]))
        out.append(row)
    return {"providers": out, "keys": names}


@router.get("")
async def get_providers(usage: bool = False):
    return await asyncio.to_thread(_state, usage)


class ProviderIn(BaseModel):
    key: str = Field("", max_length=120)


@router.put("/{pid}")
async def put_provider(pid: str, body: ProviderIn):
    def run() -> dict:
        from .. import vault
        p = providers.get(pid)
        if not p or p["kind"] != "key":
            raise HTTPException(404, detail={"error": "bad_provider", "message": "Unknown key provider"})
        name = body.key.strip()
        if name and vault.get(name) is None:
            raise HTTPException(400, detail={"error": "no_key", "message": f"No key named {name} in Settings -> Keys"})
        cur = dict(config.load_config().get("providers") or {})
        cur[pid] = {**(cur.get(pid) or {}), "key": name}
        config.update_config(providers=cur)
        bus.invalidate("engines")
        return _state()
    return await asyncio.to_thread(run)
