"""E-mail page (Settings -> Features -> mail_page): IMAP/SMTP accounts, folders, messages, flags and moves.
Every IMAP/SMTP call runs in a thread of its own small pool (imaplib blocks): a slow or silent mail server then never
holds the threads the rest of the server shares (sign-in, approvals...). See docs/dev/API.md#mail."""
from __future__ import annotations

import asyncio
import concurrent.futures
import contextlib
import contextvars
import functools
import hashlib
import inspect
import json
import logging
import math
import os
import re
import shutil
import threading
import time
from pathlib import Path
from typing import Literal, Optional
from urllib.parse import quote

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from fastapi.responses import Response
from pydantic import BaseModel, Field

from .. import config, mail
from ..mail import imap, outbox, poll, send, store
from ..mail.imap import MailError
from ..security import require_auth

log = logging.getLogger("maxxing.mail")
router = APIRouter(prefix="/api/mail", tags=["mail"], dependencies=[Depends(require_auth)])

STATUS = {"no_account": 404, "not_found": 404, "no_folder": 404, "exists": 409, "invalid": 400, "too_large": 413,
          "no_password": 409, "changed": 409, "auth": 422, "limit": 429, "refused": 422, "forbidden": 403,
          # the mail server failed, not ours: 424, never a 5xx (a proxy such as Cloudflare may hide a 502 body);
          # mail_busy: 503 + Retry-After, the mailbox is held by another request (Cloudflare passes a 503 through)
          "smtp": 424, "unreachable": 424, "tls": 424, "connection": 424, "imap": 424,
          "mail_busy": 503,
          "sent_unknown": 409}      # handed to the SMTP server, then the connection broke: probably sent, never resend blindly

MAIL_THREADS = 8        # one stuck account holds at most 1 + imap.MAX_WAITING of them
_on_pool = threading.local()
_pool = concurrent.futures.ThreadPoolExecutor(MAIL_THREADS, thread_name_prefix="mail",
                                              initializer=lambda: setattr(_on_pool, "yes", True))


def run_on_pool(fn, *args, **kw):
    """From a thread outside the mail pool (an approval clicked in the feed or on Telegram): run fn on the mail pool
    and wait for it, so its IMAP / SMTP work counts in the mail pool's limit like the E-mail page's own calls (the
    caller only waits). Already on the mail pool: runs in place (waiting on itself could fill the pool)."""
    if getattr(_on_pool, "yes", False):
        return fn(*args, **kw)
    ctx = contextvars.copy_context()
    return _pool.submit(ctx.run, functools.partial(fn, *args, **kw)).result()


async def _in_pool(fn, *args, **kw):
    """asyncio.to_thread, on the mail pool."""
    ctx = contextvars.copy_context()
    return await asyncio.get_running_loop().run_in_executor(_pool, functools.partial(ctx.run, fn, *args, **kw))


def _need_on() -> None:
    if not mail.enabled():
        raise HTTPException(409, detail={"error": "disabled", "message": "turn the E-mail page on in Settings -> Features"})


def _err(e: MailError) -> HTTPException:
    return HTTPException(STATUS.get(e.code, 400), detail={"error": e.code, "message": e.message},
                         headers={"Retry-After": "10"} if e.code == "mail_busy" else None)


async def _run(fn, *args, **kw):
    _need_on()
    try:
        return await _in_pool(fn, *args, **kw)
    except MailError as e:
        raise _err(e) from None


def _acc(acc_id: str) -> dict:
    try:
        return mail.get_account(acc_id)
    except MailError as e:
        raise _err(e) from None


Tls = Literal["ssl", "starttls", "none"]


class AccountIn(BaseModel):
    address: str
    password: str = Field(min_length=1, max_length=1024)
    label: str = ""
    name: str = ""
    username: Optional[str] = None
    imap_host: str
    imap_port: int = 993
    imap_tls: Tls = "ssl"
    smtp_host: str
    smtp_port: int = 465
    smtp_tls: Tls = "ssl"
    signature: str = ""


class AccountPatch(BaseModel):
    password: Optional[str] = Field(default=None, max_length=1024)
    label: Optional[str] = None
    name: Optional[str] = None
    username: Optional[str] = None
    imap_host: Optional[str] = None
    imap_port: Optional[int] = None
    imap_tls: Optional[Tls] = None
    smtp_host: Optional[str] = None
    smtp_port: Optional[int] = None
    smtp_tls: Optional[Tls] = None
    signature: Optional[str] = None
    poll_min: Optional[int] = None
    auth_servers: Optional[list[str]] = Field(default=None, max_length=10)


class DetectIn(BaseModel):
    address: str


class FolderIn(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    parent: Optional[str] = None


class RenameIn(BaseModel):
    name: str
    new_name: str = Field(min_length=1, max_length=200)


class ActionIn(BaseModel):
    folder: str = "INBOX"
    uids: list[int] = Field(min_length=1, max_length=1000)
    action: Literal[imap.ACTIONS]  # type: ignore[valid-type]
    target: Optional[str] = None


@router.get("/accounts")
async def get_accounts():
    _need_on()

    def rows() -> list[dict]:               # mail.db, agents' files, maybe an MX lookup: off the event loop
        cap = send.per_day()
        accounts = mail.list_accounts()
        listed: list[dict] = []                     # the agents read once, not once per mailbox
        if accounts:
            from .. import agents
            with contextlib.suppress(Exception):
                listed = agents.list_agents(counts=False)
        return [{**mail.public(a), "sent_today": send.sent_today(a["id"]), "send_per_day": cap,
                 "agents": poll.grants_of(a["id"], listed), "waiting": len(outbox.pending(a["id"]))} for a in accounts]
    return await asyncio.to_thread(rows)


@router.post("/detect")
async def post_detect(body: DetectIn):
    return await _run(mail.detect, body.address)


@router.post("/accounts")
async def post_account(body: AccountIn):
    data = body.model_dump(exclude={"password"})
    if not data.get("username"):
        data["username"] = body.address.strip()

    def added() -> dict:            # public() reads the vault and mail.db, may look up the MX: never on the event loop
        acc, result = mail.add_account(data, body.password)
        return {"account": mail.public(acc), "test": result}
    return await _run(added)


@router.patch("/accounts/{acc_id}")
async def patch_account(acc_id: str, body: AccountPatch):
    data = body.model_dump(exclude={"password"}, exclude_none=True)

    def updated() -> dict:          # public() off the event loop, as in post_account
        acc, result = mail.update_account(acc_id, data, body.password or None)
        return {"account": mail.public(acc), "test": result}
    return await _run(updated)


@router.delete("/accounts/{acc_id}")
async def delete_account(acc_id: str):
    await _run(mail.delete_account, acc_id)
    return {"ok": True}


@router.post("/accounts/{acc_id}/test")
async def test_account(acc_id: str):
    from .. import vault
    acc = _acc(acc_id)
    return await _run(lambda: mail.test(acc, vault.get(acc.get("password_key") or "") or ""))    # the vault: in the pool


@router.get("/{acc_id}/folders")
async def get_folders(acc_id: str, counts: bool = True):
    return await _run(imap.folders, _acc(acc_id), counts)


@router.post("/{acc_id}/folders")
async def post_folder(acc_id: str, body: FolderIn):
    return {"name": await _run(imap.create_folder, _acc(acc_id), body.name, body.parent)}


@router.put("/{acc_id}/folders")
async def rename_folder(acc_id: str, body: RenameIn):
    return {"name": await _run(imap.rename_folder, _acc(acc_id), body.name, body.new_name)}


@router.delete("/{acc_id}/folders")
async def delete_folder(acc_id: str, name: str):
    await _run(imap.delete_folder, _acc(acc_id), name)
    return {"ok": True}


@router.get("/{acc_id}/messages")
async def get_messages(acc_id: str, folder: str = "INBOX", page: int = 0, size: int = imap.PAGE, q: str = "",
                       unread: bool = False, flagged: bool = False):
    res = await _run(imap.messages, _acc(acc_id), folder, max(0, page), size, q or None, unread, flagged)
    await asyncio.to_thread(_seen_by, acc_id, folder, res["messages"])
    return res


def _agent_card(path: str, cache: dict) -> dict:
    if path not in cache:
        from .. import agents
        try:
            a = agents.load(path)
            cache[path] = {"name": a["name"] or path.rsplit("/", 1)[-1], "avatar": a["avatar"],
                           "exists": agents.exists(path)}
        except Exception:  # noqa: BLE001
            cache[path] = {"name": path.rsplit("/", 1)[-1], "avatar": None, "exists": False}
    return cache[path]


def _seen_by(acc_id: str, folder: str, rows: list[dict]) -> None:
    """Each row gets `seen_by`: what the agents did with it (mail.db, never written to the mailbox)."""
    keys = {store.mkey(r.get("message_id"), folder, r.get("uid")): r for r in rows}
    try:
        got = store.seen_by(acc_id, list(keys))
    except Exception:  # noqa: BLE001 - the cache is optional
        log.exception("mail.db unreadable")
        got = {}
    cache: dict = {}
    for k, r in keys.items():
        r["seen_by"] = [{**e, **_agent_card(e["agent"], cache)} for e in got.get(k, [])]


@router.get("/{acc_id}/message")
async def get_message(acc_id: str, uid: int, folder: str = "INBOX", seen: bool = True):
    m = await _run(imap.message, _acc(acc_id), folder, uid, seen)
    m.pop("auth", None)
    await asyncio.to_thread(_seen_by, acc_id, folder, [m])
    return m


CTYPE_RE = re.compile(r"[a-z0-9.+-]+/[a-z0-9.+-]+")


@router.get("/{acc_id}/attachment")
async def get_attachment(acc_id: str, uid: int, index: int, folder: str = "INBOX", inline: bool = False):
    name, ctype, data = await _run(imap.attachment, _acc(acc_id), folder, uid, index)
    if not CTYPE_RE.fullmatch(ctype):        # `image/\xe9` (read as image/\ufffd) was a 500: the header is latin-1
        ctype = "application/octet-stream"
    # only images and PDF open in the browser; everything else downloads (an HTML attachment never renders here)
    safe_inline = inline and (ctype.startswith("image/") and ctype != "image/svg+xml" or ctype == "application/pdf")
    disp = "inline" if safe_inline else "attachment"
    headers = {"Content-Disposition": f"{disp}; filename*=UTF-8''{quote(name)}", "X-Content-Type-Options": "nosniff"}
    if not (safe_inline and ctype == "application/pdf"):
        # PDF shown inline goes without it: Chrome's PDF viewer does not load under `sandbox` (as api/files.py), and a
        # PDF cannot run script with the UI session; HTML, SVG and the rest never come here as their own type
        headers["Content-Security-Policy"] = "sandbox"
    return Response(data, media_type=ctype if safe_inline else "application/octet-stream", headers=headers)


MAX_PARTS_VIEW = 100


class ViewIn(BaseModel):
    folder: str = "INBOX"
    uid: int
    indexes: list[int] = Field(min_length=1, max_length=MAX_PARTS_VIEW)


VIEW_TTL = 24 * 3600     # copies made for the viewer are removed a day later (at the next view)
_view_lock = threading.Lock()   # two views at once (a double click, two tabs) would remove each other's copies
_CTRL = re.compile(r"[\x00-\x1f\x7f]")


def _view_root() -> Path:
    return config.workspace() / "mail" / "attachments"


def _view_name(name: str) -> str:
    name = _CTRL.sub("", Path(str(name or "").replace("\\", "/")).name).strip().lstrip(".")
    if len(name.encode("utf-8", "replace")) > 200:              # a file name holds 255 bytes (CJK: 3 each)
        stem, dot, ext = name.rpartition(".")
        ext = dot + ext if stem and len(ext) <= 15 else ""
        name = name[:len(name) - len(ext)].encode("utf-8", "replace")[:200 - len(ext.encode())].decode("utf-8", "ignore") + ext
    return name or "attachment"


def _view_base(acc_id: str, folder: str, uid: int) -> Path:
    tag = hashlib.sha1(folder.encode("utf-8", "replace")).hexdigest()[:10]
    return _view_root() / re.sub(r"[^A-Za-z0-9_-]", "_", acc_id)[:64] / f"{tag}-{int(uid)}"


VIEW_ID = ".message"     # in a message's copies folder: the identity (imap.identity) of the message they came from


def _cached_view(acc_id: str, folder: str, uid: int, indexes: list[int], ident: str | None) -> dict[int, str] | None:
    """The copies of an earlier view when they are all there, under a day old, and of this very message (an IMAP
    uid can be given again to another one): no new download. None = fetch them."""
    if not ident:
        return None
    with _view_lock:
        base = _view_base(acc_id, folder, uid)
        try:
            if time.time() - base.stat().st_mtime > VIEW_TTL or (base / VIEW_ID).read_text(encoding="utf-8") != ident:
                return None
            out: dict[int, str] = {}
            for idx in dict.fromkeys(indexes):
                files = [f for f in (base / str(int(idx))).iterdir() if f.is_file() and not f.is_symlink()]
                if len(files) != 1:
                    return None
                out[idx] = str(files[0])
            os.utime(base)                              # reused: a day again before the next view's prune removes them
            return out
        except (OSError, UnicodeDecodeError):
            return None


def _save_for_view(acc_id: str, folder: str, uid: int, parts: list[tuple[int, str, str, bytes]],
                   ident: str | None = None) -> dict[int, str]:
    """Copies of the attachments under <workspace>/mail/attachments/<account>/<folder>-<uid>/<index>/<name> (inside
    the files root: the file viewer opens them like any file; `attachments` is out of the memory backup). Kept with
    the message's identity: a later view of the same message reuses them (_cached_view), copies of another message
    given the same uid are dropped; older copies pruned."""
    with _view_lock:
        return _save_for_view_locked(acc_id, folder, uid, parts, ident)


def _save_for_view_locked(acc_id: str, folder: str, uid: int, parts: list[tuple[int, str, str, bytes]],
                          ident: str | None = None) -> dict[int, str]:
    root = _view_root()
    now = time.time()
    base = _view_base(acc_id, folder, uid)
    # the copies live in the workspace, where a turn can write: a link in place of a folder (the root, an account,
    # a message) would send the cleaning below and the copies somewhere else
    for d in (root, base.parent, base):
        if d.is_symlink():
            raise HTTPException(409, detail={"error": "outside", "message": f"{d} is a link: remove it"})
    if root.is_dir():
        for d in root.glob("*/*"):
            with contextlib.suppress(OSError):
                if d.is_dir() and not d.is_symlink() and not d.parent.is_symlink() and now - d.stat().st_mtime > VIEW_TTL:
                    shutil.rmtree(d, ignore_errors=True)
    mark = base / VIEW_ID
    try:
        old = mark.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        old = None
    if old != ident and base.is_dir() and not base.is_symlink():
        shutil.rmtree(base, ignore_errors=True)         # copies of another message (or of unknown origin)
    out: dict[int, str] = {}
    for idx, name, _ctype, data in parts:
        d = base / str(int(idx))
        if d.is_symlink():
            d.unlink()
        elif d.is_dir():
            shutil.rmtree(d, ignore_errors=True)
        d.mkdir(parents=True, exist_ok=True)
        f = d / _view_name(name)
        f.write_bytes(data)
        out[idx] = str(f)
    if ident and old != ident:
        with contextlib.suppress(OSError):
            mark.write_text(ident, encoding="utf-8")
    with contextlib.suppress(OSError):
        os.utime(base)
    return out


@router.post("/{acc_id}/attachments/view")
async def view_attachments(acc_id: str, body: ViewIn):
    """Copy attachments of a message where the file viewer reads them: `{paths: {index: path}}`. 409 `outside` when
    the workspace is not inside the files root (the viewer could not open them: the UI downloads instead)."""
    try:
        config.workspace().resolve().relative_to(config.files_root().resolve())
    except ValueError:
        raise HTTPException(409, detail={"error": "outside", "message": "the workspace is outside the files root"}) from None
    acc = _acc(acc_id)
    ident = await _run(imap.identity, acc, body.folder, body.uid)        # headers only: a few hundred bytes
    paths = await asyncio.to_thread(_cached_view, acc_id, body.folder, body.uid, body.indexes, ident)
    if paths is None:
        parts = await _run(imap.attachments_of, acc, body.folder, body.uid, body.indexes)
        if not parts:
            raise HTTPException(404, detail={"error": "not_found", "message": "attachment not found"})
        paths = await asyncio.to_thread(_save_for_view, acc_id, body.folder, body.uid, parts, ident)
    return {"paths": {str(k): v for k, v in paths.items()}}


@router.post("/{acc_id}/actions")
async def post_action(acc_id: str, body: ActionIn):
    res = await _run(imap.act, _acc(acc_id), body.folder, body.uids, body.action, body.target)
    if body.action in ("delete", "trash"):
        for u in body.uids:
            with contextlib.suppress(Exception):
                await asyncio.to_thread(outbox.draft_done, acc_id, body.folder, u, "deleted")
    return res


@router.get("/{acc_id}/compose")
async def get_compose(acc_id: str, mode: str, uid: int, folder: str = "INBOX"):
    """The prefilled fields of a reply, reply all, forward, or of a draft opened again."""
    return await _run(send.compose, _acc(acc_id), mode, folder, uid)


MAX_FILES = 30
# the `data` field holds the whole text: Starlette's default limit for a form field (1 MB) refused texts `send` allows
# (MAX_TEXT characters) with a bare 400. At most 6 bytes a character in JSON (\u00XX) + the other fields
_FORM = {"form_limits": {"max_part_size": send.MAX_TEXT * 6 + 1024 * 1024}} \
    if "form_limits" in inspect.signature(APIRouter.post).parameters else {}


async def _draft_and_files(data: str, files: list[UploadFile]) -> tuple[dict, list[tuple[str, str, bytes]]]:
    try:
        draft = json.loads(data)
        assert isinstance(draft, dict)
    except (ValueError, AssertionError, RecursionError):
        raise HTTPException(400, detail={"error": "invalid", "message": "data: a JSON object"}) from None
    if len(files) > MAX_FILES:
        raise HTTPException(400, detail={"error": "invalid", "message": f"at most {MAX_FILES} attachments"})
    out, total = [], 0
    for f in files:
        b = await f.read(send.MAX_ATTACH + 1)
        total += len(b)
        if total > send.MAX_ATTACH:
            raise HTTPException(413, detail={"error": "too_large", "message": "attachments larger than 25 MB in total"})
        out.append((f.filename or "attachment", f.content_type or "", b))
    return draft, out


# drafts being sent from the page, (account, folder, uid): a second tab sending the same draft meanwhile gets a 409
_sending_drafts: set[tuple[str, str, int]] = set()
_sending_drafts_lock = threading.Lock()


@router.post("/{acc_id}/send", **_FORM)
async def post_send(acc_id: str, data: str = Form(...), files: list[UploadFile] = File(default=[])):
    """multipart: `data` = JSON {to, cc, bcc, subject, text, in_reply_to, references, reply: {folder, uid},
    forward: {folder, uid, indexes}, draft: {folder, uid}} + `files` (attachments)."""
    _need_on()
    draft, fs = await _draft_and_files(data, files)
    d = draft.get("draft") or {}
    acc = _acc(acc_id)
    mine = isinstance(d, dict) and bool(d.get("uid"))  # a draft an agent wrote, sent by the owner from the page
    try:
        key = (acc_id, str(d.get("folder") or ""), int(d["uid"])) if mine else None
    except (ValueError, TypeError, OverflowError):     # a badly typed draft: send.send refuses it (400)
        key = None
    if key is None:
        return await _send(acc_id, acc, draft, d, fs, False)
    with _sending_drafts_lock:
        if key in _sending_drafts:
            raise HTTPException(409, detail={"error": "sending", "message": "this draft is already being sent"})
        _sending_drafts.add(key)
    try:
        return await _send(acc_id, acc, draft, d, fs, True)
    finally:
        with _sending_drafts_lock:
            _sending_drafts.discard(key)


async def _send(acc_id: str, acc: dict, draft: dict, d: dict, fs: list, mine: bool):
    held: list[dict] = []
    if mine:                                            # its request is held meanwhile: Allow never sends it again
        with contextlib.suppress(Exception):
            held = await asyncio.to_thread(outbox.draft_hold, acc_id, str(d.get("folder") or ""), int(d["uid"]))
    def on_sent(status: str) -> None:                   # the held requests are marked as soon as the SMTP server has
        for row in held:                                # it: a restart before draft_done never offers them again
            outbox._mark(row["id"], status)
    try:
        res = await _run(send.send, acc, draft, fs, on_sent=on_sent if held else None)
    except Exception as e:
        # probably sent (the connection broke after the message): an agent's request for this draft ends too, its
        # Send button would send it a second time
        if mine and isinstance(e, HTTPException) and isinstance(e.detail, dict) and e.detail.get("error") == "sent_unknown":
            with contextlib.suppress(Exception):
                await asyncio.to_thread(outbox.draft_done, acc_id, str(d.get("folder") or ""), int(d["uid"]), "sent_unknown", held)
        elif held:
            with contextlib.suppress(Exception):
                await asyncio.to_thread(outbox.draft_release, held)
        raise
    if mine:
        with contextlib.suppress(Exception):
            await asyncio.to_thread(outbox.draft_done, acc_id, str(d.get("folder") or ""), int(d["uid"]), "sent", held)
    return res


@router.post("/{acc_id}/draft", **_FORM)
async def post_draft(acc_id: str, data: str = Form(...), files: list[UploadFile] = File(default=[])):
    """Same body as /send: files the message in Drafts (replacing `draft` when given). Returns {folder, uid}."""
    _need_on()
    draft, fs = await _draft_and_files(data, files)
    res = await _run(send.save_draft, _acc(acc_id), draft, fs)
    d = draft.get("draft") or {}
    if d.get("uid"):                                    # an agent's waiting draft changed by the owner: its request follows
        with contextlib.suppress(Exception):
            await asyncio.to_thread(outbox.draft_saved, acc_id, {"folder": str(d.get("folder") or ""), "uid": int(d["uid"])}, res)
    return res


# ---------------------------------------------------------------- checks, all mailboxes, the agents' outbox

class RefreshIn(BaseModel):
    account: Optional[str] = None


@router.post("/refresh")
async def post_refresh(body: RefreshIn = RefreshIn()):
    """Check one mailbox (or all) now: new mail starts the agents watching it."""
    _need_on()
    accs = [_acc(body.account)] if body.account else mail.list_accounts()
    out = []
    for a in accs:
        try:
            out.append(await _in_pool(poll.poll_account, a))
        except MailError as e:
            out.append({"account": a["id"], "ok": False, "error": e.message, "new": 0, "started": 0})
        except Exception:  # noqa: BLE001 - one mailbox never fails the others
            log.exception("mail: check of %s failed", a["id"])
            out.append({"account": a["id"], "ok": False, "error": "the check failed (see the server log)", "new": 0,
                        "started": 0})
    return out


@router.get("/all")
async def get_all(limit: int = 100, before: Optional[float] = None, cursor: Optional[str] = None):
    """The newest mails of every mailbox, as the last checks saw them (not live). `cursor`: the `next` of the page
    before (by arrival, the mails of the same second included; `before` is the arrival time only)."""
    _need_on()
    after = None
    if cursor:
        with contextlib.suppress(ValueError, TypeError, OverflowError, RecursionError):
            c = json.loads(cursor)
            if isinstance(c, list) and len(c) == 4:
                after = (float(c[0]), str(c[1]), str(c[2]), int(c[3]))
                if not math.isfinite(after[0]) or not 0 <= after[3] < 2 ** 63:  # SQLite integers: 64 bits
                    after = None
        if after is None:
            raise HTTPException(400, "invalid cursor")
    accs = {a["id"]: a for a in mail.list_accounts()}
    limit = max(1, min(500, limit))
    rows = await asyncio.to_thread(store.recent, list(accs), limit, before, after)
    by: dict[str, list[dict]] = {}
    out = []
    for r in rows:
        m = {"account": r["account"], "address": accs[r["account"]]["address"], "folder": r["folder"], "uid": r["uid"],
             "message_id": r["message_id"], "from": {"email": r["from_email"], "name": r["from_name"]},
             "from_verified": bool(r["verified"]), "subject": r["subject"], "date": r["date"], "snippet": r["snippet"],
             "seen": bool(r["seen"]), "attachments": bool(r["attachments"])}
        by.setdefault(f"{r['account']}\0{r['folder']}", []).append(m)
        out.append(m)

    def notes() -> dict:
        for k, ms in by.items():
            acc_id, folder = k.split("\0", 1)
            _seen_by(acc_id, folder, ms)
        return {a: store.last_check(a) for a in accs}
    last = rows[-1] if len(rows) == limit else None
    nxt = json.dumps([last["arrived"], last["account"], last["folder"], last["uid"]]) if last else None
    return {"messages": out, "checks": await asyncio.to_thread(notes), "next": nxt}


@router.get("/outbox")
async def get_outbox(account: Optional[str] = None):
    """Messages written by agents waiting for the owner's OK."""
    _need_on()
    rows = await asyncio.to_thread(outbox.pending, account)
    cache: dict = {}
    return [{**r, "avatar": _agent_card(r["agent"], cache)["avatar"]} for r in rows]


@router.post("/outbox/{oid}/{action}")
async def post_outbox(oid: str, action: Literal["send", "deny"]):
    _need_on()
    fn = outbox.approve if action == "send" else outbox.deny
    r = await _run(fn, oid, "web")
    return {"id": oid, "status": r.get("status")}


_task: Optional[asyncio.Task] = None


async def _loop() -> None:
    last_tidy = 0.0
    while True:
        await asyncio.sleep(poll.TICK_S)
        try:
            if not mail.enabled():
                continue
            await asyncio.to_thread(outbox.unstick)
            await _in_pool(poll.poll_due)
            now = time.time()
            if now - last_tidy > 86400:
                last_tidy = now
                await asyncio.to_thread(outbox.tidy)
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("mail loop")


async def startup() -> None:
    global _task
    _task = asyncio.get_running_loop().create_task(_loop())


async def shutdown() -> None:
    global _task
    if _task is not None:
        _task.cancel()
        with contextlib.suppress(asyncio.CancelledError, Exception):
            await _task
        _task = None
