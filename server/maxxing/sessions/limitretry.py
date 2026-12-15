"""A conversation's turn stopped by Claude's usage limit goes on by itself after the reset.

Off unless the owner switches it on (config `session_limit_retry`, Settings -> Usage, false by default): the server
then sends messages in their sessions by itself, which costs usage. Same plan as a cron job's or an agent's retry
(crons.limit_retry_at: config `limit_retry`, reset + `limit_retry_delay_s`, nothing past CATCH_UP_WINDOW_S, at most crons.MAX_RETRIES times in a row). Only the owner's
conversations: an agent's runs (agents._plan_limit_retry) and a cron job's (crons.retry_plan) have their own, and a
turn Harness queued itself (a summary) is not the owner's. The plan is kept in the session's meta (`limit_retry` =
{at, attempt}): it survives a restart, and a note in the conversation says when the turn starts again. Any message
sent to the session before then cancels it (service._enqueue): the owner took over. When due, the server loop sends
TEXT in the same session (source `limit`, sender system, ref `limit-retry:<attempt>`): the retry counts from that ref.
"""
from __future__ import annotations

import asyncio
import datetime as dt
import logging
import time

from . import store

log = logging.getLogger("maxxing.sessions.limitretry")

REF = "limit-retry:"
TEXT = ("Claude's usage limit stopped your previous turn before it ended. The limit has reset: carry on with the "
        "task above where you stopped.")
SHOWN = "Started again after the usage limit."
SOURCE = "limit"     # not "system": the conversation shows that one as a summary request (a card "Harness" here)
TICK_S = 15.0
_waiting: set[str] = set()              # sessions with a planned retry (seeded from their metas by the first pass)
_seeded = False


def setting() -> bool:
    """config session_limit_retry (Settings -> Usage): off by default."""
    from .. import config
    v = config.load_config().get("session_limit_retry", False)
    if isinstance(v, str):                          # config.json edited by hand: "true", "on", "1" turn it on
        return v.strip().lower() in ("true", "on", "yes", "1")
    return bool(v) if isinstance(v, (bool, int, float)) else False


def on() -> bool:
    """The owner's sessions start again: session_limit_retry and limit_retry (on by default) both on."""
    from .. import crons
    return setting() and crons.limit_retry_on()


def _local(when: float) -> str:
    from .. import crons
    return dt.datetime.fromtimestamp(when, crons.tz()).strftime("%Y-%m-%d %H:%M")


def _note(sid: str, text: str, level: str = "info") -> None:
    try:
        store.append_log(sid, {"type": "mx_note", "level": level, "at": time.time(), "text": text})
    except Exception:  # noqa: BLE001 - the note is a nicety, never the reason a plan fails
        log.exception("session %s: usage limit note", sid)


def _clear(sid: str) -> None:
    try:
        with store.edit(sid) as m:
            m.pop("limit_retry", None)
    except KeyError:
        pass


def _retried(last_turn: dict) -> int:
    """Which retry the ended turn was (0 = the owner's own message)."""
    for r in last_turn.get("refs") or []:
        if isinstance(r, str) and r.startswith(REF):
            try:
                return max(0, int(r[len(REF):]))
            except ValueError:
                return 0
    return 0


def owned(session: dict, meta: dict) -> bool:
    """A conversation of the owner's: not an agent's run, not a cron job's run, not a turn Harness queued itself."""
    from .. import agents
    turn = session.get("last_turn") or {}
    return not (session.get("source") == "agent" or agents.is_agent_path(session.get("path"))
                or meta.get("cron") or turn.get("source") == "cron" or (turn.get("kind") or "user") != "user")


def plan(session: dict, result: dict | None, now: float | None = None) -> float | None:
    """Turn end (service.on_turn_end): a turn stopped by the usage limit -> when it starts again (planned in the
    meta, said in the conversation), else None. Another end clears what an earlier one planned."""
    from .. import crons
    from . import service
    sid = session.get("id") or ""
    meta = store.read(sid)
    if not meta or not owned(session, meta):
        return None
    ok = bool(result.get("ok")) if isinstance(result, dict) and "ok" in result else session.get("state") != "error"
    turn = session.get("last_turn") or {}
    at_ = turn.get("at")
    try:                                # this turn's own text, never the answer of the turn before
        text = "" if ok else service.ended_turn_text(sid, float(at_) if isinstance(at_, (int, float)) else None,
                                                     bool(session.get("turn_died")))
    except Exception:  # noqa: BLE001
        text = ""
    error = str(session.get("error") or "")
    if ok or not on() or crons.classify_failure(text or error, error) != "limit":
        if meta.get("limit_retry"):
            _clear(sid)
        return None
    attempt = _retried(turn) + 1
    now = time.time() if now is None else now
    at = crons.limit_retry_at(text or error, now) if attempt <= crons.MAX_RETRIES else None
    if not at:
        if meta.get("limit_retry"):
            _clear(sid)
        if attempt > crons.MAX_RETRIES:
            _note(sid, f"Claude's usage limit stopped this turn again: after {crons.MAX_RETRIES} tries it does not "
                       "start again by itself.", "warn")
        return None
    try:
        with store.edit(sid) as m:
            # the owner wrote in the meantime (a newer turn, or one queued or running): theirs goes on instead
            if m.get("queue") or m.get("state") == "running" or (m.get("last_turn") or {}).get("at") != at_:
                return None
            m["limit_retry"] = {"at": at, "attempt": attempt}
    except KeyError:
        return None
    _waiting.add(sid)
    _note(sid, f"Claude's usage limit stopped this turn: it starts again by itself at {_local(at)} "
               "(Settings -> Usage). Send a message to cancel it.")
    return at


def cancel(meta: dict, item: dict) -> bool:
    """Inside service._enqueue's meta edit: a message other than the retry itself cancels the planned retry.
    -> False: `item` is the retry and the owner wrote since due() took it (its plan is gone): it is not queued."""
    if not any(isinstance(r, str) and r.startswith(REF) for r in item.get("refs") or []):
        meta.pop("limit_retry", None)
        return True
    e = meta.pop("limit_retry", None)
    return isinstance(e, dict) and bool(e.get("sending"))


def _seed() -> None:
    for sid in store.list_ids():
        m = store.read_cached(sid)
        if m and isinstance(m.get("limit_retry"), dict):
            _waiting.add(sid)


def _at(e: dict) -> float:
    try:
        return float(e.get("at") or 0)
    except (TypeError, ValueError):
        return 0.0                              # a damaged entry: dropped by due(), not raised on every pass


def due(now: float | None = None) -> int:
    """Server loop: start the turns whose usage limit has reset. Returns the turns started."""
    global _seeded
    from .. import budget, crons
    from . import service
    if not _seeded:
        _seeded = True
        _seed()
    n = 0
    for sid in list(_waiting):
        try:
            now_ = time.time() if now is None else now
            e = (store.read_cached(sid) or {}).get("limit_retry")    # a plain read while it waits: no meta write
            if isinstance(e, dict) and _at(e) > now_:
                continue
            with store.edit(sid) as m:
                e = m.get("limit_retry")
                if not isinstance(e, dict):
                    _waiting.discard(sid)
                    continue
                at = _at(e)
                if at > now_:
                    continue
                busy = m.get("state") == "running" or bool(m.get("queue"))
                why = None
                # sending: taken by an earlier pass whose send failed: never sent twice (paid)
                if not at or now_ - at > crons.CATCH_UP_WINDOW_S or m.get("archived") or busy or e.get("sending"):
                    why = "gone"
                elif not on():
                    why = "Automatic restart of sessions after the usage limit is off (Settings -> Usage): this turn " \
                          "does not start again by itself."
                elif stop := budget.hard_block():
                    why = f"The daily budget is reached: this turn does not start again by itself. {stop}"
                if why:
                    m.pop("limit_retry", None)
                else:                           # kept until queued: a message of the owner meanwhile still cancels it
                    m["limit_retry"] = {**e, "sending": True}
            _waiting.discard(sid)
            if why:
                if why != "gone":
                    _note(sid, why, "warn")
                continue
            service.send_message(sid, TEXT, source=SOURCE, ref=f"{REF}{int(e.get('attempt') or 1)}",
                                 sender={"kind": "system", "title": "Usage limit"}, shown=SHOWN)
            n += 1
        except KeyError:                        # the session was deleted
            _waiting.discard(sid)
        except Exception:  # noqa: BLE001
            _waiting.discard(sid)
            log.exception("session %s: usage limit retry", sid)
    return n


async def on_turn_end(session: dict, result: dict | None) -> None:
    await asyncio.to_thread(plan, session, result)


_task: asyncio.Task | None = None


async def _loop() -> None:
    while True:
        await asyncio.sleep(TICK_S)
        try:
            await asyncio.to_thread(due)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001
            log.exception("usage limit retries")


def start() -> None:
    global _task
    from . import service
    service.on_turn_end(on_turn_end)
    if _task is None or _task.done():
        _task = asyncio.get_running_loop().create_task(_loop())


async def stop() -> None:
    global _task
    if _task is not None:
        _task.cancel()
        try:
            await _task
        except (asyncio.CancelledError, Exception):  # noqa: BLE001
            pass
        _task = None
