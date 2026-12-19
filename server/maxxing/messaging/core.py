"""The messaging core: one instance on the server's event loop drives every connected app (adapters in channels/).

Incoming message (adapter -> `receive`):
  1. who: the owner(s) linked in Settings -> Messaging only; anyone else gets one "how to link" answer in private,
     nothing in a group. Linking = sending the code of Settings (store.new_link) to the bot in private.
  2. groups: only messages that mention the bot, or written in a session's thread.
  3. commands: /new /sessions /open N /stop /status /close /help (also typed as plain text by apps without commands),
     and a bare number answering a numbered choice (apps without buttons). With places on (sync.py), as Telegram's
     threads: /new in a session's place opens a sibling session (same topic) in a place of its own, /open points at the
     session's place, /close of a running session asks to /stop first.
  4. which session: the thread / place it was written in > the message it replies to / quotes > the last session
     of this conversation if written to in the last LAST_WAIT (not in a thread / channel of no session with places
     on: a new session there) > a new session in the default topic. With places on, a message written outside its
     session's place is copied there with a pointer left behind, and the answer comes in the place.
  5. files are saved under <topic>/attachments/<app>/YYYY-MM/, voice notes transcribed (Settings -> Voice) and echoed.
  6. the message goes to the session (sessions.service.send_message, source = the app id, a `ref` found again at the
     turn's end); "typing…" and, on apps that edit messages, a live status while it runs.
Turn end (sessions.service.on_turn_end -> `on_turn_end`): the answer goes back where the message came from, cut to the
app's size and format, bound to the session (a reply to it continues it), + an audio note when asked.
Alerts and reports (notify.py -> `alert` / `report`): into each app's home conversation, with buttons (or a numbered
choice) that act on the Notifications feed (feed.act).
"""
from __future__ import annotations

import asyncio
import contextlib
import hmac
import logging
import os
import re
import secrets
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from .. import bus, config
from . import CHANNELS, adapter_class, store
from . import format as mfmt
from .base import Button, Channel, ChannelError, Incoming, Sent
from .sync import Sync, places_on
from .texts import w

log = logging.getLogger("maxxing.messaging")

LAST_WAIT = 2 * 3600          # a message without reply continues the last session written to this long ago at most
TYPING_EVERY = 4.0
STATUS_DELAY = 6.0            # quick answers get no status message
STATUS_EVERY = 5.0            # a status message is edited at most this often
STILL_EVERY = 10 * 60         # apps without edits: one "still working" note this often
TURN_MAX = 3 * 3600
CHOICE_TTL = 30 * 60          # a numbered choice can be answered this long
RECENT_SHOWN = 8
REFUSE_KEEP = 300
LINK_MISSES = 5               # wrong link codes before the pending one is burnt (a new one in Settings)
COMMANDS = ("new", "sessions", "open", "stop", "status", "close", "help", "start")
_CMD = re.compile(r"^[/!]([a-zA-Z]{2,10})(?:@\S+)?(?:\s+(.*))?$", re.S)


def _service():
    from ..sessions import service
    return service


async def _remember(fn: Callable[..., Any], *args: Any) -> Any:
    """A write of the app's memory (last session, bindings, places) that never stops a message: with a damaged
    messaging/<id>.json (kept as it is, StateUnreadable) the message still reaches its session (None is returned)."""
    with contextlib.suppress(store.StateUnreadable):
        return await asyncio.to_thread(fn, *args)
    return None


def _lang() -> str:
    return config._setting("language") or "en"           # noqa: SLF001 - no config copy per message


def topic_label(path: str) -> str:
    m = re.match(r"^projects/([^/]+)/topics/([^/]+)", path or "")
    return f"{m.group(1)} / {m.group(2)}" if m else (path or "General")


def default_path() -> str:
    """The topic of new sessions: `general/inbox` when it exists, else the workspace root."""
    ws = config.workspace()
    try:
        if (ws / "projects" / "general" / "topics" / "inbox").is_dir():
            return "projects/general/topics/inbox"
        for p in sorted((ws / "projects").glob("*/topics/inbox")):
            return str(p.relative_to(ws))
    except OSError:
        pass
    return ""


def _topic_dir(path: str) -> Path:
    ws = config.workspace()
    return (ws / path) if path else ws


def _safe_name(name: str, default: str) -> str:
    name = re.sub(r"[^\w.\- ]+", "_", os.path.basename(name or "")).strip(" ._")[:120]
    return name or default


def _unique(p: Path) -> Path:
    """A free name, reserved (an empty file made with O_EXCL): two files of the same name at once never share it,
    and a dangling link is taken (writing through it lands elsewhere)."""
    p.parent.mkdir(parents=True, exist_ok=True)
    names = [p, *(p.with_name(f"{p.stem}-{k}{p.suffix}") for k in range(2, 1000))]
    for q in [*names, p.with_name(f"{p.stem}-{secrets.token_hex(3)}{p.suffix}")]:
        try:
            os.close(os.open(q, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))
            return q
        except FileExistsError:
            continue
    raise FileExistsError(p)


STATUS_STEPS = 3               # last steps shown while running (as on Telegram: telegram/gateway.render_status)
STATUS_STEPS_FINAL = 12        # in the final summary
STEP_CHARS = 42


def _clock(secs: float) -> str:
    s = int(secs)
    return f"{s // 3600}:{s % 3600 // 60:02d}:{s % 60:02d}" if s >= 3600 else f"{s // 60}:{s % 60:02d}"


def render_status(steps: list[dict], todos: list[dict], elapsed: float, final: str | None = None,
                  lang: str = "en") -> str:
    """Markdown of the live status message, Telegram's (telegram/gateway.render_status) in each app's format: one header
    line, then a quote with the current task and the last steps. final: None | "ok" | "error"."""
    from ..telegram.texts import STATUS_WORDS
    words = STATUS_WORDS.get(lang) or STATUS_WORDS["en"]
    n = len(steps)

    def short(text: str) -> str:
        text = " ".join(str(text).replace("`", "'").split())
        return text if len(text) <= STEP_CHARS else text[:STEP_CHARS - 1].rstrip() + "…"

    if final is None:
        head = f"⏳ **{words['working']}** · {_clock(elapsed)}"
    else:
        head = f"{'✅' if final == 'ok' else '⚠️'} **{words['done'] if final == 'ok' else words['failed']}** · " \
               f"{_clock(elapsed)}" + (f" · {n} {words['steps'] if n > 1 else words['step']}" if n else "")
    lines: list[str] = []
    if todos and final is None:
        done = sum(1 for t in todos if t.get("status") == "completed")
        cur = next((t for t in todos if t.get("status") == "in_progress"), None)
        label = (cur.get("activeForm") or cur.get("content")) if cur else ""
        lines.append(f"◐ {done}/{len(todos)}" + (f" {short(label)}" if label else ""))
    shown = steps[-(STATUS_STEPS if final is None else STATUS_STEPS_FINAL):]
    if n > len(shown) and final is not None:
        lines.append(f"… +{n - len(shown)}")
    for st in shown:
        lines.append(f"{ {'ok': '✓', 'error': '✗'}.get(st.get('state'), '⋯') } {short(st.get('text', ''))}")
    return head + "".join(f"\n> {x}" for x in lines)


@dataclass
class Pending:
    """A conversation waiting for the answer of a turn of `sid`."""
    cid: str
    chat: str
    thread: str | None
    reply_to: str | None
    refs: list[str] = field(default_factory=list)
    incoming: Incoming | None = None
    heard: bool = False
    status: Sent | None = None
    shown: str = ""
    steps: int = 0
    last_step: str = ""
    trail: list[dict] = field(default_factory=list)   # the turn's steps {id, state: run|ok|error, text}
    todos: list[dict] = field(default_factory=list)   # its to-do list (TodoWrite)
    offset: int = 0
    edited: float = 0.0
    started: float = field(default_factory=time.monotonic)
    task: asyncio.Task | None = None
    by_ref: dict[str, tuple[Incoming | None, str | None, bool]] = field(default_factory=dict)  # ref -> (incoming,
    # reply_to, heard) of its message: a turn's answer goes to its own message, not to one queued after it


class Core:
    def __init__(self) -> None:
        self.channels: dict[str, Channel] = {}
        self._spare: dict[str, Channel] = {}      # sends-only adapters of apps not running: one each, kept (their client)
        self.loop: asyncio.AbstractEventLoop | None = None
        self._pending: dict[str, Pending] = {}
        self._lanes: dict[str, asyncio.Lock] = {}
        # (app, chat) -> (when, options, ids of its messages, superseded: something else was said after it)
        self._choices: dict[tuple[str, str], tuple[float, list[tuple[str, str]], list[str], bool]] = {}
        self._chat_locks: dict[tuple[str, str, str], asyncio.Lock] = {}
        self._recent: dict[tuple[str, str], list[str]] = {}
        self._tasks: set[asyncio.Task] = set()
        self._refused: list[tuple[str, str]] = []
        self._hooked = False
        self.sync = Sync(self)                    # session places (modes threads / mirror): sync.py
        self._sync_task: asyncio.Task | None = None

    # ---- lifecycle ---------------------------------------------------------------------------
    def spawn(self, coro: Any, name: str = "messaging") -> asyncio.Task:
        t = asyncio.ensure_future(coro)
        t.set_name(name)
        self._tasks.add(t)
        t.add_done_callback(self._done)
        return t

    def _done(self, t: asyncio.Task) -> None:
        self._tasks.discard(t)
        if not t.cancelled() and t.exception() is not None:
            log.error("messaging task %s failed", t.get_name(), exc_info=t.exception())

    def submit(self, coro: Any) -> None:
        """Run `coro` on the core's loop from any thread."""
        if self.loop is None or self.loop.is_closed():
            coro.close()
            return
        try:
            here = asyncio.get_running_loop() is self.loop
        except RuntimeError:
            here = False
        if here:
            self.spawn(coro)
        else:
            self.loop.call_soon_threadsafe(lambda: self.spawn(coro))

    def configured(self, cid: str) -> bool:
        return store.settings(cid)["enabled"]

    async def start(self) -> None:
        self.loop = asyncio.get_running_loop()
        if not self._hooked:
            _service().on_turn_end(self._on_turn_end)
            self._hooked = True
        if self._sync_task is None or self._sync_task.done():
            self._sync_task = self.spawn(self.sync.run(), "msg-sync")
        for cid in CHANNELS:
            if self.configured(cid):
                await self.start_channel(cid)

    async def start_channel(self, cid: str) -> Channel | None:
        await self.stop_channel(cid)
        try:
            ch = adapter_class(cid)(self)
            await ch.start()
        except Exception:  # noqa: BLE001 - one app failing never stops the others
            log.exception("messaging: %s did not start", cid)
            return None
        self.channels[cid] = ch
        bus.invalidate("messaging")
        self.sync.schedule(cid, 2.0)
        return ch

    async def stop_channel(self, cid: str) -> None:
        spare = self._spare.pop(cid, None)              # its settings may change: the next one reads them again
        if spare is not None:
            with contextlib.suppress(Exception):
                await spare.stop()
        ch = self.channels.pop(cid, None)
        if ch is not None:
            with contextlib.suppress(Exception):
                await ch.stop()
            bus.invalidate("messaging")

    async def stop(self) -> None:
        for cid in list(self.channels):
            await self.stop_channel(cid)
        for t in list(self._tasks):
            t.cancel()

    async def restart(self, cid: str) -> bool | None:
        """Reconnect an app: True when it runs again; None when it is turned off (then it is stopped, and stays so)."""
        if not store.settings(cid)["enabled"]:
            await self.stop_channel(cid)
            return None
        return await self.start_channel(cid) is not None

    async def test(self, cid: str) -> list[Sent] | None:
        """The test message into the app's home conversation (None: not linked yet)."""
        home = store.settings(cid)["home"]
        return await self.say(self.channel(cid), home, w("test", _lang())) if home else None

    def channel(self, cid: str) -> Channel:
        """The running adapter, or a fresh one (sends only) when the app is configured but not started."""
        ch = self.channels.get(cid) or self._spare.get(cid)
        if ch is None:
            ch = self._spare[cid] = adapter_class(cid)(self)
        return ch

    # ---- sending helpers ---------------------------------------------------------------------
    async def say(self, ch: Channel, chat: str, md: str, *, thread: str | None = None, reply_to: str | None = None,
                  buttons: list[list[Button]] | None = None, silent: bool = False, bind: str | None = None,
                  incoming: Incoming | None = None, regone: bool = True) -> list[Sent]:
        """Markdown -> the app's format, cut, sent; the last part carries the buttons (or a numbered choice).
        A session place deleted on the platform ("thread_gone") is opened again and the rest goes there (`regone`:
        False inside the sync itself)."""
        parts = mfmt.render(md, ch.caps.markdown, ch.caps.max_chars) or ["…"]
        choice: list[tuple[str, str]] = []
        flat_all = [b for row in buttons or [] for b in row]
        if buttons and (not ch.caps.buttons or len(flat_all) > ch.caps.buttons):   # none, or more than one message
            flat = [b for b in flat_all if b.data]                                   # takes: a numbered choice
            if flat:
                choice = [(b.label, b.data) for b in flat]
                opts = " · ".join(f"{k + 1} = {b.label}" for k, b in enumerate(flat))
                extra = mfmt.render(w("choose", _lang(), options=opts), ch.caps.markdown, 10**6)[0]
                if len(parts[-1]) + 2 + len(extra) <= ch.caps.max_chars:
                    parts[-1] += "\n\n" + extra
                else:
                    parts += mfmt.split(extra, ch.caps.max_chars)
            buttons = None
        out: list[Sent] = []
        k = 0
        while k < len(parts):
            p, last = parts[k], k == len(parts) - 1
            try:
                s = await ch.send(chat, p, thread=thread, reply_to=reply_to if k == 0 else None,
                                  buttons=buttons if last else None, silent=silent, incoming=incoming)
            except ChannelError as e:
                if e.code == "thread_gone" and thread and regone:
                    regone = False                     # once: a place refused again is not chased in a loop
                    new = await self.sync.place_gone(ch.id, str(thread))
                    if new:                            # the parts already sent went with the deleted place: all
                        chat, thread, reply_to = new[0], new[1], None   # of them again, in the new one
                        out, k = [], 0
                        continue
                log.warning("messaging %s send refused: %s", ch.id, e)
                break
            except Exception:  # noqa: BLE001
                log.exception("messaging %s send failed", ch.id)
                break
            if s is not None:
                out.append(s)
            k += 1
        if bind and out:
            await _remember(store.bind, ch.id, chat, [s.msg_id for s in out], bind)
        if choice:
            self._choices[(ch.id, chat)] = (time.time(), choice, [s.msg_id for s in out], False)
        elif out and (got := self._choices.get((ch.id, chat))) and not got[3]:
            # a later message (an answer of Claude...): a bare number now answers it, not the older choice - unless
            # it replies to the choice itself
            self._choices[(ch.id, chat)] = (*got[:3], True)
        return out

    # ---- incoming ----------------------------------------------------------------------------
    async def receive(self, ch: Channel, inc: Incoming) -> None:
        """Entry point of the adapters (never raises)."""
        try:
            await self._receive(ch, inc)
        except Exception as e:  # noqa: BLE001
            log.exception("messaging %s: message not handled", ch.id)
            with contextlib.suppress(Exception):
                await self.say(ch, inc.chat, w("error", _lang(), error=str(e)[:500]), thread=inc.thread,
                               reply_to=inc.msg_id, incoming=inc)

    def _owner(self, cid: str, user: str) -> bool:
        return bool(user) and user in store.settings(cid)["owners"]

    async def _receive(self, ch: Channel, inc: Incoming) -> None:
        # one message of a conversation at a time, in order: two quick messages must not open two sessions
        key = (ch.id, inc.chat, inc.thread or "")
        lock = self._chat_locks.get(key)
        if lock is None:
            if len(self._chat_locks) > 2000:
                for k in [k for k, v in self._chat_locks.items() if not v.locked()][:1000]:
                    self._chat_locks.pop(k, None)
            lock = self._chat_locks[key] = asyncio.Lock()
        async with lock:
            await self._receive_one(ch, inc)

    async def _receive_one(self, ch: Channel, inc: Incoming) -> None:
        cid = ch.id
        text = (inc.text or "").strip()
        if not self._owner(cid, inc.user):
            if await self._try_link(ch, inc, text):
                return
            key = (cid, inc.chat)
            if inc.private and key not in self._refused:
                self._refused = (self._refused + [key])[-REFUSE_KEEP:]
                await self.say(ch, inc.chat, w("refused", inc.lang or _lang()), incoming=inc)
            return
        state = await asyncio.to_thread(store.load, cid)   # one read for the thread and the reply's session
        sid_thread = store.sid_of_thread(cid, inc.chat, inc.thread, state)
        if not inc.private and not inc.mentioned and not sid_thread:
            return
        lang = _lang()
        if re.fullmatch(r"\d{1,2}", text) and not inc.files:
            got = self._choices.get((cid, inc.chat))
            if got and time.time() - got[0] < CHOICE_TTL and (not got[3] or (inc.reply_to and inc.reply_to in got[2])) \
                    and 1 <= int(text) <= len(got[1]):
                self._choices.pop((cid, inc.chat), None)
                await self.button(ch, inc.chat, inc.user, got[1][int(text) - 1][1], incoming=inc)
                return
        m = _CMD.match(text)
        if m and m.group(1).lower() in COMMANDS and not inc.files:
            await self._command(ch, inc, m.group(1).lower(), (m.group(2) or "").strip(), sid_thread)
            return
        sid = sid_thread or store.bound(cid, inc.chat, inc.reply_to, state)
        if not sid and inc.thread and (store.place_of(cid, inc.thread, state) or ("", ""))[1] == "jarvis":
            sid = await self._jarvis_session(inc)      # the Jarvis place: its conversation of today
        elif sid:
            sid = await self._jarvis_current(sid)      # a reply to yesterday's Jarvis goes on today (as on Telegram)
        gone = bool(sid) and not await self._exists(sid)
        if gone:                                         # deleted since: a new session (in that thread)
            if sid_thread:
                await asyncio.to_thread(store.drop_thread, cid, sid_thread)
            sid = None
        if not sid and not (gone and sid_thread) and not (inc.thread and ch.caps.threads and places_on(ch)):
            # (a thread / channel of no session, places on: a new session there, not the last one written to)
            last = await asyncio.to_thread(store.last, cid, inc.chat)
            if last.get("sid") and time.time() - float(last.get("at") or 0) < LAST_WAIT \
                    and await self._usable(last["sid"]):
                sid = last["sid"]
        if not text and not inc.files:
            await self.say(ch, inc.chat, w("unsupported", lang), thread=inc.thread, incoming=inc)
            return
        if not sid:
            in_jarvis = bool(inc.thread) and (store.place_of(cid, inc.thread, state) or ("", ""))[1] == "jarvis"
            from .. import jarvis
            s = await self._new_session(ch, inc, title="", path=jarvis.PATH if in_jarvis else None)
            sid = s["id"]
        async with self._lanes.setdefault(sid, asyncio.Lock()):
            await self._converse(ch, inc, sid, text)

    async def _jarvis_current(self, sid: str) -> str:
        from .. import jarvis
        with contextlib.suppress(Exception):
            return await asyncio.to_thread(jarvis.current_for, sid)
        return sid

    async def _jarvis_session(self, inc: Incoming) -> str | None:
        """The current conversation of Jarvis; None: Jarvis is off or has none today (a new session there)."""
        from .. import jarvis
        with contextlib.suppress(Exception):
            if await asyncio.to_thread(jarvis.feature_on):
                return await asyncio.to_thread(jarvis.current_session)
        return None

    async def _exists(self, sid: str) -> bool:
        try:
            return bool(await asyncio.to_thread(_service().get_session, sid))
        except Exception:  # noqa: BLE001
            return True                                # unsure: let send_message say what is wrong

    async def _usable(self, sid: str) -> bool:
        with contextlib.suppress(Exception):
            s = await asyncio.to_thread(_service().get_session, sid)
            return bool(s) and not s.get("archived")
        return False

    async def _try_link(self, ch: Channel, inc: Incoming, text: str) -> bool:
        found = re.search(r"HM-\d{6}", text, re.I)          # no state read for every stranger's message
        if not found or not await asyncio.to_thread(store.pending_link, ch.id):
            return False
        guess = found.group(0).upper().encode()

        def judge(d: dict) -> bool:
            # check, compare and count in one locked write: messages of other chats, handled at the same time, never
            # compare more than LINK_MISSES wrong codes; a match burns the code (one owner per code)
            lk = d.get("link") or {}
            if not lk.get("code") or time.time() >= float(lk.get("expires") or 0) \
                    or int(lk.get("misses") or 0) >= LINK_MISSES:
                return False
            if not hmac.compare_digest(guess, str(lk["code"]).encode()):
                # guessing (one code per message, as many messages as wanted): a few wrong codes burn the real one
                lk["misses"] = int(lk.get("misses") or 0) + 1
                if lk["misses"] >= LINK_MISSES:
                    d.pop("link", None)
                return False
            d.pop("link", None)
            return True
        try:
            matched = await asyncio.to_thread(store.change, ch.id, judge)
        except store.StateUnreadable:                  # damaged meanwhile: kept, never written over
            return False
        if not matched:
            return False
        if not inc.private:                            # seen by others: the code is burnt, a new one is needed
            bus.invalidate("messaging")
            await self.say(ch, inc.chat, w("link_private", inc.lang or _lang()), incoming=inc)
            return True
        await asyncio.to_thread(store.update, ch.id, owners=[inc.user], home=inc.chat,
                                home_name=inc.user_name or inc.user, enabled=True)
        bus.invalidate("messaging")
        lang = inc.lang if inc.lang in config.LANGUAGES else _lang()
        await self.say(ch, inc.chat, w("linked", lang, help=w("help", lang)), incoming=inc)
        self.sync.schedule(ch.id, 1.0)
        with contextlib.suppress(Exception):
            from .. import feed
            await asyncio.to_thread(feed.system, f"{ch.name} linked", inc.user_name or inc.user, "success", "security")
        return True

    # ---- sessions ----------------------------------------------------------------------------
    async def _new_session(self, ch: Channel, inc: Incoming, title: str, path: str | None = None,
                           take: bool = True) -> dict:
        svc = _service()
        path = default_path() if path is None else path
        s = await asyncio.to_thread(svc.create_session, path, source=ch.id, title=title or None,
                                    auto_title=not title)
        await _remember(store.set_last, ch.id, inc.chat, s["id"])
        if take and inc.thread and ch.caps.threads:
            # written in a thread / channel: it becomes the session's (simple mode: a thread = a session; places on:
            # a channel the user made becomes the session's place). The places of the reports stay theirs; /new in
            # a session's place with places on opens a place of its own (take=False). Not marked as the sync's own:
            # going back to simple mode never closes a thread the user made.
            got = await asyncio.to_thread(store.place_of, ch.id, inc.thread)
            if got is None or got[0] == "session":
                await _remember(store.set_thread, ch.id, s["id"], inc.chat, inc.thread, s.get("title") or "",
                                None, ch.place_kind or "")
        return s

    async def _converse(self, ch: Channel, inc: Incoming, sid: str, text: str) -> None:
        svc = _service()
        lang = _lang()
        s = await asyncio.to_thread(svc.get_session, sid) or {}
        path = s.get("path") or ""
        saved: list[str] = []
        failed: list[str] = []
        error = ""
        heard = False
        for f in inc.files:
            try:
                p = await self._download(ch, f, path, inc)
            except Exception as e:  # noqa: BLE001 - one file that cannot be saved never drops the others
                failed.append(f.name or "file")
                error = str(e)[:200]
                continue
            if f.voice:
                said = await self._transcribe(ch, inc, p, sid)
                if said is None:
                    continue
                heard = True
                text = f"{text}\n\n{said}".strip()
            saved.append(str(p))
        if failed:
            await self.say(ch, inc.chat, w("save_failed", lang, names=", ".join(failed), error=error),
                           thread=inc.thread, incoming=inc)
        if not text and not saved:
            return
        if not text:
            text = w("files", "en", app=ch.name, names=", ".join(os.path.basename(a) for a in saved))
        if inc.quote and not inc.thread:
            q = inc.quote.strip()
            text = f"> {q[:500]}{'…' if len(q) > 500 else ''}\n\n{text}"
        t = await _remember(store.wrote, ch.id, inc.chat, inc.msg_id, sid)
        ref = secrets.token_hex(6)
        chat, thread = inc.chat, inc.thread
        places = ch.caps.threads and places_on(ch)
        if places and not t:
            got = await self.sync.ensure_place(ch.id, sid)
            t = {"chat": got[0], "thread": got[1]} if got else None
        if t and ch.caps.threads and (t.get("chat") == inc.chat or places):
            chat, thread = t.get("chat") or inc.chat, t.get("thread")
        if (chat, str(thread or "")) != (inc.chat, str(inc.thread or "")):
            # written outside the session's place (the home conversation): the conversation goes on in the place
            quoted = text[:1500] + ("…" if len(text) > 1500 else "")
            await self.say(ch, chat, w("mirrored", lang, icon="💬", text=quoted), thread=thread, silent=True, bind=sid)
            where = ch.place_link(chat, str(thread)) or f"**{s.get('title') or '…'}**"
            await self.say(ch, inc.chat, w("moved", lang, title=s.get("title") or "…", place=where), thread=inc.thread,
                           silent=True, bind=sid, incoming=inc)
        p = self._pending.get(sid)
        if p is None or p.cid != ch.id or p.chat != chat:
            offset = 0
            with contextlib.suppress(Exception):
                offset = await asyncio.to_thread(svc.end_offset, sid)
            p = self._pending[sid] = Pending(ch.id, chat, thread, None if thread else inc.msg_id, offset=offset)
        p.refs.append(ref)
        p.incoming, p.heard, p.thread = (inc if chat == inc.chat else None), heard, thread
        p.reply_to = None if thread else inc.msg_id
        p.by_ref[ref] = (p.incoming, p.reply_to, heard)
        try:
            res = await asyncio.to_thread(svc.send_message, sid, text, saved or None, source=ch.id, ref=ref)
        except Exception as e:  # noqa: BLE001 - budget reached, session gone...
            p.refs.remove(ref)
            p.by_ref.pop(ref, None)
            if not p.refs:
                self._pending.pop(sid, None)
            await self.say(ch, chat, w("error", lang, error=getattr(e, "message", None) or str(e)),
                           thread=thread, reply_to=None if thread else inc.msg_id, incoming=p.incoming)
            return
        if isinstance(res, dict) and res.get("queued"):
            await self.say(ch, chat, w("queued", lang), thread=thread, silent=True, bind=sid, incoming=p.incoming)
        if p.task is None or p.task.done():
            p.task = self.spawn(self._watch(sid), f"msg-watch-{ch.id}")

    async def _download(self, ch: Channel, f: Any, path: str, inc: Incoming) -> Path:
        sub = "voice" if f.voice else ch.id
        top = _topic_dir(path) / "attachments"
        folder = top / sub / time.strftime("%Y-%m")
        for x in (top, top / sub, folder):           # never through a link a session of the topic made there
            if x.is_symlink():
                raise ValueError(f"{x.name} is a symbolic link")
            x.mkdir(exist_ok=True)
        default = f"{'voice' if f.voice else 'file'}-{inc.msg_id or secrets.token_hex(3)}"
        dest = _unique(folder / _safe_name(f.name, _safe_name(default, "file")))
        try:
            got = await ch.download(f, dest)
        except BaseException:
            dest.unlink(missing_ok=True)               # the name reserved here: nobody else's file
            raise
        if got != dest:                                # the app added an extension: the reserved name stays empty
            with contextlib.suppress(OSError):
                if dest.stat().st_size == 0:
                    dest.unlink()
        return got

    async def _transcribe(self, ch: Channel, inc: Incoming, audio: Path, sid: str) -> str | None:
        from .. import voice
        lang = _lang()
        ready, reason = await asyncio.to_thread(voice.readiness)
        if not ready:
            await self.say(ch, inc.chat, w("voice_off", lang) if reason == "off" else w("voice_failed", lang, error=reason),
                           thread=inc.thread, incoming=inc)
            return None
        with contextlib.suppress(Exception):
            await ch.typing(inc.chat, inc.thread)
        try:
            res = await asyncio.to_thread(voice.transcribe_file, audio)
        except Exception as e:  # noqa: BLE001
            await self.say(ch, inc.chat, w("voice_failed", lang, error=getattr(e, "message", None) or e),
                           thread=inc.thread, incoming=inc)
            return None
        heard = (res.get("text") or "").strip()
        if not heard:
            await self.say(ch, inc.chat, w("voice_empty", lang), thread=inc.thread, incoming=inc)
            return None
        await self.say(ch, inc.chat, w("heard", lang, text=heard.replace("_", " ")), thread=inc.thread, silent=True,
                       bind=sid, incoming=inc)
        return heard

    # ---- while a turn runs -------------------------------------------------------------------
    async def _watch(self, sid: str) -> None:
        """'typing…' and the live status (apps that edit) or a rare 'still working' (apps that do not)."""
        started = time.monotonic()
        typed = still = 0.0
        svc = _service()
        while sid in self._pending and time.monotonic() - started < TURN_MAX:
            p = self._pending[sid]
            ch = self.channels.get(p.cid)
            if ch is None:
                return
            now = time.monotonic()
            if ch.caps.typing and now - typed >= TYPING_EVERY:
                typed = now
                with contextlib.suppress(Exception):
                    await ch.typing(p.chat, p.thread)
            try:
                events, p.offset = await asyncio.to_thread(svc.read_events, sid, p.offset)
            except Exception:  # noqa: BLE001
                events = []
            self._note_events(p, events or [])
            elapsed = now - p.started
            if ch.caps.edit and (p.trail or p.todos) and elapsed >= STATUS_DELAY:
                text = render_status(p.trail, p.todos, elapsed, None, _lang())
                if text != p.shown and (p.status is None or now - p.edited >= STATUS_EVERY):
                    p.shown, p.edited = text, now
                    md = mfmt.render(text, ch.caps.markdown, ch.caps.max_chars)[0]
                    try:
                        if p.status is None:
                            p.status = await ch.send(p.chat, md, thread=p.thread, reply_to=p.reply_to, silent=True,
                                                     incoming=p.incoming)
                        else:
                            await ch.edit(p.status, md)
                    except Exception:  # noqa: BLE001
                        log.info("messaging %s: status not shown", ch.id)
            elif not ch.caps.edit and elapsed >= STILL_EVERY and now - still >= STILL_EVERY:
                still = now
                await self.say(ch, p.chat, w("still", _lang(), min=int(elapsed // 60)), thread=p.thread, silent=True,
                               incoming=p.incoming)
            await asyncio.sleep(1.5)

    @staticmethod
    def _note_events(p: Pending, events: list[dict]) -> None:
        """Steps and to-do list of the turn from its new events (as Telegram's _progress)."""
        for ev in events:
            if ev.get("type") == "tool_use":
                inp = ev.get("input") if isinstance(ev.get("input"), dict) else {}
                if ev.get("kind") == "todo":
                    if isinstance(inp.get("todos"), list):
                        p.todos = [t for t in inp["todos"] if isinstance(t, dict)]
                    continue
                p.steps += 1
                p.last_step = str(ev.get("summary") or ev.get("name") or "")[:80]
                p.trail.append({"id": ev.get("id"), "state": "run", "text": p.last_step or "tool"})
            elif ev.get("type") == "tool_result":
                for st in reversed(p.trail):
                    if st.get("id") and st["id"] == ev.get("tool_use_id"):
                        st["state"] = "error" if ev.get("is_error") else "ok"
                        break

    def _on_turn_end(self, session: dict, result: dict | None = None) -> None:
        """sessions.service callback (on the loop): answer the turns started from an app."""
        sid = (session or {}).get("id", "")
        p = self._pending.get(sid)
        if p is not None:
            self.submit(self.on_turn_end(dict(session), result))
        if sid and self.channels:                       # the copies (mirror) and the bell in the other apps
            # the app waiting on this session answers THIS turn only when it sent it (a turn of the web UI ending
            # while its message waits in the queue is copied there like anywhere else)
            last = (session or {}).get("last_turn")
            answers = p is not None and (not isinstance(last, dict) or not last.get("refs")
                                         or bool(set(p.refs) & set(last.get("refs") or [])))
            self.submit(self.sync.after_turn(dict(session), result, p.cid if answers else None))

    async def on_turn_end(self, session: dict, result: dict | None) -> None:
        sid = session.get("id", "")
        p = self._pending.get(sid)
        if p is None:
            return
        last = session.get("last_turn") if isinstance(session.get("last_turn"), dict) else {}
        kind = last.get("kind") or "user"
        done = [r for r in p.refs if r in set(last.get("refs") or [])] if last else p.refs[:1]
        failed = session.get("state") == "error" or (isinstance(result, dict) and result.get("ok") is False)
        if not done and not failed:
            return
        if kind in ("compact", "handoff", "seed") and not failed:
            return
        if failed and not done and session.get("state") != "running":
            done = list(p.refs)                        # died unrecorded (last_turn = the turn before): nothing runs
        p.refs = [r for r in p.refs if r not in done]
        info = [p.by_ref.pop(r) for r in done if r in p.by_ref]
        if info:                                       # the answer replies to its own message (the last of the turn)
            p.incoming, p.reply_to, p.heard = info[-1]
        status, trail, todos, started = p.status, list(p.trail), list(p.todos), p.started
        if status is not None:                         # the last events of the turn (read before the summary)
            with contextlib.suppress(Exception):
                events, p.offset = await asyncio.to_thread(_service().read_events, sid, p.offset)
                self._note_events(p, events or [])
                trail = list(p.trail)
        if not p.refs:
            self._pending.pop(sid, None)
            if p.task is not None and not p.task.done() and p.task is not asyncio.current_task():
                p.task.cancel()
        else:                                          # the next turn gets a status of its own
            p.status, p.steps, p.shown, p.last_step, p.started = None, 0, "", "", time.monotonic()
            p.trail, p.todos = [], []
        ch = self.channels.get(p.cid)
        if ch is None:
            return
        if status is not None and ch.caps.edit:
            for st in trail:
                if st["state"] == "run":
                    st["state"] = "error" if failed else "ok"
            md = render_status(trail, todos, time.monotonic() - started, "error" if failed else "ok", _lang())
            with contextlib.suppress(Exception):
                await ch.edit(status, mfmt.render(md, ch.caps.markdown, ch.caps.max_chars)[0])
        await self._answer(ch, p, session, result)

    async def _answer(self, ch: Channel, p: Pending, session: dict, result: dict | None) -> None:
        text, err = await self.send_answer(ch, p.chat, p.thread, session, result, reply_to=p.reply_to,
                                           incoming=p.incoming)
        if text and not err:
            await self._speak(ch, p, text)

    async def send_answer(self, ch: Channel, chat: str, thread: str | None, session: dict, result: dict | None, *,
                          reply_to: str | None = None, incoming: Incoming | None = None, silent: bool = False,
                          head: str = "") -> tuple[str, str]:
        """The answer of the turn that just ended (its error, or "done" without text) -> (text, error)."""
        sid = session.get("id", "")
        text = ""
        at = (session.get("last_turn") or {}).get("at")    # the turn that ended: its own text, never the turn
        with contextlib.suppress(Exception):               # before nor the next one (already started from the queue)
            text = await asyncio.to_thread(_service().ended_turn_text, sid, float(at) if isinstance(
                at, (int, float)) else None, bool(session.get("turn_died"))) or ""
        err = session.get("error") if session.get("state") == "error" else None
        if not err and isinstance(result, dict) and result.get("ok") is False:
            err = result.get("error") or "the turn failed"
        lang = _lang()
        if text:
            await self.say(ch, chat, head + text, thread=thread, reply_to=reply_to, bind=sid, incoming=incoming,
                           silent=silent)
        if err:
            await self.say(ch, chat, (head if not text else "") + w("error", lang, error=str(err)[:1500]),
                           thread=thread, reply_to=None if text else reply_to, bind=sid, incoming=incoming,
                           silent=silent)
        elif not text:
            await self.say(ch, chat, head + w("done_no_text", lang), thread=thread, reply_to=reply_to, silent=True,
                           bind=sid, incoming=incoming)
        return text, str(err or "")

    async def _speak(self, ch: Channel, p: Pending, text: str) -> None:
        """An audio note of the answer: option `voice_reply` of the app ("voice": after a voice note, "all")."""
        mode = (store.settings(ch.id)["options"] or {}).get("voice_reply") or "off"
        if not ch.caps.voice_out or mode == "off" or (mode == "voice" and not p.heard):
            return
        from .. import tts, voicecall
        note = None
        try:
            chosen = await asyncio.to_thread(voicecall.settings)
            note = await asyncio.to_thread(tts.voice_note, text, None if chosen["local_voice"] == "auto"
                                           else chosen["local_voice"], chosen["local_speed"], _lang())
            await ch.send_file(p.chat, tts.out_dir() / note["file"], thread=p.thread, voice=True)
        except Exception as e:  # noqa: BLE001 - the text is there anyway
            log.info("messaging %s: voice answer not sent: %s", ch.id, e)
        finally:
            if note:
                (tts.out_dir() / note["file"]).unlink(missing_ok=True)

    # ---- commands ----------------------------------------------------------------------------
    async def _command(self, ch: Channel, inc: Incoming, cmd: str, arg: str, sid_thread: str | None) -> None:
        svc = _service()
        lang = _lang()
        say = lambda md, **kw: self.say(ch, inc.chat, md, thread=inc.thread, incoming=inc, **kw)  # noqa: E731
        if cmd in ("help", "start"):
            await say(w("help", lang))
            return
        if cmd == "new":
            title = arg[:80] if arg and len(arg) <= 80 and "\n" not in arg else ""
            if sid_thread and places_on(ch):
                # in a session's place (Telegram: /new in a session thread): a sibling session in the same topic, in
                # a place of its own - this place stays its session's
                cur = await asyncio.to_thread(svc.get_session, sid_thread)
                s = await self._new_session(ch, inc, title=title, path=(cur or {}).get("path") if cur else None,
                                            take=False)
                got = await self.sync.ensure_place(ch.id, s["id"])
                if got:
                    if arg:                            # _converse copies it there and points at it from here
                        await self._converse(ch, inc, s["id"], arg)
                    else:
                        where = ch.place_link(*got) or f"**{s.get('title') or '…'}**"
                        await say(w("moved", lang, title=s.get("title") or "…", place=where), bind=s["id"])
                    return
            else:
                s = await self._new_session(ch, inc, title=title)
            await say(w("new", lang, title=s.get("title") or ch.name, where=topic_label(s.get("path") or "")),
                      bind=s["id"])
            if arg:
                await self._converse(ch, inc, s["id"], arg)
            return
        if cmd == "sessions":
            items = [s for s in await asyncio.to_thread(svc.list_sessions, None, False) or []
                     if not s.get("archived") and not s.get("cron") and not s.get("agent")][:RECENT_SHOWN]
            if not items:
                await say(w("sessions_none", lang))
                return
            self._recent[(ch.id, inc.chat)] = [s["id"] for s in items]
            lines = [w("sessions", lang)] + [f"{k + 1}. **{(s.get('title') or '…')[:60]}** · {topic_label(s.get('path') or '')}"
                                             for k, s in enumerate(items)]
            buttons = [[Button(f"{k + 1}. {(s.get('title') or '…')[:ch.caps.button_chars - 4]}", f"open:{s['id']}")]
                       for k, s in enumerate(items)] if ch.caps.buttons else None
            await say("\n".join(lines), buttons=buttons[:5] if buttons else None)
            return
        if cmd == "open":
            ids = self._recent.get((ch.id, inc.chat)) or []
            try:
                n = int(arg)
                if n < 1:                              # ids[-1] would open the last one of the list
                    raise IndexError
                sid = ids[n - 1]
            except (ValueError, IndexError):
                await say(w("bad_number", lang, n=arg or "?"))
                return
            await self._open(ch, inc.chat, sid, inc)
            return
        sid = sid_thread or await asyncio.to_thread(store.bound, ch.id, inc.chat, inc.reply_to) \
            or (await asyncio.to_thread(store.last, ch.id, inc.chat)).get("sid")
        s = await asyncio.to_thread(svc.get_session, sid) if sid else None
        if not s:
            await say(w("no_session", lang))
            return
        if cmd == "stop":
            if s.get("state") != "running":
                await say(w("nothing_running", lang))
                return
            await asyncio.to_thread(svc.stop, sid)
            p = self._pending.pop(sid, None)
            if p is not None and p.task is not None:
                p.task.cancel()
            await say(w("stopped", lang), bind=sid)
        elif cmd == "status":
            await say(w("status", lang, title=s.get("title") or "…", where=topic_label(s.get("path") or ""),
                        state=s.get("state") or "idle"), bind=sid)
        elif cmd == "close":
            if s.get("state") == "running":            # its answer would land in a closed place (Telegram: the same)
                await say(w("stop_first", lang), bind=sid)
                return
            await asyncio.to_thread(svc.update_session, sid, archived=True)
            if not (sid_thread and places_on(ch)):     # in its place, the sync says it while closing it
                await say(w("archived", lang))
            self.sync.schedule(ch.id, 0.5)

    async def _open(self, ch: Channel, chat: str, sid: str, inc: Incoming | None = None,
                    thread: str | None = None) -> None:
        s = await asyncio.to_thread(_service().get_session, sid)
        if not s:
            return
        await _remember(store.set_last, ch.id, chat, sid)
        md = w("opened", _lang(), title=s.get("title") or "…")
        got = await self.sync.ensure_place(ch.id, sid) if ch.caps.threads and places_on(ch) else None
        if got:                                        # places on: the session goes on in its own place
            md = w("moved", _lang(), title=s.get("title") or "…",
                   place=ch.place_link(*got) or f"**{s.get('title') or '…'}**")
        await self.say(ch, chat, md, bind=sid, incoming=inc, thread=inc.thread if inc else thread)

    # ---- buttons -----------------------------------------------------------------------------
    async def button(self, ch: Channel, chat: str, user: str, data: str, sent: Sent | None = None,
                     incoming: Incoming | None = None) -> str:
        """A tap on a button (or a numbered answer). Returns a short text some apps show as a toast."""
        if not self._owner(ch.id, user):
            return "⛔"
        kind, _, rest = data.partition(":")
        if kind == "open":
            await self._open(ch, chat, rest, incoming, thread=sent.thread if sent else None)
            return "↩"
        if kind == "al":
            ev_id, _, action = rest.partition(":")
            from .. import feed
            try:
                ev = await asyncio.to_thread(feed.act, int(ev_id), action, ch.id)
            except Exception as e:  # noqa: BLE001
                err = str(getattr(e, "message", None) or e)[:180]
                if sent is None:                       # a numbered answer, or an app without toasts: say it
                    await self.say(ch, chat, w("error", _lang(), error=err), incoming=incoming,
                                   thread=incoming.thread if incoming else None)
                return err
            label = next((a.get("label") for a in (ev.get("actions") or []) if a.get("id") == action), action)
            if ch.caps.edit and sent is not None:
                await self.alert_update(ch.id, ev)
            elif not ch.caps.buttons or not ch.caps.edit:
                await self.say(ch, chat, w("choice_done", _lang(), label=ev.get("resolution") or label),
                               incoming=incoming, thread=incoming.thread if incoming else None)
            return "✓"
        if kind == "2fa":
            from .. import twofactor
            rid, _, answer = rest.partition(":")
            ok = await asyncio.to_thread(twofactor.answer_from_app, rid, answer == "ok", ch.id)   # config + feed: off the loop
            text = ("✅" if answer == "ok" else "⛔") if ok else "⌛"
            if ch.caps.edit and sent is not None:
                with contextlib.suppress(Exception):
                    await ch.edit(sent, text)
            else:
                await self.say(ch, chat, text, incoming=incoming)
            return text
        return ""

    # ---- notifications -----------------------------------------------------------------------
    def _targets(self, kind: str) -> list[tuple[Channel, str]]:
        """(app, its home conversation) of the apps on that take `kind`."""
        out = []
        for cid in CHANNELS:
            st = store.settings(cid)
            if st["enabled"] and st["home"] and st["notify"].get(kind):
                with contextlib.suppress(Exception):
                    out.append((self.channel(cid), st["home"]))
        return out

    async def report(self, kind: str, md: str, silent: bool = False) -> int:
        """A plain message into every app that takes `kind` (alerts | crons | system | agents): its place for that kind
        (places on: sync.REPORT_PLACE), else the home conversation. Returns how many apps got it."""
        n = 0
        for ch, home in self._targets(kind):
            chat, thread = await self.sync.report_place(ch, kind, home)
            n += bool(await self.say(ch, chat, md, thread=thread, silent=silent))
        return n

    def _alert_md(self, ev: dict) -> str:
        icon = {"error": "🚨", "warning": "⚠️", "success": "✅", "info": "ℹ️"}.get(ev.get("level") or "info", "ℹ️")
        body = str(ev.get("body") or "")
        md = f"{icon} **{ev.get('title') or ''}**" + (f"\n{body[:1500]}{'…' if len(body) > 1500 else ''}" if body else "")
        if ev.get("resolved") and ev.get("resolution"):
            md += f"\n✓ {ev['resolution']}"
        url = self._alert_url(ev)
        if url:
            md += f"\n[🌐 {w('web', _lang())}]({url})"
        return md

    @staticmethod
    def _alert_url(ev: dict) -> str:
        """A link to the page of the event, only where it is worth it: a question waiting for the owner (approval,
        review) or a problem (error, warning) that has a page, while it is not settled. Never for plain news."""
        url = str(ev.get("url") or "")
        if not url or ev.get("resolved"):
            return ""
        asks = str(ev.get("ref") or "").startswith(("approval:", "review:"))
        if not asks and (ev.get("level") or "info") not in ("error", "warning"):
            return ""
        if url.startswith("/") and not url.startswith("//"):
            return public_url(url)
        return url if url.startswith("https://") else ""

    def _alert_buttons(self, ev: dict, ch: Channel) -> list[list[Button]] | None:
        if ev.get("resolved"):
            return None
        row: list[Button] = []
        for act in (ev.get("actions") or [])[:4]:
            if not isinstance(act, dict) or not act.get("id") or act["id"] in ("open", "seen") or act.get("style") == "link":
                continue
            row.append(Button(str(act.get("label") or act["id"])[: ch.caps.button_chars], f"al:{ev['id']}:{act['id']}",
                              style=act.get("style") or "default"))
        return [row] if row else None

    async def alert(self, ev: dict) -> None:
        """A new event of the feed with its buttons (asks always go out; others follow the feed's rule)."""
        asks = str(ev.get("ref") or "").startswith(("approval:", "review:"))
        rule = ev.get("telegram") or "silent"
        if rule == "off" and not asks:
            return
        for ch, home in self._targets("alerts"):
            chat, thread = await self.sync.report_place(ch, "notifications", home)
            sent = await self.say(ch, chat, self._alert_md(ev), buttons=self._alert_buttons(ev, ch), thread=thread,
                                  silent=not (asks or rule == "loud"))
            if sent and ch.caps.edit:
                last = sent[-1]
                await _remember(store.note_alert, ch.id, ev.get("id"),       # a damaged app never stops the next
                                {"chat": last.chat, "msg_id": last.msg_id, "thread": last.thread})

    async def alert_update(self, cid: str | None, ev: dict) -> None:
        """An event changed (answered here or anywhere): its messages are edited (apps that edit)."""
        for ch in [self.channel(cid)] if cid else [ch for ch, _ in self._targets("alerts")]:
            if not ch.caps.edit:
                continue
            info = await asyncio.to_thread(store.alert_msg, ch.id, ev.get("id"))
            if not info:
                continue
            sent = Sent(str(info.get("msg_id")), str(info.get("chat")), info.get("thread"))
            md = mfmt.render(self._alert_md(ev), ch.caps.markdown, ch.caps.max_chars)[0]
            with contextlib.suppress(Exception):
                await ch.edit(sent, md, self._alert_buttons(ev, ch))
            if ev.get("resolved"):
                await _remember(store.note_alert, ch.id, ev.get("id"), None)


_core: Core | None = None


def core() -> Core:
    global _core
    if _core is None:
        _core = Core()
    return _core


def running() -> Core | None:
    """The core of this process when it runs (the server), else None (a CLI process, a cron run)."""
    c = _core
    return c if c is not None and c.loop is not None and not c.loop.is_closed() else None


def public_url(path: str = "") -> str:
    """https://<this server><path>, or "" when the server has no public HTTPS address (config `public_url`)."""
    base = (config.load_config().get("public_url") or "").rstrip("/")
    return base + path if base.startswith("https://") else ""


def hook_url(cid: str) -> str:
    """The webhook address a platform calls (WhatsApp Cloud API, LINE, Teams); "" without a public HTTPS address."""
    return public_url(f"/api/messaging/hook/{cid}")
