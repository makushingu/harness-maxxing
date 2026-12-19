"""Where the messaging apps keep their settings, credentials and memory.

- config.json `messaging.<id>`: {enabled, owners, home, mode, notify: {alerts, crons, system, agents}, two_factor,
  options: {...}}. Everything is off until the user connects the app (FEU rule: optional features off by default).
- the Keys vault: `msg_<id>_<field>` (tokens, secrets) - never in config.json, never sent back to the UI.
- <state>/messaging/<id>.json: the pending link code, the last session per chat, session places (`threads`: sid ->
  {chat, thread, title, renamed}), the places of the reports (`specials`: crons / alerts / notifications), alert
  messages, and which message belongs to which session (so a reply continues the right one). Small, capped, atomic
  writes, under a file lock (<id>.json.lock): the server and the `maxxing messaging` command never lose each other's.
"""
from __future__ import annotations

import contextlib
import copy
import fcntl
import json
import os
import secrets as _secrets
import threading
import time
from pathlib import Path
from typing import Any, Callable

from .. import config

LINK_TTL = 15 * 60
BINDS_KEEP = 4000              # newest message -> session bindings kept per app
ALERTS_KEEP = 500

NOTIFY_DEFAULTS = {"alerts": True, "crons": False, "system": True, "agents": False}
DEFAULTS: dict[str, Any] = {
    "enabled": False,
    "owners": [],              # platform user ids allowed to talk to Harness (strings)
    "home": "",                # the conversation that gets alerts and reports (set when the owner links)
    "home_name": "",
    "mode": "simple",          # simple (one conversation, a reply = that session) | threads (a place per open
    #                            session, kept in sync with the web UI: sync.py) | mirror (threads + the turns of the web
    #                            UI and the other apps copied there; apps without places: into the home conversation)
    "notify": dict(NOTIFY_DEFAULTS),
    "two_factor": False,       # sign-in approvals of Settings -> Security can come here
    "options": {},             # adapter options (non secret fields of its setup form)
}

_lock = threading.RLock()


def settings(cid: str) -> dict:
    """A fresh copy of `messaging.<cid>` over DEFAULTS. Read on every message and alert: from the config's shared
    cache (only this app's section is copied), not a whole unpickled config per call."""
    raw = (config._config_cached()[1].get("messaging") or {}).get(cid) or {}   # noqa: SLF001 - read only
    out = copy.deepcopy(DEFAULTS)
    for k, v in raw.items():
        if k == "notify" and isinstance(v, dict):
            out["notify"].update({n: bool(x) for n, x in v.items() if n in NOTIFY_DEFAULTS})
        elif k in DEFAULTS or k == "options":
            out[k] = copy.deepcopy(v)
    out["owners"] = [str(o) for o in out.get("owners") or []]
    return out


def mutate(cid: str, fn: Callable[[dict], None]) -> dict:
    """Read-modify-write `messaging.<cid>` (keys may be removed)."""
    with config._lock:                                     # noqa: SLF001 - same package family
        cfg = config.load_config()
        section = cfg.setdefault("messaging", {})
        cur = section.get(cid) if isinstance(section.get(cid), dict) else {}
        fn(cur)
        section[cid] = cur
        config.save_config(cfg)
    return settings(cid)


def update(cid: str, **changes: Any) -> dict:
    def fn(cur: dict) -> None:
        for k, v in changes.items():
            if k == "notify" and isinstance(v, dict):
                cur.setdefault("notify", {}).update(v)
            elif k == "options" and isinstance(v, dict):
                cur.setdefault("options", {}).update(v)
            else:
                cur[k] = v
    return mutate(cid, fn)


def forget(cid: str) -> None:
    """Drop the settings, the credentials and the memory of one app."""
    with config._lock:                                     # noqa: SLF001
        cfg = config.load_config()
        (cfg.get("messaging") or {}).pop(cid, None)
        config.save_config(cfg)
    names = [n for n in config.load_secrets() if n.startswith(secret_name(cid, ""))]
    if names:
        config.set_secrets({n: None for n in names})
    path = _path(cid)
    with _lock, _file_lock(cid):                           # a write in progress is never put back after this
        path.unlink(missing_ok=True)


# ---- the Keys vault --------------------------------------------------------------------------
def secret_name(cid: str, key: str) -> str:
    return f"msg_{cid}_{key}"


def secret(cid: str, key: str) -> str:
    return config.get_secret(secret_name(cid, key))


def set_secret(cid: str, key: str, value: str | None) -> None:
    config.set_secret(secret_name(cid, key), value or None)


# ---- state -----------------------------------------------------------------------------------
def _path(cid: str) -> Path:
    return config.state_dir("messaging") / f"{cid}.json"


def load(cid: str) -> dict:
    d = config.read_json(_path(cid), {})
    return d if isinstance(d, dict) else {}


def unreadable(cid: str) -> bool:
    """The state file exists but cannot be read or is not a JSON object (load() gives {} for it, as when missing)."""
    try:
        with open(_path(cid), encoding="utf-8") as f:
            return not isinstance(json.load(f), dict)
    except FileNotFoundError:
        return False
    except (OSError, ValueError, RecursionError):
        return True


class StateUnreadable(OSError):
    """The state file of an app exists but cannot be read: nothing is written over it (it may hold a linked account
    that a write of {} would lose: Signal wipes the keys of an account it no longer finds)."""


def _keep_damaged_once(path: Path) -> None:
    """A copy of the damaged state, once per content (every write attempt fails while the file stays damaged)."""
    try:
        raw = path.read_bytes()
    except OSError:
        return
    for old in path.parent.glob(f"{path.name}.damaged-*"):
        try:
            if old.read_bytes() == raw:
                return
        except OSError:
            continue
    config.keep_damaged(path)


@contextlib.contextmanager
def _file_lock(cid: str):
    """Across processes (the server and the `maxxing messaging` command): one read-modify-write at a time."""
    path = _path(cid)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(f"{path}.lock", os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)                                   # closing releases the lock


def change(cid: str, fn: Callable[[dict], Any]) -> Any:
    """Read-modify-write the state of `cid`. Raises StateUnreadable (a copy is kept) when the file cannot be read."""
    with _lock, _file_lock(cid):
        if unreadable(cid):
            _keep_damaged_once(_path(cid))
            raise StateUnreadable(f"messaging/{cid}.json cannot be read: repair or remove it")
        d = load(cid)
        out = fn(d)
        config.write_json(_path(cid), d, mode=0o600)
        return out


def new_link(cid: str) -> dict:
    """A code the owner sends to the bot to link this app (15 min)."""
    link = {"code": f"HM-{_secrets.randbelow(900000) + 100000}", "expires": time.time() + LINK_TTL}
    change(cid, lambda d: d.__setitem__("link", link))
    return link


def pending_link(cid: str) -> dict | None:
    link = load(cid).get("link") or {}
    return link if link.get("code") and time.time() < float(link.get("expires") or 0) else None


def _trim(d: dict, keep: int) -> None:
    """Oldest keys first (insertion order)."""
    for k in list(d)[: max(0, len(d) - keep)]:
        del d[k]


def _bind(d: dict, chat: str, msg_ids: list, sid: str) -> None:
    b = d.setdefault("binds", {})
    for m in msg_ids:
        if m:
            b.pop(f"{chat}|{m}", None)
            b[f"{chat}|{m}"] = sid
    _trim(b, BINDS_KEEP)


def bind(cid: str, chat: str, msg_ids: list[str], sid: str) -> None:
    """These messages belong to `sid`: a reply to one of them continues that session."""
    ids = [str(m) for m in msg_ids if m]
    if ids and sid:
        change(cid, lambda d: _bind(d, chat, ids, sid))


def bound(cid: str, chat: str, msg_id: str | None, d: dict | None = None) -> str | None:
    """`d`: the state already loaded (one read for several questions)."""
    if not msg_id:
        return None
    return ((load(cid) if d is None else d).get("binds") or {}).get(f"{chat}|{msg_id}")


def _set_last(d: dict, chat: str, sid: str) -> None:
    d.setdefault("last", {})[chat] = {"sid": sid, "at": time.time()}


def set_last(cid: str, chat: str, sid: str) -> None:
    change(cid, lambda d: _set_last(d, chat, sid))


def last(cid: str, chat: str, d: dict | None = None) -> dict:
    return ((load(cid) if d is None else d).get("last") or {}).get(chat) or {}


def thread_of(cid: str, sid: str, d: dict | None = None) -> dict | None:
    t = ((load(cid) if d is None else d).get("threads") or {}).get(sid)
    return t if isinstance(t, dict) else None


def wrote(cid: str, chat: str, msg_id: str, sid: str) -> dict | None:
    """A message of `chat` goes to `sid`: it becomes the chat's last session, a reply to the message continues it.
    One write; returns the thread of `sid` (thread_of)."""
    def fn(d: dict) -> dict | None:
        _set_last(d, chat, sid)
        if msg_id:
            _bind(d, chat, [str(msg_id)], sid)
        return thread_of(cid, sid, d)
    return change(cid, fn)


def sid_of_thread(cid: str, chat: str, thread: str | None, d: dict | None = None) -> str | None:
    if not thread:
        return None
    for sid, t in ((load(cid) if d is None else d).get("threads") or {}).items():
        if isinstance(t, dict) and t.get("chat") == chat and str(t.get("thread")) == str(thread):
            return sid
    return None


def set_thread(cid: str, sid: str, chat: str, thread: str, title: str = "", renamed: float | None = None,
               kind: str | None = None, own: bool | None = None) -> None:
    """`sid` lives in this thread - alone: a session started in the thread of another (/new there) takes it over.
    `renamed`: when the place got this name (the sync spaces renames out); `kind`: the adapter's place_kind when it
    was opened; `own`: opened by the sync (closed when going back to simple mode - a thread the user made is not).
    All kept when not given (same place)."""
    def fn(d: dict) -> None:
        threads = d.setdefault("threads", {})
        old = threads.get(sid) if isinstance(threads.get(sid), dict) else {}
        for other in [k for k, t in threads.items() if isinstance(t, dict) and t.get("chat") == chat
                      and str(t.get("thread")) == str(thread)]:
            del threads[other]
        entry = {"chat": chat, "thread": thread, "title": title}
        same = str(old.get("thread")) == str(thread)
        at = renamed if renamed is not None else (old.get("renamed") if same else None)
        if at:
            entry["renamed"] = at
        k = kind if kind is not None else (old.get("kind") if same else None)
        if k:
            entry["kind"] = k
        o = own if own is not None else (old.get("own") if same else None)
        if o:
            entry["own"] = True
        threads[sid] = entry
    change(cid, fn)


def drop_thread(cid: str, sid: str) -> None:
    change(cid, lambda d: (d.get("threads") or {}).pop(sid, None))


def threads(cid: str, d: dict | None = None) -> dict[str, dict]:
    """sid -> {chat, thread, title[, renamed, kind, own]} of every session place."""
    t = (load(cid) if d is None else d).get("threads") or {}
    return {k: dict(v) for k, v in t.items() if isinstance(v, dict) and v.get("thread")}


def place_of(cid: str, thread: str, d: dict | None = None) -> tuple[str, str] | None:
    """(kind, key) of a place by its id alone: ("session", sid) or ("special", kind) - the adapters of caps.rooms use it
    to know that a channel / room / group is one of theirs."""
    if not thread:
        return None
    d = load(cid) if d is None else d
    for sid, t in (d.get("threads") or {}).items():
        if isinstance(t, dict) and str(t.get("thread")) == str(thread):
            return ("session", sid)
    for kind, t in (d.get("specials") or {}).items():
        if isinstance(t, dict) and str(t.get("thread")) == str(thread):
            return ("special", kind)
    return None


def special(cid: str, kind: str, d: dict | None = None) -> dict | None:
    """The place of a kind of report (crons | alerts | notifications): {chat, thread}."""
    t = ((load(cid) if d is None else d).get("specials") or {}).get(kind)
    return t if isinstance(t, dict) and t.get("thread") else None


def set_special(cid: str, kind: str, chat: str, thread: str, place_kind: str = "") -> None:
    entry = {"chat": chat, "thread": thread, **({"kind": place_kind} if place_kind else {})}
    change(cid, lambda d: d.setdefault("specials", {}).__setitem__(kind, entry))


def drop_special(cid: str, kind: str) -> None:
    change(cid, lambda d: (d.get("specials") or {}).pop(kind, None))


def note_alert(cid: str, ev_id: Any, sent: dict | None) -> None:
    def fn(d: dict) -> None:
        a = d.setdefault("alerts", {})
        if sent is None:
            a.pop(str(ev_id), None)
            return
        a[str(ev_id)] = sent
        _trim(a, ALERTS_KEEP)
    change(cid, fn)


def alert_msg(cid: str, ev_id: Any) -> dict | None:
    return (load(cid).get("alerts") or {}).get(str(ev_id))
