"""Sessions + uploads. See docs/dev/API.md#sessions."""
from __future__ import annotations

import asyncio
import json
import mimetypes
import os
import re
import time
from pathlib import Path
from typing import Any, AsyncIterator, Callable

from fastapi import APIRouter, Depends, File, HTTPException, Query, Request, UploadFile
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, field_validator

from .. import media, security, streamcap
from .. import uploads as upload_limits
from ..security import require_auth
from ..engines import claude_costfix as costfix
from ..sessions import limitretry, maintenance, opened, service, wake
from ..sessions.service import SessionError

router = APIRouter(prefix="/api", tags=["sessions"], dependencies=[Depends(require_auth)])

HEARTBEAT_S = 15.0
# A change of the session's log or meta wakes its streams at once (sessions/wake.py: inotify, ~0.05-0.1 s); they
# also look every WAKE_RUNNING_S while it runs, every POLL_IDLE_S otherwise. Without inotify they poll:
POLL_RUNNING_S = 0.1           # a running session's log is checked this often (a stat): new events show ~0.05 s after
POLL_IDLE_S = 1.0
POLL_QUIET_S = 0.25            # a running session silent for QUIET_AFTER_S (thinking, a long tool) is checked less often
QUIET_AFTER_S = 3.0
WAKE_RUNNING_S = 2.0


class _Text(BaseModel):
    """A lone surrogate ("\\ud800" is valid JSON) cannot be written as UTF-8 to the session's files: a 422, not a 500."""

    @field_validator("*")
    @classmethod
    def _utf8(cls, v: Any) -> Any:
        for s in v if isinstance(v, list) else (v,):
            if isinstance(s, str) and not s.isascii():
                try:
                    s.encode("utf-8")
                except UnicodeEncodeError:
                    raise ValueError("text cut inside a character (lone surrogate)") from None
        return v


CLIENT_ID_RE = r"^[A-Za-z0-9_-]{1,64}$"


class WorktreeIn(BaseModel):
    repo: str
    base: str | None = Field(None, max_length=200)
    prepare: str | None = Field(None, max_length=500)    # this time only ("" = none); remembered with `remember`
    copy_env: bool | None = None
    remember: bool = False                               # keep prepare / copy_env for the next copies of this repo


class CreateIn(_Text):
    path: str = ""
    message: str | None = None
    title: str | None = None
    model: str | None = None
    engine: str | None = Field(None, max_length=40)   # the session's own engine ("" / None: Harness's, Settings -> Engine)
    effort: str | None = None         # low | medium | high | xhigh | max ("" = Claude Code's default)
    attachments: list[str] = Field(default_factory=list)
    plan_mode: bool = False
    push: bool = True                 # False: this session never rings the phones (Mobile notifications)
    voice: str | None = None          # absolute path of a voice message sent directly (transcribed afterwards)
    client_id: str | None = Field(None, pattern=CLIENT_ID_RE)   # the sender's id for the first message (see MessageIn)
    worktree: WorktreeIn | None = None                    # work on a separate copy (Code mode, worktrees.py)


class PatchIn(_Text):
    title: str | None = None
    model: str | None = None
    engine: str | None = Field(None, max_length=40)   # "" = back to the engine of the whole of Harness
    effort: str | None = None
    archived: bool | None = None
    notify: bool | None = None
    push: bool | None = None          # Mobile notifications of this session (False = muted)
    favorite: bool | None = None
    path: str | None = None           # move to another topic (idle sessions only)
    plan_mode: bool | None = None


class AskIn(_Text):
    question: str = ""


class ApproveIn(_Text):
    text: str = ""      # what the conversation shows (the client's language), e.g. "Plan validated - go ahead."


class HideIn(BaseModel):
    at: float
    hidden: bool = True


class MentionIn(BaseModel):
    kind: str = Field(max_length=16)
    ref: str = Field(max_length=300)


class MessageIn(_Text):
    text: str = ""
    attachments: list[str] = Field(default_factory=list)
    # sent during a voice call (the language of the call): Claude is told it is on the phone, answers short and
    # easy to say, in that language
    call: str | None = Field(None, pattern=r"^[a-z]{2,3}$")
    voice: str | None = None  # absolute path of a voice message sent directly: transcribed on the server, then sent
    # The sender's own id for this message, found again in its queue item and its log line (`client_ids`): a page
    # reloaded mid-send tells whether the server got it.
    client_id: str | None = Field(None, pattern=CLIENT_ID_RE)
    # @ of the composer: who the message names (mentions.resolve); Claude is told how to write to each
    mentions: list[MentionIn] = Field(default_factory=list, max_length=20)


async def _call(fn: Callable[..., Any], *args: Any, **kw: Any) -> Any:
    """Run a blocking service call in a thread, mapping SessionError to HTTP errors."""
    try:
        return await asyncio.to_thread(fn, *args, **kw)
    except SessionError as e:
        raise HTTPException(e.status, detail={"error": e.code, "message": e.message}) from None


async def _engine_ready(engine: str | None) -> None:
    """A session's own engine is only taken when it can answer now (installed, signed in or its key chosen): 409
    with what is missing, as "Switch all of Harness to ..." (api/engines.check_switch). None / "": nothing to check."""
    if not engine:
        return
    from . import engines as engines_api
    try:
        await asyncio.to_thread(engines_api.check_switch, engine)
    except ValueError as e:
        code, msg = e.args
        raise HTTPException(409 if code == "not_ready" else 400, detail={"error": code, "message": msg}) from None


def _found(s: dict | None) -> dict:
    if s is None:
        raise HTTPException(404, detail={"error": "not_found", "message": "Session not found"})
    return s


async def startup() -> None:
    service.start_watcher()
    limitretry.start()           # a turn stopped by the usage limit starts again after the reset
    costfix.start_background()   # one-time repair of costs counted before 2.0.0a32
    maintenance.start_background()   # nightly: compact the logs written that day, remove unused lock files


async def shutdown() -> None:
    await service.stop_watcher()
    await limitretry.stop()


# ---- collection ----------------------------------------------------------------------------
@router.get("/sessions")
async def list_sessions(path: str | None = None, archived: int | None = Query(None, ge=0, le=1)):
    arch = None if archived is None else bool(archived)
    rows = await _call(service.list_sessions, path.strip("/") if path is not None else None, arch)
    if path is None:                    # Jarvis's sessions live on its page (unless its setting shows them)
        from .. import jarvis
        rows = [s for s in rows if not jarvis.hides(s.get("path"))]
    # Plain JSON data: a JSONResponse skips FastAPI's jsonable_encoder walk (~11 ms for 300 sessions), same body.
    return JSONResponse(rows)


@router.post("/sessions")
async def create_session(body: CreateIn):
    wt = None
    if body.worktree:
        wt = {"repo": body.worktree.repo, "base": body.worktree.base, "prepare": body.worktree.prepare,
              "copy_env": body.worktree.copy_env}
        if body.worktree.remember:
            await asyncio.to_thread(_remember_copy, body.worktree)
    await _engine_ready(body.engine)
    return await _call(service.create_session, body.path, message=body.message, title=body.title,
                       model=body.model, engine=body.engine, effort=body.effort, attachments=body.attachments, source="web",
                       plan_mode=body.plan_mode, voice_path=body.voice, client_id=body.client_id, worktree=wt,
                       push=body.push)


def _remember_copy(w: WorktreeIn) -> None:
    from .. import codediff, worktrees
    from ..gitsafe import GitError
    if not worktrees.enabled():
        return                                            # create_session refuses it (code_mode_off): nothing kept
    try:
        repo = worktrees.main_clone(codediff.checked_repo(w.repo))
    except GitError:
        return                                            # create_session says why
    worktrees.set_prefs(repo, prepare=w.prepare, copy_env=w.copy_env)


@router.get("/sessions/search")
async def search(q: str = ""):
    return await _call(service.search, q)


class OpenIn(BaseModel):
    open: list[str] = Field(default_factory=list, max_length=200)
    close: list[str] = Field(default_factory=list, max_length=200)
    order: list[str] = Field(default_factory=list, max_length=200)
    tabs: bool | None = None
    front: str | None = Field(default=None, max_length=64)


@router.get("/sessions/open")
async def open_sessions():
    """The sessions open on screen, shared by the user's browsers (sessions/opened.py); `ids: null` = none shared yet."""
    return await asyncio.to_thread(opened.load)


@router.post("/sessions/open")
async def set_open_sessions(body: OpenIn):
    return await asyncio.to_thread(opened.update, body.open, body.close, body.order, body.tabs, body.front)


# ---- one session ---------------------------------------------------------------------------
@router.get("/sessions/{sid}")
async def get_session(sid: str):
    return _found(await _call(service.get_session, sid))


@router.patch("/sessions/{sid}")
async def patch_session(sid: str, body: PatchIn):
    await _engine_ready(body.engine)
    return await _call(service.update_session, sid, title=body.title, model=body.model, effort=body.effort,
                       engine=body.engine, archived=body.archived, notify=body.notify, plan_mode=body.plan_mode,
                       favorite=body.favorite, path=body.path, push=body.push)


@router.post("/sessions/{sid}/ask")
async def ask_aside(sid: str, body: AskIn):
    """Side question: Claude answers about the session without interrupting it (nothing is saved)."""
    from ..sessions import aside
    return await _call(aside.ask, sid, body.question)


@router.post("/sessions/{sid}/plan/approve")
async def approve_plan(sid: str, body: ApproveIn):
    return await _call(service.approve_plan, sid, body.text)


@router.delete("/sessions/{sid}")
async def delete_session(sid: str):
    await _call(service.delete_session, sid)
    return {"ok": True}


@router.post("/sessions/{sid}/messages")
async def send_message(sid: str, body: MessageIn):
    return await _call(service.send_message, sid, body.text, body.attachments, "web",
                       call=body.call, voice_path=body.voice, client_id=body.client_id,
                       mentions=[m.model_dump() for m in body.mentions])


@router.get("/sessions/{sid}/mentions")
async def mentions(sid: str):
    """Who the composer's @ can name: the other sessions, the agents, the Team contacts and groups."""
    from .. import mentions as mentions_mod
    return {"items": await _call(mentions_mod.candidates, sid)}


@router.post("/sessions/{sid}/queue/take")
async def take_queue(sid: str):
    return await _call(service.take_queue, sid)


@router.post("/sessions/{sid}/hide")
async def hide_message(sid: str, body: HideIn):
    await _call(service.hide_message, sid, body.at, body.hidden)
    return {"ok": True}


@router.post("/sessions/{sid}/inject")
async def inject(sid: str):
    return await _call(service.inject, sid)


@router.post("/sessions/{sid}/steer")
async def steer(sid: str):
    return await _call(service.steer, sid)


@router.delete("/sessions/{sid}/queue")
async def clear_queue(sid: str):
    await _call(service.clear_queue, sid)
    return {"ok": True}


@router.post("/sessions/{sid}/stop")
async def stop(sid: str):
    await _call(service.stop, sid)
    return {"ok": True}


@router.post("/sessions/{sid}/compact")
async def compact(sid: str):
    await _call(service.compact, sid)
    return {"ok": True}


@router.post("/sessions/{sid}/handoff")
async def handoff(sid: str):
    return await _call(service.handoff, sid)


class SeenIn(BaseModel):
    seen: bool = True


@router.post("/sessions/{sid}/seen")
async def seen(sid: str, body: SeenIn | None = None):
    await _call(service.mark_seen, sid, body.seen if body else True)
    return {"ok": True}


@router.get("/sessions/{sid}/turns")
async def turns(sid: str):
    """What each turn of the session did, in numbers (trace.py): duration, model and tool calls, tokens, cost."""
    from ..sessions import trace
    _found(await asyncio.to_thread(service.get_session, sid))
    return {"turns": await asyncio.to_thread(trace.turns, sid)}


@router.get("/sessions/{sid}/turns/{n}")
async def turn(sid: str, n: int, download: bool = False):
    """One turn step by step: every model call and tool call with its time, tokens and outcome."""
    from ..sessions import trace
    _found(await asyncio.to_thread(service.get_session, sid))
    t = await asyncio.to_thread(trace.turn, sid, n) if 1 <= n <= 1_000_000 else None
    if t is None:
        raise HTTPException(404, detail={"error": "not_found", "message": "Turn not found"})
    head = {"Content-Disposition": f'attachment; filename="harness-turn-{sid[:8]}-{n}.json"'} if download else {}
    return JSONResponse({"session": sid, "turn": t}, headers=head)


@router.get("/sessions/{sid}/events")
async def events(sid: str, from_: int | None = Query(None, alias="from", ge=0),
                 tail: int | None = Query(None, ge=1, le=5000), before: int | None = Query(None, ge=0),
                 limit: int = Query(200, ge=1, le=5000)):
    """Forward (`from`), last events (`tail`) or backward paging (`before` + `limit`)."""
    if tail is not None or before is not None:
        page = await _call(service.read_back, sid, before, tail if tail is not None else limit)
        s = _found(await _call(service.get_session, sid))
        if page.get("reset"):
            return {"events": [], "reset": True, "state": s["state"]}
        media.warm_events(page.get("events") or [])
        return JSONResponse({**page, "state": s["state"]})
    from_ = from_ or 0
    if not await asyncio.to_thread(service.offset_valid, sid, from_):
        s = _found(await _call(service.get_session, sid))
        return {"events": [], "next": from_, "state": s["state"], "more": False, "reset": True}
    evs, nxt = await _call(service.read_events, sid, from_)
    s = _found(await _call(service.get_session, sid))
    more = await asyncio.to_thread(service.has_more, sid, nxt)
    return JSONResponse({"events": evs, "next": nxt, "state": s["state"], "more": more})


@router.get("/sessions/{sid}/stream")
async def stream(sid: str, request: Request, from_: int = Query(0, alias="from", ge=0)):
    _found(await _call(service.get_session, sid))
    return streamcap.stream_response(request.cookies.get(security.COOKIE), lambda: _sse(sid, from_, request),
                                     media_type="text/event-stream",
                                     headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})


def _frame(event: str, data: Any) -> str:
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


def _probe(sid: str) -> tuple[tuple[int, int] | None, tuple[int, int, int] | None]:
    return service.log_ident(sid), service.meta_ident(sid)


def _read_tick(sid: str, offset: int | None, session: bool) -> tuple[list[dict], int | None, bool, dict | None]:
    """New events from `offset` (None = the log did not grow), whether more are waiting, and the Session (when
    asked). Raises SessionError when the session is gone."""
    evs, nxt, more = [], offset, False
    if offset is not None:
        evs, nxt = service.read_events(sid, offset)
        more = bool(evs) and service.has_more(sid, nxt)
    return evs, nxt, more, (service.get_session(sid) if session else None)


async def _sse(sid: str, offset: int, request: Request) -> AsyncIterator[str]:
    """Tail the raw log: `events` frames as lines arrive, `state` frames when the Session changes,
    `reset` (then end of stream) when the log was rewritten under us: the client reloads the tail.
    A quiet tick is one stat of the log and of the meta file; events and the Session are only read when
    they changed (a running Session is re-read at least every POLL_IDLE_S: a dead runner is repaired there)."""
    auth = security.StreamAuth(request.cookies.get(security.COOKIE))
    yield "retry: 3000\n\n"
    last_state = ""
    last_out = time.monotonic()
    if not await asyncio.to_thread(service.offset_valid, sid, offset):
        yield _frame("reset", {})                      # the client's offset belongs to an older log
        return
    ident = await asyncio.to_thread(service.log_ident, sid)
    s: dict | None = None
    seen_meta: tuple[int, int, int] | None = None      # meta file stat when `s` was read
    read_at = 0.0
    changed_at = time.monotonic()                      # last new event or state frame
    while True:
        if await request.is_disconnected():
            return
        if not auth.ok():                              # signed out / password changed / expired: close
            return
        ev = wake.mark(sid)                            # before looking: a change from now on ends the wait below
        cur, meta = _probe(sid)                         # two stat() calls: cheaper inline than a thread hop per tick
        if ident and cur and (cur[0] != ident[0] or cur[1] < offset):
            yield _frame("reset", {})                  # log rewritten (compact-logs) or shrunk
            return
        ident = cur or ident
        if meta is None:
            yield _frame("state", None)                # deleted
            return
        grew = cur is not None and cur[1] > offset
        stale = s is None or meta != seen_meta or (
            s["state"] == "running" and time.monotonic() - read_at >= POLL_IDLE_S)
        evs: list[dict] = []
        more = False
        if grew or stale:
            try:
                evs, nxt, more, fresh = await asyncio.to_thread(_read_tick, sid, offset if grew else None, stale)
            except SessionError:
                yield _frame("state", None)
                return
            media.warm_events(evs)
            if nxt is not None and nxt != offset:
                offset = nxt
                if evs:
                    yield _frame("events", {"events": evs, "next": nxt})
                    last_out = changed_at = time.monotonic()
            if stale:
                if fresh is None:
                    yield _frame("state", None)
                    return
                s, seen_meta, read_at = fresh, meta, time.monotonic()
                sig = json.dumps(s, sort_keys=True)
                if sig != last_state:
                    last_state = sig
                    yield _frame("state", s)
                    last_out = changed_at = time.monotonic()
        if more:
            continue                                   # a long backlog: keep reading
        if time.monotonic() - last_out >= HEARTBEAT_S:
            yield ": ping\n\n"
            last_out = time.monotonic()
        running = bool(s and s["state"] == "running")
        if ev is not None:
            await wake.wait(ev, WAKE_RUNNING_S if running else POLL_IDLE_S)
        elif running:
            await asyncio.sleep(POLL_RUNNING_S if time.monotonic() - changed_at < QUIET_AFTER_S else POLL_QUIET_S)
        else:
            await asyncio.sleep(POLL_IDLE_S)


# ---- uploads -------------------------------------------------------------------------------
_SAFE = re.compile(r"[^A-Za-z0-9._ -]+")


def safe_name(name: str) -> str:
    base = _SAFE.sub("_", Path(name or "file").name).strip(" .") or "file"
    if len(base) <= 120:
        return base
    stem, dot, ext = base.rpartition(".")
    ext = dot + ext if stem and len(ext) <= 20 else ""   # a long name keeps its extension (a .png stays an image)
    return (base[:120 - len(ext)].rstrip(" .") or "file") + ext


def unique_path(folder: Path, name: str) -> Path:
    p = folder / name
    stem, suf, n = p.stem, p.suffix, 1
    while p.exists():
        p = folder / f"{stem}-{n}{suf}"
        n += 1
    return p


def reserve_path(folder: Path, name: str) -> tuple[Path, int]:
    """Like unique_path, but creates the file exclusively (O_EXCL): two uploads with the same name at
    the same moment can never write into the same file. Returns (path, open fd)."""
    p = folder / name
    stem, suf, n = p.stem, p.suffix, 1
    while True:
        try:
            return p, os.open(p, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o666)
        except FileExistsError:
            p = folder / f"{stem}-{n}{suf}"
            n += 1


def save_upload(up: UploadFile, folder: Path) -> dict:
    """Copy one spooled upload into `folder`: 413 over `upload_max_mb`, 507 when the copy would leave less
    than `upload_min_free_mb` free there (maxxing/uploads.py)."""
    size = up.size
    if size is None:
        try:
            size = os.fstat(up.file.fileno()).st_size
        except (OSError, AttributeError, ValueError):
            size = 0
    upload_limits.check_room(folder, size)
    max_b, _ = upload_limits.limits()
    dest, fd = reserve_path(folder, safe_name(up.filename or "file"))
    try:
        with os.fdopen(fd, "wb") as out:
            done = 0
            while chunk := up.file.read(1024 * 1024):
                done += len(chunk)
                if max_b and done > max_b:
                    raise upload_limits.too_large(max_b)
                out.write(chunk)
    except BaseException:
        dest.unlink(missing_ok=True)                    # no half-written file left behind
        raise
    return {"path": str(dest), "name": dest.name, "size": dest.stat().st_size,
            "mime": up.content_type or mimetypes.guess_type(dest.name)[0] or "application/octet-stream"}


def save_uploads(files: list[UploadFile], folder: Path) -> list[dict]:
    """All the files of one request, or none: a 413/507 on one removes those saved before it
    (a client retrying the request would otherwise get `f0-1.bin` next to the kept `f0.bin`)."""
    saved: list[dict] = []
    try:
        for up in files:
            saved.append(save_upload(up, folder))
    except BaseException:
        for done in saved:
            Path(done["path"]).unlink(missing_ok=True)
        raise
    return saved


@router.post("/uploads")
async def uploads(path: str = "", file: list[UploadFile] = File(...)):
    folder = await _call(service.uploads_dir, path.strip("/"))
    return {"files": await asyncio.to_thread(save_uploads, file, folder)}
