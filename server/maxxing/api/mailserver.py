"""The mail server of this installation (mailboxes on the user's domain, hosted here): install, domains and their DNS,
mailboxes, aliases, relay, queue, log. See docs/dev/API.md#mail-server."""
from __future__ import annotations

import asyncio
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from .. import mailserver
from ..mailserver import journal, store, system
from ..security import require_auth

router = APIRouter(prefix="/api/mailserver", tags=["mail"], dependencies=[Depends(require_auth)])
_install_lock = asyncio.Lock()


async def _run(fn, *args, **kw):
    try:
        return await asyncio.to_thread(fn, *args, **kw)
    except mailserver.MailServerError as e:
        raise HTTPException(e.status, {"error": e.code, "message": e.message})


def _installed() -> None:
    if not store.ready():
        raise HTTPException(404, {"error": "not_installed", "message": "the mail server is not installed"})


class InstallIn(BaseModel):
    domain: str
    host: Optional[str] = None


class DomainIn(BaseModel):
    name: str


class MailboxIn(BaseModel):
    address: str
    name: str = ""
    password: Optional[str] = None
    add_to_page: bool = True


class PasswordIn(BaseModel):
    password: Optional[str] = None


class AliasIn(BaseModel):
    source: str
    targets: list[str]


class RelayIn(BaseModel):
    host: str = ""
    port: int = 587
    username: str = ""
    password: Optional[str] = None
    spf_include: str = ""


@router.get("")
async def get_status():
    return await _run(mailserver.status)


@router.post("/install")
async def post_install(body: InstallIn):
    if _install_lock.locked():
        raise HTTPException(409, {"error": "busy", "message": "the mail server is being installed"})
    async with _install_lock:
        return await _run(mailserver.install, body.domain, body.host)


@router.post("/checks")
async def post_checks(domain: Optional[str] = None):
    """Check now: `?domain=` the DNS of that domain (1-2 s); without, every domain and sending (about 10 s)."""
    return await _run(mailserver.check, domain)


@router.post("/domains")
async def post_domain(body: DomainIn):
    return await _run(mailserver.add_domain, body.name)


@router.delete("/domains/{name}")
async def delete_domain(name: str):
    await _run(mailserver.remove_domain, name)
    return {"ok": True}


@router.post("/domains/{name}/publish")
async def post_publish(name: str):
    return await _run(mailserver.publish_dns, name)


@router.get("/mailboxes", dependencies=[Depends(_installed)])
async def get_mailboxes():
    return await _run(store.list_mailboxes)


@router.post("/mailboxes")
async def post_mailbox(body: MailboxIn):
    return await _run(mailserver.create_mailbox, body.address, body.name, body.password, body.add_to_page)


@router.post("/mailboxes/{address}/password")
async def post_password(address: str, body: PasswordIn):
    return await _run(mailserver.set_password, address, body.password)


@router.get("/mailboxes/{address}/password")
async def get_password(address: str):
    pw = await _run(mailserver.mailbox_password, address)
    if pw is None:
        raise HTTPException(404, {"error": "not_found", "message": "Harness does not keep this mailbox's password"})
    return {"password": pw}


@router.delete("/mailboxes/{address}")
async def delete_mailbox(address: str, purge: bool = False):
    await _run(mailserver.delete_mailbox, address, purge)
    return {"ok": True}


@router.get("/aliases", dependencies=[Depends(_installed)])
async def get_aliases():
    return await _run(store.list_aliases)


@router.post("/aliases", dependencies=[Depends(_installed)])
async def post_alias(body: AliasIn):
    return await _run(store.set_alias, body.source, body.targets)


@router.delete("/aliases/{source}", dependencies=[Depends(_installed)])
async def delete_alias(source: str):
    await _run(store.remove_alias, source)
    return {"ok": True}


@router.put("/relay")
async def put_relay(body: RelayIn):
    """Send through a relay; an empty host sends directly again. password null keeps the one already set."""
    return await _run(mailserver.set_relay, body.host, body.port, body.username, body.password, body.spf_include)


@router.get("/queue", dependencies=[Depends(_installed)])
async def get_queue():
    return await _run(system.queue)


@router.post("/queue/flush", dependencies=[Depends(_installed)])
async def post_flush():
    await _run(system.flush)
    return await _run(system.queue)


@router.get("/logs", dependencies=[Depends(_installed)])
async def get_logs(tail: int = 300):
    text = await _run(system.logs, max(10, min(tail, 5000)))
    return {"logs": text, "events": journal.events(text)}
