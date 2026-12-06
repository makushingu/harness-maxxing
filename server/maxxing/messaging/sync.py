"""Session places kept in sync with the web UI: the messaging apps' version of Telegram's threads
(telegram/gateway.py `sync_threads`), shared by every app whose adapter has caps.threads.

Modes (Settings -> Messaging, `messaging.<id>.mode`):
- "simple": one conversation, a reply continues a session. Nothing is created; going back to it closes the places the
  sync opened.
- "threads": one place per open session - human sessions (no job), not archived, active in the last THREAD_DAYS days or
  running, the most recent caps.max_threads - created for the sessions of the web UI too, renamed with the session,
  closed when it is archived or deleted (`/close` in a place archives its session), opened again when the user deletes
  it on the platform while the session is open. A place is a channel / room / group of its own (caps.rooms: Discord
  channels in a private "Harness Maxxing" category, Slack private channels, Matrix rooms, Signal groups) or a thread of
  the home conversation (Teams posts in a team channel, Slack / Matrix / Discord "threads" options). Reports get places of their own, opened on first use: crons, alerts (alerts + server
  problems), notifications (the feed, agents). A message written outside its session's place (the home conversation)
  is copied into the place, where the answer comes.
- "mirror": "threads" + every turn made elsewhere (the web UI, Telegram, another app) is copied into the session's
  place: the user message, then the answer - silently unless the session has Notify on. Apps without places copy into
  their home conversation (a reply to the copy continues the session).
The bell (a session's Notify on): a turn made elsewhere posts "✅ title - preview" in the session's place, else in the
home conversation.

Runs a few seconds after any session change (bus topics "sessions", "workspace"), every RECONCILE_EVERY seconds, when
an app starts, is linked or changes mode (RETRY_SLOW after a pass cut short by a rate limit or the network). One pass
per app at a time: a lock per app, also taken by `ensure_place` / `ensure_special` (which never send with `regone`
inside it: say -> place_gone -> ensure_place would wait on itself). The apps due together read the sessions once.
Places the sync opened are marked `own`: going back to simple mode closes only those (a thread the user made, a
session of its own in simple mode, stays). A place the platform would not open is not asked again by the passes for
RETRY_OPEN seconds (threads of the home conversation post an intro first: one per pass otherwise), a missing
permission stops the pass, and the "deleted" news of a place the sync closed itself is ignored (no reopen / close
loop with platforms that report the bot's own deletions).
Differences with Telegram, on purpose: renames are spaced RENAME_EVERY (platform limits) instead of one quick rename
of a new thread; a new session written from the home conversation goes to the default topic (no "where?").
"""
from __future__ import annotations

import asyncio
import contextlib
import logging
import time
import unicodedata
from typing import TYPE_CHECKING, Any

from .. import bus, config
from . import CHANNELS, store
from .base import Channel, ChannelError
from .texts import w

if TYPE_CHECKING:
    from .core import Core

log = logging.getLogger("maxxing.messaging")

PLACES_MODES = ("threads", "mirror")
MODES = ("simple", *PLACES_MODES)
THREAD_DAYS = 30               # like Telegram's default thread_days
SYNC_DEBOUNCE = 3.0            # session changes come in bursts
RECONCILE_EVERY = 600.0        # a full pass (sessions leaving the THREAD_DAYS window, places deleted unseen)
TITLE_WAIT = 60.0              # a new session's place waits (at most) this long for its short title
RENAME_EVERY = 300.0           # between two renames of one place (Discord: 2 channel renames per 10 min)
CREATE_PAUSE = 1.0             # between creations after the first few (first link, a change of mode)
QUOTE_MAX = 1500
PREVIEW = 300
SPECIALS = ("crons", "alerts", "notifications", "jarvis")
JARVIS_PREVIEW = 2500          # Jarvis's answers come whole (as on Telegram)
REPORT_PLACE = {"crons": "crons", "alerts": "alerts", "system": "alerts", "agents": "notifications"}
SLOW = ("rate_limited", "network")      # ChannelError codes: stop this pass, the next one goes on
STOP = (*SLOW, "forbidden")            # ... and a missing permission: the other sessions would be refused the same
RETRY_OPEN = RECONCILE_EVERY           # a place the platform would not open: not asked again by the passes before
#                                        this (on demand - a message, a copy - it is): no intro posted every pass
RETRY_SLOW = 30.0                      # a pass cut short by the platform (rate limit, network) goes on this soon
CLOSED_KEEP = 120.0                    # a place closed by the sync: its "deleted" news is no news this long


def _service():
    from ..sessions import service
    return service


def _lang() -> str:
    return config._setting("language") or "en"           # noqa: SLF001 - no config copy per message


def places_on(ch: Channel, st: dict | None = None) -> bool:
    """The app keeps one place per session (modes threads / mirror, an adapter with places, linked)."""
    st = store.settings(ch.id) if st is None else st
    return bool(ch.caps.threads and st["enabled"] and st["home"] and st["owners"] and st["mode"] in PLACES_MODES)


def is_human(s: dict) -> bool:
    """Sessions that get a place: not started by a scheduled job (telegram.gateway.is_human)."""
    return s.get("source") != "cron" and not s.get("cron")


def is_jarvis(s: dict) -> bool:
    """A conversation of Jarvis: they all share one place ("🤖 Jarvis"), none of their own."""
    from .. import jarvis
    return (s.get("path") or "").strip("/") == jarvis.PATH


def jarvis_rings(session: dict, cid: str) -> bool:
    """jarvis.rings for app `cid`: Jarvis's own setting (Settings -> Jarvis, the one of Telegram) - `important` = the
    morning brief, an answer that asks something, a failed turn; `all` = every answer; never a turn sent from this app,
    a summary, or the night pass."""
    from .. import jarvis
    if session.get("cron") or not jarvis.feature_on():
        return False
    mode = jarvis.settings()["telegram"]
    last = session.get("last_turn") if isinstance(session.get("last_turn"), dict) else {}
    if mode == "off" or (last.get("source") or "web") == cid or (last.get("kind") or "user") != "user":
        return False
    if mode == "all" or session.get("state") == "error":
        return True
    return last.get("source") == "cron" or jarvis._asks(jarvis.last_answer(session))   # noqa: SLF001


def open_sessions(limit: int, every: list[dict] | None = None) -> list[dict]:
    """Sessions that get a place: human, not archived, active in the last THREAD_DAYS days (or running), the most
    recent first, at most `limit`. `every`: the list of sessions already read (one read for the apps of a batch)."""
    cutoff = time.time() - THREAD_DAYS * 86400
    every = (_service().list_sessions(None, False) or []) if every is None else every
    out = [s for s in every if is_human(s) and not s.get("archived") and not is_jarvis(s)
           and ((s.get("updated") or 0) >= cutoff or s.get("state") == "running")]
    out.sort(key=lambda s: s.get("updated") or 0, reverse=True)
    return out[:max(1, limit)]


def label(s: dict) -> str:
    """A place's name: "[<emoji> ]<project>/<topic> · <title>", as Telegram names its threads."""
    from ..telegram.gateway import session_label
    return session_label(s)


def group_label(path: str) -> str:
    """The group of a session's place (apps with Channel.groups): its project, with the project's emoji
    ("🛒 acme"); "" outside a project (the place stays with the report places)."""
    from ..telegram.gateway import _TOPIC_RE, _emoji
    m = _TOPIC_RE.match((path or "").strip("/"))
    if not m:
        return ""
    e = _emoji(m.group(1))
    return ((f"{e} " if e else "") + m.group(1))[:100]


def topic_label(path: str) -> str:
    from .core import topic_label as tl
    return tl(path)


def _name_text(name: str) -> str:
    """A name without its emoji (the project's icon): changing only the icon renames nothing."""
    return " ".join("".join(c for c in name if unicodedata.category(c) not in {"So", "Sk", "Cn", "Cf", "Mn", "Me"})
                    .split())


def _title_wait(s: dict) -> float:
    """Seconds before opening the place of a new session whose short title is not known yet (0 = now): the place is
    named once."""
    try:
        left = TITLE_WAIT - (time.time() - float(s.get("created") or 0))
    except (TypeError, ValueError):
        return 0
    if left <= 0:
        return 0
    try:
        from ..sessions import titles
        return left if titles.pending(s["id"]) else 0
    except Exception:  # noqa: BLE001 - never blocks a place
        return 0


def web_url(sid: str) -> str:
    from .core import public_url
    return public_url(f"/sessions/{sid}") if sid else ""


def rings(session: dict, cid: str) -> bool:
    """The bell of `cid` for a finished turn: Notify on, a human session, a real message (no summary) that did not come
    from this app (answered there) nor from a job."""
    last = session.get("last_turn") if isinstance(session.get("last_turn"), dict) else {}
    return bool(session.get("notify")) and is_human(session) and (last.get("kind") or "user") == "user" \
        and (last.get("source") or "web") not in (cid, "cron", "system")


def _source_icon(source: str) -> str:
    if source in ("", "web", None):
        return "🖥"
    if source == "telegram":
        return "✈️ Telegram ·"
    if source in CHANNELS:
        return f"💬 {CHANNELS[source][0]} ·"
    return "🖥"


class Sync:
    def __init__(self, core: Core) -> None:
        self.core = core
        self._locks: dict[str, asyncio.Lock] = {}
        self._due: dict[str, float] = {}               # app -> monotonic time its next pass is due
        self._wake: asyncio.Event | None = None
        self.errors: dict[str, str] = {}               # app -> why its places cannot be made (shown in Settings)
        self._refused: dict[tuple[str, str], float] = {}   # (app, sid) -> monotonic time its place was refused
        self._closed: dict[tuple[str, str], float] = {}    # (app, place) -> monotonic time the sync closed it
        self._batch: list[dict] | None = None          # the sessions read once for the apps of one batch (run)

    def _lock(self, cid: str) -> asyncio.Lock:
        lock = self._locks.get(cid)
        if lock is None:
            lock = self._locks[cid] = asyncio.Lock()
        return lock

    # ---- scheduling --------------------------------------------------------------------------
    def schedule(self, cid: str | None = None, delay: float = SYNC_DEBOUNCE) -> None:
        """A pass of `cid` (every running app: None) in `delay` seconds at most. Callable from any thread."""
        loop = self.core.loop
        if loop is None or loop.is_closed():
            return
        def do() -> None:
            at = time.monotonic() + max(0.0, delay)
            for c in [cid] if cid else list(self.core.channels):
                self._due[c] = min(self._due.get(c, at), at)
            if self._wake is not None:
                self._wake.set()
        try:
            here = asyncio.get_running_loop() is loop
        except RuntimeError:
            here = False
        if here:
            do()
        else:
            loop.call_soon_threadsafe(do)

    async def run(self) -> None:
        """The core's background task: passes when due, after session changes, and every RECONCILE_EVERY."""
        self._wake = asyncio.Event()
        q = bus.subscribe()
        listen = asyncio.ensure_future(q.get())
        last_full = time.monotonic()
        try:
            while True:
                now = time.monotonic()
                if now - last_full >= RECONCILE_EVERY:
                    last_full = now
                    for cid in list(self.core.channels):
                        self._due.setdefault(cid, now)
                self._batch = None                     # the apps due together read the sessions once
                for cid in [c for c, at in self._due.items() if at <= now]:
                    self._due.pop(cid, None)
                    try:
                        await self.sync_app(cid, batch=True)
                    except asyncio.CancelledError:
                        raise
                    except Exception:  # noqa: BLE001 - disk full, an odd answer...: the next pass
                        log.warning("messaging %s: places not synced", cid, exc_info=True)
                self._batch = None
                wait = min([at - time.monotonic() for at in self._due.values()] + [30.0])
                self._wake.clear()
                waker = asyncio.ensure_future(self._wake.wait())
                done, _ = await asyncio.wait({listen, waker}, timeout=max(0.05, wait),
                                             return_when=asyncio.FIRST_COMPLETED)
                waker.cancel()
                if listen in done:
                    topics = listen.result()
                    listen = asyncio.ensure_future(q.get())
                    if "sessions" in topics or "workspace" in topics:
                        self.schedule(None, SYNC_DEBOUNCE)
        finally:
            listen.cancel()
            bus.unsubscribe(q)

    # ---- one pass ----------------------------------------------------------------------------
    async def sync_app(self, cid: str, batch: bool = False) -> dict:
        ch = self.core.channels.get(cid)
        if ch is None:
            return {}
        async with self._lock(cid):
            return await self._sync(ch, batch)

    async def _sessions(self) -> list[dict]:
        """Every session not archived, read once for the apps of a batch of `run`."""
        if self._batch is None:
            self._batch = await asyncio.to_thread(lambda: _service().list_sessions(None, False) or [])
        return self._batch

    async def _sync(self, ch: Channel, batch: bool = False) -> dict:
        res: dict[str, Any] = {"created": 0, "renamed": 0, "closed": 0, "moved": 0, "error": ""}
        cid = ch.id
        st = await asyncio.to_thread(store.settings, cid)
        state = await asyncio.to_thread(store.load, cid)
        mapped = store.threads(cid, state)
        if not places_on(ch, st):
            if st["mode"] == "simple" or not ch.caps.threads:   # back to one conversation (or an option without
                # places, Signal "none"): the places the sync opened go (a thread the user made, a session of its
                # own in simple mode, stays)
                for sid, t in mapped.items():
                    if t.get("own") and await self._close(ch, t):
                        await asyncio.to_thread(store.drop_thread, cid, sid)
                        res["closed"] += 1
                for kind in SPECIALS:
                    sp = store.special(cid, kind, state)
                    if sp and await self._close(ch, sp):
                        await asyncio.to_thread(store.drop_special, cid, kind)
            self.errors.pop(cid, None)
            return res
        try:
            space = await ch.space(st["home"])
        except ChannelError as e:
            self.errors[cid] = res["error"] = str(e)
            return res
        self.errors.pop(cid, None)
        svc = _service()
        wanted = open_sessions(ch.caps.max_threads, await self._sessions()) if batch else \
            await asyncio.to_thread(open_sessions, ch.caps.max_threads)
        want = {s["id"]: s for s in wanted}
        for sid, t in list(mapped.items()):
            if sid in want and (t.get("kind") or "") == (ch.place_kind or "") and \
                    (t.get("chat") == space or not ch.caps.rooms):
                continue
            if sid in want:                            # another kind of place was chosen (or another space): reopened
                if not t.get("own") or await self._close(ch, t):   # (a thread the user made is left as it is)
                    await asyncio.to_thread(store.drop_thread, cid, sid)
                    mapped.pop(sid, None)
                continue
            s = await asyncio.to_thread(svc.get_session, sid)
            if s is None and await asyncio.to_thread(svc.session_exists, sid):
                continue                               # its file could not be read just now: not gone
            if s is not None and s.get("archived"):
                await self.core.say(ch, t["chat"], w("closed", _lang()), thread=t["thread"], silent=True, regone=False)
            if await self._close(ch, t):
                await asyncio.to_thread(store.drop_thread, cid, sid)
                res["closed"] += 1
        for kind in SPECIALS:                          # report places of another kind / space: reopened on next use
            sp = store.special(cid, kind, state)
            if sp and ((sp.get("kind") or "") != (ch.place_kind or "") or (ch.caps.rooms and sp.get("chat") != space)):
                if await self._close(ch, sp):
                    await asyncio.to_thread(store.drop_special, cid, kind)
        later = float("inf")
        for s in reversed(wanted):                     # oldest first: the newest place is created last
            sid, name = s["id"], label(s)
            t = mapped.get(sid)
            if t is None:
                wait = _title_wait(s)
                if wait > 0:
                    later = min(later, wait)
                    continue
                refused = self._refused.get((cid, sid))
                if refused is not None and time.monotonic() - refused < RETRY_OPEN:
                    continue
                if await asyncio.to_thread(store.thread_of, cid, sid):
                    continue                           # given a place meanwhile (a channel the user made, ensure_place)
                try:
                    if await self._open(ch, space, s, name):
                        res["created"] += 1
                    else:
                        self._refused[(cid, sid)] = time.monotonic()
                except ChannelError as e:
                    res["error"] = str(e)
                    if e.code in STOP:
                        if e.code in SLOW:
                            self.schedule(cid, RETRY_SLOW)
                        break
                    self._refused[(cid, sid)] = time.monotonic()
                    continue
                if res["created"] > 3:
                    await asyncio.sleep(CREATE_PAUSE)
                continue
            stale = False                              # its name must change though the title did not
            if ch.groups and t.get("own"):           # its project's group (a place of an older version, a renamed
                try:                                   # project: moved, never made again) - then named without it
                    if await ch.regroup(t["chat"], t["thread"], group_label(s.get("path") or "")):
                        res["moved"] += 1
                        stale = True
                    stale = stale or not ch.named(t["thread"], name)
                except ChannelError as e:
                    if e.code in SLOW:
                        self.schedule(cid, RETRY_SLOW)
                        res["error"] = str(e)
                        break
                    log.info("messaging %s: place not moved to its project: %s", cid, e)
            old = t.get("title") or ""
            if not stale and (old == name or (old and _name_text(old) == _name_text(name))):
                continue
            wait = RENAME_EVERY - (time.time() - float(t.get("renamed") or 0))
            if wait > 0:
                later = min(later, wait)
                continue
            try:
                await ch.rename_thread(t["chat"], t["thread"], name)
                res["renamed"] += 1
            except ChannelError as e:
                if e.code in ("thread_gone", "not_found"):       # deleted by hand: a new one for the open session
                    await asyncio.to_thread(store.drop_thread, cid, sid)
                    with contextlib.suppress(ChannelError):
                        if await self._open(ch, space, s, name):
                            res["created"] += 1
                    continue
                if e.code in SLOW:
                    self.schedule(cid, RETRY_SLOW)
                    break
                log.info("messaging %s: place not renamed: %s", cid, e)   # not retried until the name changes again
            await asyncio.to_thread(store.set_thread, cid, sid, t["chat"], t["thread"], name, time.time())
        if ch.groups and not res["error"]:            # the groups left empty go (an archived session's project)
            try:
                await ch.tidy_groups(space, {group_label(s.get("path") or "") for s in wanted})
            except ChannelError as e:
                log.info("messaging %s: groups not tidied: %s", cid, e)
        if later != float("inf"):
            self.schedule(cid, later + 0.5)
        if res["error"]:
            self.errors[cid] = res["error"]
        return res

    async def _close(self, ch: Channel, t: dict) -> bool:
        """Close a place; False when it must be tried again later (the platform did not answer)."""
        now = time.monotonic()
        self._closed = {k: at for k, at in self._closed.items() if now - at < CLOSED_KEEP}
        self._closed[(ch.id, str(t["thread"]))] = now  # its deletion event, if the platform sends one, is ours
        try:
            await ch.close_thread(str(t["chat"]), str(t["thread"]))
        except ChannelError as e:
            if e.code in SLOW:
                self.schedule(ch.id, RETRY_SLOW)
                return False
            log.info("messaging %s: place not closed: %s", ch.id, e)   # a refusal is not retried forever
        except Exception:  # noqa: BLE001
            log.warning("messaging %s: place not closed", ch.id, exc_info=True)
            self.schedule(ch.id, RETRY_SLOW)
            return False
        return True

    async def _open(self, ch: Channel, space: str, s: dict, name: str) -> tuple[str, str] | None:
        """Open the place of session `s` with its first message (title, topic, link to the web UI)."""
        sid, lang = s["id"], _lang()
        intro = w("intro", lang, title=s.get("title") or "…", where=topic_label(s.get("path") or ""))
        url = web_url(sid)
        if url:
            intro += f"\n[{w('web', lang)}]({url})"
        first = None
        if not ch.caps.rooms:                          # a thread hangs from a message of the home conversation
            sent = await self.core.say(ch, space, intro, silent=True, bind=sid, regone=False)
            if not sent:
                return None
            first = sent[0]
        group = {"group": group_label(s.get("path") or "")} if ch.groups else {}
        thread = await ch.new_thread(space, name, first, about=f"{topic_label(s.get('path') or '')}"
                                                              + (f" · {url}" if url else ""), **group)
        if not thread:
            return None
        self._refused.pop((ch.id, sid), None)
        await asyncio.to_thread(store.set_thread, ch.id, sid, space, thread, name, None, ch.place_kind or "", True)
        if ch.caps.rooms:
            await self.core.say(ch, space, intro, thread=thread, silent=True, bind=sid, regone=False)
        return space, thread

    # ---- on demand ---------------------------------------------------------------------------
    async def ensure_place(self, cid: str, sid: str) -> tuple[str, str] | None:
        """The (chat, thread) of session `sid` in app `cid`, opened now when it has none (places on); None: the app
        has no places, the session is not one that gets a place, or the platform refused."""
        ch = self.core.channels.get(cid)
        if ch is None or not places_on(ch):
            return None
        t = await asyncio.to_thread(store.thread_of, cid, sid)
        if t:
            return t["chat"], t["thread"]
        s0 = await asyncio.to_thread(_service().get_session, sid)
        if s0 and is_jarvis(s0):                       # every conversation of Jarvis: its one place
            return await self.ensure_special(cid, "jarvis")
        async with self._lock(cid):
            t = await asyncio.to_thread(store.thread_of, cid, sid)
            if t:
                return t["chat"], t["thread"]
            s = await asyncio.to_thread(_service().get_session, sid)
            if not s or s.get("archived") or not is_human(s):
                return None
            try:
                space = await ch.space(store.settings(cid)["home"])
                return await self._open(ch, space, s, label(s))
            except ChannelError as e:
                self.errors[cid] = str(e)
                log.info("messaging %s: no place for %s: %s", cid, sid, e)
                return None

    async def ensure_special(self, cid: str, kind: str) -> tuple[str, str] | None:
        """The place of a kind of report (crons | alerts | notifications), opened on first use."""
        ch = self.core.channels.get(cid)
        if ch is None or not places_on(ch) or kind not in SPECIALS:
            return None
        sp = await asyncio.to_thread(store.special, cid, kind)
        if sp:
            return sp["chat"], sp["thread"]
        async with self._lock(cid):
            sp = await asyncio.to_thread(store.special, cid, kind)
            if sp:
                return sp["chat"], sp["thread"]
            name = w(f"sp_{kind}", _lang())
            try:
                space = await ch.space(store.settings(cid)["home"])
                first = None
                if not ch.caps.rooms:
                    sent = await self.core.say(ch, space, f"**{name}**", silent=True, regone=False)
                    if not sent:
                        return None
                    first = sent[0]
                thread = await ch.new_thread(space, name, first, about="Harness Maxxing",
                                             **({"group": ""} if ch.groups else {}))
            except ChannelError as e:
                log.info("messaging %s: no %s place: %s", cid, kind, e)
                return None
            if not thread:
                return None
            await asyncio.to_thread(store.set_special, cid, kind, space, thread, ch.place_kind or "")
            return space, thread

    async def place_gone(self, cid: str, thread: str) -> tuple[str, str] | None:
        """The platform says a place was deleted (an event, or a send refused "thread_gone"): forgotten, and a new
        one opened when it belonged to an open session or a kind of report. Returns the new place."""
        got = await asyncio.to_thread(store.place_of, cid, thread)
        if got is None:
            return None
        kind, key = got
        at = self._closed.get((cid, str(thread)))
        if at is not None and time.monotonic() - at < CLOSED_KEEP:
            # closed by the sync itself (out of the session window, another kind of place...): an adapter that
            # reports its own deletions must not get it opened again - and closed again by the next pass, forever
            return None
        if kind == "session":
            await asyncio.to_thread(store.drop_thread, cid, key)
            return await self.ensure_place(cid, key)
        await asyncio.to_thread(store.drop_special, cid, key)
        return await self.ensure_special(cid, key)

    async def report_place(self, ch: Channel, kind: str, home: str) -> tuple[str, str | None]:
        """Where a report of `kind` goes: its own place (places on), else the home conversation."""
        place = REPORT_PLACE.get(kind, kind)
        if places_on(ch):
            got = await self.ensure_special(ch.id, place)
            if got:
                return got
        return home, None

    # ---- turns made elsewhere ----------------------------------------------------------------
    async def after_turn(self, session: dict, result: dict | None, answered: str | None) -> None:
        """A turn of `session` ended: the copies (mode mirror) and the bell, in every app but the one that answered
        it (`answered`)."""
        sid = session.get("id", "")
        last = session.get("last_turn") if isinstance(session.get("last_turn"), dict) else {}
        if not sid or (last.get("kind") or "user") in ("compact", "handoff", "seed"):
            return
        if not is_human(session) or session.get("archived"):
            return
        source = last.get("source") or "web"
        jarvis_turn = is_jarvis(session)
        for cid, ch in list(self.core.channels.items()):
            if cid == answered or source == cid:
                continue
            if jarvis_turn:                            # its own rule and place, never the session bell
                try:
                    if jarvis_rings(session, cid):
                        await self._jarvis(ch, session)
                except Exception:  # noqa: BLE001
                    log.warning("messaging %s: Jarvis not posted", cid, exc_info=True)
                continue
            st = await asyncio.to_thread(store.settings, cid)
            if not (st["enabled"] and st["home"] and st["owners"]):
                continue
            try:
                if st["mode"] == "mirror" and source not in ("cron", "system"):
                    await self._mirror(ch, st, session, result, source)
                elif rings(session, cid):
                    await self._bell(ch, st, session)
            except Exception:  # noqa: BLE001 - one app never stops the others
                log.warning("messaging %s: turn not copied", cid, exc_info=True)

    async def _mirror(self, ch: Channel, st: dict, session: dict, result: dict | None, source: str) -> None:
        sid, lang = session["id"], _lang()
        place = await self.ensure_place(ch.id, sid) if places_on(ch, st) else None
        chat, thread = place or (st["home"], None)
        head = "" if place else f"**{session.get('title') or '…'}**\n"
        user = None
        with contextlib.suppress(Exception):
            user = await asyncio.to_thread(_service().last_user_message, sid)
        if user and (user.get("source") or "web") not in (ch.id, "cron") and (user.get("text") or "").strip():
            text = user["text"].strip()
            text = text[:QUOTE_MAX] + ("…" if len(text) > QUOTE_MAX else "")
            await self.core.say(ch, chat, head + w("mirrored", lang, icon=_source_icon(user.get("source") or source),
                                                   text=text), thread=thread, silent=True, bind=sid)
            head = ""
        await self.core.send_answer(ch, chat, thread, session, result, silent=not session.get("notify"), head=head)

    async def _jarvis(self, ch: Channel, session: dict) -> None:
        """Jarvis's answer, whole, into its place (else the home conversation), a reply to it goes on with Jarvis."""
        from .. import jarvis
        from ..telegram import format as tfmt
        st = await asyncio.to_thread(store.settings, ch.id)
        place = await self.ensure_special(ch.id, "jarvis") if places_on(ch, st) else None
        chat, thread = place or (st["home"], None)
        if session.get("state") == "error":
            md = w("bell_error", _lang(), title="Jarvis", error=str(session.get("error") or "error")[:PREVIEW])
        else:
            text = await asyncio.to_thread(jarvis.last_answer, session)
            md = ("" if place else "**Jarvis**\n") + tfmt.head(text, JARVIS_PREVIEW)
        from .core import public_url
        url = public_url("/jarvis")
        if url:
            md += f"\n[{w('web', _lang())}]({url})"
        await self.core.say(ch, chat, md, thread=thread, bind=session["id"])

    async def _bell(self, ch: Channel, st: dict, session: dict) -> None:
        sid, lang = session["id"], _lang()
        t = await asyncio.to_thread(store.thread_of, ch.id, sid) if places_on(ch, st) else None
        chat, thread = (t["chat"], t["thread"]) if t else (st["home"], None)
        title = session.get("title") or "Session"
        if session.get("state") == "error":
            md = w("bell_error", lang, title=title, error=str(session.get("error") or "error")[:PREVIEW])
        else:
            from ..telegram import format as tfmt
            preview = tfmt.preview(session.get("last_text") or "", PREVIEW)
            md = w("bell", lang, title=title, preview=f" - {preview}" if preview else "")
        url = web_url(sid)
        if url:
            md += f"\n[{w('web', lang)}]({url})"
        await self.core.say(ch, chat, md, thread=thread, bind=sid)
