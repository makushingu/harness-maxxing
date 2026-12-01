"""Local models (maxxing/local_models.py): Settings -> Local models and the gateway that serves them.

Signed in:
  GET    /api/local-models                    {on, url, local_url, ollama, models, servers, backends, keys, machine,
                                               suggestions, pulls, install}  (only {on, url, local_url} when off)
  GET    /api/local-models/key                {value} the default key (from the vault), "" when it is gone
  POST   /api/local-models/keys               {name} -> {key, value}  (the value is shown once)
  POST   /api/local-models/keys/default       a new default key (the old one stops working) -> {key, value}
  DELETE /api/local-models/keys/{id}
  PUT    /api/local-models/backends           {urls: [...]} OpenAI-compatible servers added by hand
  POST   /api/local-models/install            Ollama's install script (Linux, root) or {manual: true, command}
  POST   /api/local-models/pull               {name} download a model with Ollama (progress in GET .pulls)
  DELETE /api/local-models/models/{name}      remove an Ollama model
Public, the key is the permission (Authorization: Bearer <key> or x-api-key: <key>):
  GET    /api/local-models/v1/models          OpenAI list of every model found
  POST   /api/local-models/v1/{chat/completions|completions|embeddings|responses|messages|messages/count_tokens}
         relayed (streams too) to the server that has the body's `model`
"""
from __future__ import annotations

import asyncio
import json
import time

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, Field
from starlette.background import BackgroundTask

from .. import local_models as lm
from ..security import require_auth

router = APIRouter(prefix="/api/local-models", tags=["local-models"])
AUTH = [Depends(require_auth)]
RELAYED = {"chat/completions", "completions", "embeddings", "responses", "messages", "messages/count_tokens"}
_tasks: set[asyncio.Task] = set()


def _on() -> None:
    if not lm.enabled():
        raise HTTPException(409, detail={"error": "off", "message": "Local models are off (Settings -> Features)"})


def _bad(code: str, msg: str, status: int = 400) -> HTTPException:
    return HTTPException(status, detail={"error": code, "message": msg})


# ---- the page --------------------------------------------------------------------------------------------
@router.get("", dependencies=AUTH)
async def status():
    return await lm.status()


@router.get("/key", dependencies=AUTH)
async def default_key():
    _on()
    return {"value": await asyncio.to_thread(lm.default_key_value)}


class NewKey(BaseModel):
    name: str = Field("", max_length=60)


@router.post("/keys", dependencies=AUTH)
async def new_key(body: NewKey):
    _on()
    try:
        key, value = await asyncio.to_thread(lm.create_key, body.name)
    except ValueError:
        raise _bad("too_many_keys", f"{lm.MAX_KEYS} keys at most: revoke one first") from None
    return {"key": key, "value": value}


@router.post("/keys/default", dependencies=AUTH)
async def new_default_key():
    _on()
    key, value = await asyncio.to_thread(lm.create_key, "default", True)
    return {"key": key, "value": value}


@router.delete("/keys/{kid}", dependencies=AUTH)
async def revoke(kid: str):
    if not await asyncio.to_thread(lm.revoke_key, kid):
        raise _bad("not_found", "No such key", 404)
    return {"ok": True}


class Backends(BaseModel):
    urls: list[str] = Field(default_factory=list, max_length=lm.MAX_BACKENDS)


@router.put("/backends", dependencies=AUTH)
async def put_backends(body: Backends):
    _on()
    try:
        urls = await asyncio.to_thread(lm.set_backends, body.urls)
    except ValueError:
        raise _bad("bad_url", "An address: http(s)://host:port of an OpenAI-compatible server") from None
    lm.forget()
    return {"backends": urls}


@router.post("/install", dependencies=AUTH)
async def install():
    _on()
    return await asyncio.to_thread(lm.start_install)


class Pull(BaseModel):
    name: str = Field(..., max_length=200)


@router.post("/pull", dependencies=AUTH)
async def pull(body: Pull):
    _on()
    try:
        name = lm.clean_model_name(body.name)
    except ValueError:
        raise _bad("bad_model", "A model name of the Ollama library, like llama3.2:3b") from None
    if name in lm._pulls and not lm._pulls[name]["done"]:   # noqa: SLF001
        return {"ok": True, "name": name}
    t = asyncio.create_task(lm.pull(name))
    _tasks.add(t)
    t.add_done_callback(_tasks.discard)
    return {"ok": True, "name": name}


@router.delete("/models/{name:path}", dependencies=AUTH)
async def delete_model(name: str):
    _on()
    try:
        name = lm.clean_model_name(name)
    except ValueError:
        raise _bad("bad_model", "Not a model name") from None
    if not await lm.delete(name):
        raise _bad("not_removed", "Ollama could not remove this model", 502)
    return {"ok": True}


# ---- the gateway -----------------------------------------------------------------------------------------
def _err(status: int, code: str, msg: str) -> JSONResponse:
    # the OpenAI shape (Anthropic clients read `error.message` too)
    return JSONResponse({"error": {"message": msg, "type": code, "code": code}}, status_code=status)


def _key_of(request: Request) -> str:
    auth = request.headers.get("authorization", "")
    if auth.lower().startswith("bearer "):
        return auth[7:].strip()
    return request.headers.get("x-api-key", "").strip()


def _gate(request: Request) -> JSONResponse | None:
    if not lm.enabled():
        return _err(404, "not_found", "Local models are off on this server")
    if not lm.check_key(_key_of(request)):
        return _err(401, "invalid_api_key", "Missing or wrong API key (Settings -> Local models)")
    return None


@router.get("/v1/models")
async def gw_models(request: Request):
    if (e := await asyncio.to_thread(_gate, request)) is not None:
        return e
    d = await lm.discover()
    now = int(time.time())
    return {"object": "list", "data": [{"id": m["id"], "object": "model", "created": now,
                                        "owned_by": m["source"]} for m in d["models"]]}


@router.post("/v1/{path:path}")
async def gw_relay(path: str, request: Request):
    if (e := await asyncio.to_thread(_gate, request)) is not None:
        return e
    if path not in RELAYED:
        return _err(404, "not_found", f"Unknown endpoint /v1/{path}")
    body = await request.body()
    try:
        model = json.loads(body).get("model")
    except (ValueError, AttributeError):
        model = None
    if not isinstance(model, str) or not model:
        return _err(400, "invalid_request_error", "The body needs a `model` (GET /v1/models lists them)")
    m = await lm.route(model)
    if m is None:
        return _err(404, "model_not_found", f"No local model named {model!r} (GET /v1/models lists them)")
    headers = {k: v for k, v in request.headers.items()
               if k.lower() in ("content-type", "accept", "anthropic-version", "anthropic-beta")}
    client = httpx.AsyncClient(timeout=httpx.Timeout(600, connect=5))
    try:
        req = client.build_request("POST", f"{m['base']}/v1/{path}", content=body, headers=headers,
                                   params=dict(request.query_params))
        r = await client.send(req, stream=True)
    except httpx.HTTPError:
        await client.aclose()
        return _err(502, "server_unreachable", f"The server of {model!r} ({m['source']}) is not answering")

    async def close():
        await r.aclose()
        await client.aclose()

    keep = {k: v for k, v in r.headers.items() if k.lower() in ("content-type", "cache-control")}
    keep.setdefault("cache-control", "no-store")
    keep["x-accel-buffering"] = "no"
    return StreamingResponse(r.aiter_raw(), status_code=r.status_code, headers=keep, background=BackgroundTask(close))
