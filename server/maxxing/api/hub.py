"""Accounts (maxxing/hub: one container and one Harness per account) and the managed side (maxxing/managed.py).

The Hub, signed in on the host (409 `off` while Settings -> Features -> Accounts is off):
  GET    /api/hub                          {on, version, org, check, host, share, accounts: [...], features}  ({on: false} when off)
  PUT    /api/hub/org                      {name?, domain?, brand_name?, limits?, features?, keys?, share?} -> {org, sync}
  PUT    /api/hub/org/claude               {kind: "api_key" | "token" | null, value} -> {org, sync}
  PUT    /api/hub/org/logo?dark=0|1&type=  the image bytes (type, or Content-Type: image/png|svg+xml|webp|jpeg); DELETE removes it
  POST   /api/hub/accounts                 {id, name?, password, limits?, features?, claude?} -> 202 {account}
  GET    /api/hub/accounts/{id}            {account, log}
  PUT    /api/hub/accounts/{id}            {name?, limits?, features?, claude?} -> {account}
  POST   /api/hub/accounts/{id}/password   {password}
  POST   /api/hub/accounts/{id}/suspend | resume | retry
  POST   /api/hub/accounts/{id}/enter      -> {url}  a one-minute link, written in the journal
  DELETE /api/hub/accounts/{id}?confirm=<id>
  POST   /api/hub/update                   every account gets this server's version (runs apart) -> 202
  GET    /api/hub/journal                  {events: [{at, action, account, detail}]}
Anyone (the sign-in page shows the organization's brand):
  GET    /api/brand/logo?dark=0|1          the organization's logo, 404 without one
An account, opened by its administrator (the link of /enter):
  GET    /api/managed/enter?t=<token>      signs this browser in, tells the owner in the notifications, goes to /
"""
from __future__ import annotations

import asyncio
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse, RedirectResponse
from pydantic import BaseModel

from .. import hub, managed, security
from ..security import require_auth

router = APIRouter(tags=["hub"])
AUTH = [Depends(require_auth)]
_MIME = {"image/png": "png", "image/svg+xml": "svg", "image/webp": "webp", "image/jpeg": "jpg"}


def _on() -> None:
    if not hub.enabled():
        raise HTTPException(409, detail={"error": "off", "message": "Accounts are off (Settings -> Features)"})


async def _do(fn, *args, **kw):
    _on()
    try:
        return await asyncio.to_thread(fn, *args, **kw)
    except hub.HubError as e:
        raise HTTPException(e.status, detail={"error": e.code, "message": str(e)}) from None
    except hub.IncusError as e:
        raise HTTPException(502, detail={"error": e.code, "message": str(e)}) from None


async def startup() -> None:
    """Accounts left in `creating` by a restart are built again (apart from the server)."""
    if hub.enabled():
        await asyncio.to_thread(hub.resume_creations)


@router.get("/api/hub", dependencies=AUTH)
async def status():
    if not hub.enabled():
        return {"on": False, "managed": managed.active()}
    return await _do(hub.status)


@router.get("/api/hub/dns", dependencies=AUTH)
async def dns():
    """Asked by the page when it shows the DNS step, not with every refresh: a look-up can take seconds."""
    return await _do(hub.dns)


class OrgIn(BaseModel):
    name: Optional[str] = None
    domain: Optional[str] = None
    brand_name: Optional[str] = None
    limits: Optional[dict] = None
    features: Optional[dict] = None
    keys: Optional[list[str]] = None
    share: Optional[bool] = None


@router.put("/api/hub/org", dependencies=AUTH)
async def put_org(body: OrgIn):
    org = await _do(hub.set_org, body.model_dump(exclude_none=True))
    return {"org": org, "sync": await _do(hub.sync_all)}


class ClaudeIn(BaseModel):
    kind: Optional[str] = None
    value: str = ""


@router.put("/api/hub/org/claude", dependencies=AUTH)
async def put_org_claude(body: ClaudeIn):
    org = await _do(hub.set_org_claude, body.kind, body.value)
    return {"org": org, "sync": await _do(hub.sync_all)}


@router.put("/api/hub/org/logo", dependencies=AUTH)
async def put_logo(request: Request, dark: bool = False, type: str = ""):
    kind = _MIME.get(type.strip().lower()) or _MIME.get((request.headers.get("content-type") or "").split(";")[0].strip().lower())
    data = bytearray()
    async for chunk in request.stream():
        data += chunk
        if len(data) > managed.LOGO_MAX:
            break
    if not kind:
        raise HTTPException(400, detail={"error": "invalid_logo", "message": "The logo is a PNG, SVG, WebP or JPEG image"})
    await _do(hub.set_logo, bytes(data), kind, dark)
    return {"org": await _do(hub.org), "sync": await _do(hub.sync_all)}


@router.delete("/api/hub/org/logo", dependencies=AUTH)
async def delete_logo(dark: bool = False):
    await _do(hub.set_logo, None, "png", dark)
    return {"org": await _do(hub.org), "sync": await _do(hub.sync_all)}


class AccountIn(BaseModel):
    id: str
    name: str = ""
    password: str
    limits: Optional[dict] = None
    features: Optional[dict] = None
    claude: str = "own"


@router.post("/api/hub/accounts", dependencies=AUTH, status_code=202)
async def create(body: AccountIn):
    chk = await _do(hub.check)
    if not chk["ready"]:
        raise HTTPException(409, detail={"error": "not_ready", "message": "This server is not ready for accounts yet",
                                         "problems": chk["problems"]})
    a = await _do(hub.create, body.id, body.name, body.password, body.limits, body.features, body.claude)
    await _do(hub.spawn_provision, a["id"])
    return {"account": hub.shown(a)}


@router.get("/api/hub/accounts/{aid}", dependencies=AUTH)
async def get_account(aid: str):
    a = await _do(hub.account, aid)
    return {"account": hub.shown(a), "log": await _do(hub.log_tail, aid)}


class AccountEdit(BaseModel):
    name: Optional[str] = None
    limits: Optional[dict] = None
    features: Optional[dict] = None
    claude: Optional[str] = None


@router.put("/api/hub/accounts/{aid}", dependencies=AUTH)
async def put_account(aid: str, body: AccountEdit):
    return {"account": hub.shown(await _do(hub.update, aid, body.model_dump(exclude_none=True)))}


class PasswordIn(BaseModel):
    password: str


@router.post("/api/hub/accounts/{aid}/password", dependencies=AUTH)
async def password(aid: str, body: PasswordIn):
    await _do(hub.set_password, aid, body.password)
    return {"ok": True}


@router.post("/api/hub/accounts/{aid}/suspend", dependencies=AUTH)
async def suspend(aid: str):
    return {"account": hub.shown(await _do(hub.suspend, aid))}


@router.post("/api/hub/accounts/{aid}/resume", dependencies=AUTH)
async def resume(aid: str):
    return {"account": hub.shown(await _do(hub.resume, aid))}


@router.post("/api/hub/accounts/{aid}/retry", dependencies=AUTH, status_code=202)
async def retry(aid: str):
    a = await _do(hub.account, aid)
    if a["status"] not in ("error", "creating"):
        raise HTTPException(409, detail={"error": "not_failed", "message": "This account is built"})
    await _do(hub.spawn_provision, aid)
    return {"ok": True}


@router.post("/api/hub/accounts/{aid}/enter", dependencies=AUTH)
async def enter(aid: str):
    return {"url": await _do(hub.enter_url, aid)}


@router.delete("/api/hub/accounts/{aid}", dependencies=AUTH)
async def delete(aid: str, confirm: str = ""):
    if confirm != aid:
        raise HTTPException(400, detail={"error": "confirm", "message": "Type the name of the account to delete it"})
    await _do(hub.delete, aid)
    return {"ok": True}


@router.post("/api/hub/update", dependencies=AUTH, status_code=202)
async def update_all():
    await _do(hub.spawn_update)
    return {"ok": True}


@router.get("/api/hub/journal", dependencies=AUTH)
async def journal():
    return {"events": await _do(hub.journal_tail)}


# ---- anyone: the brand ------------------------------------------------------------------------------------
@router.get("/api/brand/logo")
async def brand_logo(dark: bool = False):
    f = await asyncio.to_thread(managed.brand_logo, dark)
    if not f:
        raise HTTPException(404, detail={"error": "not_found", "message": "No logo"})
    headers = {"Cache-Control": "public, max-age=300", "X-Content-Type-Options": "nosniff",
               "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; sandbox"}
    return FileResponse(f[0], media_type=f[1], headers=headers)


# ---- an account: its administrator comes in ------------------------------------------------------------------
@router.get("/api/managed/enter")
async def managed_enter(request: Request, t: str = ""):
    key = security.client_key(request)
    refused, _ = security.begin_attempt(key)
    if refused:
        raise HTTPException(429, detail={"error": "too_many", "message": "Too many attempts, try again later"})
    ok = await asyncio.to_thread(managed.check_enter, t)
    security.end_attempt(key, ok)
    if not ok:
        raise HTTPException(403, detail={"error": "bad_link", "message": "This link is no longer valid: ask for a new one"})
    from .. import feed
    await asyncio.to_thread(feed.post, "Your administrator opened your account",
                            "The administrator of your organization signed in to this Harness from the Accounts page.",
                            "warning", "accounts")
    resp = RedirectResponse("/", status_code=303)
    security.set_cookie(resp, request)
    return resp
