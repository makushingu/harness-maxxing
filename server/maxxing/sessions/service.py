"""Sessions service - the only entry point the rest of the server uses (docs/dev/INTERNALS.md).

Blocking functions (file I/O, waiting for a runner) are plain functions: call them through
`asyncio.to_thread` from async code. The turn-end watcher (`start_watcher`) runs on the event loop.
"""
from __future__ import annotations

import asyncio
import fcntl
import inspect
import json
import logging
import math
import os
import re
import shutil
import signal
import threading
import time
from pathlib import Path
from typing import Any, Callable

from .. import bus, claude_models, config, engines, voice, workspace
from . import clip, journal, limitretry, normalize, opened, spawn, store, titles, voicejobs, wake
from .runner import SUMMARY_PROMPT  # noqa: F401  (also used by the runner's automatic compaction)

log = logging.getLogger("maxxing.sessions")

READ_CHUNK = 4 * 1024 * 1024          # max bytes normalised per read_events call
BACK_CHUNK = 256 * 1024               # backward reading step
BACK_SCAN_MAX = 64 * 1024 * 1024      # max bytes scanned by one read_back call (then more_before)
TASK_START_SCAN_MAX = 32 * 1024 * 1024  # how far back read_back looks for the task_started of a task in its page
STOP_WAIT_S = 10.0
# Turns started by the repair of a dead runner for the queue it left behind (`_queue_respawn`): a spawn that
# keeps failing is never retried for ever - the error state is the truth after that.
RESPAWN_MAX = 3
_MODEL_RE = re.compile(rb'"model"\s*:\s*"(claude-[a-z0-9.-]+)"')
# a model id given by a client: passed to `claude --model`, so no option, no NUL, no control character
_MODEL_ID = re.compile(r"(?!.*/-)[A-Za-z0-9._:@/\[\]][A-Za-z0-9._:@/\[\]-]{0,99}")   # nor a part after a "/"


def _check_effort(effort: str | None) -> str:
    effort = (effort or "").strip().lower()
    if effort and effort not in spawn.EFFORTS:
        raise SessionError(400, "bad_effort", f"Effort is one of: {', '.join(spawn.EFFORTS)}")
    return effort


def _thread_engine(m: dict) -> str:
    """The engine that answered this session last (its current thread's): shown, never chosen (one engine for all)."""
    from .. import engines
    return engines.thread_engine(m)


def _check_engine(engine: str | None) -> str:
    """A session's own engine ("" = the engine of the whole of Harness): one this version can run. Whether it is
    installed and connected is the caller's check (api/engines.check_switch) and, at each turn, the runner's."""
    engine = (engine or "").strip()
    if engine and not engines.usable(engine):
        raise SessionError(400, "bad_engine", "Unknown engine")
    return engine


def _check_model(model: str | None) -> str:
    model = (model or "").strip()
    if model and not _MODEL_ID.fullmatch(model):
        raise SessionError(400, "bad_model", "Invalid model id")
    return model


# a result of the contract (`"windows": {model: tokens}`); an old journal: engines.legacy().legacy_windows
_WINDOWS_RE = re.compile(rb'"windows"\s*:\s*\{([^{}]*)\}')
_WINDOWS_ITEM_RE = re.compile(rb'"(claude-[a-z0-9.-]+)"\s*:\s*(\d+)')


class SessionError(Exception):
    """Error carrying an HTTP status and an API code."""

    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status, self.code, self.message = status, code, message


# ---- public representation -----------------------------------------------------------------
def _queue_respawn(m: dict) -> bool:
    """A queue left behind by a dead turn: its `held` messages become plain ones again (the summary that
    held them died with it) and the queue gets another runner - at most RESPAWN_MAX times, the count
    dropped by runner._take when a turn really starts. -> a runner should be started."""
    q = [x for x in m.get("queue") or [] if isinstance(x, dict)]
    if not q:
        return False
    for x in q:
        x.pop("held", None)
    n = int(_num(m.get("respawn_attempts")))
    if n >= RESPAWN_MAX:
        return False                        # already tried that many times: the error state is the truth now
    m["respawn_attempts"] = n + 1
    return True


def _effective(meta: dict) -> dict:
    """Repairs a session whose runner died while 'running' (crash, reboot, killed unit)."""
    sid = meta["id"]
    state = meta.get("state")
    if state not in ("running", "error") or store.runner_alive(sid, meta):
        return meta
    if state == "error" and (not meta.get("queue") or int(_num(meta.get("respawn_attempts"))) >= RESPAWN_MAX):
        return meta                      # nothing waiting, or the repair had its tries: no write, no spawn
    # journalctl of the dead unit, up to 5 s: never called under the meta lock - every write of this session
    # (its end, an appended note, a Stop) would wait behind it. The unit is read from the same meta.
    oom = state == "running" and spawn.unit_end_reason(meta.get("unit")) == "oom"
    respawn = False
    try:
        with store.edit(sid) as m:
            if m.get("state") == "running" and not store.runner_alive(sid, m) and m.get("warm_until") \
                    and not m.get("pid") and m.get("queue"):
                # a message queued for a runner keeping its Claude (_enqueue), that died before taking it: the
                # message was never sent, a new runner takes it (once: warm_until is gone)
                m.pop("warm_until", None)
                m.update(spawned_at=time.time(), updated=time.time(), error=None)
                respawn = True
            elif m.get("state") == "running" and not store.runner_alive(sid, m):
                if oom:
                    error = "The turn was stopped: the server ran out of memory."
                    text = ("The turn was stopped: the server ran out of memory (a command used too much RAM; "
                            "`journalctl -k | grep -i oom` shows which). Ask for a lighter way: a lower resolution, "
                            "a render in parts, fewer inputs at once.")
                else:
                    error = "The turn process ended unexpectedly."
                    text = "The turn process ended unexpectedly (server reboot or crash)."
                m.update(state="error", pid=None, spawned_at=None, updated=time.time(), error=error)
                store.append_log(sid, {"type": "mx_note", "level": "error", "at": time.time(), "text": text})
                respawn = _queue_respawn(m)   # its queue runs after all, instead of waiting for a new message
            elif m.get("state") == "error" and m.get("queue") and not store.runner_alive(sid, m):
                respawn = _queue_respawn(m)   # the spawn of the repair failed: another try, bounded
            if respawn:
                # the spawn grace (runner_alive): the reads of the session while the new runner starts (UI,
                # list, another tab) do not spawn it again; _spawn clears it if the start fails
                m["spawned_at"] = time.time()
            out = dict(m)
    except KeyError:
        return meta
    if respawn:
        _spawn(sid)
        out = store.read(sid) or out
    return out


def _waiting_items(m: dict) -> list:
    """Messages really waiting behind a turn. While a turn is starting (state running, the runner has not
    popped its item yet: no pid), the head of the queue is the message being sent, not a queued one. Same for a
    message held at the head during an idle compaction: it was sent (shown in the thread), the summary runs first."""
    q = m.get("queue") or []
    if not isinstance(q, list):
        return []
    if q and m.get("state") == "running" and not m.get("pid"):
        q = q[1:]                                  # the head is being sent (held or not): drop it once, not twice
    return [x for x in q if not (isinstance(x, dict) and x.get("held"))]


def _waiting(m: dict) -> int:
    return len(_waiting_items(m))


QUEUE_PREVIEW_CHARS = 280
QUEUE_PREVIEW_ITEMS = 20       # sent with every session of the list and every live update: the stack shows the last


QUEUE_PREVIEW_FILES = 10


def _queue_preview(m: dict) -> list[dict]:
    """What the queue stack shows for each waiting message, whoever queued it (another tab or device, Telegram,
    a cron, the server itself): the start of the text, how many files and the first ones (opened in the viewer),
    where it comes from."""
    out = []
    for q in _waiting_items(m)[-QUEUE_PREVIEW_ITEMS:]:
        if not isinstance(q, dict):
            continue
        att = q.get("attachments")
        out.append({"text": str(q.get("text") or "")[:QUEUE_PREVIEW_CHARS],
                    "attachments": len(att) if isinstance(att, list) else 0,
                    **({"files": [str(a) for a in att[:QUEUE_PREVIEW_FILES]]} if isinstance(att, list) and att else {}),
                    "source": str(q.get("source") or "web"), "kind": str(q.get("kind") or "user"),
                    **({"voice": True} if q.get("voice") else {}),
                    **({"client_ids": [str(c) for c in q["client_ids"]]} if isinstance(q.get("client_ids"), list) else {})})
    return out


SENT_PREVIEW_CHARS = 4000


def _sent_preview(m: dict) -> list[dict]:
    """Messages sent but not in the log yet: the one held at the head while a summary runs first (smart resume,
    idle compaction), or the head while its turn starts. The thread shows them as sent, also in a tab or on a
    device that did not send them (a reloaded page, another window): else they vanish until their turn starts."""
    q = m.get("queue") or []
    if not isinstance(q, list) or m.get("state") != "running":
        return []
    out = []
    for i, x in enumerate(q):
        if not isinstance(x, dict) or not (x.get("held") or (i == 0 and not m.get("pid"))):
            continue
        if (x.get("source") or "web") == "system":     # a summary waiting to start: not a message
            continue
        att = x.get("attachments")
        out.append({"text": str(x.get("text") or "")[:SENT_PREVIEW_CHARS],
                    "attachments": [str(a) for a in att] if isinstance(att, list) else [],
                    "source": str(x.get("source") or "web"),
                    **({"voice": v} if (v := _voice_paths(x)) else {}),
                    **({"client_ids": [str(c) for c in x["client_ids"]]} if isinstance(x.get("client_ids"), list) else {})})
    return out


def _num(v: object) -> float:
    """A number from a session file that may have been edited by hand (string, null, junk, nan, inf -> 0)."""
    try:
        f = float(v)  # type: ignore[arg-type]
    except (TypeError, ValueError, OverflowError):     # OverflowError: a JSON integer of more than 309 digits
        return 0.0
    return f if math.isfinite(f) else 0.0


def _list(v: object) -> list:
    """A list from a session file that may have been edited by hand (anything else -> [])."""
    return v if isinstance(v, list) else []


def _text(v: object) -> str:
    """A text from a session file that may have been edited by hand (anything else -> "")."""
    return v if isinstance(v, str) else ""


def public(meta: dict, exits_waiting: dict[str, dict] | None = None) -> dict:
    """Internal meta -> API.md Session. exits_waiting: browser/exits.waiting_by_session() when the caller turns many
    metas (one read of the waiting turns for the whole list)."""
    m = _effective(meta)
    finished, seen = _num(m.get("finished_at")), _num(m.get("seen_at"))
    return {"id": m["id"], "title": _text(m.get("title")) or "Untitled", "path": _text(m.get("path")),
            "state": _text(m.get("state")) or "idle", "queue": _waiting(m), "queue_items": _queue_preview(m), "sent_items": _sent_preview(m),
            "created": _num(m.get("created")) or None,
            "updated": _num(m.get("updated") or m.get("created")) or None,
            "turns": int(_num(m.get("turns"))), "cost_usd": round(_num(m.get("cost_usd")), 4),
            "model": _text(m.get("model")), "effort": _text(m.get("effort")), "real_model": _text(m.get("real_model")) or None,
            "context_tokens": ct if type(ct := m.get("context_tokens")) in (int, float) and math.isfinite(ct) else None,
            "context_window": _context_window(m),
            "archived": bool(m.get("archived")), "favorite": bool(m.get("favorite")),
            "notify": bool(m.get("notify")), "push": m.get("push") is not False, "source": _text(m.get("source")) or "web", "cron": bool(m.get("cron")),
            "unread": (bool(finished) and finished > seen or bool(m.get("marked_unread"))) and m.get("state") != "running",
            "last_text": _text(m.get("last_text")), "error": _text(m.get("error")) or None,
            "plan_mode": bool(m.get("plan_mode")), "plan_ready": bool(m.get("plan_ready")),
            "permission_mode": _text(m.get("permission_mode")), "approvals": _approvals_waiting(m["id"]),
            "code_repos": [r for r in _list(m.get("code_repos")) if isinstance(r, str)],
            "worktree": _worktree_public(m),
            "browser_asks": _browser_waiting(m["id"]),
            "browser_exit": _exit_waiting(m["id"]) if exits_waiting is None else exits_waiting.get(m["id"]),
            "device_asks": _devices_waiting(m["id"]), "compact_tokens": _own_compact(m),
            "engine": _thread_engine(m), "engine_choice": _text(m.get("engine_choice")),
            # the engines its turns ran on (its total mixes their ways of counting when there are several)
            "engines_used": sorted(k for k in (m.get("engine_usage") or {}) if isinstance(k, str))
            if isinstance(m.get("engine_usage"), dict) else []}


def _own_compact(m: dict) -> int | None:
    """A session with its own compaction threshold (Jarvis's conversation: config.session_config), else None."""
    if _text(m.get("path")).strip("/") != config.JARVIS_PATH:
        return None
    cfg = config.load_config()
    own = config.session_config(cfg, m.get("path"))
    return config.int_setting(own, "auto_compact_tokens") if own is not cfg else None


def _worktree_public(m: dict) -> dict | None:
    """The session's separate copy (worktrees.py), what the list and the header show."""
    wt = m.get("worktree")
    if not isinstance(wt, dict):
        return None
    return {**{k: wt.get(k) for k in ("path", "repo", "branch", "base", "pr", "kept_branch", "port")},
            "removed": bool(wt.get("removed")),
            "preparing": isinstance(wt.get("prepare"), dict) and wt["prepare"].get("state") == "running"}


def _browser_waiting(sid: str) -> int:
    """`ask_human` requests of the session waiting for the user (maxxing/browser/asks.py; in memory)."""
    from ..browser import asks
    return asks.waiting(sid)


def _devices_waiting(sid: str) -> int:
    """`ask_human` requests of the session on the person's devices (maxxing/devices/asks.py; in memory)."""
    from ..devices import asks
    return asks.waiting(sid)


def _exit_waiting(sid: str) -> dict | None:
    """Its browser's exit went down during a turn: {exit, profile, at, resume} (browser/exits.py), else None."""
    from ..browser import exits
    return exits.waiting_for(sid)


def _approvals_waiting(sid: str) -> int:
    """Tool calls of the session waiting for the user's Allow / Deny (agents with approvals; in memory)."""
    from .. import approvals
    return approvals.waiting(sid)


_no_window: set[str] = set()      # sessions whose log names no window (do not rescan on every list)


def _context_window(m: dict) -> int | None:
    """Window of the session's model. Sessions older than this field are filled once from the last
    result of their log."""
    cw = store._window(m.get("context_window"))        # noqa: SLF001 - a damaged value (text, inf) is no window
    if cw or not m.get("turns") or m["id"] in _no_window or m.get("state") == "running":
        return cw or None
    ev = journal.last(m["id"], "result", tail=256 * 1024)
    found = None
    if ev:
        store.record_windows(ev.get("windows"))
        found = store.context_window_of(ev, _text(m.get("real_model")))
    if not found:
        _no_window.add(m["id"])
        return None
    try:
        with store.edit(m["id"]) as cur:
            if not store._window(cur.get("context_window")):     # noqa: SLF001 - absent or damaged: repaired
                cur["context_window"] = found
    except (KeyError, OSError):
        pass
    return found


def _require(sid: str) -> dict:
    m = store.read(sid) if store.is_valid_id(sid) else None
    if m is None:
        raise SessionError(404, "not_found", "Session not found")
    return m


# ---- queries -------------------------------------------------------------------------------
def list_sessions(path: str | None = None, archived: bool | None = None) -> list[dict]:
    from ..browser import exits
    out = []
    ids = store.list_ids()
    waiting = exits.waiting_by_session()
    store.forget_cached(set(ids))
    for sid in ids:
        m = store.read_cached(sid)
        if m is None or (path is not None and (m.get("path") or "") != path):
            continue
        if archived is not None and bool(m.get("archived")) != archived:
            continue
        try:                                            # one damaged file (a field of the wrong type): that session
            out.append(public(m, waiting))              # is left out, never the whole list in a 500
        except Exception:  # noqa: BLE001
            log.exception("session %s left out of the list: unreadable metadata", sid)
    return sorted(out, key=lambda s: s["updated"] or 0, reverse=True)   # public(): a number or None


def session_exists(sid: str) -> bool:
    """The session's file is there (get_session may still return None: unreadable just now)."""
    return store.is_valid_id(sid) and store.meta_path(sid).exists()


def get_session(sid: str) -> dict | None:
    m = store.read_cached(sid) if store.is_valid_id(sid) else None
    if not m:
        return None
    try:                                                # a damaged file (a field of the wrong type): not found, as
        return public(m)                                # in the list, never a 500
    except Exception:  # noqa: BLE001
        log.exception("session %s unreadable: damaged metadata", sid)
        return None


# ---- turns ---------------------------------------------------------------------------------
MESSAGE_MAX = 4_000_000     # characters of one message (the 8 MB body cap of a message lets a 3 MB paste through)
QUEUE_MAX = 4_000_000       # characters of all the messages waiting behind a turn
# (the queue lives in the session's meta, read and written again by every change of the session)


def _check_size(text: str, m: dict | None = None) -> None:
    """413 `too_long` for a message over MESSAGE_MAX, or one that would put the waiting messages of `m` over
    QUEUE_MAX: never cut (the end would be lost without a word)."""
    if len(text) > MESSAGE_MAX:
        raise SessionError(413, "too_long", f"Message too long ({len(text)} characters, at most {MESSAGE_MAX}): "
                                            "send it as a file.")
    queue = (m or {}).get("queue")
    waiting = sum(len(str(i.get("text") or "")) for i in queue if isinstance(i, dict)) if isinstance(queue, list) else 0
    if text and waiting + len(text) > QUEUE_MAX:
        raise SessionError(413, "too_long", f"Too many characters waiting behind the turn ({waiting + len(text)}, "
                                            f"at most {QUEUE_MAX}): wait for it to end, or send the text as a file.")


def _item(text: str, attachments: list[str] | None, source: str, kind: str = "user", **extra: Any) -> dict:
    return {"text": text, "attachments": list(attachments or []), "source": source, "kind": kind,
            "at": time.time(), **extra}


def _extras(client_id: str | None, silent_ok: bool, ref: str | None, call: str | None) -> dict:
    """The optional fields of a queue item (only those that are set)."""
    return {**({"client_ids": [client_id]} if client_id else {}), **({"silent_ok": True} if silent_ok else {}),
            **({"refs": [str(ref)]} if ref else {}), **({"call": call} if call else {})}


SENDER_KINDS = ("session", "agent", "cron", "feed", "mail", "group", "manual", "cli", "github", "system")


def _sent_by(sender: dict | None, shown: str | None) -> dict:
    """The queue item's `sender` and `shown` (send_message), when set: only known kinds and short strings."""
    out: dict = {}
    if isinstance(sender, dict) and sender.get("kind") in SENDER_KINDS:
        out["sender"] = {k: str(sender[k])[:200] for k in ("kind", "title", "path", "session") if sender.get(k)}
    if shown and str(shown).strip():
        out["shown"] = str(shown).strip()
    return out


def _check_attachments(paths: list[str] | None) -> list[str]:
    out = []
    for p in paths or []:
        pp = Path(str(p))
        if not pp.is_absolute() or not pp.is_file():
            raise SessionError(400, "bad_attachment", f"Attachment not found: {p}")
        out.append(str(pp))
    return out


HANDOFF_HOLD_S = 600.0               # a hand-off summary that takes longer no longer holds the new session's queue


def _handoff_held(m: dict) -> bool:
    """A continuation waiting for its hand-off summary (meta `handoff_pending` = when it was created): messages
    sent to it are queued behind the summary seed, for HANDOFF_HOLD_S at most (a summary that never comes - its
    runner died - can never keep them stuck)."""
    pending = _num(m.get("handoff_pending"))
    return bool(pending) and time.time() - pending < HANDOFF_HOLD_S


def _enqueue(sid: str, item: dict, *, reset_cron: bool = False) -> bool:
    """Append to the queue and start a runner if none is alive. Returns True when queued behind
    a running turn (or behind a hand-off summary that is coming)."""
    with store.edit(sid) as m:
        # again under the lock: two messages sent at once both passed the caller's check on the same queue
        _check_size(str(item.get("text") or ""), m)
        if not limitretry.cancel(m, item):    # the owner wrote before the usage limit reset: no automatic restart
            return True                       # (the retry itself, cancelled while it was being sent: not queued)
        m.setdefault("queue", []).append(item)
        m["updated"] = time.time()
        if reset_cron:                    # a cron session you talk to becomes a normal one
            m["cron"], m["archived"] = False, False
            m.pop("jarvis_archived", None)    # archived by Jarvis once its work was done: followed up
        busy = m.get("state") == "running" and store.runner_alive(sid, m)
        held = not busy and _handoff_held(m)     # runner._handoff puts the seed first and starts it
        # a runner keeping its Claude after the last turn (runner._wait_warm) takes the message from the queue
        warm = not busy and not held and (_num(m.get("warm_until")) or 0) > time.time() and store.runner_alive(sid, m)
        if not busy and not held:                # pid=None: a dead runner's pid is never signalled (it may be reused)
            m.update(state="running", spawned_at=time.time(), error=None, pid=None)
        busy = busy or held
    if not busy and not warm:
        _spawn(sid)
    bus.invalidate("sessions", "workspace")
    return busy


def _spawn(sid: str) -> None:
    try:
        unit = spawn.start(sid)
        store.update(sid, unit=unit)
    except Exception as e:
        log.exception("spawn failed for %s", sid)
        store.update(sid, state="error", spawned_at=None, error=f"Could not start the turn: {e}"[:300])
        store.append_log(sid, {"type": "mx_note", "level": "error", "at": time.time(),
                               "text": f"Could not start the turn: {e}"[:500]})


def _default_title(path: str, message: str | None) -> str:
    return titles.provisional(message or "") or f"Session {len(list_sessions(path)) + 1}"


def create_session(path: str, message: str | None = None, title: str | None = None,
                   model: str | None = None, attachments: list[str] | None = None,
                   source: str = "web", notify: bool = False, cron: bool = False,
                   env: dict | None = None, timeout_s: int | None = None, plan_mode: bool = False,
                   permission_mode: str = "", auto_title: bool = False, voice_path: str | None = None,
                   client_id: str | None = None, silent_ok: bool = False, ref: str | None = None,
                   effort: str | None = None, worktree: dict | None = None, call: str | None = None,
                   sender: dict | None = None, shown: str | None = None, push: bool = True,
                   budget_usd: float | None = None, mcp_loaded: list[str] | None = None,
                   engine: str | None = None) -> dict:
    """Its turns run on the active engine of the moment (Settings -> Engine), like every session's.
    `mcp_loaded`: MCP servers loaded in every turn of it (an agent's pinned servers, agents.py; `maxxing mcp load`).
    `budget_usd`: a scheduled job's cap per run (runner.py); `push`: False = this session never rings the phones (Mobile notifications, api/push.py).
    `worktree` = {repo, base?, prepare?, copy_env?, pr?}: the session works on a separate copy (worktrees.py),
    made before its first turn.
    `sender`, `shown`: as send_message's, for the first message.
    `auto_title`: `title` was made from the first message by the caller (Telegram) - still worth a short title.
    `silent_ok`: a scheduled job that reports every run - its turn may answer [SILENT] (runner, spawn.CRON_SILENT).
    `ref`, `call`: as send_message's, for the first message."""
    try:
        p = workspace.normalize_path(path)
        workspace.topic_dir(p)
    except ValueError as e:
        raise SessionError(400, "bad_path", str(e)) from None
    if message and (message or "").strip():
        _owner_budget(source)
    files = _check_attachments(attachments)
    audio = _check_voice(voice_path)
    given = (title or "").strip()[:120]
    model = _check_model(model)
    effort = _check_effort(effort)
    engine = _check_engine(engine)                      # its own engine ("" = the engine of the whole of Harness)
    meta = store.new_meta(p, given or _default_title(p, message), model=model or "", engine=engine,
                          source=source, notify=notify, cron=cron, env=env, timeout_s=timeout_s, plan_mode=plan_mode,
                          permission_mode=permission_mode)
    if not push:
        meta["push"] = False
    if budget_usd:
        meta["budget_usd"] = float(budget_usd)
    if mcp_loaded:
        meta["mcp_loaded"] = [str(n) for n in mcp_loaded][:50]
    automatic, has_text = auto_title or not given, bool((message or "").strip())
    _check_size((message or "").strip())
    if effort:
        meta["effort"] = effort
    if worktree:
        from .. import worktrees
        from ..gitsafe import GitError
        if (worktree.get("pr") or {}).get("outside"):
            meta["plan_mode"] = True                  # code of a stranger: read before anything runs
        try:
            meta["worktree"] = worktrees.create(p, str(worktree.get("repo") or ""), worktree.get("base"),
                                                given or meta["title"], meta["id"], pr=worktree.get("pr"),
                                                prepare=worktree.get("prepare"), copy_env=worktree.get("copy_env"),
                                                untrusted=bool(worktree.get("untrusted")))
        except GitError as e:
            raise SessionError(e.status, e.code, e.message) from None
    if automatic and not has_text:
        meta["title_auto"] = meta["title"]       # short title on the first message (titles.first_message)
    try:
        store.create(meta)
    except BaseException:
        if meta.get("worktree"):
            from .. import worktrees
            worktrees.undo(meta["id"], meta["worktree"])
        raise
    first = _item((message or "").strip(), files, source, **_extras(client_id, silent_ok, ref, call),
                  **_sent_by(sender, shown))
    if audio:
        _enqueue_voice(meta["id"], first, audio)
    elif (message or "").strip() or files:
        _enqueue(meta["id"], first)
    if automatic and has_text:
        titles.schedule(meta["id"], meta["title"], message or "")   # short title in the background
    bus.invalidate("sessions", "workspace")
    return get_session(meta["id"]) or public(meta)


def _voice_paths(item: dict) -> list[str]:
    return [str(v["path"]) for v in _list(item.get("voice")) if isinstance(v, dict) and v.get("path")]


def _drop_voice_jobs(sid: str, *items: dict) -> None:
    """Voice messages removed from the queue (Stop, Clear, Edit): their transcription is no longer needed."""
    ids = {v.get("id") for x in items for v in _list(x.get("voice")) if isinstance(v, dict)}
    if not ids:
        return
    with store.edit(sid) as m:
        jobs = m.get("voice_jobs")
        if isinstance(jobs, dict):
            for j in ids:
                jobs.pop(j, None)


def _check_voice(path: str | None) -> str | None:
    """The audio of a voice message sent directly: an existing file under an attachments/ folder of the workspace
    (the transcription remuxes it in place), and a transcription engine that is ready."""
    if not path:
        return None
    pp = Path(str(path))
    if not pp.is_absolute() or not pp.is_file():
        raise SessionError(400, "bad_attachment", f"Voice message not found: {path}")
    pp = pp.resolve()
    try:
        rel = pp.relative_to(config.workspace().resolve())
    except ValueError:
        rel = None
    if rel is None or "attachments" not in rel.parts[:-1]:
        raise SessionError(400, "bad_attachment", f"Voice message outside the workspace attachments: {path}")
    ready, reason = voice.readiness()
    if not ready:
        raise SessionError(409, "voice_off", f"Voice transcription is not ready ({reason}): Settings -> Voice")
    return str(pp)


def _enqueue_voice(sid: str, item: dict, audio: str, *, reset_cron: bool = False) -> bool:
    """Queue a voice message and start its transcription (the runner waits for it before the turn)."""
    with store.edit(sid) as m:
        job = voicejobs.new_job(m, audio)
    item["voice"] = [job]
    queued = _enqueue(sid, item, reset_cron=reset_cron)
    voicejobs.submit(sid, job["id"], audio)
    return queued


def send_message(sid: str, text: str, attachments: list[str] | None = None, source: str = "web",
                 voice_path: str | None = None, ref: str | None = None,
                 client_id: str | None = None, silent_ok: bool = False, mentions: list[dict] | None = None,
                 relay: dict | None = None, call: str | None = None, sender: dict | None = None,
                 shown: str | None = None) -> dict:
    """`ref`: an id the caller (Telegram) finds again in the meta of the turn that ran this message
    (`turn_refs` while it runs, `last_turn.refs` once it ended; see live_refs). `client_id`: the web page's own id
    for it, kept in its queue item and its log line (`client_ids`). `mentions`: the @ of the composer ({kind, ref},
    see mentions.resolve): Claude reads with the message how to write to each. `relay`: sent by another session's
    turn (relay_message). `call`: sent during a voice call, in that language (runner.CALL_PREFACE).
    `sender`: who sent it when it is neither the owner nor a session's turn (relay) - {kind, title?, path?, session?},
    kind = cron | agent | feed | mail | group | manual | cli | github | system (shown as a card, runner._sender).
    `shown`: the part of the text for the owner, when the rest is instructions for Claude (the card shows it)."""
    m = _require(sid)
    _owner_budget(source)
    _check_size((text or "").strip(), m)
    files = _check_attachments(attachments)
    audio = _check_voice(voice_path)
    if not (text or "").strip() and not files and not audio:
        raise SessionError(400, "empty", "Empty message")
    extra = _extras(client_id, silent_ok, ref, call)
    if mentions:
        from .. import mentions as mentions_mod
        if found := mentions_mod.resolve(mentions, sender=sid):
            extra["mentions"] = found
    if relay:
        extra["relay"] = relay
    extra.update(_sent_by(sender, shown))
    if text.strip():
        titles.first_message(sid, text.strip())
    item = _item(text.strip(), files, source, **extra)
    if source in OWNER_SOURCES and not relay and "sender" not in extra:
        store.update(sid, owner_at=time.time())         # the owner wrote here (Jarvis: reuse and archiving rules)
    reset = source not in ("cron", "agent")         # an agent's next message keeps its session an agent's
    queued = _enqueue_voice(sid, item, audio, reset_cron=reset) if audio else _enqueue(sid, item, reset_cron=reset)
    return {"queued": queued, "session": get_session(sid)}


from ..messaging import CHANNEL_IDS as _MSG_APPS   # noqa: E402 - plain constants, no import cycle
# a message typed by the owner (not a session, agent, cron): the web UI, Telegram, the other messaging apps
OWNER_SOURCES = ("web", "telegram", *_MSG_APPS)


def _owner_budget(source: str) -> None:
    """The owner's own message (web, Telegram, `maxxing sessions send` from a shell) is refused while the daily budget
    is reached and `daily_budget_hard` is on (budget.hard_block): 429 `daily_budget_reached`, with how to lift it."""
    if source in OWNER_SOURCES or source == "cli":
        from .. import budget
        if why := budget.hard_block():
            raise SessionError(429, "daily_budget_reached", why)
MAX_HOPS = 3                                           # session -> session -> ... (agents count too)


def relay_message(to: str, text: str, attachments: list[str] | None = None, sender: dict | None = None,
                  hops: int = 0, short: bool = False) -> dict:
    """`maxxing sessions send`: a turn (or the owner's shell) writes to another session, as a message typed in it.
    `to`: a session id (or its first 6+ characters) or its title (case and accents ignored, a unique beginning is
    enough). `sender`: the session of the turn ({id, title, path}) or None. `hops`: how many sends led to this one
    (the sender turn's, + 1): refused above MAX_HOPS, so two sessions never answer each other forever.
    `short`: its answer is a report read by another turn (Jarvis's board): Claude is asked for a short final answer
    (runner.SHORT_ANSWER_NOTE, not displayed). -> {queued, session}"""
    target = _jarvis_target(to) or find_session(to)
    if sender and target["id"] == sender.get("id"):
        raise SessionError(400, "self", "A session cannot send a message to itself")
    check_hops(hops)
    relay = {"hops": hops}
    if sender:
        relay.update({"from": sender.get("id") or "", "title": sender.get("title") or "",
                      "path": sender.get("path") or ""})
    if short:
        relay["short"] = True
    return send_message(target["id"], text, attachments, "session" if sender else "cli", relay=relay)


def _jarvis_target(to: str) -> dict | None:
    """`to` = "jarvis" (its feature on): Jarvis's conversation of the moment (made when there is none yet); one of
    its past conversations -> the current one too (it changes each morning, a send never lands in yesterday's)."""
    from .. import jarvis
    if not jarvis.feature_on() or not jarvis.is_jarvis_project(jarvis.PROJECT):
        return None
    want = (to or "").strip()
    if want.casefold() == "jarvis":
        sid = jarvis.current_session()
        return (get_session(sid) if sid else None) or jarvis.conversation()
    if store.is_valid_id(want) and want != (cur := jarvis.current_for(want)):
        return get_session(cur)
    return None


def check_hops(hops: int) -> None:
    """A message that comes from `hops` sends in a row (sessions, agents): refused above MAX_HOPS."""
    if hops > MAX_HOPS:
        raise SessionError(429, "too_many_hops", f"Not sent: this message comes from {hops - 1} sends in a row "
                           f"between sessions or agents (at most {MAX_HOPS}). Ask the user instead.")


def find_session(to: str) -> dict:
    """A session (not archived first) by its id, the beginning of its id (6+ characters) or its title."""
    import unicodedata

    def fold(s: str) -> str:
        return "".join(c for c in unicodedata.normalize("NFKD", s or "") if not unicodedata.combining(c)).casefold().strip()
    want = (to or "").strip()
    if not want:
        raise SessionError(400, "no_session", "Say which session the message is for")
    from .. import agents
    # an agent's sessions are reached through `maxxing agents send` only (its guards, outside text marked as such)
    if store.is_valid_id(want) and (s := get_session(want)):
        if agents.is_agent_path(s["path"]):
            raise SessionError(403, "agent_session", "This is an agent's session: use `maxxing agents send <agent>`")
        return s
    rows = [s for s in list_sessions() if not agents.is_agent_path(s["path"])]
    rows.sort(key=lambda s: bool(s.get("archived")))
    if len(want) >= 6 and (hit := [s for s in rows if s["id"].startswith(want.lower())]):
        if len(hit) == 1:
            return hit[0]
    f = fold(want)
    found = [s for s in rows if fold(s["title"]) == f] or [s for s in rows if fold(s["title"]).startswith(f)]
    live = [s for s in found if not s.get("archived")]
    found = live or found
    if len(found) == 1:
        return found[0]
    if not found:
        raise SessionError(404, "no_such_session", f"No session {to!r} (give its id or its title)")
    names = "; ".join(f"{s['id'][:8]} {s['title']}" for s in found[:8])
    raise SessionError(409, "ambiguous", f"Several sessions match {to!r}: {names} - give its id")


def clear_queue(sid: str) -> dict:
    _require(sid)
    with store.edit(sid) as m:
        dropped = [x for x in m.get("queue") or [] if isinstance(x, dict)]
        m["queue"], m["updated"] = [], time.time()
    _drop_voice_jobs(sid, *dropped)
    bus.invalidate("sessions")
    return get_session(sid) or {}


def hide_message(sid: str, at: float, hidden: bool = True) -> None:
    """Hide (or show again) the user message logged at `at`: an `mx_hide` line is appended to the log, the UI
    drops that message's rows. Nothing is erased and Claude's own thread is not touched. 404 when no user message
    has that time; nothing is written when the message is already in that state."""
    _require(sid)
    found, state = False, False
    try:
        with open(store.log_path(sid), "rb") as f:
            for raw in f:
                if b'"mx_user"' not in raw and b'"mx_hide"' not in raw:
                    continue
                try:
                    ev = json.loads(raw)
                except ValueError:
                    continue
                if ev.get("type") == "mx_user" and ev.get("at") == at:
                    found = True
                elif ev.get("type") == "mx_hide" and ev.get("ref") == at:
                    state = ev.get("hidden") is not False
    except OSError:
        pass
    if not found:
        raise SessionError(404, "not_found", "Message not found")
    if state == bool(hidden):
        return
    store.append_log(sid, {"type": "mx_hide", "ref": at, "hidden": bool(hidden), "at": time.time()})


def stop(sid: str) -> None:
    """Clear the queue and abort the running turn (blocks up to ~10 s for the runner to settle). A message held
    behind an idle-compaction summary (`held`) stays queued: only the summary is cancelled - and once no runner
    is left to take it back, it is a plain queued message again (visible in `queue`, not invisible forever)."""
    _require(sid)
    with store.edit(sid) as m:
        q = [x for x in m.get("queue") or [] if isinstance(x, dict)] if isinstance(m.get("queue"), list) else []
        dropped = [x for x in q if not x.get("held")]
        m["queue"] = [x for x in q if x.get("held")]
        turns0, running = int(_num(m.get("turns"))), m.get("state") == "running"
        if not running:                        # no runner: no summary will take them back, plain messages again
            for x in m["queue"]:
                x.pop("held", None)
    _drop_voice_jobs(sid, *dropped)
    if not running:
        bus.invalidate("sessions")
        return
    signalled: set[int] = set()
    deadline = time.time() + STOP_WAIT_S
    m = store.read(sid) or {}
    while time.time() < deadline:
        m = store.read(sid) or {}
        if m.get("state") != "running" or int(_num(m.get("turns"))) > turns0:
            break
        pid = int(_num(m.get("pid")))
        # Only a runner that holds the run lock: the pid of a dead one (OOM, kill -9) may belong to another process.
        if pid and pid not in signalled and store.runner_alive(sid, {}):
            _signal(pid, signal.SIGTERM)
            signalled.add(pid)
        if not store.runner_alive(sid, m):
            break
        time.sleep(0.2)
    else:
        spawn.stop_unit(m.get("unit"))
        # Only the runner that holds the lock now, and only if it is one we signalled: an earlier pid may be reused.
        pid = int(_num(m.get("pid")))
        if pid in signalled and store.runner_alive(sid, {}):
            _signal(pid, signal.SIGKILL)
    with store.edit(sid) as m:
        if m.get("state") == "running" and not store.runner_alive(sid, {}):
            m.update(state="idle", pid=None, spawned_at=None, updated=time.time())
            for x in m.get("queue") or []:     # the summary that held them died with the runner: plain again
                if isinstance(x, dict):
                    x.pop("held", None)
            store.append_log(sid, {"type": "mx_note", "text": "Stopped.", "level": "warn", "stopped": True,
                                        "at": time.time()})
    bus.invalidate("sessions", "workspace")


def _user_items(m: dict) -> tuple[list[int], list[dict]]:
    """Indexes of the queued user messages (not the head while a turn is starting), and the queue."""
    q = m.get("queue") or []
    head = 1 if q and m.get("state") == "running" and not m.get("pid") else 0
    return [i for i, x in enumerate(q) if i >= head and (x.get("kind") or "user") == "user"], q


def take_queue(sid: str) -> dict:
    """Edit: removes the user messages waiting in the queue and returns them, so the composer can show
    them for editing (resent as a normal message afterwards). -> {messages:[{text, attachments}], session}
    A voice message comes back as its transcript when it is ready, otherwise as its audio file attached."""
    _require(sid)
    with store.edit(sid) as m:
        idx, q = _user_items(m)
        mine = [q[i] for i in idx]
        m["queue"] = [x for i, x in enumerate(q) if i not in set(idx)]
        m["updated"] = time.time()
        jobs = m.get("voice_jobs") if isinstance(m.get("voice_jobs"), dict) else {}
        out = []
        for x in mine:
            texts, files = [x.get("text") or ""], list(x.get("attachments") or [])
            for v in x.get("voice") or []:
                job = jobs.get(v.get("id")) if isinstance(v, dict) else None
                if isinstance(job, dict) and job.get("state") == "done" and job.get("text"):
                    texts.append(str(job["text"]))
                elif isinstance(v, dict) and v.get("path"):
                    files.append(str(v["path"]))
            out.append({"text": "\n\n".join(t for t in texts if t.strip()), "attachments": files})
    _drop_voice_jobs(sid, *mine)
    bus.invalidate("sessions")
    return {"messages": out, "session": get_session(sid)}


def _merged_relay(mine: list[dict]) -> tuple[list[str], dict | None]:
    """Texts and relay of merged messages. One sender for all: its relay as is (one preface, the "↩ session" mark).
    Mixed (the user's own text with a message sent by another session, or two senders): each relayed text gets its
    own preface inline, so the user's words are never introduced as a colleague's. The hops are the highest."""
    from .runner import relay_preface
    relays = [x.get("relay") for x in mine if x.get("relay")]
    texts = [x["text"] for x in mine if x.get("text")]
    if not relays:
        return texts, None
    hops = max(int(r.get("hops") or 0) for r in relays)
    senders = {r.get("from") or "" for r in relays}
    if len(relays) == len(mine) and len(senders) == 1:
        return texts, {**relays[0], "hops": hops}
    texts = [(relay_preface(x["relay"]) if (x.get("relay") or {}).get("from") else "") + x["text"]
             for x in mine if x.get("text")]
    return texts, {"hops": hops}


def _merged(mine: list[dict], **extra: Any) -> dict:
    """The queued user messages `mine` as ONE queue item (texts, files, voice, ids and refs kept)."""
    texts, relay = _merged_relay(mine)
    return _item("\n\n".join(texts),
                 [a for x in mine for a in x.get("attachments") or []],
                 mine[-1].get("source") or "web", **extra,
                 **({"voice": [v for x in mine for v in x.get("voice") or []]}
                    if any(x.get("voice") for x in mine) else {}),
                 **({"call": calls[-1]} if (calls := [x["call"] for x in mine if x.get("call")]) else {}),
                 **({"client_ids": ids} if (ids := [c for x in mine for c in x.get("client_ids") or []]) else {}),
                 **({"plan_approved": True} if any(x.get("plan_approved") for x in mine) else {}),
                 **({"mentions": ms} if (ms := [mm for x in mine for mm in x.get("mentions") or []]) else {}),
                 **({"relay": relay} if relay else {}),
                 **({"refs": refs} if (refs := [r for x in mine for r in x.get("refs") or []]) else {}))


def inject(sid: str) -> dict:
    """Add to plan, without interrupting: the messages waiting in the queue become ONE message written into the turn
    that runs (SIGUSR2: the runner writes it to Claude's stream-json stdin). Claude Code reads it at its next step,
    between two tool calls - nothing is cut short, unlike a steer; if the turn was already ending, it answers it
    right after, in the same process. When the runner cannot write it (no stream-json input, the turn just ended),
    the message simply stays queued and runs after the turn, as before - never lost, never sent twice.
    `reason` when nothing was done: idle (no turn running / nothing queued), unsupported (a runner from before this
    feature), summary (a compact / hand-off summary, or the seed turn of a continuation, runs), voice / plan (voice
    messages and plan approvals run as their own turn: steer or wait). -> {injected: bool, reason, session}"""
    _require(sid)
    with store.edit(sid) as m:
        idx, q = _user_items(m)
        mine = [q[i] for i in idx]
        turn = m.get("turn_id")
        if m.get("state") != "running" or not m.get("pid") or not idx:
            reason = "idle"
        elif "inject" not in (m.get("runner_caps") or []) or not turn:
            reason = "unsupported"
        elif m.get("turn_kind") in ("compact", "handoff", "seed"):
            reason = "summary"
        elif any(x.get("voice") for x in mine):
            reason = "voice"
        elif any(x.get("plan_approved") for x in mine):
            reason = "plan"
        else:
            reason = ""
            m["queue"] = [_merged(mine, inject=turn)] + [x for i, x in enumerate(q) if i not in set(idx)]
            m["updated"] = time.time()
        pid = int(_num(m.get("pid")))
    if reason:
        return {"injected": False, "reason": reason, "session": get_session(sid)}
    # {}: the run lock only, not the spawn grace (the pid of a runner that died may belong to another process)
    if pid and store.runner_alive(sid, {}):
        _signal(pid, signal.SIGUSR2)
    bus.invalidate("sessions")
    return {"injected": True, "reason": None, "session": get_session(sid)}


def steer(sid: str) -> dict:
    """Steer: the messages waiting in the queue become ONE message that runs right now. The running turn
    is cut short (SIGUSR1: the runner ends it and continues with the head of the queue in the same Claude
    thread, so nothing is lost); the prompt tells Claude it was interrupted and should go on with it.
    The turn targeted is recorded (steer_turn = turn_id) so a late signal never hits another turn; a
    compact / handoff / seed turn is not interrupted (the message just runs right after it).
    -> {steered: bool, interrupted: bool, session}"""
    _require(sid)
    with store.edit(sid) as m:
        idx, q = _user_items(m)
        # Only while a turn is really in progress (the runner popped its item and set its pid).
        idle = m.get("state") != "running" or not m.get("pid") or not idx
        if not idle:
            merged = _merged([q[i] for i in idx], steer=True)
            m["queue"] = [merged] + [x for i, x in enumerate(q) if i not in set(idx)]
            m["updated"] = time.time()
            pid, caps, turn = int(_num(m.get("pid"))), m.get("runner_caps") or [], m.get("turn_id")
            interrupt = m.get("turn_kind") not in ("compact", "handoff", "seed")
            if interrupt and turn:
                m["steer_turn"] = turn
    if idle:    # get_session outside the edit: it may repair a dead runner under the same (non reentrant) flock
        return {"steered": False, "interrupted": False, "session": get_session(sid)}
    if interrupt and pid and store.runner_alive(sid, {}):   # the lock only, as in inject
        # A runner from before this feature does not handle SIGUSR1 (its default action would kill it):
        # SIGTERM also ends only the current turn and the queue goes on.
        _signal(pid, signal.SIGUSR1 if "steer" in caps and turn else signal.SIGTERM)
    bus.invalidate("sessions")
    return {"steered": True, "interrupted": interrupt, "session": get_session(sid)}


def live_refs(sid: str) -> set[str]:
    """Refs (send_message `ref`) of the messages still to answer: queued, or in the turn running now."""
    m = store.read(sid) if store.is_valid_id(sid) else None
    if not m:
        return set()
    out = {str(r) for x in m.get("queue") or [] if isinstance(x, dict) for r in x.get("refs") or []}
    if m.get("state") == "running":
        out |= {str(r) for r in m.get("turn_refs") or []}
    return out


def _signal(pid: int, sig: int) -> None:
    try:
        os.kill(pid, sig)
    except OSError:
        pass


def update_session(sid: str, title: str | None = None, model: str | None = None,
                   archived: bool | None = None, notify: bool | None = None,
                   plan_mode: bool | None = None, favorite: bool | None = None,
                   path: str | None = None, effort: str | None = None, push: bool | None = None,
                   engine: str | None = None) -> dict:
    """`engine`: the session's own engine for its next turns ("" = back to the engine of the whole of Harness). A model
    the new engine does not run is dropped with it (its default answers), unless `model` names another one."""
    cur = _require(sid)
    if engine is not None:
        engine = _check_engine(engine)
    if model is not None:
        model = _check_model(model)
    if effort is not None:
        effort = _check_effort(effort)
    if path is not None:
        move_session(sid, path, cur)
    renamed = False
    with store.edit(sid) as m:
        if title is not None and title.strip():
            renamed = m.get("title") != title.strip()[:120]
            m["title"] = title.strip()[:120]
        if model is not None:
            m["model"] = model
        if engine is not None and engine != _text(m.get("engine_choice")):
            cfg = config.load_config()
            was = engines.of_session(m, cfg)
            if engine:
                m["engine_choice"] = engine
            else:
                m.pop("engine_choice", None)
            now, mdl = engines.of_session(m, cfg), _text(m.get("model"))
            # a bare id is a model of the old engine's own provider (Codex's gpt-5 is no Claude model): dropped too,
            # unless it is a Claude id going to Claude Code (`sonnet` picked while Harness ran on OpenCode)
            bare_other = now != was and mdl and not engines.provider_of(mdl) and \
                not (now == engines.DEFAULT and engines._claude_id(mdl))
            if model is None and (not engines.model_fits(now, mdl) or bare_other):
                m["model"] = ""
        if effort is not None:
            m["effort"] = effort
        if archived is not None:
            m["archived"] = bool(archived)
            if archived:
                m["archived_at"] = time.time()       # the age the nightly clean-up counts from (archive_keep_days)
            else:
                m.pop("archived_at", None)
        if notify is not None:
            m["notify"] = bool(notify)
        if push is not None:
            m["push"] = bool(push)
        if favorite is not None:
            m["favorite"] = bool(favorite)
        if plan_mode is not None:
            m["plan_mode"] = bool(plan_mode)
            if not plan_mode:
                m["plan_ready"] = False
    if renamed and cur.get("worktree"):
        from .. import worktrees
        worktrees.rename_for_title(sid, title.strip()[:120])
    bus.invalidate("sessions", "workspace")
    return get_session(sid) or {}


def approve_plan(sid: str, text: str = "") -> dict:
    """The user validates the plan Claude proposed: plan mode goes off and Claude is told to implement it
    (a message shown as the user's `text`). -> {queued, session}"""
    _require(sid)
    with store.edit(sid) as m:
        was_ready = bool(m.get("plan_ready"))
        if was_ready:                                # a stale click (old tab, a new plan under way) changes nothing
            m["plan_mode"], m["plan_ready"] = False, False
    if not was_ready:                                # approved already (a double click, another tab): queued once
        return {"queued": False, "session": get_session(sid)}
    queued = _enqueue(sid, _item((text or "").strip() or "Plan approved.", [], "web", plan_approved=True))
    return {"queued": queued, "session": get_session(sid)}


def delete_session(sid: str, only_if=None) -> None:
    """Moves the session to the trash (Settings -> Trash restores it). `only_if`: see trash.trash_session."""
    m = _require(sid)
    if m.get("state") == "running":
        stop(sid)
    if m.get("worktree"):
        from .. import worktrees
        worktrees.on_delete(m)
    from .. import trash
    trash.trash_session(sid, only_if)
    _models_seen.pop(sid, None)
    opened.forget(sid)
    bus.invalidate("sessions", "workspace")


ARCHIVE_KEEP_MAX = 3650


def archive_keep_days(cfg: dict | None = None) -> int:
    """Config `archive_keep_days`: archived sessions older than this go to the trash; 0 = never (default 90)."""
    v = (cfg if cfg is not None else config.load_config()).get("archive_keep_days", 90)
    try:
        return max(0, min(ARCHIVE_KEEP_MAX, int(v)))
    except (TypeError, ValueError):
        return 90


def purge_archived(days: int | None = None, now: float | None = None) -> list[str]:
    """Archived sessions untouched for `days` (since archived and since their last turn) -> the trash, where they stay
    restorable for trash.KEEP_DAYS. Favorites, running or queued sessions and separate copies (worktree) stay."""
    days = archive_keep_days() if days is None else days
    if days <= 0:
        return []
    cutoff, gone = (now or time.time()) - days * 86400, []

    def due(m: dict) -> bool:
        if not m.get("archived") or m.get("favorite") or m.get("worktree") or m.get("state") == "running" or m.get("queue"):
            return False
        last = max(_num(m.get("archived_at")), _num(m.get("updated")), _num(m.get("created")))   # nan would slip past
        return bool(last) and last < cutoff
    for sid in store.list_ids():
        if not due(store.read(sid) or {}):
            continue
        try:
            delete_session(sid, due)                        # decided again under the meta lock (unarchived meanwhile)
            gone.append(sid)
        except KeyError:
            pass
        except Exception:                                   # one session never stops the others
            log.exception("moving the archived session %s to the trash failed", sid)
    return gone


def mark_seen(sid: str, seen: bool = True) -> None:
    """Read (opened, or "Mark as read"), or back to unread by hand ("Mark as unread": stays so until read again)."""
    _require(sid)
    with store.edit(sid) as m:
        if seen:
            m["seen_at"] = time.time()
            m.pop("marked_unread", None)
        else:
            m["marked_unread"] = True
    bus.invalidate("sessions", "workspace")


def _idle_with_history(sid: str) -> dict:
    m = public(_require(sid))
    if m["state"] == "running":
        raise SessionError(409, "busy", "A turn is running - wait for it to finish")
    if not m["turns"]:
        raise SessionError(400, "empty_session", "Nothing to summarise yet")
    return m


def compact(sid: str) -> None:
    """Summary turn, then the runner switches to a fresh Claude thread seeded with it."""
    _idle_with_history(sid)
    _enqueue(sid, _item(SUMMARY_PROMPT, [], "system", "compact"))


def handoff(sid: str) -> dict:
    """New session seeded with a summary of this one (which gets archived once it is handed over)."""
    old = _idle_with_history(sid)
    meta = store.read(sid) or {}
    base = re.sub(r"\s*\(cont\.(?: \d+)?\)$", "", old["title"])
    n = sum(1 for s in list_sessions(old["path"]) if s["title"].startswith(base + " (cont."))
    new = store.new_meta(old["path"], f"{base} (cont.{' %d' % (n + 1) if n else ''})",
                         model=old["model"], source=old["source"], notify=old["notify"],
                         env=meta.get("env"), timeout_s=meta.get("timeout_s"),
                         # what limited this session limits its continuation (a pull request read in plan mode...)
                         plan_mode=bool(meta.get("plan_mode")), permission_mode=meta.get("permission_mode") or "",
                         engine=_text(meta.get("engine_choice")))
    if meta.get("budget_usd"):
        new["budget_usd"] = meta["budget_usd"]
    if meta.get("favorite"):                 # the continuation stays in the user's favorites
        new["favorite"] = True
    if meta.get("push") is False:            # and muted on the phones
        new["push"] = False
    if meta.get("effort"):
        new["effort"] = meta["effort"]
    new["handoff_pending"] = time.time()     # messages sent to it wait for the summary seed (runner._handoff)
    store.create(new)
    store.append_log(new["id"], {"type": "mx_note", "level": "info", "at": time.time(),
                                 "text": f"Continuation of '{old['title']}' - waiting for the summary…"})
    _enqueue(sid, _item(SUMMARY_PROMPT, [], "system", "handoff", target=new["id"]))
    return get_session(new["id"]) or public(new)


# ---- events --------------------------------------------------------------------------------
def read_raw(sid: str, offset: int = 0, max_bytes: int = READ_CHUNK) -> tuple[list[str], int]:
    """Complete lines from `offset` (bytes) -> (lines, next_offset). Never splits a line."""
    path = store.log_path(sid)
    try:
        size = path.stat().st_size
    except OSError:
        return [], offset
    if offset >= size or offset < 0:
        return [], min(max(offset, 0), size)
    with open(path, "rb") as f:
        f.seek(offset)
        chunk = f.read(max_bytes)
        cut = chunk.rfind(b"\n")
        if cut < 0:
            if len(chunk) < max_bytes:
                return [], offset             # line still being written
            rest = f.readline()               # one huge line: take it whole
            if not rest.endswith(b"\n"):
                return [], offset
            chunk += rest
            cut = len(chunk) - 1
    # cut on b"\n" only: str.splitlines() also cuts on U+2028 / U+2029 / U+0085, which json.dumps(ensure_ascii=False)
    # leaves raw in a line, and the whole event (a tool call, its result) would vanish from the thread
    lines = [ln.decode("utf-8", "replace").removesuffix("\r") for ln in chunk[:cut].split(b"\n")]
    return lines, offset + cut + 1


def read_events(sid: str, offset: int = 0) -> tuple[list[dict], int]:
    _require(sid)
    lines, nxt = read_raw(sid, offset)
    return normalize.normalize_lines(lines), nxt


def end_offset(sid: str) -> int:
    """Offset just after the last complete line of the log: where the events of the next turn start."""
    try:
        with open(store.log_path(sid), "rb") as f:
            pos = os.fstat(f.fileno()).st_size
            while pos > 0:
                step = min(BACK_CHUNK, pos)
                pos -= step
                f.seek(pos)
                cut = f.read(step).rfind(b"\n")
                if cut >= 0:
                    return pos + cut + 1
    except (OSError, KeyError):
        pass
    return 0


def offset_valid(sid: str, offset: int) -> bool:
    """True when `offset` is a line boundary of the current log (False after a rewrite/shrink)."""
    if offset == 0:
        return True
    try:
        with open(store.log_path(sid), "rb") as f:
            if offset < 0 or offset > os.fstat(f.fileno()).st_size:
                return False
            f.seek(offset - 1)
            return f.read(1) == b"\n"
    except (OSError, KeyError):
        return False


def log_ident(sid: str) -> tuple[int, int] | None:
    """(inode, size) of the raw log: a different inode or a smaller size = the log was rewritten."""
    try:
        st = store.log_path(sid).stat()
    except (OSError, KeyError):
        return None
    return st.st_ino, st.st_size


def meta_ident(sid: str) -> tuple[int, int, int] | None:
    """(inode, mtime_ns, size) of the meta file (atomic writes = a new inode): unchanged = same Session."""
    try:
        st = store.meta_path(sid).stat()
    except (OSError, KeyError):
        return None
    return st.st_ino, st.st_mtime_ns, st.st_size


def _line_end(f: Any, size: int) -> int:
    """Offset just after the last complete line (a line still being written is left out)."""
    pos = size
    while pos > 0:
        n = min(BACK_CHUNK, pos)
        f.seek(pos - n)
        i = f.read(n).rfind(b"\n")
        if i >= 0:
            return pos - n + i + 1
        pos -= n
    return 0


def read_back(sid: str, end: int | None = None, limit: int = 200) -> dict:
    """Read the log BACKWARDS from byte `end` (None = end of the log): whole lines, until at least
    `limit` normalised events (or BACK_SCAN_MAX bytes scanned). Never loads the whole file.
    -> {events, start, next, more_before} (`start` = offset of the first line read, `next` = end),
    or {reset: True} when `end` is not a line boundary of the current log (rewritten / shrunk)."""
    _require(sid)
    limit = max(1, int(limit))
    try:
        f = open(store.log_path(sid), "rb")
    except OSError:
        return {"events": [], "start": 0, "next": 0, "more_before": False}
    with f:
        size = os.fstat(f.fileno()).st_size
        if end is None:
            end = _line_end(f, size)
        elif end > size:
            return {"reset": True}
        elif end > 0:
            f.seek(end - 1)
            if f.read(1) != b"\n":
                return {"reset": True}
        groups: list[list[dict]] = []
        count, pos, start, carry = 0, end, end, b""
        while start > 0 and count < limit and end - pos < BACK_SCAN_MAX:
            n = min(BACK_CHUNK, pos)
            pos -= n
            f.seek(pos)
            buf = f.read(n) + carry                    # covers [pos, start)
            if pos > 0:
                i = buf.find(b"\n")
                if i < 0:                              # inside one long line: keep reading
                    carry = buf
                    continue
                carry, body, base = buf[: i + 1], buf[i + 1:], pos + i + 1
            else:
                carry, body, base = b"", buf, 0
            lines = body.split(b"\n")[:-1]            # body ends with a newline
            offs, o = [], base
            for ln in lines:
                offs.append(o)
                o += len(ln) + 1
            for ln, o in zip(reversed(lines), reversed(offs)):
                start = o
                evs = normalize.normalize_lines([ln.decode("utf-8", "replace")])
                if evs:
                    groups.append(evs)
                    count += sum(e["type"] != "task" for e in evs)   # frequent progress lines: not thread rows
                    if count >= limit:
                        break
        if start == end and pos > 0:                   # one line longer than BACK_SCAN_MAX: skip it, else every
            while pos > 0:                             # ?before= stopped there and nothing before it was ever read
                n = min(BACK_CHUNK, pos)
                pos -= n
                f.seek(pos)
                i = f.read(n).rfind(b"\n")
                if i >= 0:
                    pos += i + 1
                    break
            start = pos
        events = [e for g in reversed(groups) for e in g]
        _add_task_starts(f, start, events)
    return {"events": events, "start": start, "next": end, "more_before": start > 0}


_START_FIELDS = ("kind", "background", "description", "agent_type")
_task_starts: dict[tuple, dict | int] = {}   # (log path, dev, inode, task id) -> fields of its start, or lowest offset scanned in vain
_task_starts_lock = threading.Lock()


def _add_task_starts(f, before: int, events: list[dict]) -> None:
    """A task whose task_started line is before the page (a long agent: its progress lines only) would show
    without its kind (the UI hides tasks of unknown kind): copy kind / background / description / agent_type
    of that line onto the task's first event of the page. Only lines holding `task_started` are parsed."""
    first: dict[str, dict] = {}
    for e in events:
        if e["type"] == "task":
            first.setdefault(e["id"], e)
            if "kind" in e:
                first[e["id"]] = {}                   # its start is in the page
    want = {tid: e for tid, e in first.items() if e}
    # remembered per version of the log (a compaction replaces the file): every page of a long agent whose start is
    # far or gone re-read up to TASK_START_SCAN_MAX bytes
    st = os.fstat(f.fileno())
    log = (str(f.name), st.st_dev, st.st_ino)
    lowest = max(0, before - -(-TASK_START_SCAN_MAX // BACK_CHUNK) * BACK_CHUNK)   # where the scan below stops
    with _task_starts_lock:
        for tid in list(want):
            known = _task_starts.get((*log, tid))
            if isinstance(known, dict):
                tgt = want.pop(tid)
                for k, v in known.items():
                    tgt.setdefault(k, v)
            elif known is not None and known <= lowest:   # no start in the lines after `known`: none here either
                want.pop(tid)
    asked = dict(want)
    pos, carry = before, b""
    while want and pos > 0 and before - pos < TASK_START_SCAN_MAX:
        n = min(BACK_CHUNK, pos)
        pos -= n
        f.seek(pos)
        buf = f.read(n) + carry
        i = buf.find(b"\n") if pos > 0 else -1
        carry, body = buf[: i + 1], buf[i + 1:]
        if pos > 0 and i < 0:
            carry, body = buf, b""
        for ln in reversed(body.split(b"\n")):
            if b"task_started" not in ln:
                continue
            for ev in normalize.normalize_lines([ln.decode("utf-8", "replace")]):
                tgt = want.pop(ev["id"], None) if ev["type"] == "task" and "kind" in ev else None
                if tgt is not None:
                    found = {k: ev[k] for k in _START_FIELDS if k in ev}
                    with _task_starts_lock:
                        _task_starts[(*log, ev["id"])] = found
                    for k, v in found.items():
                        tgt.setdefault(k, v)
    with _task_starts_lock:
        if len(_task_starts) > 4096:
            _task_starts.clear()
        for tid in asked.keys() & want.keys():        # no start among the lines after `pos` (its start is before
            _task_starts[(*log, tid)] = pos              # the page: a later page has no other line to look at)


COMPACT_FREE_MARGIN = 256 * 1024 * 1024               # free space kept beyond the copy of a log


def _log_shrinks(path: Path, size: int) -> bool:
    """Whether compact_log would drop or shorten a line among the first `size` bytes (stops at the first one)."""
    consumed = 0
    with open(path, "rb") as src:
        for raw in src:
            consumed += len(raw)
            line = raw[:-1] if raw.endswith(b"\n") else raw
            if clip.drop_line(line):
                return True
            # bytes against bytes: a long non-ASCII line (é: 1 character, 2 bytes) is not "shorter" once decoded
            if clip.worth_clipping(line) and len(clip.clip_line(line.decode("utf-8", "replace")).encode("utf-8")) < len(line):
                return True
            if consumed >= size:
                break
    return False


def compact_log(sid: str, dry_run: bool = False) -> dict:
    """Rewrite a raw log with clipped tool outputs and slimmed system lines (clip.py), atomically,
    streaming line by line.
    -> {id, status:"compacted"|"unchanged"|"running"|"no_space"|"missing", before, after} (bytes).
    Skips a session whose runner is alive; holds the run lock meanwhile so none starts."""
    meta = store.read(sid)
    path = store.log_path(sid)
    if meta is None or not path.is_file():
        return {"id": sid, "status": "missing", "before": 0, "after": 0}
    before = path.stat().st_size
    if store.runner_alive(sid, meta):
        return {"id": sid, "status": "running", "before": before, "after": before}
    fd = store.hold_run_lock(sid, wait_s=0)
    if fd is None:
        return {"id": sid, "status": "running", "before": before, "after": before}
    tmp = path.with_name(f"{path.name}.compact.tmp")
    marker = store.compacting_path(sid)
    try:
        # The lock is held, so a runner arriving now waits on this marker instead of giving up in silence
        # (runner.run: no marker = another runner owns the session). Touch it first, in `dry_run` too - the
        # lock is taken there as well, and until now the marker only appeared after the whole log was read.
        marker.touch()
        if not dry_run and not _log_shrinks(path, before):   # most logs (clipped when written): no copy at all
            return {"id": sid, "status": "unchanged", "before": before, "after": before}
        if not dry_run and shutil.disk_usage(path.parent).free < before + COMPACT_FREE_MARGIN:
            return {"id": sid, "status": "no_space", "before": before, "after": before}
        after = 0
        consumed = 0                                   # bytes of the log read so far
        marks = _log_marks(meta)                       # offsets kept in the session's meta: where they land after
        moved = {m: m for m in marks}
        out = None if dry_run else open(tmp, "wb")
        try:
            with open(path, "rb") as src:
                for raw in src:
                    for m in marks:                    # (a mark is the start of a line: the size of the log then)
                        if consumed <= m < consumed + len(raw):
                            moved[m] = after
                    consumed += len(raw)
                    end = b"\n" if raw.endswith(b"\n") else b""
                    line = raw[:-1] if end else raw
                    if not clip.drop_line(line):
                        if clip.worth_clipping(line):
                            new = clip.clip_line(line.decode("utf-8", "replace"))
                            new_b = new.encode("utf-8")
                            if len(new_b) < len(line):        # bytes with bytes (a str is shorter in characters)
                                line = new_b
                        after += len(line) + len(end)
                        if out is not None:
                            out.write(line + end)
                    if consumed >= before:
                        break                          # what the server appends meanwhile is copied below
        finally:
            if out is not None:
                out.close()
        if after >= before:
            return {"id": sid, "status": "unchanged", "before": before, "after": before}
        if not dry_run:
            # Appends (store.append_log) take this lock: the tail written since the read is copied as is, then the
            # new file replaces the old one before any other line can go to the old one.
            with open(path, "rb") as src, open(tmp, "ab") as dst:
                fcntl.flock(src, fcntl.LOCK_EX)
                src.seek(consumed)
                tail = src.read()
                dst.write(tail)
                after += len(tail)
                dst.flush()
                os.fsync(dst.fileno())
                os.chmod(tmp, 0o600)
                os.replace(tmp, path)
            shift = after - (consumed + len(tail))       # marks past what was read (the tail): moved as a block
            _move_log_marks(sid, {m: (moved[m] if m < consumed else m + shift) for m in marks})
        return {"id": sid, "status": "compacted", "before": before, "after": after}
    finally:
        tmp.unlink(missing_ok=True)
        marker.unlink(missing_ok=True)
        os.close(fd)


def _log_marks(meta: dict) -> list[int]:
    """The byte offsets of the journal a session's meta keeps (what each engine's thread has seen: the catch-up of an
    engine that takes the session back starts there; catch_up_at: that of an engine switched to that has not answered
    yet)."""
    out = [int(meta.get(k) or 0) for k in ("thread_log_at", "catch_up_at")]
    out += [int((t or {}).get("log_at") or 0) for t in (meta.get("engine_threads") or {}).values()
            if isinstance(t, dict)]
    return sorted({m for m in out if m > 0})


def _move_log_marks(sid: str, moved: dict[int, int]) -> None:
    """After the journal was rewritten shorter: the same marks, at the same lines."""
    if not any(k != v for k, v in moved.items()):
        return
    with store.edit(sid) as m:
        for k in ("thread_log_at", "catch_up_at"):
            if m.get(k) is not None and int(m.get(k) or 0) in moved:
                m[k] = moved[int(m[k])]
        for t in (m.get("engine_threads") or {}).values():
            if isinstance(t, dict) and int(t.get("log_at") or 0) in moved:
                t["log_at"] = moved[int(t["log_at"])]


def has_more(sid: str, offset: int) -> bool:
    return store.log_size(sid) > offset


def _tail_events(sid: str, nbytes: int = 512 * 1024) -> list[dict]:
    size = store.log_size(sid)
    start = max(0, size - nbytes)
    lines, _ = read_raw(sid, start, nbytes + 1)
    if start:
        lines = lines[1:]                     # first line is probably partial
    return normalize.normalize_lines(lines)


def last_assistant_text(sid: str, turn_only: bool = False) -> str:
    """turn_only: from the last turn only ("" if it wrote nothing, never the answer of the turn before)."""
    for ev in reversed(_tail_events(sid)):
        if ev["type"] == "assistant":
            return ev["text"]
        if turn_only and ev["type"] == "user" and not ev.get("injected"):
            return ""
    return ""


def last_user_message(sid: str) -> dict | None:
    """The last user message of the log -> {text, attachments, source, at} (None if there is none). A voice
    message sent directly gets its transcript as text."""
    heard = None
    for ev in reversed(_tail_events(sid)):
        if ev["type"] == "voice_text":
            heard = ev.get("text") or ""
        if ev["type"] == "user":
            if ev.get("voice") and heard:
                return {**ev, "text": "\n\n".join(t for t in (ev.get("text") or "", heard) if t.strip())}
            return ev
    return None


def _ended_turn(evs: list[dict], at: float | None, died: bool) -> tuple[int, int]:
    """[start, end) of the turn that ended in `evs`. `at`: the time of its message (meta last_turn.at), so a message
    queued meanwhile that already runs is never taken for it; `died`: it ended without being recorded (killed,
    server restarted) - the last message's turn."""
    # a message added to the running turn (inject) is part of that turn, not the start of another one
    users = [i for i, ev in enumerate(evs) if ev["type"] == "user" and not ev.get("injected")]
    def ran(i: int) -> bool:                  # the message of the turn at `at`
        return bool(at) and abs((evs[i].get("at") or 0) - at) < 1e-3
    if died:                                  # its message (none if it never started: the last one is recorded)
        if users and ran(users[-1]):
            return len(evs), len(evs)
        start = users[-1] + 1 if users else 0
    elif at:
        start = next((i + 1 for i in reversed(users) if ran(i)), None)
        if start is None:
            if any((evs[i].get("at") or 0) < at for i in users):
                return len(evs), len(evs)     # its message should be in there: nothing of another turn
            # its message is older than the tail read (a turn that wrote more than the window): the tail starts
            # inside it, up to the next message (one queued meanwhile)
            return 0, users[0] if users else len(evs)
    else:                                     # an older runner (no last_turn.at): the turn of the last result
        end = next((i for i in range(len(evs) - 1, -1, -1) if evs[i]["type"] == "result"), len(evs))
        return next((i + 1 for i in reversed(users) if i < end), 0), end
    return start, next((i for i in users if i >= start), len(evs))


TURN_READ = (512 * 1024, 4 * 1024 * 1024)    # tail read for a turn that ended, then once more for a big turn


def _turn_window(sid: str, at: float | None, died: bool) -> tuple[list[dict], int, int]:
    """The tail of the log and the [start, end) of the turn that ended in it: read further back (once, bounded)
    when its message is not in the first read; past that, the part of the turn the tail holds (_ended_turn)."""
    evs: list[dict] = []
    for n in TURN_READ:
        evs = _tail_events(sid, nbytes=n)
        if died or not at or any(ev["type"] == "user" and abs((ev.get("at") or 0) - at) < 1e-3 for ev in evs) \
                or store.log_size(sid) <= n:
            break
    start, end = _ended_turn(evs, at, died)
    return evs, start, end


def ended_turn_text(sid: str, at: float | None = None, died: bool = False) -> str:
    """What the turn that ended wrote ("" if nothing), never a reply of another turn (see _ended_turn)."""
    evs, start, end = _turn_window(sid, at, died)
    return next((ev["text"] for ev in reversed(evs[start:end]) if ev["type"] == "assistant"), "")


STEPS_MAX = 40                                # tools kept per turn in the agent's thread (the run shows them all)


def ended_turn_steps(sid: str, at: float | None = None, died: bool = False) -> dict:
    """The tools the last turn that ended used ({name, summary, error?}, the last STEPS_MAX), with its model and
    duration: what the agent page shows under the turn's answer without reading its whole log."""
    evs, start, end = _turn_window(sid, at, died)
    uses: list[dict] = []
    failed: set[str] = set()
    for ev in evs[start:end]:
        if ev["type"] == "tool_use":
            uses.append(ev)
        elif ev["type"] == "tool_result" and ev.get("is_error"):
            failed.add(ev.get("tool_use_id") or "")
    tools = [{"name": u.get("name") or "", "summary": (u.get("summary") or "")[:160],
              **({"error": True} if u.get("id") in failed else {})} for u in uses]
    res = next((ev for ev in reversed(evs[start:end]) if ev["type"] == "result"), {})
    return {"tools": tools[-STEPS_MAX:], "tools_total": len(tools), "model": res.get("model") or "",
            "duration_ms": int(res.get("duration_ms") or 0)}


def last_result(sid: str) -> dict | None:
    for ev in reversed(_tail_events(sid)):
        if ev["type"] == "result":
            return ev
        if ev["type"] == "user" and not ev.get("injected"):
            return None
    return None


# ---- search --------------------------------------------------------------------------------
def search(q: str, limit: int = 50) -> list[dict]:
    """Sessions whose title or messages match (all words, prefixes, accent-insensitive), best first.
    Served by the full-text index (maxxing/search.py)."""
    from .. import search as engine
    res = engine.search(q, ["session"], limit)["results"]
    return [{"id": r["id"], "title": r["title"], "path": r["path"],
             "snippet": r["snippet"].replace("\x02", "").replace("\x03", ""), "at": r["at"]} for r in res]


# ---- models --------------------------------------------------------------------------------
_models_cache: tuple[float, list[dict]] = (0.0, [])


def _label(mid: str) -> str:
    parts = mid.split("-")[1:]
    if not parts:
        return mid
    fam = parts[0].capitalize()
    nums = [p for p in parts[1:] if p.isdigit() and len(p) < 4]
    return f"{fam} {'.'.join(nums)}".strip()


_models_seen: dict[str, tuple[int, int, set[str]]] = {}    # session -> (log inode, bytes scanned, models seen)


def forget_models_cache() -> None:
    global _models_cache
    _models_cache = (0.0, [])


def models() -> list[dict]:
    """The newest model of each family (claude_models, read from Anthropic once a day) + ids seen in session logs
    (cached 60 s; each pass reads only what was appended)."""
    global _models_cache
    if time.time() - _models_cache[0] < 60:
        return _models_cache[1]
    seen = set(claude_models.latest())
    windows: dict = {}
    for sid in store.list_ids():
        try:
            p = store.log_path(sid)
            st = p.stat()
            ino, done, ids = _models_seen.get(sid, (0, 0, set()))
            if ino != st.st_ino or done > st.st_size:     # rewritten (message hidden, compacted): start over
                done, ids = 0, set()
            if done < st.st_size:
                with open(p, "rb") as f:
                    f.seek(max(done, st.st_size - 300_000))
                    tail = f.read()
                ids = ids | {m.decode() for m in _MODEL_RE.findall(tail)}
                windows.update(engines.legacy().legacy_windows(tail))
                for body in _WINDOWS_RE.findall(tail):
                    windows.update({k.decode(): int(v) for k, v in _WINDOWS_ITEM_RE.findall(body)})
                _models_seen[sid] = (st.st_ino, st.st_size, ids)
            seen |= ids
        except OSError:
            pass
    if windows:
        store.record_windows(windows)     # windows of models seen before this field existed
    fam = {"opus": 0, "sonnet": 1, "haiku": 2, "fable": 3}

    def key(mid: str) -> tuple:
        parts = mid.split("-")
        v = [int(x) for x in parts[2:] if x.isdigit() and len(x) < 4][:3] + [0, 0, 0]
        return (fam.get(parts[1] if len(parts) > 1 else "", 9), [-x for x in v[:3]], mid)
    windows = store.known_windows()
    out = [{"id": m, "label": _label(m), "context_window": windows.get(m)} for m in sorted(seen, key=key)]
    _models_cache = (time.time(), out)
    return out


# ---- workspace hooks -----------------------------------------------------------------------
def _threads_of(meta: dict, sid: str) -> list[tuple[str, str]]:
    """[(engine id, thread id)] of a session: its current thread and the ones other engines keep for it."""
    from .. import engines
    out = [(engines.thread_engine(meta), str(meta.get("csid") or sid))]
    for key, t in (meta.get("engine_threads") or {}).items():
        if isinstance(t, dict) and t.get("csid"):
            out.append((str(key).split("@", 1)[0], str(t["csid"])))
    return out


def _move_transcript(threads: list[tuple[str, str]], old_cwd: Path, new_cwd: Path) -> None:
    """The threads of a session follow its new folder, each by its own engine's driver, so the engine can resume it
    (best effort; the runner falls back to a new thread)."""
    from .. import engines
    for eng, csid in threads:
        if engines.known(eng):
            engines.driver(eng).move_thread(csid, str(old_cwd), str(new_cwd))


def move_session(sid: str, path: str, meta: dict | None = None) -> None:
    """Move one session to another topic (its cwd from the next turn). Refused while a turn runs or
    messages wait: the turn's process lives in the old folder."""
    m = meta or _require(sid)
    try:
        new = workspace.normalize_path(path)
        workspace.topic_dir(new)
    except ValueError as e:
        raise SessionError(400, "bad_path", str(e)) from None
    old = m.get("path") or ""
    if new == old:
        return
    from .. import agents
    if agents.is_agent_path(new):                     # an agent's folder is its own: its runs start there
        raise SessionError(400, "bad_path", "A session moves to a topic, not into an agent's folder")
    if m.get("state") == "running" or _waiting(m):
        raise SessionError(409, "busy", "Wait for the current turn to finish before moving the session")
    from .. import worktrees
    if worktrees.live(m):
        raise SessionError(409, "has_copy", "This session works on a separate copy of its topic: finish or "
                                            "discard the copy before moving it")
    root = workspace.root()
    with store.edit(sid) as mm:
        if mm.get("state") == "running" or _waiting(mm):      # again under the lock: a turn may have just started
            raise SessionError(409, "busy", "Wait for the current turn to finish before moving the session")
        old = mm.get("path") or ""
        mm["path"] = new
        # its own mode (set by a cron or an agent) came from the old topic: the new topic's mode applies, so a
        # session moved into a sandboxed topic never keeps a bypass of its own
        mm.pop("permission_mode", None)
        if agents.is_agent_path(old) and isinstance(mm.get("env"), dict):   # out of an agent: no longer its turns
            mm["env"] = {k: v for k, v in mm["env"].items() if not k.startswith("MAXXING_AGENT")}
        threads = _threads_of(mm, sid)
    _move_transcript(threads, root / old if old else root, root / new if new else root)
    bus.invalidate("sessions", "workspace")


def remap_paths(old: str, new: str, sessions: list[dict]) -> None:
    """After a folder rename: rewrite session paths and move the engine's threads so
    they keep working from the new cwd (best effort; the runner falls back to a new thread)."""
    root = workspace.root()
    for s in sessions:
        sp = s["path"]
        np = new + sp[len(old):]
        try:
            with store.edit(s["id"]) as m:
                m["path"] = np
                threads = _threads_of(m, s["id"])
        except KeyError:
            continue
        _move_transcript(threads, root / sp, root / np)
    bus.invalidate("sessions")


def trash_sessions(ids: list[str], dest: Path) -> None:
    """Move session files (meta + log) of a deleted topic into the trash. Under each session's meta lock:
    an edit already under way finishes before the move, and one waiting for the lock then finds no meta
    (KeyError) instead of writing it back next to the trashed copy - the rule trash.trash_session follows,
    and without which a session deleted during an end of turn resurrected in the list."""
    if not ids:
        return
    dest.mkdir(parents=True, exist_ok=True)
    for sid in ids:
        with store._flock(sid):                     # noqa: SLF001
            moved = True
            for ext in (".json", ".log"):
                try:
                    shutil.move(str(store._path(sid, ext)), str(dest / f"{sid}{ext}"))
                except (FileNotFoundError, KeyError):
                    pass
                except OSError:
                    moved = False                   # disk full...: its history stays where it is
                    log.exception("moving session %s%s to the trash failed: kept", sid, ext)
            if moved:
                store.remove(sid)
    bus.invalidate("sessions")


# ---- turn-end watcher ----------------------------------------------------------------------
_turn_cbs: list[Callable[..., Any]] = []
_watch_task: asyncio.Task | None = None
_known: dict[str, tuple[tuple, int, str, bool]] = {}    # sid -> ((inode, mtime_ns, size), turns, state, unread)


def on_turn_end(cb: Callable[[dict, dict | None], Any]) -> None:
    """Register `cb(session, result)` (sync or async), called on the event loop when a turn of
    any session ends (the turn counter grows, or running -> error). Registering the same callback again
    (a second app start in one process) does nothing."""
    if cb not in _turn_cbs:
        _turn_cbs.append(cb)


# A meta change wakes the watcher at once (wake.py: inotify); it also passes every WATCH_WAKE_RUNNING_S while a session
# runs (dead runner check: an unchanged running session is re-read at most every RUNNING_RECHECK_S) and every
# `interval` otherwise - every WATCH_IDLE_WAKE_S when nothing runs (inotify already wakes it on every change; only a
# hand-off hold expiry is due by time, and it shortens the wait). Without inotify it polls: every WATCH_RUNNING_S while a session runs (its turn end - Telegram
# reply, notification, cron result - is seen within 0.25 s instead of 1 s), every `interval` otherwise.
WATCH_RUNNING_S = 0.25
WATCH_WAKE_RUNNING_S = 2.0
WATCH_IDLE_WAKE_S = 30.0
RUNNING_RECHECK_S = 1.0
FULL_SCAN_S = 30.0          # with inotify a pass reads only the changed and running sessions, and all of them this often
_checked: dict[str, float] = {}


_damaged: dict[str, tuple] = {}        # session -> (inode, mtime_ns, size) of a meta file public() could not read


_recorded: dict[str, int] = {}         # session -> turns of a turn end reported while its runner was still running
_held: dict[str, float] = {}           # continuation with queued messages -> when its hand-off hold expires


def release_handoff(sid: str) -> None:
    """End the hand-off hold of a continuation (the summary never came): its queued messages run."""
    try:
        with store.edit(sid) as m:
            m.pop("handoff_pending", None)
            go = bool(m.get("queue")) and not (m.get("state") == "running" and store.runner_alive(sid, m))
            if go:
                m.update(state="running", spawned_at=time.time(), error=None)
    except KeyError:
        return
    if go:
        _spawn(sid)


def _ended(s: dict, m: dict, died: bool = False) -> dict:
    """The Session given to on_turn_end callbacks, plus `last_turn`: which item the ended turn ran (id, kind,
    source, refs, at) and `turn_died`: it failed without being recorded (last_turn is then the turn before) - not
    part of the API Session."""
    return {**s, "last_turn": m.get("last_turn") if isinstance(m.get("last_turn"), dict) else {}, "turn_died": died}


def _ident(p: Path) -> tuple[int, int, int]:
    """(inode, mtime_ns, size) of a meta file, as meta_ident: two writes in the same tick of the kernel's coarse
    clock keep the same mtime_ns, but an atomic write is a new inode (and mostly a new size)."""
    st = p.stat()
    return st.st_ino, st.st_mtime_ns, st.st_size


def _scan(primed: bool, only: set[str] | None = None) -> tuple[list[tuple[dict, dict | None]], bool, bool]:
    """One pass over the meta files -> (turn ends, sessions changed, workspace changed). `only`: the sessions whose meta
    changed (wake.take_changed) - the pass reads those and the running or held ones instead of every meta file."""
    ends: list[tuple[dict, dict | None]] = []
    since = 0.0 if primed else _last_pass()
    now = time.monotonic()
    changed = ws_changed = False
    d = store.sessions_dir()
    partial = only is not None and primed
    if partial:                               # a deleted meta file is in `only` too (inotify): no folder listing
        ids = list(only | _held.keys() | {k for k, v in _known.items() if v[2] == "running"})
        alive = set(_known) | set(_held) | set(ids)
    else:
        ids = store.list_ids()
        alive = set(ids)
    for sid in ids:
        try:
            mt = _ident(d / f"{sid}.json")
        except FileNotFoundError:
            if partial:
                alive.discard(sid)
            continue
        except OSError:
            continue
        prev = _known.get(sid)
        if prev and prev[0] == mt and (prev[2] != "running" or now - _checked.get(sid, 0) < RUNNING_RECHECK_S):
            continue
        if _damaged.get(sid) == mt:
            continue
        _checked[sid] = now
        m = store.read(sid)
        if m is None:
            continue
        if m.get("handoff_pending") and m.get("queue"):
            _held[sid] = _num(m.get("handoff_pending")) + HANDOFF_HOLD_S
        else:
            _held.pop(sid, None)
        try:
            s = public(m)
        except Exception:                     # one damaged session file never stops the others' turn ends
            log.warning("session %s: unreadable meta", sid, exc_info=True)
            _damaged[sid] = mt                         # logged once: read again only when the file changes
            continue
        # `mt` stays the identity taken BEFORE the read: a write made since (the turn end) is read again next pass
        cur = (mt, s["turns"], s["state"], s["unread"])
        if prev is None:
            if not primed:                    # first pass: baseline - except turns that ended while the server was down
                _known[sid] = cur
                if s["state"] != "running" and _num(m.get("finished_at")) > since:
                    ends.append((_ended(s, m), last_result(sid)))
                continue
            prev = (0, 0, "idle", False)      # new session: its turns all happened since
            ws_changed = True
        elif prev[0] == mt:
            continue
        _known[sid] = cur
        changed = True
        if (prev[2], prev[3]) != (cur[2], cur[3]):
            ws_changed = True
            if "/agents/" in (m.get("path") or ""):   # an agent's turn started / ended: its page refetches, not all
                _agent_turns.add(m["path"])
        # a turn ended, or failed to start (error without a new turn - also when it failed before this watcher
        # ever saw it running: systemd-run refusing within one pass)
        # a failed turn is recorded (turns + 1, still running) and then set to error: one end, not a second "died"
        popped = prev[2] == "running" and _recorded.get(sid) == cur[1]
        if not (cur[2] == "running" and _recorded.get(sid) == cur[1]):
            _recorded.pop(sid, None)
        if cur[1] > prev[1] or (prev[2] != "error" and cur[2] == "error" and cur[1] == prev[1] and not popped):
            ends.append((_ended(s, m, died=cur[1] == prev[1]), last_result(sid)))
            if cur[2] == "running" and cur[1] > prev[1]:
                _recorded[sid] = cur[1]
    for sid in [k for k, until in _held.items() if k not in alive or until <= time.time()]:
        _held.pop(sid, None)
        if sid in alive:
            release_handoff(sid)
            changed = True
    for sid in set(_known) - alive:
        _known.pop(sid, None)
        _checked.pop(sid, None)
        _recorded.pop(sid, None)
        changed = ws_changed = True
    return ends, changed, ws_changed


_firing: set[asyncio.Task] = set()
_agent_turns: set[str] = set()       # agents whose session started or ended a turn since the last bus message (_scan)


async def _fire(session: dict, result: dict | None) -> None:
    for cb in list(_turn_cbs):
        try:
            res = cb(session, result)
            if inspect.isawaitable(res):
                await res
        except Exception:
            log.exception("on_turn_end callback failed")


# The watcher records its last pass (STATE/session-watcher.json): after the first pass, at once after a report (a
# restart does not repeat it), and at most every PASS_STAMP_S after passes that saw a session change - a pass that
# saw nothing has nothing to record (a turn that ends while the server is down is newer than the stamp anyway).
# Read only by the first pass after a start.
PASS_STAMP_S = 5.0


def _stamp_path() -> Path:
    return config.STATE / "session-watcher.json"


def _last_pass() -> float:
    """When the watcher last scanned (persisted): turns that ended after it, while the server was stopped or
    restarting, are reported by the first pass of the next start. Never stamped (first start): nothing."""
    d = config.read_json(_stamp_path(), {})
    at = _num(d.get("at")) if isinstance(d, dict) else 0.0
    return at or time.time()


def _stamp(at: float) -> None:
    """Tiny and rewritten often: a plain atomic rename, no fsync (losing the last stamp in a power cut only means a
    turn end reported twice)."""
    p = _stamp_path()
    tmp = p.with_name(f".{p.name}.{os.getpid()}.tmp")
    try:
        with open(tmp, "w", opener=lambda f, fl: os.open(f, fl, 0o600)) as f:
            json.dump({"at": at}, f, separators=(",", ":"))
        os.replace(tmp, p)
    except OSError:
        tmp.unlink(missing_ok=True)
        log.warning("session watcher: cannot write %s", p, exc_info=True)


async def _watch(interval: float) -> None:
    primed, stamped, dirty, full_at = False, 0.0, True, 0.0
    while True:
        ev = wake.mark(wake.ANY)                         # before the pass: a change made during it wakes the next one
        only = wake.take_changed()                       # after mark: a change made during the pass is in the next set
        try:
            t0 = time.time()
            if t0 - full_at >= FULL_SCAN_S:               # a missed inotify event is caught up within FULL_SCAN_S
                only = None
            ends, changed, ws = await asyncio.to_thread(_scan, primed, only)
            if only is None:
                full_at = t0
            primed = True
            dirty = dirty or changed
            if ends or dirty and t0 - stamped >= PASS_STAMP_S:
                await asyncio.to_thread(_stamp, t0)
                stamped, dirty = t0, False
            if changed:
                agent_topics = [f"agents:{p}" for p in sorted(_agent_turns)]
                _agent_turns.clear()
                bus.invalidate(*(("sessions", "workspace") if ws else ("sessions",)), *agent_topics)
            for s, r in ends:
                t = asyncio.get_running_loop().create_task(_fire(s, r))
                _firing.add(t)                 # keep a reference: an unreferenced task can be collected mid-run
                t.add_done_callback(_firing.discard)
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("session watcher pass failed")
            full_at = 0.0                              # the changes it took are read again by a full pass
        running = any(v[2] == "running" for v in _known.values())
        if ev is not None:
            if running:
                timeout = WATCH_WAKE_RUNNING_S
            else:
                timeout = max(interval, WATCH_IDLE_WAKE_S)
                if _held:
                    timeout = min(timeout, max(interval, min(_held.values()) - time.time() + 0.05))
            await wake.wait(ev, timeout)
        else:
            await asyncio.sleep(min(interval, WATCH_RUNNING_S) if running else interval)


def start_watcher(interval: float = 1.0) -> None:
    global _watch_task
    wake.start()
    if _watch_task is None or _watch_task.done():
        _known.clear()
        _watch_task = asyncio.get_running_loop().create_task(_watch(interval))


async def stop_watcher() -> None:
    global _watch_task
    if _watch_task is not None:
        _watch_task.cancel()
        try:
            await _watch_task
        except (asyncio.CancelledError, Exception):
            pass
        _watch_task = None
    wake.stop()


def wait_turn(sid: str, timeout_s: float) -> dict:
    """Block until the session is no longer running (queue drained) or timeout; returns the Session."""
    deadline = time.time() + max(0.0, float(timeout_s))
    while True:
        s = get_session(sid)
        if s is None:
            raise SessionError(404, "not_found", "Session not found")
        if s["state"] != "running" and s["queue"] == 0:
            return s
        if time.time() >= deadline:
            return s
        time.sleep(0.5)


def uploads_dir(path: str) -> Path:
    """<topic>/attachments/YYYY-MM/ (created). Also the folder of an agent (<agent>/attachments/). Never through a
    symbolic link: an agent that writes its own folder cannot send the owner's uploads elsewhere."""
    try:
        base = workspace.topic_dir(path)
    except ValueError as e:
        raise SessionError(400, "bad_path", str(e)) from None
    return month_dir(base / "attachments")


def month_dir(top: Path) -> Path:
    """<top>/YYYY-MM/ (created), refused when <top> or the month folder is a symbolic link."""
    d = top / time.strftime("%Y-%m")
    for x in (top, d):
        if x.is_symlink():
            raise SessionError(400, "bad_path", f"{x.name} is a symbolic link")
        try:
            x.mkdir(exist_ok=True)
        except OSError as e:
            raise SessionError(400, "bad_path", f"Cannot create {x.name}: {e.strerror or e}") from None
        if not x.is_dir():
            raise SessionError(400, "bad_path", f"{x.name} is not a folder")
    return d

