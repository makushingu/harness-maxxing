"""Engines (maxxing/engines): the coding agent CLI that runs every turn of Harness - ONE active engine for everything.

  GET  /api/engines                    the active engine, every engine of the matrix: its capabilities, installed and
                                       pinned version, settings {model, small_model, favorites}, the providers it
                                       accepts (connected or not), `ready` and what it `needs`
  PUT  /api/engines                    {engine?, settings?: {id: {model?, small_model?, favorites?}}} - `engine`
                                       switches the whole of Harness (409 `not_ready` when it lacks something)
  GET  /api/engines/{id}/impact        what switching to it would refuse (plan mode, agents, modes it cannot do)
  GET  /api/engines/models             the chat's model list for the active engine (?engine= another): its own
                                       models and the favourites chosen in Settings -> Engine, by provider
  GET  /api/engines/{id}/catalog       every model it could run (to pick favourites), by provider
  POST /api/engines/{id}/install       install (or move to) the pinned version - a few minutes (download)
  POST /api/engines/codex/login        start `codex login --device-auth` (ChatGPT plan): {state, url, code}
  GET  /api/engines/codex/login        where it is: waiting (url + code to enter) | done | failed (error)
  DELETE /api/engines/codex/login      cancel a sign-in waiting for its code
  GET    /api/engines/{id}/accounts             its subscription accounts {accounts, auto, can_add, pending}
  POST   /api/engines/{id}/accounts {label}     "Add an account": its next sign-in is stored as a new one
  POST   /api/engines/{id}/accounts/{aid}/use   make it the live account
  PATCH  /api/engines/{id}/accounts/{aid} {label}   rename
  DELETE /api/engines/{id}/accounts/{aid}       remove (the last one signs out; `pending` cancels an "Add")
  (a credential is never returned)
"""
from __future__ import annotations

import asyncio
import re
import threading
import time
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from .. import bus, config, engines, fallback, providers
from ..engines import accounts
from ..security import require_auth

router = APIRouter(prefix="/api/engines", tags=["engines"], dependencies=[Depends(require_auth)])
_installing: set[str] = set()
_lock = threading.Lock()


def _keys() -> set[str]:
    from .. import vault
    return set(vault.exposed_env())


def _providers_of(eid: str, cfg: dict) -> list[dict]:
    out = []
    for p in providers.for_engine(eid):
        on = providers.connected(cfg, p["id"]) if p["kind"] == "key" else None   # subscriptions: the engine says
        out.append({"id": p["id"], "label": p["label"], "kind": p["kind"], "connected": on})
    return out


def notes(mod) -> list[str]:
    """What changes with an engine, in the module's own words (`NOTE`: a string or a list of short sentences), for an
    engine the interface has no translated text for (a module dropped in the workspace)."""
    raw = getattr(mod, "NOTE", None) or []
    return [str(x).strip()[:300] for x in ([raw] if isinstance(raw, str) else list(raw)) if str(x).strip()][:10]


def _engine(eid: str, cfg: dict, keys: set[str]) -> dict:
    """An engine of the matrix with its state: the same shape for every engine (its module's `info`)."""
    out = {"id": eid, **engines.CAPS[eid], "installed": None, "pinned": None, "needs": [],
           "installing": eid in _installing, "settings": engines.settings_of(cfg, eid),
           "providers": _providers_of(eid, cfg)}
    mod = engines.module(eid)
    if mod is not None and hasattr(mod, "info"):
        out.update(mod.info(cfg, keys))
    out["login"] = "device" if hasattr(mod, "login_device") else ""     # /api/engines/<id>/login
    out["accounts"] = accounts.supported(eid)                          # several subscription accounts: /accounts
    out["account_count"] = accounts.count(eid)
    out["note"] = notes(mod)                                            # its limits in its module's own words
    for p in out["providers"]:                         # a subscription is connected when its engine is signed in
        if p["kind"] == "subscription":
            p["connected"] = bool(out.get("signed_in"))
    if not engines.usable(eid):
        out["needs"] = ["planned"]
    out["ready"] = not out["needs"]
    return out


def _state() -> dict:
    cfg = config.load_config()
    keys = _keys()
    return {"active": engines.active(cfg), "default": engines.DEFAULT,
            "engines": [_engine(e, cfg, keys) for e in engines.ORDER],
            "problems": engines.problems(),                # engine modules that could not be loaded, with the reason
            "fallback": fallback.clean(cfg.get("engine_fallback"))}   # unattended turns carry on there (fallback.py)


NEEDS = {"planned": "not available yet in this version", "install": "not installed",
         "key": "the key of its model's provider is not selected (Settings -> Providers)",
         "signin": "not signed in"}


def check_switch(eid: str, force: bool = False, cfg: dict | None = None) -> None:
    """ValueError(code, message) when Harness cannot switch to `eid` with the settings `cfg` (default: the saved ones)
    - before anything is written."""
    if eid not in engines.CAPS:
        raise ValueError("bad_engine", f"Unknown engine: {eid}")
    st = _engine(eid, cfg if cfg is not None else config.load_config(), _keys())
    if not st["ready"] and not (force and "install" not in st["needs"] and st["status"] != "planned"):
        fix = " (`maxxing deps update claude` installs it)" if eid == engines.DEFAULT and "install" in st["needs"] else ""
        raise ValueError("not_ready", f"{st['label']} is not ready: "
                         + ", ".join(NEEDS.get(n, n) for n in st["needs"]) + fix)


def switch(eid: str, force: bool = False) -> dict:
    """Switch the whole of Harness to `eid` (API and CLI). ValueError(code, message) when it is not ready, unless
    `force` (the installer, before the sign-in: an unready engine's turns are refused with what is missing)."""
    check_switch(eid, force)
    config.update_config(engine=eid)
    bus.invalidate("engines")
    return _state()


@router.get("")
async def get_engines():
    return await asyncio.to_thread(_state)


class EngineSettingsIn(BaseModel):
    model: Optional[str] = Field(None, max_length=200)
    small_model: Optional[str] = Field(None, max_length=200)
    favorites: Optional[list[str]] = Field(None, max_length=engines.FAVORITES_MAX * 2)


class EnginesIn(BaseModel):
    engine: Optional[str] = Field(None, max_length=40)
    settings: Optional[dict[str, EngineSettingsIn]] = None
    fallback: Optional[list[str]] = Field(None, max_length=fallback.MAX_CHAIN)   # [] = no fallback (the default)


@router.put("")
async def put_engines(body: EnginesIn):
    def run() -> dict:
        changes: dict = {}
        for eid, patch in (body.settings or {}).items():
            try:
                changes.update(engines.settings_changes({**config.load_config(), **changes}, eid,
                                                        patch.model_dump(exclude_none=True)))
            except ValueError as e:
                raise HTTPException(400, detail={"error": "bad_model", "message": str(e)}) from None
        if body.fallback is not None:
            try:
                changes["engine_fallback"] = fallback.clean(body.fallback, strict=True)
                fallback.check_known(changes["engine_fallback"])
            except fallback.FallbackError as e:
                raise HTTPException(400, detail={"error": "bad_fallback", "message": str(e)}) from None
        to = body.engine if body.engine is not None and body.engine != engines.active(config.load_config()) else None
        if to is not None:                             # checked with the new settings, before any of them is written
            try:
                check_switch(to, cfg={**config.load_config(), **changes})
            except ValueError as e:
                code, msg = e.args
                raise HTTPException(409 if code == "not_ready" else 400, detail={"error": code, "message": msg}) \
                    from None
        if changes or to is not None:
            config.update_config(**changes, **({"engine": to} if to is not None else {}))
            bus.invalidate("engines")
        return _state()
    return await asyncio.to_thread(run)


def _agent_refused(eid: str, a: dict, cfg: dict) -> str:
    """Why an agent's runs would be refused on `eid` (engines.unsupported, as the runner asks it)."""
    from .. import agent_guard
    mode = str(a.get("permission_mode") or cfg.get("permission_mode") or "bypass")
    mode = "acceptEdits" if mode == "sandbox" else mode
    if a.get("approvals"):
        mode = "default"
    if a.get("sandbox"):
        mode = agent_guard.mode(mode)
    return engines.unsupported(eid, mode=mode, agent=True, approvals=bool(a.get("approvals")),
                               sandbox=bool(a.get("sandbox")), tools=(list(a.get("disallowed_tools") or []), []),
                               guard=bool(a.get("rules")))


def _mode_refused(eid: str, m: str) -> str:
    """Why a topic's permission mode would be refused on `eid` (as the runner asks it: `ask` = default + approvals)."""
    return engines.unsupported(eid, mode="default" if m == "ask" else m, approvals=m == "ask", sandbox=m == "sandbox")


def impact(eid: str) -> dict:
    """What a switch to `eid` would refuse, so the confirmation says it: sessions in plan mode, agents (or theirs
    with a sandbox / approvals / forbidden tools / a mode it cannot do), the permission modes in use that it cannot
    do. The same answers as the turns' (engines.unsupported). Counts, never names of contents."""
    from .. import agents, workspace
    from ..sessions import store
    c = engines.caps(eid)
    cfg = config.load_config()
    out: dict = {"engine": eid, "plan_sessions": 0, "agents": 0, "agents_boxed": 0, "modes": [], "aside": c["aside"]}
    if engines.unsupported(eid, plan=True):
        for sid in store.list_ids():
            m = store.read_cached(sid) or {}
            if m.get("plan_mode") and not m.get("archived") and not m.get("engine_choice"):   # (its own engine: stays)
                out["plan_sessions"] += 1
    try:
        listed = agents.list_agents(counts=False) if agents.feature_on() else []
    except Exception:  # noqa: BLE001 - a broken agent folder never blocks the dialog
        listed = []
    for a in listed:
        if engines.unsupported(eid, agent=True):
            out["agents"] += 1
        elif _agent_refused(eid, a, cfg):
            out["agents_boxed"] += 1
    modes = {str(cfg.get("permission_mode") or "bypass")}
    root = config.workspace()
    for d in sorted(root.glob("projects/*/topics/*")):
        if d.is_dir():
            modes.add(workspace.topic_permission_mode(str(d.relative_to(root))))
    modes.discard("")
    out["modes"] = sorted(m for m in modes if _mode_refused(eid, m))
    return out


@router.get("/{eid}/impact")
async def get_impact(eid: str):
    if eid not in engines.CAPS:
        raise HTTPException(404, detail={"error": "bad_engine", "message": "Unknown engine"})
    return await asyncio.to_thread(impact, eid)


def _base_models(eid: str, cfg: dict) -> list[dict]:
    """The engine's own models (its provider's list), before the favourites."""
    if eid == engines.DEFAULT:
        from ..sessions import service
        return [{"id": m["id"], "label": m.get("label"), "context_window": m.get("context_window"),
                 "provider": "", "base": True} for m in service.models()]
    st = engines.settings_of(cfg, eid)
    own = [m for m in (st["model"], st["small_model"]) if m]
    mod = engines.module(eid)
    if engines.caps(eid)["models"] == "default" and mod is not None and hasattr(mod, "models"):
        own += [m for m in mod.models() if m not in own]           # its own catalogue (Codex: `codex debug models`)
    return [{"id": m, "provider": engines.provider_of(m), "base": True} for m in own]


def chat_models(eid: str) -> dict:
    cfg = config.load_config()
    st = engines.settings_of(cfg, eid)
    out, seen = [], set()
    for m in _base_models(eid, cfg) + [{"id": f, "provider": engines.provider_of(f) or "", "base": False}
                                       for f in st["favorites"]]:
        if m["id"] in seen or not engines.model_fits(eid, m["id"]):
            continue
        seen.add(m["id"])
        m["missing"] = providers.missing_for(cfg, eid, m["id"])   # a provider without its key: shown, not usable
        m["free"] = m["id"].endswith(":free") or m["id"].endswith("/free")
        out.append(m)
    return {"engine": eid, "label": engines.caps(eid)["label"], "default": st["model"], "models": out}


@router.get("/models")
async def get_chat_models(engine: Optional[str] = None):
    eid = engine or engines.active(config.load_config())
    if eid not in engines.CAPS:
        raise HTTPException(404, detail={"error": "bad_engine", "message": "Unknown engine"})
    return await asyncio.to_thread(chat_models, eid)


def catalog(eid: str) -> dict:
    """Every model `eid` could run, by provider: its own catalogue (an engine of any provider: its module's
    `models()`); the others: their providers' public lists."""
    cfg = config.load_config()
    groups: list[dict] = []
    if engines.caps(eid)["models"] == "provider":
        free = {m["id"] for m in providers.catalog("openrouter") if m["free"]}
        by: dict[str, list] = {}
        for m in getattr(engines.module(eid), "models", lambda: [])():
            by.setdefault(m.split("/", 1)[0], []).append({"id": m, "name": m.split("/", 1)[1], "free": m in free
                                                          or m.endswith(":free")})
        for pid, ms in sorted(by.items()):
            p = providers.get(pid)
            groups.append({"provider": pid, "label": p["label"] if p else pid, "models": ms,
                           "connected": providers.connected(cfg, pid) if p else None})
    else:
        groups.append({"provider": "", "label": engines.caps(eid)["vendor"],
                       "models": [{"id": m["id"], "name": m["id"], "free": False} for m in _base_models(eid, cfg)],
                       "connected": None})
        for via in engines.caps(eid).get("via", []):
            groups.append({"provider": via, "label": providers.get(via)["label"], "models": providers.catalog(via),
                           "connected": providers.connected(cfg, via)})
    return {"engine": eid, "groups": groups}


@router.get("/{eid}/catalog")
async def get_catalog(eid: str):
    if eid not in engines.CAPS:
        raise HTTPException(404, detail={"error": "bad_engine", "message": "Unknown engine"})
    return await asyncio.to_thread(catalog, eid)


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
        ok, msg = await asyncio.to_thread(engines.install, eid)
    finally:
        _installing.discard(eid)
    if not ok:
        raise HTTPException(502, detail={"error": "install_failed", "message": msg})
    return await asyncio.to_thread(_state)


# ---- sign in by device code (a server has no browser) ----------------------------------------------------------------
# An engine that signs in to a subscription gives, in its module: `login_device() -> Popen` (its CLI's device-code
# sign-in, output on stdout), `login_error(output, returncode, timed_out) -> str` ("" = signed in) and
# `login_cancel(proc)`. The routes are the same for every engine: /api/engines/<id>/login.
_logins: dict[str, dict] = {}
_URL = re.compile(r"https://\S+")
_CODE = re.compile(r"\b[A-Z0-9]{4,5}-[A-Z0-9]{4,6}\b")
_ANSI = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")


def _login_of(eid: str) -> dict:
    return _logins.setdefault(eid, {"state": "idle", "url": "", "code": "", "error": "", "proc": None})


def _login_module(eid: str):
    mod = engines.module(eid)
    if mod is None or not hasattr(mod, "login_device"):
        raise HTTPException(404, detail={"error": "no_login", "message": "This engine has no sign-in of its own"})
    return mod


def _watch_login(eid: str, mod, proc) -> None:
    st, out = _login_of(eid), []
    for line in proc.stdout:
        out.append(line)
        text = _ANSI.sub("", line)
        if not st["url"] and (m := _URL.search(text)):
            st["url"] = m.group(0).rstrip(".,)")
        if not st["code"] and (m := _CODE.search(text)):
            st["code"] = m.group(0)
    proc.wait()
    error = mod.login_error("".join(out), proc.returncode, getattr(proc, "mx_timed_out", False))
    if st["proc"] is proc:                              # not a cancelled attempt replaced by a new one
        st.update(state="failed" if error else "done", proc=None, error=error)
        if not error:
            try:
                accounts.signed_in(eid)                 # a new account after "Add an account", else the same one
            except Exception:  # noqa: BLE001 - the sign-in itself worked
                pass
    bus.invalidate("engines")


def _login_public(eid: str) -> dict:
    st = _login_of(eid)
    return {k: st[k] for k in ("state", "url", "code", "error")}


@router.post("/{eid}/login")
async def login(eid: str):
    mod = _login_module(eid)

    def run() -> dict:
        st = _login_of(eid)
        with _lock:
            if st["state"] == "waiting" and st["proc"] is not None:
                return _login_public(eid)
            try:
                proc = mod.login_device()
            except FileNotFoundError as e:
                raise HTTPException(409, detail={"error": "not_installed", "message": str(e)}) from None
            st.update(state="waiting", url="", code="", error="", proc=proc)
        threading.Thread(target=_watch_login, args=(eid, mod, proc), daemon=True).start()
        deadline = time.time() + 20                      # the URL and the code come within a few seconds
        while time.time() < deadline and st["state"] == "waiting" and not (st["url"] and st["code"]):
            time.sleep(0.2)
        return _login_public(eid)
    return await asyncio.to_thread(run)


@router.get("/{eid}/login")
async def login_state(eid: str):
    _login_module(eid)
    return _login_public(eid)


@router.delete("/{eid}/login")
async def login_cancel(eid: str):
    mod = _login_module(eid)
    st = _login_of(eid)
    with _lock:
        proc = st["proc"]
        st.update(state="idle", url="", code="", error="", proc=None)
    mod.login_cancel(proc)
    return _login_public(eid)


# ---- several subscription accounts per engine (engines/accounts.py) -------------------------------------------------
class AccountIn(BaseModel):
    label: str = Field("", max_length=200)


def _accounts_call(eid: str, fn, *args):
    if eid not in engines.CAPS or not accounts.supported(eid):
        raise HTTPException(404, detail={"error": "no_accounts", "message": "This engine has no accounts"})
    try:
        out = fn(*args)
    except accounts.AccountError as e:
        raise HTTPException(404 if e.code in ("bad_engine", "not_found") else 400,
                            detail={"error": e.code, "message": str(e)}) from None
    bus.invalidate("engines")
    return out


@router.get("/{eid}/accounts")
async def get_accounts(eid: str):
    if eid not in engines.CAPS or not accounts.supported(eid):
        raise HTTPException(404, detail={"error": "no_accounts", "message": "This engine has no accounts"})
    return await asyncio.to_thread(accounts.public, eid)


@router.post("/{eid}/accounts")
async def add_account(eid: str, body: AccountIn):
    await asyncio.to_thread(_accounts_call, eid, accounts.begin_add, eid, body.label)
    return await asyncio.to_thread(accounts.public, eid)


@router.post("/{eid}/accounts/{aid}/use")
async def use_account(eid: str, aid: str):
    await asyncio.to_thread(_accounts_call, eid, accounts.use, eid, aid)
    return await asyncio.to_thread(accounts.public, eid)


@router.patch("/{eid}/accounts/{aid}")
async def rename_account(eid: str, aid: str, body: AccountIn):
    await asyncio.to_thread(_accounts_call, eid, accounts.rename, eid, aid, body.label)
    return await asyncio.to_thread(accounts.public, eid)


@router.delete("/{eid}/accounts/{aid}")
async def remove_account(eid: str, aid: str):
    fn = accounts.cancel_add if aid == "pending" else accounts.remove
    await asyncio.to_thread(_accounts_call, eid, fn, eid, *([] if aid == "pending" else [aid]))
    return await asyncio.to_thread(accounts.public, eid)
