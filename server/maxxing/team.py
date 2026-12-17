"""Team: plain chats between people (direct messages and groups), next to the sessions. See docs/dev/INTERNALS.md#maxxing.team.

Config `team_page` (off by default). The chats live in `<state>/team/team.json` and are also sent to the other
members' servers by `teampeer` (connections, signing, delivery); their events come back through `apply_remote()`. Nothing written in a chat ever reaches Claude by itself:
the user clicks "Summarize" (one short call to the engine, without tools, on the messages shown) or "Send to a session" on a
message (the text goes to a session as a normal web message, quoted and labelled with its author).

Document: {"me": "me", "chats": [{id, kind: dm|group, name,
emoji, members: [ids], created, read_at, remote, admin, pins?: [{msg, by, at}] (shared with every member, newest
last, at most PINS_MAX), messages: [Message]}]}; Message = {id, author, at, text,
kind: text|summary|poll, reply_to?, files?: [{path, name, size, mime, fid?, pending?, failed?}], poll?: {question,
multi, options: [{id, label, votes: [ids]}]}, sent?: [{session, title, at}], reactions?: {emoji: [ids]}, pending?:
[ids not delivered yet], recv?: when it reached this server (messages of others: unread counts on it, not
on the sender's clock)}. People's ids are `teampeer.pid(address)` (the contacts: `teampeer.people()`).
"""
from __future__ import annotations

import contextlib
import hashlib
import logging
import math
import mimetypes
import os
import re
import secrets
import shutil
import subprocess  # noqa: F401 - the tests patch subprocess.Popen (engines.quick runs it)
import threading
import time
import unicodedata
from pathlib import Path
from typing import Callable
from urllib.parse import urlsplit

from . import bus, config, teampeer

log = logging.getLogger(__name__)

ME = "me"
TEXT_MAX = 8000
SUMMARY_MODEL = "sonnet"       # Claude Code's name for its newest Sonnet
SUMMARY_TIMEOUT_S = 120
SUMMARY_MESSAGES = 200         # at most this many messages are summarized
SUMMARY_CHARS = 100_000        # and at most this much text (~25k tokens): the oldest of them are left out
_summarizing: set[str] = set()  # chats with a summary being written
FILES_MAX = 10                  # files per message
GROUPS_PER_CREATOR = 50         # groups another server's user may open here (they all live in team.json)
COLORS = ("clay", "blue", "violet", "green", "amber", "rose", "teal", "zinc")
_ID = re.compile(r"^[a-z]_[0-9a-f]{8,32}\Z")         # message and poll option ids (the same on every server)
REACTIONS = ("👍", "❤️", "😂", "🎉", "🤔", "👀")
PINS_MAX = 50                   # pinned messages per chat (the oldest pin goes first)

_lock = config.ProcessLock("team")          # team.json: also written by `maxxing team send` in other processes
_slots = threading.BoundedSemaphore(4)          # files of the others: 4 downloads at a time
_queued = [0]                                   # downloads started or waiting (at most QUEUE_MAX, the others fail)
QUEUE_MAX = 100
SENDER_QUEUE_MAX, SENDER_SLOTS = 25, 2          # one sender never fills the queue nor holds every slot
_by_sender: dict[str, list] = {}                # address -> [queued, its semaphore]
TYPING_S = 6                    # "is writing" lasts this long after the last signal
TYPING_EVERY = 3                # the user's own signal goes out at most this often per chat
_typing: dict[str, dict[str, float]] = {}       # chat -> person -> until (memory only, never saved)
_typing_sent: dict[str, float] = {}             # chat -> when the user's last signal went out
_typing_gen: dict[tuple[str, str], int] = {}   # the live expiry timer of (chat, person); older ones stop
READ_EVERY = 2                  # the user's "read up to" goes out at most this often per chat
_read_sent: dict[str, float] = {}


class TeamError(Exception):
    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status, self.code, self.message = status, code, message


def _path() -> Path:
    return config.state_dir("team") / "team.json"


def _load() -> dict:
    doc = config.read_json(_path(), None)
    if not isinstance(doc, dict):
        if doc is not None or _path().exists():      # unreadable: moved aside (never overwritten, no chat lost)
            stamp = time.strftime('%Y%m%d-%H%M%S')
            dest, n = _path().with_name(f"team.json.damaged-{stamp}"), 1
            while dest.exists():                     # two in the same second: the first copy stays
                dest, n = _path().with_name(f"team.json.damaged-{stamp}-{n}"), n + 1
            with contextlib.suppress(OSError):
                os.replace(_path(), dest)
                log.error("team.json is damaged: kept as %s", dest)
        doc = {"me": ME, "chats": []}
    doc.setdefault("chats", [])
    return doc


_peeked: tuple[tuple | None, dict] | None = None


def _peek() -> dict:
    """team.json for reading only (never change what it returns): parsed again only when the file changed."""
    global _peeked
    cached = _peeked
    if (sig := teampeer._sig(_path())) is None or cached is None or cached[0] != sig:
        cached = _peeked = (sig, _load())
    return cached[1]


_UNSEEN = ("unseen",)
_written: list[tuple | None] = [_UNSEEN]        # team.json as this process last wrote or noticed it


def _save(doc: dict) -> None:
    global _peeked
    config.write_json(_path(), doc)
    _peeked = None
    _written[0] = teampeer._sig(_path())
    bus.invalidate("team")


def notice_outside_writes() -> None:
    """team.json written by another process (`maxxing team send`): the open pages refetch (outbox worker, every 5 s)."""
    sig = teampeer._sig(_path())
    if sig != _written[0]:
        first = _written[0] is _UNSEEN
        _written[0] = sig
        if not first:
            bus.invalidate("team")


def _finite(x: object, default: float) -> float:
    """A number from another server: NaN / infinity / junk would break every page of Team once saved."""
    try:
        v = float(x)  # type: ignore[arg-type]
    except (TypeError, ValueError, OverflowError):     # float(10**400) overflows
        return default
    return v if math.isfinite(v) else default


def _id(prefix: str) -> str:
    return f"{prefix}_{secrets.token_hex(4)}"


ME_NAME = {"en": "Me", "fr": "Moi", "es": "Yo", "de": "Ich", "it": "Io", "pt": "Eu", "zh": "我", "ja": "自分"}   # the owner without a profile name


def _me() -> dict:
    from .api.settings import profile
    p = profile()
    return {"name": p["name"] or ME_NAME.get(config.language(), ME_NAME["en"]), "emoji": p["emoji"], "color": p["color"] or "blue",
            "photo": p["photo"], "photo_url": p["photo_url"], "server": "", "status": "online"}


def _chat(doc: dict, cid: str) -> dict:
    if (c := next((c for c in doc["chats"] if c["id"] == cid), None)) is None:
        raise TeamError(404, "not_found", "Chat not found")
    return c


def _message(chat: dict, mid: str) -> dict:
    if (m := next((m for m in chat["messages"] if m["id"] == mid), None)) is None:
        raise TeamError(404, "not_found", "Message not found")
    return m


def _summary(chat: dict, doc: dict) -> dict:
    msgs = chat["messages"]
    last = next((m for m in reversed(msgs) if m.get("kind") != "info"), None)   # the preview: a real message
    read_at = chat.get("read_at", 0)
    unread = sum(1 for m in msgs if m["author"] != ME and m.get("kind") != "info" and m.get("recv", m["at"]) > read_at)
    return {k: v for k, v in chat.items() if k != "messages"} | {
        "last": ({"author": last["author"], "at": last["at"], "kind": last.get("kind", "text"),
                  "text": (last.get("poll") or {}).get("question") or last["text"][:140]
                  or ", ".join(f["name"] for f in last.get("files") or []),
                  "files": len(last.get("files") or []), "deleted": bool(last.get("deleted"))} if last else None),
        "unread": unread,
        "updated": msgs[-1]["at"] if msgs else chat.get("created", 0),
    }


# ---- reading ------------------------------------------------------------------------------------------------
def state() -> dict:
    """People (the user under "me") and the chats, most recent first, without their messages."""
    with _lock:
        doc = _peek()
        people = teampeer.people() | {ME: _me()}
        chats = sorted((_summary(c, doc) for c in doc["chats"]), key=lambda c: -c["updated"])
        return {"me": ME, "people": people, "chats": chats, "reactions": list(REACTIONS), "typing": _typing_now()}


def _typing_now() -> dict:
    now = time.time()
    return {cid: [p for p, until in d.items() if until > now] for cid, d in _typing.items()
            if any(until > now for until in d.values())}


def typing(cid: str) -> None:
    """The user is writing in a chat: tell its members, best effort (never queued, at most every TYPING_EVERY s)."""
    now = time.time()
    with _lock:
        chat = _chat(_peek(), cid)
        if not chat.get("remote") or now - _typing_sent.get(cid, 0) < TYPING_EVERY:
            return
        _typing_sent[cid] = now
        addrs = _addresses(chat)
    teampeer.signal_all(addrs, {"type": "typing", "chat": cid})


def _remote_typing(cid: str, who: str) -> None:
    """Someone writes: shown until TYPING_S after their last signal. A signal while already shown only moves the
    end (no refresh, no new timer): a flood of signals costs nothing but this."""
    now = time.time()
    with _lock:
        d = _typing.setdefault(cid, {})
        started = d.get(who, 0) <= now
        d[who] = now + TYPING_S
        if started:
            _arm_typing(cid, who, TYPING_S)
    if started:
        bus.invalidate("team_live")


def _arm_typing(cid: str, who: str, delay: float) -> None:
    gen = _typing_gen.get((cid, who), 0) + 1
    _typing_gen[(cid, who)] = gen
    t = threading.Timer(delay + 0.2, _typing_ends, (cid, who, gen))
    t.daemon = True
    t.start()


def _typing_ends(cid: str, who: str, gen: int) -> None:
    with _lock:
        if _typing_gen.get((cid, who)) != gen:   # replaced (a message came, then new signals): not ours any more
            return
        left = _typing.get(cid, {}).get(who, 0) - time.time()
        if left > 0.05:                          # moved by a later signal: wait for the new end
            _arm_typing(cid, who, left)
            return
        _typing_gen.pop((cid, who), None)
        _typing.get(cid, {}).pop(who, None)
        if cid in _typing and not _typing[cid]:
            _typing.pop(cid)
    bus.invalidate("team_live")


def messages(cid: str) -> dict:
    with _lock:
        doc = _peek()
        chat = _chat(doc, cid)
        return {"chat": _summary(chat, doc), "messages": chat["messages"]}


def mark_read(cid: str) -> None:
    now = time.time()
    with _lock:
        chat = _chat(_peek(), cid)
        newest = max((m.get("recv", m["at"]) for m in chat["messages"]), default=0)
        if chat.get("read_at", 0) < newest:              # something new to mark: written, else nothing to write
            doc = _load()
            chat = _chat(doc, cid)
            chat["read_at"] = now
            _save(doc)
        if not chat.get("remote") or chat.get("left") or now - _read_sent.get(cid, 0) < READ_EVERY:
            return
        _read_sent[cid] = now
        addrs = _addresses(chat)
    teampeer.signal_all(addrs, {"type": "read", "chat": cid, "at": now})   # "Seen" at the others (best effort)


# ---- writing ------------------------------------------------------------------------------------------------
def _post_mine(cid: str, text: str, kind: str = "text", check: Callable[[dict], None] | None = None, **extra) -> dict:
    """A message of the user: read and written once (with who must still receive it: the clock shows at once), then
    sent to the chat's real people. `check(chat)` runs first, under the lock."""
    with _lock:
        doc = _load()
        chat = _writable(doc, cid)
        if check:
            check(chat)
        msg = {"id": _id("m"), "author": ME, "at": time.time(), "text": text, "kind": kind} | extra
        remote = bool(chat.get("remote"))
        addrs = _addresses(chat) if remote else []
        if remote:
            msg["pending"] = [teampeer.pid(a) for a in addrs]
        chat["messages"].append(msg)
        chat["read_at"] = msg["at"]
        _save(doc)
    if remote:
        teampeer.send(addrs, {"type": "message", "message": _wire(msg), "chat": cid}, msg["id"])
    return msg


def _writable(doc: dict, cid: str) -> dict:
    chat = _chat(doc, cid)
    if chat.get("left"):
        raise TeamError(409, "left", "You are no longer in this group")
    return chat


def _info(chat: dict, who: str, what: str, **extra) -> None:
    """A line in the thread ("Léa left the group"): local, never sent, never counted as unread."""
    chat["messages"].append({"id": _id("i"), "author": who, "at": time.time(), "text": "", "kind": "info", "info": what} | extra)


def files_dir() -> Path:
    """Files sent in the chats: <workspace>/team/attachments/YYYY-MM/ (inside the files root: the viewer opens them)."""
    d = config.workspace() / "team" / "attachments" / time.strftime("%Y-%m")
    d.mkdir(parents=True, exist_ok=True)
    return d


def _clean_files(files: list[dict] | None) -> list[dict]:
    """Only files uploaded to the team folder (an uploaded file's path comes back from the browser)."""
    root = (config.workspace() / "team" / "attachments").resolve()
    out = []
    for f in (files or [])[:FILES_MAX]:
        try:
            p = Path(str((f or {}).get("path") or "")).resolve()
            if root not in p.parents or not p.is_file():
                raise ValueError
        except (OSError, ValueError):                   # also a NUL byte in the path
            raise TeamError(400, "bad_file", "Unknown file") from None
        out.append({"path": str(p), "name": p.name, "size": p.stat().st_size,
                    "mime": mimetypes.guess_type(p.name)[0] or "application/octet-stream"})
    return out


def send(cid: str, text: str, reply_to: str | None = None, files: list[dict] | None = None) -> dict:
    text = (text or "").strip()[:TEXT_MAX]
    clean = _clean_files(files)
    if not text and not clean:
        raise TeamError(400, "empty", "Empty message")
    extra = ({"reply_to": reply_to} if reply_to else {}) | ({"files": clean} if clean else {})
    def check(chat: dict) -> None:
        if reply_to:
            _message(chat, reply_to)              # 404 when it is not a message of this chat
        if chat.get("remote"):
            for f in clean:
                f["fid"] = teampeer.share_file(f["path"], cid, f)
    return _post_mine(cid, text, check=check, **extra)


GROUP_ID_RE = re.compile(r"g_[0-9a-f]{16}")    # what create_chat makes: a remote group id is never anything else


def dm_id(a: str, b: str) -> str:
    """The id of the direct chat between two addresses: the same on both servers."""
    return "d_" + hashlib.sha256("|".join(sorted((a, b))).encode()).hexdigest()[:16]


def create_chat(kind: str, members: list[str], name: str = "", emoji: str = "") -> dict:
    peers = {k: v for k, v in teampeer.people().items() if v.get("contact")}
    with _lock:
        doc = _load()
        members = [m for m in dict.fromkeys(members) if m in peers]
        if not members:
            raise TeamError(400, "no_members", "Choose at least one contact")
        if kind == "dm":
            members = members[:1]
            for c in doc["chats"]:
                if c["kind"] == "dm" and c["members"] == members:
                    return _summary(c, doc)
        cid = dm_id(teampeer.own_address(), peers[members[0]]["address"]) if kind == "dm" else "g_" + secrets.token_hex(8)
        chat = {"id": cid, "kind": kind, "name": (name or "").strip()[:60], "emoji": (emoji or "").strip()[:8],
                "members": members, "created": time.time(), "read_at": time.time(), "messages": [],
                "remote": True, "admin": ME if kind == "group" else None}
        doc["chats"].append(chat)
        _save(doc)
    if kind == "group":
        _send_group(chat, peers)
    return _summary(chat, _load())


def _send_group(chat: dict, peers: dict, new: list[str] | None = None, removed: list[str] | None = None) -> None:
    """The group (its roster) to every member. Members who may not know each other get a key per pair - only for
    the pairs with someone new (`new`: everybody when the group is created). Removed members get the roster without
    them: their copy of the group closes."""
    me = teampeer.own_address()
    members = [m for m in chat["members"] if m in peers]
    addrs = [peers[m]["address"] for m in members]
    fresh = set(addrs if new is None else [peers[m]["address"] for m in new])
    pair = {}
    for i, a in enumerate(addrs):
        for b in addrs[i + 1:]:
            if a in fresh or b in fresh:
                pair[(a, b)] = pair[(b, a)] = teampeer.new_pair_key()
    roster = [{"address": me, **teampeer._profile()}] + [
        {"address": peers[m]["address"], "name": peers[m]["name"], "emoji": peers[m]["emoji"], "color": peers[m]["color"],
         "photo": peers[m].get("photo", "")}
        for m in members]
    base = {"type": "chat", "chat": chat["id"], "kind": "group", "name": chat["name"], "emoji": chat["emoji"],
            "admin": me, "members": roster}
    for a in addrs:
        teampeer.send([a], base | {"keys": {b: pair[(a, b)] for b in addrs if (a, b) in pair}})
    for r in removed or []:
        teampeer.send([r], base | {"keys": {}})


def _addresses(chat: dict) -> list[str]:
    people = teampeer.people()
    return [people[m]["address"] for m in chat["members"] if m in people]


def _wire(msg: dict) -> dict:
    """A message as sent to the other servers (no local paths)."""
    out = {k: msg[k] for k in ("id", "at", "text", "kind", "reply_to") if k in msg}
    if msg.get("poll"):
        out["poll"] = {"question": msg["poll"]["question"], "multi": msg["poll"].get("multi", False),
                       "options": [{"id": o["id"], "label": o["label"]} for o in msg["poll"]["options"]]}
    if msg.get("summary"):
        out["summary"] = {"count": msg["summary"].get("count", 0)}
    if msg.get("files"):
        out["files"] = [{"id": f["fid"], "name": f["name"], "size": f["size"], "mime": f["mime"]} for f in msg["files"] if f.get("fid")]
    return out


def _broadcast(cid: str, chat: dict, event: dict) -> None:
    """An event of the user (a reaction, an edit...) to the members of a chat with real people (`chat` as just saved)."""
    if chat.get("remote"):
        teampeer.send(_addresses(chat), event | {"chat": cid}, None)


def delivered(cid: str, mid: str, who: str) -> None:
    with _lock:
        try:                                      # nothing to change (a late or repeated receipt): never parsed again
            if who not in (_message(_chat(_peek(), cid), mid).get("pending") or []):
                return
        except TeamError:
            return
        doc = _load()
        m = _message(_chat(doc, cid), mid)
        if who in (m.get("pending") or []):
            m["pending"].remove(who)
            if not m["pending"]:
                m.pop("pending")
            _save(doc)


def is_member(cid: str, who: str) -> bool:
    with _lock:
        try:
            return who in _chat(_peek(), cid)["members"]
        except TeamError:
            return False


def react(cid: str, mid: str, emoji: str) -> dict:
    if emoji not in REACTIONS:
        raise TeamError(400, "invalid_emoji", "Unknown reaction")
    with _lock:
        doc = _load()
        chat = _writable(doc, cid)
        msg = _message(chat, mid)
        if msg.get("deleted"):
            raise TeamError(409, "deleted", "This message was deleted")
        who = msg.setdefault("reactions", {}).setdefault(emoji, [])
        who.remove(ME) if ME in who else who.append(ME)
        msg["reactions"] = {e: w for e, w in msg["reactions"].items() if w}
        _save(doc)
    _broadcast(cid, chat, {"type": "react", "msg": mid, "emoji": emoji, "on": ME in who})
    return msg


def create_poll(cid: str, question: str, options: list[str], multi: bool = False) -> dict:
    """A poll: one choice (round buttons) or several (`multi`, square boxes)."""
    question = (question or "").strip()[:200]
    opts = [o.strip()[:120] for o in options if o and o.strip()][:12]
    if not question or len(opts) < 2:
        raise TeamError(400, "invalid_poll", "A question and at least two options")
    poll = {"question": question, "multi": bool(multi), "options": [{"id": _id("o"), "label": o, "votes": []} for o in opts]}
    return _post_mine(cid, question, kind="poll", poll=poll)


def vote(cid: str, mid: str, option: str) -> dict:
    """Toggle the user's vote on an option (one choice: the other votes of the user go)."""
    with _lock:
        doc = _load()
        chat = _writable(doc, cid)
        msg = _message(chat, mid)
        poll = msg.get("poll") or {}
        opt = next((o for o in poll.get("options", []) if o["id"] == option), None)
        if opt is None:
            raise TeamError(404, "not_found", "Option not found")
        mine = ME in opt["votes"]
        for o in poll["options"]:
            if ME in o["votes"] and (o is opt or not (mine or poll.get("multi"))):
                o["votes"].remove(ME)
        if not mine:
            opt["votes"].append(ME)
        _save(doc)
    _broadcast(cid, chat, {"type": "vote", "msg": mid, "options": [o["id"] for o in poll["options"] if ME in o["votes"]]})
    return msg


def _set_pin(chat: dict, mid: str, on: bool, who: str) -> bool:
    """Pin (newest last, at most PINS_MAX) or unpin a message of the chat. -> whether something changed."""
    pins = [p for p in chat.get("pins") or [] if isinstance(p, dict)]
    there = any(p.get("msg") == mid for p in pins)
    if on == there:
        return False
    pins = pins + [{"msg": mid, "by": who, "at": time.time()}] if on else [p for p in pins if p.get("msg") != mid]
    chat["pins"] = pins[-PINS_MAX:]
    if not chat["pins"]:
        chat.pop("pins")
    return True


def _drop_gone_pins(chat: dict) -> None:
    """Pins of messages deleted or no longer kept go."""
    if not chat.get("pins"):
        return
    alive = {m["id"] for m in chat["messages"] if not m.get("deleted")}
    chat["pins"] = [p for p in chat["pins"] if isinstance(p, dict) and p.get("msg") in alive]
    if not chat["pins"]:
        chat.pop("pins")


def pin(cid: str, mid: str, pinned: bool) -> dict:
    """Pin or unpin a message for everybody in the chat (any member may, as for reactions). -> the chat."""
    with _lock:
        doc = _load()
        chat = _writable(doc, cid)
        msg = _message(chat, mid)
        if msg.get("deleted"):
            raise TeamError(409, "deleted", "This message was deleted")
        if msg.get("kind") == "info":
            raise TeamError(400, "not_pinnable", "This line cannot be pinned")
        changed = _set_pin(chat, mid, bool(pinned), ME)
        if changed:
            _save(doc)
        out = _summary(chat, doc)
    if changed:
        _broadcast(cid, chat, {"type": "pin", "msg": mid, "on": bool(pinned)})
    return out


def mark_sent(cid: str, mid: str, session: str, title: str) -> dict:
    with _lock:
        doc = _load()
        msg = _message(_chat(doc, cid), mid)
        msg.setdefault("sent", []).append({"session": session, "title": title[:120], "at": time.time()})
        _save(doc)
        return msg


# ---- changing what was said, groups, mute -----------------------------------------------------------------------
def edit_message(cid: str, mid: str, text: str) -> dict:
    """The user rewrites one of their text messages."""
    text = (text or "").strip()[:TEXT_MAX]
    with _lock:
        doc = _load()
        chat = _writable(doc, cid)
        msg = _message(chat, mid)
        if msg["author"] != ME or msg.get("kind") != "text" or msg.get("deleted"):
            raise TeamError(403, "forbidden", "Only your own messages can be edited")
        if not text and not msg.get("files"):
            raise TeamError(400, "empty", "Empty message")
        if text == msg["text"]:
            return msg
        msg["text"], msg["edited"] = text, time.time()
        _save(doc)
    _broadcast(cid, chat, {"type": "edit", "msg": mid, "text": text})
    return msg


def _blank(msg: dict) -> list[dict]:
    """A message becomes "deleted": its text, files, poll and reactions go. -> the files it had."""
    files = msg.get("files") or []
    for k in ("files", "poll", "reactions", "summary", "reply_to", "edited", "pending"):
        msg.pop(k, None)
    msg |= {"text": "", "deleted": True}
    return files


def delete_message(cid: str, mid: str) -> dict:
    """The user deletes one of their messages here and at the others; their files stay here but are no longer shared."""
    with _lock:
        doc = _load()
        chat = _writable(doc, cid)
        msg = _message(chat, mid)
        if msg["author"] != ME:
            raise TeamError(403, "forbidden", "Only your own messages can be deleted")
        if msg.get("deleted"):
            return msg
        for f in _blank(msg):
            if f.get("fid"):
                teampeer.unshare_file(f["fid"])
        _drop_gone_pins(chat)
        _save(doc)
    _broadcast(cid, chat, {"type": "delete", "msg": mid})
    return msg


MAX_CHAT_MESSAGES = 5000                       # the newest messages kept per conversation


def _drop_received_file(f: dict) -> None:
    """A downloaded copy of someone's file, when they delete the message (only inside the team folder)."""
    root = (config.workspace() / "team" / "attachments").resolve()
    p = Path(f.get("path") or "")
    with contextlib.suppress(OSError):
        if f.get("path") and root in p.resolve().parents and p.is_file():
            p.unlink()


def update_group(cid: str, name: str | None = None, emoji: str | None = None, add: list[str] | None = None,
                 remove: list[str] | None = None) -> dict:
    """Rename a group, add contacts, remove members - its creator only."""
    people = teampeer.people()
    contacts = {k for k, v in people.items() if v.get("contact")}
    with _lock:
        doc = _load()
        chat = _writable(doc, cid)
        if chat["kind"] != "group" or chat.get("admin") != ME:
            raise TeamError(403, "forbidden", "Only the group's creator can change it")
        new = [m for m in dict.fromkeys(add or []) if m in contacts and m not in chat["members"]]
        gone = [m for m in dict.fromkeys(remove or []) if m in chat["members"]]
        members = [m for m in chat["members"] if m not in gone] + new
        if not members:
            raise TeamError(400, "no_members", "A group needs at least one other member")
        if len(members) > 49:
            raise TeamError(400, "too_many", "50 people at most in a group")
        if name is not None:
            chat["name"] = name.strip()[:60]
        if emoji is not None:
            chat["emoji"] = emoji.strip()[:8]
        chat["members"] = members
        for m in new:
            _info(chat, m, "joined")
        for m in gone:
            _info(chat, m, "removed")
        _save(doc)
    gone_addrs = [people[m]["address"] for m in gone if m in people]
    _send_group(chat, people, new=new, removed=gone_addrs)
    for a in gone_addrs:                       # what the removed members send to this group is refused from now on
        teampeer.drop_group_key(a, cid)
    return _summary(chat, _load())


def leave_group(cid: str) -> dict:
    """The user leaves a group: the others are told; the history stays here, read-only."""
    with _lock:
        doc = _load()
        chat = _writable(doc, cid)
        if chat["kind"] != "group":
            raise TeamError(400, "not_a_group", "Only a group can be left")
        addrs = _addresses(chat)
        chat["left"] = "self"
        _info(chat, ME, "left")
        _save(doc)
    teampeer.send(addrs, {"type": "leave", "chat": cid})
    return _summary(chat, _load())


def set_muted(cid: str, muted: bool) -> dict:
    """A muted chat: no notification, its unread messages do not count in the sidebar (this browser's server only)."""
    with _lock:
        doc = _load()
        chat = _chat(doc, cid)
        chat.update(muted=True) if muted else chat.pop("muted", None)
        _save(doc)
        return _summary(chat, doc)


# ---- summary (one short call to the engine, no tools) -----------------------------------------------------------------
SUMMARY_PROMPT = (
    "You summarize a chat between humans (friends or colleagues working together, each with their own AI assistant). "
    "Write everything in the language of the chat, section titles included. Markdown, short: a one-line gist, then "
    "only the sections that have content among Decided, Ideas, To do (with who, when someone took it) and Open "
    "questions - each title in bold, translated. "
    "Bullets of one line. No preamble, no closing sentence, never invent anything that was not said.")


def _transcript(msgs: list[dict]) -> list[str]:
    """One line per message ("" for those Claude never sees)."""
    people = teampeer.people() | {ME: _me()}
    name = lambda pid: (people.get(pid) or {}).get("name") or pid   # noqa: E731
    lines = []
    for m in msgs:
        if m.get("kind") in ("summary", "info") or m.get("deleted"):   # a deleted poll has no "poll" left
            lines.append("")
        elif m.get("kind") == "poll":
            p = m["poll"]
            opts = "; ".join(f"{o['label']} ({', '.join(name(v) for v in o['votes']) or 'no vote'})" for o in p["options"])
            lines.append(f"{name(m['author'])} [poll] {p['question']}: {opts}")
        else:
            names = ", ".join(f["name"] for f in m.get("files") or [])
            lines.append(f"{name(m['author'])}: {m['text']}" + (f" [files: {names}]" if names else ""))
    return lines


def summarize(cid: str, ids: list[str] | None = None, since: float | None = None) -> dict:
    """Summarize the chosen messages (`ids`), else those after `since` (default: after the last summary); the
    summary is posted as a message of the user."""
    from . import engines
    with _lock:
        if cid in _summarizing:              # another tab or device asked already: Claude is not paid twice
            raise TeamError(409, "busy", "A summary of this chat is already being written")
        doc = _load()
        chat = _writable(doc, cid)           # a group left: refused before Claude is paid (the summary could not be posted)
        # only what Claude reads counts (a summary, a "joined" line or a deleted message has no line for it)
        msgs = [m for m in chat["messages"] if m.get("kind") not in ("summary", "info") and not m.get("deleted")]
        if ids:
            want = set(ids)
            part = [m for m in msgs if m["id"] in want]
        else:
            if since is None:                # on this server's clock: a contact's clock may be slow (`at` is theirs)
                since = next((m.get("recv", m["at"]) for m in reversed(chat["messages"]) if m.get("kind") == "summary"), 0)
            part = [m for m in msgs if m.get("recv", m["at"]) > since]
        part = part[-SUMMARY_MESSAGES:]
        if len(part) < 2:
            raise TeamError(409, "nothing_new", "Choose at least two messages to summarize")
        lines = _transcript(part)
        while sum(map(len, lines)) > SUMMARY_CHARS:    # a line is ~25 000 characters at most: two always fit
            part, lines = part[1:], lines[1:]
        text = "\n".join(x for x in lines if x)
        _summarizing.add(cid)
    try:
        t0 = time.time()
        r = engines.quick(text, system=SUMMARY_PROMPT, model=SUMMARY_MODEL, small=False, timeout=SUMMARY_TIMEOUT_S,
                          cwd=str(config.state_dir("claude-titles")))
        if r.get("timeout"):
            raise TeamError(504, "timeout", f"No summary after {SUMMARY_TIMEOUT_S} s")
        if r.get("spawn_failed"):
            raise TeamError(500, "spawn_failed", r["error"])
        out = r["text"].strip()
        if not r["ok"] or not out:
            raise TeamError(502, "summary_failed", out or r["error"])
        return _post_mine(cid, out, kind="summary",
                          summary={"from": part[0]["at"], "to": part[-1]["at"], "count": len(part),
                                   "cost_usd": round(float(r.get("cost") or 0), 4),
                                   "duration_ms": int(r.get("duration_ms") or (time.time() - t0) * 1000)})
    finally:
        _summarizing.discard(cid)


# ---- from a command (`maxxing team`, see cmd_team.py) ---------------------------------------------------------
def _fold(name: str) -> str:
    """"Léa " and "lea" are the same name for a recipient."""
    return "".join(c for c in unicodedata.normalize("NFKD", str(name or "")) if not unicodedata.combining(c)).casefold().strip()


def recipients() -> list[dict]:
    """Who a command can write to: the contacts (a private chat, created on the first message) and the groups the
    user is still in. [{kind: dm|group, name, id: person id or chat id, chat?, address?, status?, members?}]"""
    doc = _peek()
    people = teampeer.people()
    dms = {c["members"][0]: c["id"] for c in doc["chats"] if c["kind"] == "dm" and c.get("members")}
    out = [{"kind": "dm", "name": p["name"], "id": k, "chat": dms.get(k), "address": p["address"], "status": p["status"]}
           for k, p in people.items() if p.get("contact")]
    for c in doc["chats"]:
        if c["kind"] == "group" and not c.get("left"):
            names = [(people.get(m) or {}).get("name") or m for m in c["members"]]
            out.append({"kind": "group", "name": c.get("name") or ", ".join(names), "id": c["id"], "chat": c["id"],
                        "members": names})
    return sorted(out, key=lambda r: (r["kind"] != "dm", _fold(r["name"])))


def find_recipient(to: str) -> dict:
    """A contact or a group by its name (case and accents ignored, a unique beginning is enough), a contact by its
    address or server name, a chat by its id."""
    want = _fold(to)
    if not want:
        raise TeamError(400, "no_recipient", "Say who the message is for")
    rows = recipients()
    exact = [r for r in rows if want in (_fold(r["name"]), r["id"], _fold(r.get("chat") or ""))
             or (r.get("address") and want in (_fold(r["address"]), _fold(urlsplit(r["address"]).netloc),
                                               _fold(urlsplit(r["address"]).hostname or "")))]
    found = exact or [r for r in rows if _fold(r["name"]).startswith(want)]
    if len(found) == 1:
        return found[0]
    if not found:
        known = ", ".join(r["name"] for r in rows) or "none yet (Team -> Connections)"
        raise TeamError(404, "unknown_recipient", f"No contact or group called {to!r}. Contacts and groups: {known}")
    raise TeamError(409, "ambiguous", f"{to!r} is ambiguous: " + "; ".join(
        f"{r['name']} ({'group ' + r['id'] if r['kind'] == 'group' else r['address']})" for r in found))


def _attach(paths: list[str]) -> list[dict]:
    """Files of the server, copied into the team folder (only files there are sent)."""
    srcs = [Path(raw).expanduser() for raw in (paths or [])[:FILES_MAX]]
    for raw, src in zip(paths or [], srcs):        # every file checked before the first copy
        if not src.is_file():
            raise TeamError(400, "bad_file", f"No such file: {raw}")
    from fastapi import HTTPException
    from . import uploads
    from .api.sessions import reserve_path
    try:                                           # the limits of the Team page: upload_max_mb and the free space
        sizes = [src.stat().st_size for src in srcs]
        for size in sizes:
            uploads.check_room(files_dir(), size)
        reserve = uploads.limits()[1]
        if uploads.free_bytes(files_dir()) - sum(sizes) < reserve:   # all of them together
            raise uploads.disk_full(reserve)
    except HTTPException as e:
        raise TeamError(e.status_code, e.detail["error"], e.detail["message"]) from None
    except OSError as e:
        raise TeamError(400, "bad_file", f"Cannot read a file: {e}") from None
    out: list[dict] = []
    try:
        for src in srcs:
            dest, fd = reserve_path(files_dir(), _safe_name(src.name))
            os.fchmod(fd, 0o600)                   # a private file stays private once copied
            os.close(fd)
            out.append({"path": str(dest)})
            shutil.copyfile(src, dest)
    except BaseException as e:                     # a copy failed: the ones already made go away
        for f in out:
            Path(f["path"]).unlink(missing_ok=True)
        if isinstance(e, OSError):                 # gone meanwhile, disk full...: said, not a trace
            raise TeamError(400, "bad_file", f"Cannot copy a file: {e}") from None
        raise
    return out


def send_to(to: str, text: str, files: list[str] | None = None) -> dict:
    """`maxxing team send`: the message goes out as the user's, exactly like one typed on the Team page."""
    if not config.load_config().get("team_page"):
        raise TeamError(409, "team_off", "Team is off: Settings -> Features -> Team")
    if len(files or []) > FILES_MAX:
        raise TeamError(400, "too_many_files", f"At most {FILES_MAX} files per message")
    r = find_recipient(to)
    if not (text or "").strip() and not files:
        raise TeamError(400, "empty", "Empty message")
    if len((text or "").strip()) > TEXT_MAX:           # send() would cut it without a word
        raise TeamError(400, "too_long", f"At most {TEXT_MAX} characters per message")
    cid = r.get("chat") or create_chat("dm", [r["id"]])["id"]
    attached = _attach(files or [])
    try:
        msg = send(cid, text, files=attached)
    except BaseException:
        for f in attached:
            Path(f["path"]).unlink(missing_ok=True)
        raise
    return {"to": r["name"], "kind": r["kind"], "chat": cid, "message": msg}


# ---- events from the other servers ---------------------------------------------------------------------------
def _safe_name(name: str) -> str:
    name = Path(str(name or "file")).name.strip().replace("\x00", "")
    if len(name) > 120 or len(name.encode("utf-8", "replace")) > 200:   # a file name holds 255 bytes (CJK: 3 each)
        stem, dot, ext = name.rpartition(".")
        ext = dot + ext if stem and len((dot + ext).encode("utf-8", "replace")) <= 20 else ""
        room = 200 - len(ext.encode("utf-8", "replace"))
        base = name[:len(name) - len(ext)].encode("utf-8", "replace")[:room].decode("utf-8", "ignore")
        name = base[:120 - len(ext)] + ext
    return name if name and name not in (".", "..") else "file"


def _remote_message(frm_pid: str, raw: dict) -> dict:
    raw = raw if isinstance(raw, dict) else {}
    kind = raw.get("kind") if raw.get("kind") in ("text", "summary", "poll") else "text"
    now = time.time()
    at = max(min(_finite(raw.get("at") or now, now), now), 0.0)
    mid = str(raw.get("id") or "")
    if not _ID.match(mid):
        raise TeamError(400, "bad_id", "Bad message id")
    msg = {"id": mid, "author": frm_pid, "at": at, "recv": now,
           "text": str(raw.get("text") or "")[:TEXT_MAX * 2 if kind == "summary" else TEXT_MAX], "kind": kind}
    if _ID.match(str(raw.get("reply_to") or "")):
        msg["reply_to"] = raw["reply_to"]
    if kind == "poll":
        p = raw.get("poll") if isinstance(raw.get("poll"), dict) else {}
        opts: dict[str, dict] = {}                       # valid ids only, each once (a vote is counted by id)
        for o in p.get("options") if isinstance(p.get("options"), list) else []:
            if isinstance(o, dict) and _ID.match(str(o.get("id"))) and str(o["id"]) not in opts:
                opts[str(o["id"])] = {"id": str(o["id"]), "label": str(o.get("label") or "")[:120], "votes": []}
        if len(opts) < 2:
            raise TeamError(400, "invalid_poll", "Bad poll")
        msg["poll"] = {"question": str(p.get("question") or msg["text"])[:200], "multi": bool(p.get("multi")),
                       "options": list(opts.values())[:12]}
    if kind == "summary":
        summ = raw.get("summary") if isinstance(raw.get("summary"), dict) else {}
        msg["summary"] = {"count": int(_finite(summ.get("count"), 0)) % 100000, "from": at, "to": at}
    files = []
    raw_files = raw.get("files") or []
    if not isinstance(raw_files, list):
        raise ValueError("files must be a list")
    seen: set[str] = set()
    for f in raw_files[:FILES_MAX]:
        if isinstance(f, dict) and f.get("id") and str(f["id"])[:40] not in seen:   # one id, one file: never an orphan
            seen.add(str(f["id"])[:40])
            name = _safe_name(f.get("name"))
            size = max(int(_finite(f.get("size"), 0)), 0)
            files.append({"path": "", "name": name, "size": size,
                          "mime": mimetypes.guess_type(name)[0] or "application/octet-stream",
                          "fid": str(f["id"])[:40], "pending": True})
    if files:
        msg["files"] = files
    if not msg["text"] and not files and kind == "text":
        raise TeamError(400, "empty", "Empty message")
    return msg


def apply_remote(frm: str, contact: bool, event: dict) -> None:
    """A verified event of another server (teampeer.receive). Only what the sender may do in that chat."""
    who = teampeer.pid(frm)
    kind, cid = event.get("type"), str(event.get("chat") or "")[:40]
    me = teampeer.own_address()
    fetch: list[tuple[str, dict]] = []
    with _lock:
        chat = next((c for c in _peek()["chats"] if c["id"] == cid), None)   # read only: typing/read rarely write
        if kind == "typing":
            if chat and chat.get("remote") and not chat.get("left") and who in chat["members"]:
                _remote_typing(cid, who)
            return
        if kind == "read":                       # "Seen": only moves forward, never in the future
            if chat and chat.get("remote") and who in chat["members"]:
                at = min(_finite(event.get("at"), 0), time.time())
                if at > (chat.get("seen") or {}).get(who, 0) + 1:
                    doc = _load()
                    _chat(doc, cid).setdefault("seen", {})[who] = at
                    _save(doc)
            return
        doc = _load()
        chat = next((c for c in doc["chats"] if c["id"] == cid), None)
        if kind == "chat":
            if not contact or not GROUP_ID_RE.fullmatch(cid) or (chat and chat.get("admin") != who):
                raise TeamError(403, "forbidden", "Only a contact may add you to a group, only its creator may change it")
            roster = [m for m in (event.get("members") if isinstance(event.get("members"), list) else []) if isinstance(m, dict)][:50]
            keys = event.get("keys") if isinstance(event.get("keys"), dict) else {}
            addrs: list[tuple[str, dict]] = []
            for m in roster:
                try:
                    addrs.append((teampeer.normalize(str(m.get("address"))), m))
                except teampeer.PeerError:
                    continue
            in_roster = any(a == me for a, _ in addrs)
            if chat is None and not in_roster:   # a group we are not in: nothing is stored
                return
            if chat is not None and chat.get("left") == "self":   # we left: a late roster never brings us back
                return
            if not in_roster:                    # removed by the creator: the group closes here, history kept
                if not chat.get("left"):
                    chat["left"] = "removed"
                    _info(chat, ME, "removed")
                    _save(doc)
                teampeer.drop_chat_keys(cid)
                return
            if chat is None and sum(1 for c in doc["chats"] if c.get("remote") and c.get("admin") == who and not c.get("left")) >= GROUPS_PER_CREATOR:
                raise TeamError(429, "too_many_groups", "Too many groups from this contact")
            teampeer.add_group_peers(cid, [(a, k if isinstance(k := keys.get(a), str) else None, m) for a, m in addrs if a not in (me, frm)])
            # A contact of ours is a member only if the creator handed a key for the pair or they were already in:
            # a roster alone must not make us send this group's messages to a contact who was never invited.
            prior = set(chat.get("members") or []) if chat else set()
            members = [teampeer.pid(a) for a, _ in addrs if a != me and (
                a == frm or (teampeer.has_link(a, cid) and (teampeer.pid(a) in prior or teampeer._key_ok(keys.get(a)))))]
            doc = _load()
            chat = next((c for c in doc["chats"] if c["id"] == cid), None)
            if chat is None:
                chat = {"id": cid, "kind": "group", "created": time.time(), "read_at": 0, "messages": [], "remote": True, "admin": who}
                doc["chats"].append(chat)
            before = set(chat.get("members") or [])
            for m in members:
                if before and m not in before and m != who:
                    _info(chat, m, "joined")
            gone = before - set(members) - {who}
            for m in gone:
                _info(chat, m, "removed")
            chat |= {"name": str(event.get("name") or "")[:60], "emoji": str(event.get("emoji") or "")[:8], "members": members}
            chat.pop("left", None)
            _save(doc)
            people = teampeer.people()
            for m in gone:                       # their key for this group goes: nothing more from them here
                if m in people:
                    teampeer.drop_group_key(people[m]["address"], cid)
            return
        if chat is None:
            if kind == "message" and contact and cid == dm_id(me, frm):
                chat = {"id": cid, "kind": "dm", "name": "", "emoji": "", "members": [who], "created": time.time(),
                        "read_at": 0, "messages": [], "remote": True, "admin": None}
                doc["chats"].append(chat)
            elif kind in ("vote", "react", "edit", "delete", "pin"):   # gone here: nothing to change (a 404 is retried)
                return
            else:
                raise TeamError(404, "not_found", "Unknown chat")
        if not chat.get("remote") or chat.get("left") or who not in chat["members"]:
            raise TeamError(403, "forbidden", "Not a member of this chat")
        if kind == "leave":
            if chat["kind"] != "group":
                raise TeamError(400, "not_a_group", "Only a group can be left")
            chat["members"].remove(who)
            if chat.get("admin") == who:
                chat["admin"] = None
            chat.get("seen", {}).pop(who, None)
            _info(chat, who, "left")
            _save(doc)
            teampeer.drop_group_key(frm, cid)
            return
        if kind in ("edit", "delete"):
            mid = str(event.get("msg"))[:40]
            msg = next((m for m in chat["messages"] if m.get("rid", m["id"]) == mid and m["author"] == who), None)
            if msg is None:                      # not theirs, or never arrived: nothing to change
                return
            if kind == "edit":
                text = str(event.get("text") or "").strip()[:TEXT_MAX]
                if msg.get("kind") != "text" or msg.get("deleted") or (not text and not msg.get("files")):
                    return
                msg["text"], msg["edited"] = text, time.time()
            elif not msg.get("deleted"):
                for f in _blank(msg):
                    _drop_received_file(f)
                _drop_gone_pins(chat)
            _save(doc)
            return
        if kind == "message":
            msg = _remote_message(who, event.get("message"))
            if any(m.get("rid", m["id"]) == msg["id"] and m["author"] == who for m in chat["messages"]):
                return                           # already here: no-op
            if any(m["id"] == msg["id"] for m in chat["messages"]):   # id taken by another member: kept under a
                msg["rid"] = msg["id"]           # local id, so nobody can hide a message by claiming its id first
                msg["id"] = "m_" + hashlib.sha256(f"{who}\0{msg['id']}".encode()).hexdigest()[:24]
            chat["messages"].append(msg)
            chat["messages"].sort(key=lambda m: m["at"])
            if len(chat["messages"]) > MAX_CHAT_MESSAGES:   # a member cannot grow the file (read on each save) forever
                for old in chat["messages"][:-MAX_CHAT_MESSAGES]:
                    for f in _blank(old):
                        _drop_received_file(f)
                del chat["messages"][:-MAX_CHAT_MESSAGES]
                _drop_gone_pins(chat)
            _typing.get(cid, {}).pop(who, None)     # the message is there: no more "is writing"
            _typing_gen.pop((cid, who), None)
            fetch = [(msg["id"], f) for f in msg.get("files") or []]
        elif kind == "vote":
            msg = next((m for m in chat["messages"] if m["id"] == str(event.get("msg"))[:40]), None)
            if msg is None:                      # never arrived or deleted here: nothing to change
                return
            opts = event.get("options") if isinstance(event.get("options"), list) else []
            chosen = {str(x) for x in opts[:12]}
            poll = msg.get("poll") or {"options": []}
            if not poll.get("multi") and len(chosen) > 1:
                chosen = set(list(chosen)[:1])
            for o in poll["options"]:
                if who in o["votes"]:
                    o["votes"].remove(who)
                if o["id"] in chosen:
                    o["votes"].append(who)
        elif kind == "react":
            emoji = event.get("emoji")
            if emoji not in REACTIONS:
                raise TeamError(400, "invalid_emoji", "Unknown reaction")
            msg = next((m for m in chat["messages"] if m["id"] == str(event.get("msg"))[:40]), None)
            if msg is None or msg.get("deleted"):   # never arrived or deleted here: nothing to change
                return
            who_list = msg.setdefault("reactions", {}).setdefault(emoji, [])
            if bool(event.get("on")) != (who in who_list):
                who_list.remove(who) if who in who_list else who_list.append(who)
            msg["reactions"] = {e: w for e, w in msg["reactions"].items() if w}
        elif kind == "pin":                      # shared by every member (same rights as a reaction)
            msg = next((m for m in chat["messages"] if m["id"] == str(event.get("msg"))[:40]), None)
            if msg is None or msg.get("deleted") or msg.get("kind") == "info":   # never arrived or deleted here
                return
            if not _set_pin(chat, msg["id"], bool(event.get("on")), who):
                return                           # already so: nothing to write
        else:
            raise TeamError(400, "unknown_event", "Unknown event")
        _save(doc)
    for mid, f in fetch:
        threading.Thread(target=_fetch, args=(frm, cid, mid, f), daemon=True).start()


def _fetch(frm: str, cid: str, mid: str, f: dict) -> None:
    from .api.sessions import reserve_path
    from .uploads import free_bytes, limits
    max_b, reserve = limits()
    d = files_dir()
    ok, dest = False, None
    with _lock:
        mine = _by_sender.setdefault(frm, [0, threading.BoundedSemaphore(SENDER_SLOTS)])
        _queued[0] += 1
        mine[0] += 1
        room = _queued[0] <= QUEUE_MAX and mine[0] <= SENDER_QUEUE_MAX
    try:
        try:
            room = room and (not max_b or f["size"] <= max_b) and free_bytes(d) - f["size"] >= reserve
        except Exception:                               # the folder unreadable: marked failed below, never pending
            log.exception("team: free space of %s", d)
            room = False
        if room:
            with mine[1], _slots:
                try:
                    dest, fd = reserve_path(d, f["name"])  # the name is taken at once: two "image.png" never collide
                except OSError:                         # a name the file system refuses: marked failed below
                    log.exception("team: no place for %s", f["fid"])
                else:
                    os.close(fd)
                    try:
                        ok = teampeer.fetch_file(frm, f["fid"], dest, max_b, cid, reserve)
                    except Exception:                   # the file is then marked failed, never pending forever
                        log.exception("team: download of %s", f["fid"])
                    if not ok:
                        dest.unlink(missing_ok=True)
    finally:
        with _lock:
            _queued[0] -= 1
            mine[0] -= 1
            if not mine[0]:
                _by_sender.pop(frm, None)
    with _lock:
        doc = _load()
        try:
            msg = _message(_chat(doc, cid), mid)
        except TeamError:
            msg = None
        if msg is None or msg.get("deleted"):     # deleted while it was downloading
            if ok:
                dest.unlink(missing_ok=True)
            return
        for x in msg.get("files") or []:
            if x.get("fid") == f["fid"]:
                x.pop("pending", None)
                if ok:
                    x["path"], x["size"] = str(dest), dest.stat().st_size
                else:
                    x["failed"] = True
        _save(doc)


_DOWNLOAD_TMP = re.compile(r"\.[0-9a-f]{8}\.part$")


def fail_stale_downloads() -> None:
    """At start-up: a received file still pending was being downloaded when the server stopped, nothing resumes it."""
    with _lock:
        doc = _load()
        changed = False
        for chat in doc["chats"]:
            for msg in chat.get("messages") or []:
                for f in msg.get("files") or []:
                    if f.get("pending"):
                        f.pop("pending")
                        f["failed"] = changed = True
        if changed:
            _save(doc)
        kept = {str(Path(str(x["path"])).resolve()) for c in doc["chats"] for m in c.get("messages") or []
                for x in m.get("files") or [] if x.get("path")}
    # the download's own temporary file (X.<8 hex>.part, see teampeer.fetch_file) and the empty file reserved for a
    # download the restart cut; a file of a message (even one named draft.part) always stays
    # both sides resolved: sent files are stored resolved (_clean_files), the workspace may be reached via a symlink
    root = (config.workspace() / "team" / "attachments").resolve()
    for f in root.glob("*/*") if root.is_dir() else []:
        try:
            real = f.resolve()
            # a month folder (or a file) that is a link out of the attachments is never cleaned through
            if str(real) in kept or not f.is_file() or not real.is_relative_to(root) or f.parent.resolve().parent != root:
                continue
            if _DOWNLOAD_TMP.search(f.name) or f.stat().st_size == 0:
                f.unlink(missing_ok=True)
        except OSError:
            log.exception("team: cleaning %s", f)
