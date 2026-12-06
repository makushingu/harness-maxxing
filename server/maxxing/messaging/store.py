"""Where the messaging apps keep their settings, credentials and memory.

- config.json `messaging.<id>`: {enabled, owners, home, mode, notify: {alerts, crons, system, agents}, two_factor,
  options: {...}}. Everything is off until the user connects the app (FEU rule: optional features off by default).
- the Keys vault: `msg_<id>_<field>` (tokens, secrets) - never in config.json, never sent back to the UI.
- <state>/messaging/<id>.json: the pending link code, the last session per chat, session threads, alert messages, and
  which message belongs to which session (so a reply continues the right one). Small, capped, atomic writes.
"""
from __future__ import annotations

import copy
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
    "mode": "simple",          # simple (one conversation, a reply = that session) | threads (a thread per session)
    "notify": dict(NOTIFY_DEFAULTS),
    "two_factor": False,       # sign-in approvals of Settings -> Security can come here
    "options": {},             # adapter options (non secret fields of its setup form)
}

_lock = threading.RLock()


def settings(cid: str) -> dict:
    raw = (config.load_config().get("messaging") or {}).get(cid) or {}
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
    _path(cid).unlink(missing_ok=True)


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


def change(cid: str, fn: Callable[[dict], Any]) -> Any:
    with _lock:
        d = load(cid)
        out = fn(d)
        config.write_json(_path(cid), d, mode=0o600)
        return out


def new_link(cid: str) -> dict:
    """A code the owner sends to the bot to link this app (15 min)."""
    import secrets as _s
    code = f"HM-{_s.randbelow(900000) + 100000}"
    link = {"code": code, "expires": time.time() + LINK_TTL}
    change(cid, lambda d: d.__setitem__("link", link))
    return link


def pending_link(cid: str) -> dict | None:
    link = load(cid).get("link") or {}
    return link if link.get("code") and time.time() < float(link.get("expires") or 0) else None


def bind(cid: str, chat: str, msg_ids: list[str], sid: str) -> None:
    """These messages belong to `sid`: a reply to one of them continues that session."""
    ids = [str(m) for m in msg_ids if m]
    if not ids or not sid:
        return

    def fn(d: dict) -> None:
        b = d.setdefault("binds", {})
        for m in ids:
            b.pop(f"{chat}|{m}", None)
            b[f"{chat}|{m}"] = sid
        if len(b) > BINDS_KEEP:
            for k in list(b)[: len(b) - BINDS_KEEP]:
                del b[k]
    change(cid, fn)


def bound(cid: str, chat: str, msg_id: str | None) -> str | None:
    if not msg_id:
        return None
    return (load(cid).get("binds") or {}).get(f"{chat}|{msg_id}")


def set_last(cid: str, chat: str, sid: str) -> None:
    change(cid, lambda d: d.setdefault("last", {}).__setitem__(chat, {"sid": sid, "at": time.time()}))


def last(cid: str, chat: str) -> dict:
    return (load(cid).get("last") or {}).get(chat) or {}


def thread_of(cid: str, sid: str) -> dict | None:
    t = (load(cid).get("threads") or {}).get(sid)
    return t if isinstance(t, dict) else None


def sid_of_thread(cid: str, chat: str, thread: str | None) -> str | None:
    if not thread:
        return None
    for sid, t in (load(cid).get("threads") or {}).items():
        if isinstance(t, dict) and t.get("chat") == chat and str(t.get("thread")) == str(thread):
            return sid
    return None


def set_thread(cid: str, sid: str, chat: str, thread: str, title: str = "") -> None:
    """`sid` lives in this thread - alone: a session started in the thread of another (/new there) takes it over."""
    def fn(d: dict) -> None:
        threads = d.setdefault("threads", {})
        for other in [k for k, t in threads.items() if isinstance(t, dict) and t.get("chat") == chat
                      and str(t.get("thread")) == str(thread)]:
            del threads[other]
        threads[sid] = {"chat": chat, "thread": thread, "title": title}
    change(cid, fn)


def drop_thread(cid: str, sid: str) -> None:
    change(cid, lambda d: (d.get("threads") or {}).pop(sid, None))


def note_alert(cid: str, ev_id: Any, sent: dict | None) -> None:
    def fn(d: dict) -> None:
        a = d.setdefault("alerts", {})
        if sent is None:
            a.pop(str(ev_id), None)
            return
        a[str(ev_id)] = sent
        if len(a) > ALERTS_KEEP:
            for k in list(a)[: len(a) - ALERTS_KEEP]:
                del a[k]
    change(cid, fn)


def alert_msg(cid: str, ev_id: Any) -> dict | None:
    return (load(cid).get("alerts") or {}).get(str(ev_id))
