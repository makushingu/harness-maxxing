"""Settings -> Messaging: the messaging apps other than Telegram (maxxing/messaging). See docs/dev/API.md#messaging.

Signed-in routes set an app up (credentials checked against the platform, then stored in the Keys vault), link it
(a code the owner sends to the bot), test it, change its options, remove it. Two public routes: the webhook of the
apps that call the server (WhatsApp Cloud API, LINE, Microsoft Teams: each checks the platform's signature), and the
relay of notifications from other processes of this server (127.0.0.1 + a key only root can read).
"""
from __future__ import annotations

import asyncio
import logging
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse, PlainTextResponse, Response
from pydantic import BaseModel

from .. import bus, config, twofactor
from ..messaging import CHANNELS, adapter_class, notify, store
from ..messaging.base import ChannelError
from ..messaging.core import core, running
from ..security import loopback, require_auth

log = logging.getLogger("maxxing.messaging")
router = APIRouter(prefix="/api/messaging", tags=["messaging"])
AUTH = [Depends(require_auth)]
WEBHOOK_MAX = 2 * 1024 * 1024
OPTIONS = {"voice_reply"}                              # options of every app (core.py), beside its setup fields


def _cls(cid: str):
    if cid not in CHANNELS:
        raise HTTPException(404, detail={"error": "not_found", "message": f"No messaging app {cid!r}"})
    try:
        return adapter_class(cid)
    except Exception as e:  # noqa: BLE001 - an adapter that fails to import must not break the page
        raise HTTPException(500, detail={"error": "unavailable", "message": str(e)}) from None


def _configured(cid: str, cls: Any) -> bool:
    st = store.settings(cid)
    required = [f for f in cls.fields() if f.required]
    if not required:                                   # nothing to type (QR code apps): set up once turned on
        return bool(st["enabled"] or st["owners"])
    return all(store.secret(cid, f.key) if f.secret else st["options"].get(f.key) not in (None, "") for f in required)


def _can_turn_on(cid: str, cls: Any) -> bool:
    """Its credentials are there (an app with nothing to type, a QR code one, can always be turned on)."""
    return not any(f.required for f in cls.fields()) or _configured(cid, cls)


def _view(cid: str) -> dict:
    name, _ = CHANNELS[cid]
    st = store.settings(cid)
    out: dict[str, Any] = {"id": cid, "name": name, "enabled": st["enabled"], "linked": bool(st["owners"]),
                           "home_name": st["home_name"], "mode": st["mode"], "notify": st["notify"],
                           "two_factor": st["two_factor"], "options": st["options"], "link": store.pending_link(cid)}
    try:
        cls = adapter_class(cid)
    except Exception as e:  # noqa: BLE001
        return {**out, "error": f"unavailable: {e}", "fields": [], "configured": False, "caps": {}}
    c = running()
    ch = c.channels.get(cid) if c else None
    fields = [{**f.public(), "set": bool(store.secret(cid, f.key)) if f.secret else st["options"].get(f.key) not in (None, "")}
              for f in cls.fields()]
    inst = ch or cls(core())
    try:
        info = inst.setup_info()
    except Exception:  # noqa: BLE001
        info = {}
    caps = inst.caps                                   # an instance: some apps' caps depend on their mode (WhatsApp)
    return {**out, "fields": fields, "configured": _configured(cid, cls), "running": ch is not None,
            "health": ch.health() if ch else None, "webhook": cls.webhook, "docs": cls.docs, "setup": info,
            "caps": {"threads": caps.threads, "rooms": caps.rooms, "buttons": caps.buttons > 0, "edit": caps.edit,
                     "voice_out": caps.voice_out},
            "sync_error": (c.sync.errors.get(cid) or "") if c else ""}


@router.get("", dependencies=AUTH)
async def list_apps():
    return {"apps": [await asyncio.to_thread(_view, cid) for cid in CHANNELS]}


@router.get("/{cid}", dependencies=AUTH)
async def get_app(cid: str):
    _cls(cid)
    return await asyncio.to_thread(_view, cid)


class SetupIn(BaseModel):
    values: dict[str, Any] = {}


@router.put("/{cid}/setup", dependencies=AUTH)
async def setup(cid: str, body: SetupIn):
    """Check the credentials with the platform, then store them (secrets in the vault) and start the app."""
    cls = _cls(cid)
    fields = {f.key: f for f in cls.fields()}
    st = store.settings(cid)
    merged: dict[str, str] = {}
    for key, f in fields.items():
        v = body.values.get(key)
        if isinstance(v, bool):
            v = "1" if v else ""
        v = "" if v is None else str(v).strip()
        if not v and (f.secret or key not in body.values):   # an empty secret keeps the stored one; an option sent
            v = store.secret(cid, key) if f.secret else str(st["options"].get(key) or "")   # empty clears it
        elif f.secret and any(ord(ch) < 32 or ord(ch) == 127 for ch in v):   # pasted with a line break: it would end
            raise HTTPException(400, detail={"error": "bad_value", "field": key,   # up in an HTTP header
                                             "message": f"{f.label}: remove the line breaks or spaces inside it"})
        if f.required and not v:
            raise HTTPException(400, detail={"error": "missing", "message": f"{f.label} is required", "field": key})
        merged[key] = v
    try:
        info = await cls(core()).check(merged)
    except ChannelError as e:
        raise HTTPException(400, detail={"error": e.code, "message": _hide(str(e), merged, fields)}) from None
    except Exception as e:  # noqa: BLE001 - the platform did not answer
        raise HTTPException(502, detail={"error": "unreachable", "message": _hide(str(e), merged, fields)[:300]}) from None
    secrets_ = {store.secret_name(cid, k): v for k, v in merged.items() if fields[k].secret}
    if secrets_:
        await asyncio.to_thread(config.set_secrets, secrets_)
    opts = {k: v for k, v in merged.items() if not fields[k].secret and fields[k].keep}   # one-time codes: not kept
    await asyncio.to_thread(store.update, cid, enabled=True, options=opts)
    await core().start_channel(cid)
    bus.invalidate("messaging")
    return {"ok": True, "info": info or {}, "app": await asyncio.to_thread(_view, cid)}


def _hide(text: str, values: dict[str, str], fields: dict) -> str:
    """An error never sends a secret back (an HTTP library quotes the bad header value: a token with a newline)."""
    for k, v in values.items():
        if fields[k].secret and len(v) >= 4:
            text = text.replace(v, "***")
    return text


class SettingsIn(BaseModel):
    mode: Literal["simple", "threads", "mirror"] | None = None
    notify: dict[str, bool] | None = None
    options: dict[str, Any] | None = None
    two_factor: bool | None = None
    enabled: bool | None = None


@router.put("/{cid}/settings", dependencies=AUTH)
async def put_settings(cid: str, body: SettingsIn):
    cls = _cls(cid)
    changes: dict[str, Any] = {}
    if body.mode is not None:
        if body.mode == "threads" and not core().channel(cid).caps.threads:
            raise HTTPException(409, detail={"error": "no_threads", "message": "This app has no threads: use mirror"})
        changes["mode"] = body.mode
    if body.notify is not None:
        changes["notify"] = {k: bool(v) for k, v in body.notify.items() if k in notify.KINDS}
    if body.options is not None:
        # the non secret fields of the setup form + the core's own options; never a secret, never what the adapter
        # keeps for itself there (WeChat's base_url: the address its token goes to)
        allowed = {f.key for f in cls.fields() if not f.secret} | OPTIONS
        changes["options"] = {k: v for k, v in body.options.items() if k in allowed}
    if body.two_factor is not None:
        if body.two_factor and not store.settings(cid)["owners"]:
            raise HTTPException(409, detail={"error": "not_linked", "message": "Link the app first"})
        changes["two_factor"] = body.two_factor
    if body.enabled is not None:
        if body.enabled and not _can_turn_on(cid, cls):
            raise HTTPException(409, detail={"error": "not_configured", "message": "Set the app up first"})
        changes["enabled"] = body.enabled
    await asyncio.to_thread(store.update, cid, **changes)
    if body.enabled is False or body.two_factor is False:    # the last way to answer sign-in requests may be gone
        await asyncio.to_thread(twofactor.app_removed, cid)
    if body.enabled is not None:
        if body.enabled:
            await core().start_channel(cid)
        else:
            await core().stop_channel(cid)
    if (body.mode is not None or (body.options and {"places", "server", "channel"} & body.options.keys())) \
            and (c := running()) is not None:
        c.sync.schedule(cid, 0.5)                      # places opened / closed for the new mode
    bus.invalidate("messaging")
    return await asyncio.to_thread(_view, cid)


@router.post("/{cid}/link", dependencies=AUTH)
async def new_link(cid: str):
    cls = _cls(cid)
    if not _configured(cid, cls):
        raise HTTPException(409, detail={"error": "not_configured", "message": "Set the app up first"})
    if not store.settings(cid)["enabled"]:             # an app turned off never reads the code
        raise HTTPException(409, detail={"error": "off", "message": "Turn the app on first"})
    try:
        link = await asyncio.to_thread(store.new_link, cid)
    except store.StateUnreadable as e:
        raise HTTPException(409, detail={"error": "state_unreadable", "message": str(e)}) from None
    if running() and cid not in core().channels:
        await core().start_channel(cid)
    return link


@router.post("/{cid}/test", dependencies=AUTH)
async def test(cid: str):
    _cls(cid)
    sent = await core().test(cid)
    if sent is None:
        raise HTTPException(409, detail={"error": "not_linked", "message": "Link the app first"})
    if not sent:
        raise HTTPException(502, detail={"error": "not_sent",
                                         "message": f"{core().channel(cid).name} did not accept the message - see the server log"})
    return {"ok": True}


@router.post("/{cid}/restart", dependencies=AUTH)
async def restart(cid: str):
    _cls(cid)
    return {"ok": bool(await core().restart(cid))}     # an app turned off stays off (as `maxxing messaging restart`)


@router.delete("/{cid}", dependencies=AUTH)
async def forget(cid: str):
    cls = _cls(cid)
    await core().stop_channel(cid)
    try:                                               # the app's own files (Signal's account keys, WhatsApp's login)
        fn = getattr(cls(core()), "forget", None)      # (an adapter that fails: its settings still go)
        res = fn() if fn is not None else None
        if asyncio.iscoroutine(res):
            await res
    except Exception:  # noqa: BLE001
        log.exception("messaging %s: forget failed", cid)
    if store.settings(cid)["two_factor"]:
        await asyncio.to_thread(twofactor.app_removed, cid)
    await asyncio.to_thread(store.forget, cid)
    bus.invalidate("messaging")
    return {"ok": True}


@router.get("/teams/manifest", dependencies=AUTH)
async def teams_manifest():
    """The Teams app package (manifest + icons) to upload in Teams -> Apps -> Manage your apps."""
    ch = core().channel("teams")
    if not store.settings("teams")["options"].get("app_id"):
        raise HTTPException(409, detail={"error": "not_configured", "message": "Set Microsoft Teams up first"})
    data = await asyncio.to_thread(ch.manifest_zip)
    return Response(data, media_type="application/zip",
                    headers={"Content-Disposition": 'attachment; filename="harness-maxxing-teams.zip"'})


# ---- public ----------------------------------------------------------------------------------
@router.api_route("/hook/{cid}", methods=["GET", "POST"], include_in_schema=False)
async def hook(cid: str, request: Request):
    """The platform calls the server (WhatsApp Cloud API, LINE, Teams). The adapter checks its signature."""
    if cid not in CHANNELS or not store.settings(cid)["enabled"]:
        return JSONResponse({"error": "not_found"}, status_code=404)
    c = running()
    ch = c.channels.get(cid) if c else None
    if ch is None or not ch.webhook:
        return JSONResponse({"error": "not_running"}, status_code=503)
    body = b""
    if request.method == "POST":
        buf = bytearray()
        async for chunk in request.stream():
            buf += chunk
            if len(buf) > WEBHOOK_MAX:
                return JSONResponse({"error": "too_big"}, status_code=413)
        body = bytes(buf)
    try:
        status, out = await ch.on_webhook(request.method, {k.lower(): v for k, v in request.headers.items()},
                                          dict(request.query_params), body)
    except Exception:  # noqa: BLE001
        log.exception("messaging %s webhook failed", cid)
        return JSONResponse({"error": "failed"}, status_code=500)
    if isinstance(out, Response):
        return out
    if isinstance(out, str):
        return PlainTextResponse(out, status_code=status)
    return JSONResponse(out if out is not None else {}, status_code=status)


@router.post("/relay", include_in_schema=False)
async def relay(request: Request):
    if not loopback(request) or not notify.relay_ok(request.headers.get("x-maxxing-relay") or ""):
        return JSONResponse({"error": "forbidden"}, status_code=403)
    try:
        payload = await request.json()
    except Exception:  # noqa: BLE001
        return JSONResponse({"error": "bad_json"}, status_code=400)
    if not isinstance(payload, dict):
        return {"ok": True}
    if payload.get("what") in ("health", "test", "restart"):
        return await notify.answer(payload)
    notify.handle(payload)
    return {"ok": True}


async def startup() -> None:
    await core().start()                               # the turn-end hook + the apps that are on


async def shutdown() -> None:
    await core().stop()
