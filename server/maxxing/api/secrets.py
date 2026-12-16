"""Keys vault. See docs/dev/API.md#settings--secrets and maxxing/vault.py."""
from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from .. import vault
from ..security import require_auth

router = APIRouter(prefix="/api/secrets", tags=["secrets"], dependencies=[Depends(require_auth)])


def _own(name: str) -> None:
    """An organization key (an account of a Hub, managed.py) is read-only here."""
    from .. import managed
    if managed.org_key(name):
        raise HTTPException(403, detail={"error": "managed", "message": "This key is set by your organization"})


class SecretIn(BaseModel):
    value: Optional[str] = None
    note: Optional[str] = None
    expose: Optional[bool] = None
    topics: Optional[list[str]] = None      # projects / topics the key is given to; [] = every topic
    create: bool = False          # "Add key": 409 exists instead of replacing a key of that name


@router.get("")
def list_secrets():
    return vault.list_secrets()


@router.put("/{name}")
def put_secret(name: str, body: SecretIn):
    _own(name)
    try:
        vault.put(name, body.value, body.note, body.expose, create=body.create, topics=body.topics)
    except vault.VaultError as e:
        status = 409 if e.code in ("exists", "name_taken") else 400
        raise HTTPException(status, detail={"error": e.code, "message": str(e)}) from None
    return {"ok": True}


@router.get("/{name}/reveal")
def reveal(name: str):
    v = vault.get(name)
    if v is None:
        raise HTTPException(404, detail={"error": "not_found", "message": f"no secret {name}"})
    return {"value": v}


@router.delete("/{name}")
def delete_secret(name: str):
    _own(name)
    if not vault.delete(name):
        raise HTTPException(404, detail={"error": "not_found", "message": f"no secret {name}"})
    return {"ok": True}


class CheckIn(BaseModel):
    command: str = ""             # "" removes the check


@router.put("/{name}/check")
def put_check(name: str, body: CheckIn):
    """A key's health check command (keychecks.py): run with the key as $NAME, once a day by the server."""
    try:
        vault.set_check(name, body.command)
    except vault.VaultError as e:
        raise HTTPException(404 if e.code == "not_found" else 400, detail={"error": e.code, "message": str(e)}) from None
    return {"ok": True}


@router.post("/{name}/check")
def run_check(name: str):
    """Run a key's check now -> {name, ok, out, at}."""
    from .. import keychecks
    if name not in vault.checks():
        raise HTTPException(404, detail={"error": "not_found", "message": f"no check for {name}"})
    return keychecks.run(name)
