"""Engines (maxxing/engines): the coding agent CLI that runs the sessions' turns, Claude Code by default.

  GET  /api/engines                    feature on/off, default engine, every engine of the matrix: its capabilities,
                                       installed version, pinned version, settings, whether its key is in the vault
  PUT  /api/engines                    {engine?, models?: {id: model}} the default engine of new sessions, the
                                       default model of any engine (its module's `model_changes`)
  POST /api/engines/{id}/install       install (or move to) the pinned version - a few minutes (download)
  GET  /api/engines/opencode/models    every `provider/model` OpenCode knows, with the providers that have a key
"""
from __future__ import annotations

import asyncio
import threading
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from .. import bus, config, engines
from ..security import require_auth

router = APIRouter(prefix="/api/engines", tags=["engines"], dependencies=[Depends(require_auth)])
_installing: set[str] = set()
_lock = threading.Lock()


def _keys() -> set[str]:
    from .. import vault
    return set(vault.exposed_env())


def _engine(eid: str, cfg: dict, keys: set[str]) -> dict:
    """An engine of the matrix with its state: the same shape for every engine (its module's `info`)."""
    out = {"id": eid, **engines.CAPS[eid], "installed": None, "pinned": None, "settings": {}, "needs": [],
           "installing": eid in _installing}
    mod = engines.module(eid)
    if mod is not None and hasattr(mod, "info"):
        out.update(mod.info(cfg, keys))
    return out


def _state() -> dict:
    cfg = config.load_config()
    keys = _keys()
    return {"feature": engines.feature_on(cfg), "default": engines.default_engine(cfg),
            "engines": [_engine(e, cfg, keys) for e in engines.ORDER]}


@router.get("")
async def get_engines():
    return await asyncio.to_thread(_state)


class EnginesIn(BaseModel):
    engine: Optional[str] = Field(None, max_length=40)
    models: Optional[dict[str, str]] = None            # {"opencode": "openrouter/…", "claude-code": "sonnet"}


@router.put("")
async def put_engines(body: EnginesIn):
    def run() -> dict:
        changes: dict = {}
        if body.engine is not None:
            if not engines.usable(body.engine):
                raise HTTPException(400, detail={"error": "bad_engine", "message": "Unknown or unavailable engine"})
            changes["engine"] = body.engine
        for eid, model in (body.models or {}).items():
            mod = engines.module(eid)
            if mod is None or not hasattr(mod, "model_changes"):
                raise HTTPException(400, detail={"error": "bad_engine", "message": f"No model setting for {eid}"})
            try:
                changes.update(mod.model_changes({**config.load_config(), **changes}, str(model)[:200]))
            except ValueError as e:
                raise HTTPException(400, detail={"error": "bad_model", "message": str(e)}) from None
        if changes:
            config.update_config(**changes)
            bus.invalidate("engines")
        return _state()
    return await asyncio.to_thread(run)


@router.post("/{eid}/install")
async def install(eid: str):
    mod = engines.module(eid)
    if mod is None or not hasattr(mod, "install"):
        raise HTTPException(400, detail={"error": "bad_engine", "message": "Nothing to install for this engine"})
    with _lock:
        if eid in _installing:
            raise HTTPException(409, detail={"error": "busy", "message": "Already installing"})
        _installing.add(eid)
    try:
        ok, msg = await asyncio.to_thread(mod.install)
    finally:
        _installing.discard(eid)
    if not ok:
        raise HTTPException(502, detail={"error": "install_failed", "message": msg})
    return await asyncio.to_thread(_state)


@router.get("/opencode/models")
async def opencode_models():
    from ..engines import opencode

    def run() -> dict:
        keys = _keys()
        have = sorted(p for p, names in opencode.PROVIDER_KEYS.items() if any(n in keys for n in names))
        return {"models": opencode.models(), "providers_with_key": have}
    return await asyncio.to_thread(run)
