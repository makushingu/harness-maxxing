"""Local models (maxxing/local_models.py): the Local models page and the gateway that serves them.

Signed in:
  GET    /api/local-models                    {on, url, local_url, models (with their kind), servers, backends, keys,
                                               machine, suggestions}  (only {on, url, local_url} when off)
  GET    /api/local-models/key                {value} the default key (from the vault), "" when it is gone
  POST   /api/local-models/keys               {name} -> {key, value}  (the value is shown once)
  POST   /api/local-models/keys/default       a new default key (the old one stops working) -> {key, value}
  DELETE /api/local-models/keys/{id}
  GET    /api/local-models/usage?days=30      {days, total, per_day, models, callers}: what each model did, and who
                                               asked (an API key or Harness itself): local_models_usage.py
  PUT    /api/local-models/backends           {urls: [...]} OpenAI-compatible servers added by hand
Installing an engine, downloading or removing a model: a session does it (the page opens one, skill
maxxing-local-models), never this API.
Public, the key is the permission (Authorization: Bearer <key> or x-api-key: <key>):
  GET    /api/local-models/v1/models          OpenAI list of every model found
  POST   /api/local-models/v1/{chat/completions|completions|embeddings|responses|messages|messages/count_tokens|
                             images/generations|audio/transcriptions|audio/speech}
         relayed (streams too) to the server that has the body's `model` (a form field for audio/transcriptions);
         the `harness/...` models (Whisper of the dictation, Piper) run here
"""
from __future__ import annotations

import asyncio
import json
import tempfile
import time
from pathlib import Path

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse, PlainTextResponse, Response, StreamingResponse
from pydantic import BaseModel, Field
from starlette.background import BackgroundTask

from .. import config, local_models as lm, local_models_usage as lmu
from ..security import require_auth

router = APIRouter(prefix="/api/local-models", tags=["local-models"])
AUTH = [Depends(require_auth)]
RELAYED = {"chat/completions", "completions", "embeddings", "responses", "messages", "messages/count_tokens",
           "images/generations", "audio/transcriptions", "audio/speech"}


def _on() -> None:
    if not lm.enabled():
        raise HTTPException(409, detail={"error": "off", "message": "Local models are off (Settings -> Features)"})


def _bad(code: str, msg: str, status: int = 400) -> HTTPException:
    return HTTPException(status, detail={"error": code, "message": msg})


async def shutdown() -> None:
    await asyncio.to_thread(lmu.flush)              # what was counted in the last seconds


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
    try:
        key, value = await asyncio.to_thread(lm.create_key, "default", True)
    except ValueError:
        raise _bad("too_many_keys", f"{lm.MAX_KEYS} keys at most: revoke one first") from None
    return {"key": key, "value": value}


@router.delete("/keys/{kid}", dependencies=AUTH)
async def revoke(kid: str):
    if not await asyncio.to_thread(lm.revoke_key, kid):
        raise _bad("not_found", "No such key", 404)
    return {"ok": True}


@router.get("/usage", dependencies=AUTH)
async def usage(days: int = 30):
    """The Usage tab: what each model did and who asked for it (local_models_usage.summary)."""
    _on()
    out = await asyncio.to_thread(lmu.summary, days)
    keys = {k["id"]: k for k in await asyncio.to_thread(lm.list_keys)}
    for c in out["callers"]:
        k = keys.get(c["via"].removeprefix("key:")) if c["via"].startswith("key:") else None
        c["name"] = k["name"] if k else ""
        c["default"] = bool(k and k["default"])
        c["revoked"] = c["via"].startswith("key:") and k is None
    return out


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


# ---- the gateway -----------------------------------------------------------------------------------------
def _err(status: int, code: str, msg: str) -> JSONResponse:
    # the OpenAI shape (Anthropic clients read `error.message` too)
    return JSONResponse({"error": {"message": msg, "type": code, "code": code}}, status_code=status)


def _key_of(request: Request) -> str:
    auth = request.headers.get("authorization", "")
    if auth.lower().startswith("bearer "):
        return auth[7:].strip()
    return request.headers.get("x-api-key", "").strip()


def _gate(request: Request) -> JSONResponse | str:
    """An error, or the id of the request's key."""
    if not lm.enabled():
        return _err(404, "not_found", "Local models are off on this server")
    if not (kid := lm.check_key(_key_of(request))):
        return _err(401, "invalid_api_key", "Missing or wrong API key (Local models page -> Address and keys)")
    return kid


@router.get("/v1/models")
async def gw_models(request: Request):
    if not isinstance(e := await asyncio.to_thread(_gate, request), str):
        return e
    d = await lm.discover()
    now = int(time.time())
    return {"object": "list", "data": [{"id": m["id"], "object": "model", "created": now,
                                        "owned_by": m["source"]} for m in d["models"]]}


@router.get("/v1/models/{model:path}")
async def gw_model(model: str, request: Request):
    """One model (OpenAI clients check the model they were given with it)."""
    if not isinstance(e := await asyncio.to_thread(_gate, request), str):
        return e
    m = await lm.route(model)
    if m is None:
        return _err(404, "model_not_found", f"No local model named {model!r} (GET /v1/models lists them)")
    return {"id": model, "object": "model", "created": int(time.time()), "owned_by": m["source"]}


MAX_UPLOADS = 4                  # multipart bodies (audio files) the gateway holds in memory at once
_uploads = 0


@router.post("/v1/{path:path}")
async def gw_relay(path: str, request: Request):
    global _uploads
    if not isinstance(kid := await asyncio.to_thread(_gate, request), str):
        return kid
    lmu.via.set(f"key:{kid}")                       # the voice of Harness counts its calls under this key too
    if path not in RELAYED:
        return _err(404, "not_found", f"Unknown endpoint /v1/{path}")
    upload = request.headers.get("content-type", "").startswith("multipart/form-data")
    if upload:
        if _uploads >= MAX_UPLOADS:
            return _err(429, "rate_limit_exceeded", "Too many files sent at once: try again in a moment")
        _uploads += 1
    try:
        return await _relay(path, request, upload)
    finally:
        if upload:
            _uploads -= 1


async def _relay(path: str, request: Request, upload: bool):
    body = await request.body()
    form, data = None, {}
    if upload:
        form = await request.form()                  # read from the body already in memory
        model = form.get("model")
    else:
        try:
            data = json.loads(body)
            model = data.get("model")
        except (ValueError, AttributeError):
            data, model = {}, None
    if not isinstance(model, str) or not model:
        return _err(400, "invalid_request_error", "The body needs a `model` (GET /v1/models lists them)")
    m = await lm.route(model)
    if m is None:
        return _err(404, "model_not_found", f"No local model named {model!r} (GET /v1/models lists them)")
    if m["server"] == "harness":
        return await _harness(path, m, form, data)
    headers = {k: v for k, v in request.headers.items()
               if k.lower() in ("content-type", "accept", "anthropic-version", "anthropic-beta")}
    headers["accept-encoding"] = "identity"         # the raw bytes are relayed: never a compressed body
    found = [s for s in await lm.device_servers() if s["base"] == m["base"]] if m.get("device") else None
    if m.get("device") and not found:               # gone offline since the list: never the system's DNS for it
        return _err(503, "device_offline", f"The computer that serves {model!r} is not connected right now")
    client = lm.client(httpx.Timeout(600, connect=10 if found else 5), found)
    up = m.get("upstream") or model
    t0 = time.monotonic()
    try:
        if up != model and upload:                   # a model of a device (`laptop/whisper`): its own name there
            fields = {k: v for k, v in form.multi_items() if isinstance(v, str)}
            fields["model"] = up
            files = [(k, (v.filename or "file", await v.read(), v.content_type or "application/octet-stream"))
                     for k, v in form.multi_items() if not isinstance(v, str)]
            headers.pop("content-type", None)
            req = client.build_request("POST", f"{m['base']}/v1/{path}", data=fields, files=files, headers=headers,
                                       params=dict(request.query_params))
        else:
            if up != model:
                body = json.dumps({**data, "model": up}).encode()
            req = client.build_request("POST", f"{m['base']}/v1/{path}", content=body, headers=headers,
                                       params=dict(request.query_params))
        r = await client.send(req, stream=True)
    except httpx.HTTPError:
        await client.aclose()
        lmu.record(model, ok=False, ms=(time.monotonic() - t0) * 1000)
        return _err(502, "server_unreachable", f"The server of {model!r} ({m['source']}) is not answering")

    meter = lmu.Meter(r.headers.get("content-type", "")) if r.status_code < 400 else None
    counted = False

    def count(ok: bool) -> None:
        nonlocal counted
        if counted:
            return
        counted = True
        tin, tout = meter.done() if meter else (0, 0)
        said = data.get("input") if path == "audio/speech" else None
        lmu.record(model, ok=ok, ms=(time.monotonic() - t0) * 1000, tokens_in=tin, tokens_out=tout,
                   chars=len(said) if isinstance(said, str) else 0)

    async def relay():
        ok = r.status_code < 400
        try:
            async for chunk in r.aiter_raw():
                if meter:
                    meter.feed(chunk)
                yield chunk
        except Exception:
            ok = False
            raise
        finally:
            count(ok)

    async def close():
        count(False)                                # the answer never reached its end
        await r.aclose()
        await client.aclose()

    keep = {k: v for k, v in r.headers.items() if k.lower() in ("content-type", "cache-control")}
    keep.setdefault("cache-control", "no-store")
    keep["x-accel-buffering"] = "no"
    return StreamingResponse(relay(), status_code=r.status_code, headers=keep, background=BackgroundTask(close))


MAX_VOICE = 2                    # voice requests of the gateway at once: each waits in a thread of the shared pool
_voice = 0


async def _harness(path: str, m: dict, form, data: dict):
    """A voice model of Harness: Whisper (audio/transcriptions) or Piper (audio/speech), run on this server."""
    global _voice
    want = {"transcript": "audio/transcriptions", "tts": "audio/speech"}[m["kind"]]
    if path != want:
        return _err(400, "invalid_request_error", f"{m['id']} is served on /v1/{want}")
    if _voice >= MAX_VOICE:          # a queue of transcriptions would starve the other routes of threads
        return _err(429, "rate_limit_exceeded", "The voice of Harness is busy: try again in a moment")
    _voice += 1
    try:
        return await _harness_run(path, m, form, data, want)
    finally:
        _voice -= 1


async def _harness_run(path: str, m: dict, form, data: dict, want: str):
    from ..voice import VoiceError
    try:
        if form is not None:
            f = form.get("file")
            fmt = form.get("response_format") or "json"
            if not hasattr(f, "read"):
                return _err(400, "invalid_request_error", "The form needs a `file`")
            if fmt not in ("json", "text", "verbose_json"):
                return _err(400, "invalid_request_error", "response_format: json, text or verbose_json")
            lang = form.get("language")
            suf = Path(f.filename or "a").suffix.lower()    # a name from the client: letters and digits only
            if not (len(suf) <= 6 and suf[1:].isascii() and suf[1:].isalnum()):
                suf = ""
            with tempfile.NamedTemporaryFile(suffix=suf,
                                             dir=config.state_dir("voice", "tmp")) as tmp:
                tmp.write(await f.read())
                tmp.flush()
                out, kind = await asyncio.to_thread(lm.harness_transcribe, Path(tmp.name), m["id"],
                                                    lang if isinstance(lang, str) else None, fmt)
            return PlainTextResponse(out) if kind == "text/plain" else JSONResponse(out)
        if want != "audio/speech":
            return _err(400, "invalid_request_error", "audio/transcriptions takes a multipart form")
        text, fmt = data.get("input"), data.get("response_format") or "mp3"
        if not isinstance(text, str) or not text.strip():
            return _err(400, "invalid_request_error", "The body needs an `input` text")
        if len(text) > 4000:
            return _err(400, "invalid_request_error", "`input`: 4000 characters at most")
        if not isinstance(fmt, str) or fmt not in lm.AUDIO_TYPES:
            return _err(400, "invalid_request_error", f"response_format: {', '.join(lm.AUDIO_TYPES)}")
        try:
            speed = float(data.get("speed") or 1.0)
        except (TypeError, ValueError):
            speed = 1.0
        voice = data.get("voice") if isinstance(data.get("voice"), str) else None
        audio = await asyncio.to_thread(lm.harness_speech, text, voice, speed, fmt)
        return Response(audio, media_type=lm.AUDIO_TYPES[fmt], headers={"cache-control": "no-store"})
    except VoiceError as e:
        return _err(e.status, e.code, e.message)
