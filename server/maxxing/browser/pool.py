"""The running profiles of the Harness Browser: one Chromium per profile, started when someone needs it, asleep when
nobody does (`max_active_profiles` at once: the oldest unused one sleeps to make room).

Inside a profile's Chromium, tabs belong to navigators (navs.py): the person's, an agent's (all its runs), a
session's. A turn reaches its profile with a token (`turns/<session>.json`, written by the runner, removed when the
turn ends): its folder and profile come from that file, never from the request. Each turn gets its own
chrome-devtools-mcp (started on its first call, stopped when the turn ends or after CHILD_IDLE); it sees only the tabs
of its navigator (view.py). New tabs are made here, one at a time per profile (`create`), so each one lands in the
navigator that asked for it.

The person watching a navigator drives its tab shown; while they have a tab, Claude's commands on that tab wait (the
other tabs go on). Tabs unused for `tab_sleep_min` sleep (closed, kept in tabs/<profile>.json, woken by a click); a
profile stops after `idle_min` with nobody watching, no turn and no request, and its tabs come back asleep at the next
start.

A profile whose exit is down (exits.py): a tool call waits `exit_wait_s` for it, then answers that the exit is offline
(the session gets a card, the user a notification); it never goes out by this server's address unless the profile
says so (`on_exit_down: vps`).
"""
from __future__ import annotations

import asyncio
import base64
import contextlib
import json
import logging
import os
import random
import re
import secrets
import shutil
import stat
import time
from pathlib import Path
from typing import BinaryIO

from .. import browser, bus, config
from . import cdm, domains, exits, human as human_mod, keys, navs, replays, rules, unit
from .live import Watcher
from .proxy import Proxy
from .tabs import Tabs, public as tab_public
from .turns import check_turn, clear_turns, end_turn, read_turn, sites_of, turn_alive, write_turn  # noqa: F401 - used by the API
from .view import View

log = logging.getLogger("maxxing.browser")

WATCH_EVERY = 15.0
CHILD_IDLE = 300.0                     # a turn's tools stop after this long without a call
CONTROL_IDLE = 60.0                    # the person's hand on a tab lapses after this long without input
TAB_WAIT = 100.0                       # Claude's command on a tab the person has waits at most this long
TURN_END_SLEEP = 15 * 60.0             # a session's tabs sleep this long after its turn ended (if no new turn)
POPUP_S = 5.0                          # a page nobody opened, this soon after Claude's command on a tab: its popup
CLAUDE_BUSY = 15.0                     # Claude acted on a tab this recently: it is "using" it
EXIT_POLL = 10.0                       # a tool waiting for its exit checks it this often
TRAIL_MAX = 30                         # pages a person went to in a tab of a turn (told to Claude after)
PICTURE_MAX = 400_000                  # bytes of the picture given back to Claude with a hand-back
MEM_WARN, MEM_CRITICAL = 0.85, 0.92    # share of the server's memory (or of a browser's cap)
UPLOAD_MAX = 50 * 1024 * 1024          # one file the person gives to a page from the live view (read in memory)
CLAUDE_UPLOAD_MAX = 2 * 1024 * 1024 * 1024   # one file Claude gives to a page (upload_file: copied on disk, videos)
UPLOAD_KEEP = 6 * 3600                 # a staged copy older than this is removed at the next upload (pages read it at once)
UPLOAD_FREE_MIN = 1024 * 1024 * 1024   # disk left free after a copy
RETRY_SAFE = {"take_snapshot", "take_screenshot", "list_pages", "select_page", "wait_for", "get_console_message",
              "list_console_messages", "get_css_styles"}   # sent again on a new tools child if the old one died


def _session_running(sid: str) -> bool:
    from ..sessions import store
    try:
        m = store.read(sid)
    except Exception:  # noqa: BLE001 - unreadable: not running
        return False
    return bool(m and m.get("state") == "running")


class Turn:
    """A turn using a profile: its tools (chrome-devtools-mcp) and what it was told."""

    def __init__(self, sid: str, owner: str) -> None:
        self.sid, self.owner = sid, owner
        self.path = browser.owner_path(owner)
        self.secret = secrets.token_urlsafe(24)
        self.sites: list[str] | None = None             # what it may open (its turn file: _turn)
        self.child: cdm.Child | None = None
        self.lock = asyncio.Lock()
        self.starting = asyncio.Lock()                   # one tools child started at a time (calls come in parallel)
        self.last_call = time.time()
        self.told_at = time.time()
        self.started = time.time()                       # this use of the browser (a hidden line comes back on a new one)
        self.last_target: str | None = None
        self.mouse: dict[str, tuple[float, float]] = {}  # tab -> where the human-like hand left the pointer (human.py)
        self.nav = navs.of_turn(sid, owner)
        kind = "agent" if owner.startswith("agent:") else "session"
        self.by = {"kind": kind, "sid": sid, "path": self.path}
        if kind == "agent":
            self.by["name"] = self.path.rstrip("/").rsplit("/", 1)[-1]

    async def stop(self) -> None:
        if self.child is not None:
            with contextlib.suppress(Exception):
                await self.child.stop()
            self.child = None


class Browser:
    """One running profile."""

    def __init__(self, profile: dict, tabs: Tabs) -> None:
        self.pid = profile["id"]
        self.profile = profile                      # its settings at start
        self.tabs = tabs
        self.proc: asyncio.subprocess.Process | None = None
        self.ws_path = ""
        self.proxy: Proxy | None = None
        self.watcher: Watcher | None = None
        self.started = time.time()
        self.last_use = time.time()
        self.state = "starting"
        self.turns: dict[str, Turn] = {}
        self.control: dict[str, dict] = {}          # navigator -> {tab: targetId, vid, name, at}: the person's hand
        self.released = asyncio.Event()
        self.released.set()
        self.claude_at: dict[str, float] = {}       # targetId -> last command of a turn on it
        self.turn_ended: dict[str, float] = {}      # session navigator -> when its last turn ended
        self.trail: dict[str, list[dict]] = {}      # targetId -> pages the person went to
        tabs.recent = self._recent                  # whose is a page nobody opened (tabs.resolve)
        self.mem = 0
        self.last_input: dict[str, float] = {}      # navigator -> the person's last input in it
        self.create_lock = asyncio.Lock()           # one new tab at a time: each lands in its navigator
        self.display = "stream"                     # how it was started: "stream" (headless) or "vnc" (noVNC screen)
        self.level = ""                             # CPU priority given to its unit (unit.set_level)

    @property
    def run(self) -> Path:
        return browser.run_dir() / self.pid

    @property
    def data(self) -> Path:
        return browser.profile_dir(self.pid)

    def _recent(self) -> dict | None:
        """The tab Claude acted on a moment ago (POPUP_S), if any: a window that appears by itself right after is its."""
        now = time.time()
        near = [(at, tid) for tid, at in self.claude_at.items() if now - at < POPUP_S]
        return self.tabs.of_target(max(near)[1]) if near else None

    def busy(self) -> bool:
        """Someone uses it now: a turn, a viewer, the person's hand."""
        return bool(self.turns or (self.watcher and self.watcher.watched()) or self.control)


class Pool:
    def __init__(self) -> None:
        self.browsers: dict[str, Browser] = {}
        self._tabs: dict[str, Tabs] = {}
        self._start_lock = asyncio.Lock()
        self._task: asyncio.Task | None = None
        self.server_mem = (0, 0)

    def tabs(self, pid: str) -> Tabs:
        t = self._tabs.get(pid)
        if t is None:
            t = self._tabs[pid] = Tabs(pid)
            t.load()
        return t

    def running(self) -> list[Browser]:
        return [b for b in self.browsers.values() if b.state in ("starting", "running")]

    def get(self, pid: str) -> Browser | None:
        b = self.browsers.get(pid)
        return b if b and b.state == "running" else None

    # ---- lifecycle -------------------------------------------------------------------------------------------
    async def ensure(self, pid: str) -> Browser:
        p = browser.profile(pid)
        if p is None:
            raise browser.BrowserError(404, "no_profile", "No such browser profile")
        b = self.browsers.get(pid)
        if self._live(b):                           # already up: never wait behind another profile's start
            return b
        async with self._start_lock:
            b = self.browsers.get(pid)
            if self._live(b):
                return b
            if b:
                await self._stop_locked(pid, "restart")
            await self._make_room(pid)
            b = self.browsers[pid] = Browser(p, self.tabs(pid))
            try:
                await self._start(b)
            except BaseException:
                await self._stop_locked(pid, "failed")
                raise
        self._changed()
        return b

    @staticmethod
    def _live(b: Browser | None) -> bool:
        return bool(b and b.state == "running" and (b.proc is None or b.proc.returncode is None) and b.watcher
                    and b.watcher.cdp and not b.watcher.cdp.closed)

    async def _make_room(self, pid: str) -> None:
        """At most `max_active_profiles` running: the one unused for the longest sleeps; none free -> refused."""
        from . import asks
        limit = browser.settings()["max_active_profiles"]
        others = [b for b in self.running() if b.pid != pid]
        if len(others) < limit:
            return
        free = sorted((b for b in others if not b.busy() and not asks.pending_for_profile(b.pid)),
                      key=lambda b: b.last_use)
        if not free:
            raise browser.BrowserError(409, "too_many_profiles",
                                       f"{limit} browser profiles are in use right now (Settings -> Features -> Harness Browser): "
                                       "try again when one is free")
        await self._stop_locked(free[0].pid, "to make room for another profile")

    async def _start(self, b: Browser) -> None:
        av = await asyncio.to_thread(unit.available)
        if not av["ok"]:
            raise browser.BrowserError(503, "unavailable", "The browser is not set up on this server (missing: "
                                       + ", ".join(av["missing"]) + "). Run `maxxing browser setup` as root.")
        s = browser.settings()
        b.display = await asyncio.to_thread(browser.display)   # ONE browser: a real window once its screen is installed
        downloads = (config.workspace() / "downloads" / "browser") if s["downloads"] else None
        await asyncio.to_thread(browser.migrate)
        await asyncio.to_thread(unit.prepare_dirs, b.data, b.run, downloads)
        ids = unit.user_ids()
        b.proxy = Proxy(b.run / "proxy.sock", ids[1] if ids and not unit._direct() else None,
                        upstream=lambda: self._upstream(b.pid))
        await b.proxy.start()
        if unit._direct():                          # no unit: Chromium sees the real folder
            root = str(b.run / "uploads") + "/"
            if root not in rules.UPLOAD_ROOTS:
                rules.UPLOAD_ROOTS.append(root)
        b.proc = await unit.start(b.pid, b.data, b.run, rules.policy(s["downloads"], s["search"]), downloads,
                                  **({"display": "vnc"} if b.display == "vnc" else {}))
        b.ws_path = await unit.ready(b.run, b.proc, b.pid)
        b.watcher = Watcher(b.run / "cdp.sock", b.ws_path, b.tabs)
        b.watcher.on_state = self._changed
        b.watcher.on_move = lambda tid, url, title: self._moved(b, tid, url, title)
        b.watcher.may_follow = lambda tid: self._may_follow(b, tid)
        if b.display == "vnc":
            from . import vnc
            b.watcher.vnc = vnc.Layout(b.watcher, run=b.run)
        await b.watcher.start()
        if unit._direct():                          # no managed policy in this mode: downloads off, or to their folder
            await b.watcher.cdp.call("Browser.setDownloadBehavior", unit.download_behavior(downloads),
                                     own=True)   # blocked for every client, not for us
        b.state = "running"
        b.last_use = time.time()
        self.server_mem = await asyncio.to_thread(unit.server_memory)
        await self._level(b)

    def _upstream(self, pid: str) -> tuple[str | None, exits.Upstream | None]:
        """For the proxy (in a thread): where this profile's connections go now."""
        p = browser.profile(pid)
        if not p or p["exit"] == browser.DIRECT:
            return None, None
        e = exits.get(p["exit"])
        if e is None:                               # its exit is gone (config edited by hand): never direct by itself
            if p["on_exit_down"] == "vps":
                return None, None
            raise exits.ExitDown(f"the exit {p['exit']!r} of this profile no longer exists")
        if p["on_exit_down"] == "vps" and e["type"] == "proxy" and (exits.runtime().state.get(e["id"]) or {}).get("ok") is False:
            return None, None                       # a proxy is never found down here, only by its check
        try:
            return e["id"], exits.runtime().upstream(e)
        except exits.ExitDown:
            if p["on_exit_down"] == "vps":
                return None, None
            raise

    async def stop(self, pid: str, why: str = "", only: Browser | None = None) -> None:
        """only: stop that browser, not one started again for this profile while the caller waited."""
        async with self._start_lock:
            if only is not None and self.browsers.get(pid) is not only:
                return
            await self._stop_locked(pid, why)
        self._changed()

    async def _stop_locked(self, pid: str, why: str) -> None:
        b = self.browsers.pop(pid, None)
        if not b:
            return
        b.state = "stopped"
        b.released.set()
        try:
            for t in list(b.turns.values()):
                await t.stop()
            if b.watcher is not None:
                with contextlib.suppress(Exception):
                    await b.watcher.stop()
            try:
                await unit.stop(b.pid, b.proc, b.run)
            except Exception:  # noqa: BLE001
                log.exception("stopping the browser")
        except asyncio.CancelledError:              # cut short (the server stops): nothing of it stays running
            self._kill_now(b)
            raise
        finally:
            if b.proxy:
                b.proxy.close()
        if b.proxy:
            await b.proxy.stop()
        b.tabs.all_asleep()
        await asyncio.to_thread(b.tabs.save)
        log.info("Harness Browser profile %s stopped (%s)", pid, why or "asked")

    async def stop_other_display(self, display: str) -> None:
        """The screen was installed: the running profiles shown another way that nobody uses stop (their next use
        starts them with it). Checked again under the start lock: one that got busy or started meanwhile stays."""
        from . import asks

        def idle(b: Browser) -> bool:
            return b.state == "running" and b.display != display and not b.busy() \
                and not asks.pending_for_profile(b.pid)
        for b in [b for b in self.running() if idle(b)]:
            async with self._start_lock:
                if self.browsers.get(b.pid) is not b or not idle(b):
                    continue
                await self._stop_locked(b.pid, "its screen was installed")
            self._changed()

    @staticmethod
    def _kill_now(b: Browser) -> None:
        """At once, without waiting: its tools children, the browser, and its proxy stops listening."""
        for t in list(b.turns.values()):
            proc = getattr(t.child, "proc", None)
            if proc is not None and proc.returncode is None:
                with contextlib.suppress(ProcessLookupError):
                    proc.kill()
        unit.kill_now(b.pid, b.proc)
        if b.proxy:
            b.proxy.close()

    async def stop_all(self) -> None:
        """Every profile at once (the server gives them one deadline): a slow one never keeps the others running.
        Cut short while a start holds the lock (up to READY_TIMEOUT): every profile is killed without it."""
        try:
            await self._start_lock.acquire()
        except asyncio.CancelledError:
            for pid in list(self.browsers):
                b = self.browsers.pop(pid)
                b.state = "stopped"
                b.released.set()
                self._kill_now(b)
            raise
        try:
            await asyncio.gather(*(self._stop_locked(pid, "server stops") for pid in list(self.browsers)),
                                 return_exceptions=True)
        finally:
            self._start_lock.release()
        self._changed()

    def by_secret(self, pid: str, secret: str) -> tuple[Browser, Turn] | None:
        b = self.browsers.get(pid)
        if not b or not secret:
            return None
        import hmac
        for t in b.turns.values():
            if hmac.compare_digest(t.secret.encode(), secret.encode()):
                return b, t
        return None

    def _changed(self) -> None:
        with contextlib.suppress(Exception):
            bus.invalidate("browser")

    async def _level(self, b: Browser) -> None:
        """CPU priority of its unit: first while someone watches it or Claude acts in it, last while nobody does."""
        if b.state != "running":
            return
        watched = bool(b.watcher and b.watcher.watched()) or bool(b.control)
        acting = any(t.lock.locked() or time.time() - t.last_call < CLAUDE_BUSY for t in b.turns.values())
        level = "live" if watched or acting else "background"
        if level != b.level:
            b.level = level
            await asyncio.to_thread(unit.set_level, b.pid, level, b.proc)

    # ---- the watcher -----------------------------------------------------------------------------------------
    def watch(self) -> None:
        if self._task is None or self._task.done():
            self._task = asyncio.get_running_loop().create_task(self._loop())
        exits.runtime().watch()

    async def _loop(self) -> None:
        while True:
            await asyncio.sleep(WATCH_EVERY)
            try:
                await self.tidy()
            except Exception:  # noqa: BLE001
                log.exception("browser watcher")

    async def tidy(self) -> None:
        self.server_mem = await asyncio.to_thread(unit.server_memory)
        for pid in list(self.browsers):
            b = self.browsers.get(pid)
            if b:
                try:
                    await self._tidy(b)
                except Exception:  # noqa: BLE001 - one profile's error never leaves the others running
                    log.exception("browser watcher: profile %s", pid)
        await self._close_sessions()
        for t in self._tabs.values():
            await asyncio.to_thread(t.save)

    async def _tidy(self, b: Browser) -> None:
        if b.state != "running":
            return
        s = browser.settings()
        p = browser.profile(b.pid, s)
        now = time.time()
        dead = (b.proc is not None and b.proc.returncode is not None) or \
            (b.proc is None and not await unit.unit_active(b.pid)) or not (b.watcher and b.watcher.cdp) \
            or b.watcher.cdp.closed
        if dead:
            return await self.stop(b.pid, "the browser stopped", only=b)
        if not browser.feature_on() or p is None:
            return await self.stop(b.pid, "turned off" if p else "its profile was deleted")
        for sid, t in list(b.turns.items()):
            ended = not await asyncio.to_thread(turn_alive, sid)
            if not ended:                       # the folder moved to another profile: its next turn uses that browser
                f = await asyncio.to_thread(read_turn, sid)
                ended = f is not None and (f.get("profile") or browser.MAIN) != b.pid
            if ended or (now - t.last_call > CHILD_IDLE and not t.lock.locked()):
                await t.stop()
                b.turns.pop(sid, None)
                self._changed()
                if ended and navs.kind(t.nav) == "session":
                    b.turn_ended[t.nav] = now
        for nav, at in list(b.turn_ended.items()):
            if any(x.nav == nav for x in b.turns.values()):
                b.turn_ended.pop(nav, None)                 # a new turn uses it again
            elif now - at > TURN_END_SLEEP and await self._sleep_turn_tabs(b, nav):
                b.turn_ended.pop(nav, None)
        for nav, c in list(b.control.items()):
            if now - c["at"] > CONTROL_IDLE:
                self._release(b, nav)
        if self._unused(b, s, now):
            async with self._start_lock:                # another profile's start may hold it: a turn may take it meanwhile
                if self.browsers.get(b.pid) is not b or not self._unused(b, s, time.time()):
                    return
                await self._stop_locked(b.pid, "unused")
            return self._changed()
        b.mem = await asyncio.to_thread(unit.memory_current, b.pid, b.proc)
        await self._level(b)
        await self._sleep_tabs(b, s, now)

    @staticmethod
    def _unused(b: Browser, s: dict, now: float) -> bool:
        from . import asks
        return not b.busy() and not asks.pending_for_profile(b.pid) and now - b.last_use > s["idle_min"] * 60

    async def _sleep_turn_tabs(self, b: Browser, nav: str) -> bool:
        """A session's turn ended TURN_END_SLEEP ago: its tabs sleep (a page left running - a 3D render, a video -
        would keep the CPU busy). They stay in the list; the next turn opens them again. Not while the person
        watches or drives that navigator, nor while another turn of it runs (False: try again later)."""
        if navs.kind(nav) != "session":
            return True
        if not b.watcher or b.control.get(nav) or b.watcher.watched(nav) or any(x.nav == nav for x in b.turns.values()):
            return False
        sid = nav.split(":", 1)[1]
        f = await asyncio.to_thread(read_turn, sid)
        elsewhere = f is not None and (f.get("profile") or browser.MAIN) != b.pid   # the folder moved to another profile
        if not elsewhere and await asyncio.to_thread(_session_running, sid):
            return False                # a new turn that has not used the browser yet: its pages may be in use
        going = b.tabs.awake(nav)
        for tab in going:
            await b.watcher.close_tab(tab["target"], sleep=True)
        if going:
            log.info("Harness Browser %s: %d tab(s) of %s asleep (turn ended)", b.pid, len(going), nav)
            self._changed()
        return True

    async def _close_sessions(self) -> None:
        """A session's navigator is temporary: once the session has had no turn on it for `idle_min`, its tabs are
        closed (the profile's journal keeps a line of what it did)."""
        idle = browser.settings()["idle_min"] * 60
        now = time.time()
        for prof in browser.profiles():
            pid = prof["id"]
            tabs = self.tabs(pid)
            b = self.browsers.get(pid)
            for nav in list(tabs.navs()):
                if navs.kind(nav) != "session":
                    continue
                if b and (any(t.nav == nav for t in b.turns.values()) or b.control.get(nav)
                          or (b.watcher and b.watcher.watched(nav))):
                    continue
                if now - max((t["used"] for t in tabs.of_nav(nav)), default=0) > idle:
                    log.info("Harness Browser %s: the tabs of %s closed (session idle)", pid, nav)
                    await self.drop_nav(pid, nav)

    def mem_level(self, b: Browser | None = None) -> str:
        used, total = self.server_mem
        share = used / total if total else 0.0
        mine_ = max(((x.mem / unit.MEMORY_MAX_BYTES) for x in ([b] if b else self.running()) if x.mem), default=0.0)
        top = max(share, mine_)
        return "critical" if top >= MEM_CRITICAL else "warn" if top >= MEM_WARN else "ok"

    async def _sleep_tabs(self, b: Browser, s: dict, now: float, force: int = 0) -> int:
        """Tabs unused for tab_sleep_min, above max_tabs, or (memory critical / force) the oldest ones, go to sleep."""
        if not b.watcher:
            return 0
        keep = b.watcher.shown() | {c["tab"] for c in b.control.values()}
        tabs = b.tabs
        candidates = [t for t in tabs.awake() if t["target"] not in keep
                      and now - b.claude_at.get(t["target"], 0) > CLAUDE_BUSY]
        candidates.sort(key=lambda t: max(t["used"], b.claude_at.get(t["target"], 0)))
        going: list[dict] = []
        for t in candidates:
            last = max(t["used"], b.claude_at.get(t["target"], 0))
            blank = not str(t["url"]).startswith(("http://", "https://"))
            if now - last > s["tab_sleep_min"] * 60 or (blank and now - last > 120 and len(tabs.awake()) > 1):
                going.append(t)
        over = len(tabs.awake()) - len(going) - s["max_tabs"]
        rest = [t for t in candidates if t not in going]
        if over > 0:
            going += rest[:over]
        if force or self.mem_level(b) == "critical":
            rest = [t for t in candidates if t not in going]
            going += rest[:force or 1]
        for t in going:
            await b.watcher.close_tab(t["target"], sleep=True)
        if going:
            log.info("Harness Browser %s: %d tab(s) asleep", b.pid, len(going))
            self._changed()
        return len(going)

    # ---- a tool call of a turn -------------------------------------------------------------------------------
    async def call(self, sid: str, name: str, args: dict) -> dict:
        turn = read_turn(sid)
        if not turn:
            return _error("This turn has no browser (it ended, or the browser is off for this folder).")
        owner, pid = turn["owner"], turn.get("profile") or browser.MAIN
        on = browser.active_for(browser.owner_path(owner))
        if not on:
            return _error("The browser is off for this folder (its settings, or Settings -> Features).")
        shipped = cdm.shipped_tools()
        if name in cdm.BLOCKED_TOOLS or shipped and name not in {t.get("name") for t in cdm.offered(shipped)}:
            return _error(f"Unknown browser tool {name}")
        p = browser.profile(pid)
        if p is None:
            return _error("The browser profile of this turn was deleted.")
        args = cdm.clean_args(args, name)
        sites = sites_of(turn)
        why = rules.page_refusal(args.get("url"), sites) if isinstance(args.get("url"), str) else None
        if why:
            await asyncio.to_thread(domains.blocked, owner, args.get("url"), sites)   # its owner may add it
            await asyncio.to_thread(replays.log_action, pid,
                                    {"at": time.time(), "session": sid, "nav": navs.of_turn(sid, owner), "tool": name,
                                     "args": replays.summary(name, args), "ok": False, "refused": why[:200]})
            return _error(why)
        down = await self.exit_ready(p, sid, owner)
        if down:
            return _error(down)
        t0 = time.time()
        try:
            b = await self.ensure(pid)
            t = await self._turn(b, sid, owner, sites)
        except browser.BrowserError:
            raise
        except (RuntimeError, OSError, asyncio.TimeoutError) as e:
            log.warning("the browser did not start for %s: %s", sid, e)
            return _error(f"The browser did not start: {e}")
        b.last_use = t.last_call = time.time()
        # the human-like driving (human.py), asked by the call itself (`human: true`, no setting): click / hover / drag
        # by the pointer's travel, fields typed key by key unless the call says "fast"
        human = args.get("human") is True and name in cdm.HUMAN_TOOLS
        args = {k: v for k, v in args.items() if k != "human"} if "human" in args else args
        keyed = cdm.keyed(name, args) or (human and name in ("fill", "fill_form") and args.get("mode") != "fast")
        handed = human and name in human_mod.TOOLS
        # type_text "fast" with a uid: the field is clicked first (the tools child's type_text has no uid)
        click_first = args.get("uid") if name == "type_text" and not keyed else None
        if not keyed:
            args = cdm.child_args(name, args)
        staged: list[str] | None = None
        asked_before: dict = {}
        if name == cdm.UPLOAD_TOOL and "filePaths" in args:
            # every file is copied into the profile's uploads folder (the only files the relay lets reach a page):
            # the page gets the copy, by path, never the bytes through the DevTools protocol
            raw = args["filePaths"]
            if not isinstance(raw, list) or not raw or len(raw) > 20 or not all(isinstance(x, str) for x in raw):
                return _error("filePaths: give 1 to 20 file paths.")
            if not str(args.get("uid") or ""):          # checked before any copy (a video is big)
                return _error(UPLOAD_NO_UID)
            staged = []
            try:
                for x in raw:
                    staged.append(await asyncio.to_thread(claude_file, b, t.path, x))
            except browser.BrowserError as e:
                unstage(b, staged)                      # the copies already made go: nothing was given
                return _error(e.message)
            except BaseException:
                unstage(b, staged)
                raise
            args = {**args, "filePaths": staged}
            asked_before = {k: dict(v) for k, v in b.watcher.choosers.items()} if b.watcher else {}
            # done by Harness, never by the tools child: it gets no file path at all (its own path checks stay on).
            # A click on the field or the button opens the page's file picker, which the watcher catches and fills.
        if name == cdm.UPLOAD_TOOL and staged is None:   # never the child's own upload_file
            return _error("upload_file: give filePaths, the files of your folder to give to the page.")
        told = trail_text(self._untold(b, t))
        ok = False
        given = {"files": False}                        # upload_file: the page may read the copies (kept)
        try:
            async with t.lock:
                await self._level(b)
                try:
                    if staged is not None:              # upload_file: by Harness (_upload), never by the child
                        res = await self._upload(b, t, str(args.get("uid") or ""), staged, asked_before,
                                                 snapshot=args.get("includeSnapshot") is True, handed=given)
                    elif keyed:                         # real key presses, sent by us (keys.py)
                        res = await self._keyed(b, t, name, args, human=human)
                    else:
                        # None: the hand leaves it to the tools child (an element in a frame, covered, out of reach)
                        res = await self._human(b, t, name, args) if handed else None
                        if res is None and isinstance(click_first, str) and click_first:
                            r = await t.child.call("tools/call", {"name": "click",   # type: ignore[union-attr]
                                                                  "arguments": {"uid": click_first}})
                            res = r if r.get("isError") else None
                        if res is None:
                            res = await t.child.call("tools/call", {"name": name, "arguments": args})  # type: ignore[union-attr]
                except RuntimeError as e:
                    if t.child and t.child.alive:
                        raise
                    await t.stop()
                    if staged is not None:              # its uid belonged to the tools that stopped
                        return _error("The browser tools restarted: take_snapshot, then upload_file again with the "
                                      "new uid.")
                    if not isinstance(e, cdm.NotSent) and name not in RETRY_SAFE:
                        return _error(f"The browser tools stopped during {name}: it may have been done. "
                                      "Look at the page (take_snapshot) before doing it again.")
                    t = await self._turn(b, sid, owner, sites)
                    res = await t.child.call("tools/call", {"name": name, "arguments": args})  # type: ignore[union-attr]
            ok = not res.get("isError")
            res = _explain(res, b, sites)
            if ok and name == "new_page":
                await self._drop_blank(b, t)
            extra = []
            if sites is not None:
                extra += await self._keep_to(b, t, sites)
            if told:
                extra.append("[Harness Maxxing] Since your last action, the person drove a tab of yours: " + told)
            content = list(res.get("content") or [])
            if name == "list_pages":
                content += self._tabs_note(b, t)
            if extra:
                content = [{"type": "text", "text": x} for x in extra] + content
            return {**res, "content": content}
        except (asyncio.TimeoutError, RuntimeError) as e:
            return _error(f"Browser: {e or 'timed out'}")
        finally:
            if staged and not given["files"]:
                unstage(b, staged)
            b.last_use = t.last_call = time.time()
            page = ""
            if t.last_target and b.watcher and t.last_target in b.watcher.pages:
                page = b.watcher.pages[t.last_target].get("url") or ""
            await asyncio.to_thread(replays.log_action, pid,
                                    {"at": t0, "session": sid, "nav": t.nav, "tool": name,
                                     "args": replays.summary(name, args),
                                     "ok": ok, "ms": int((time.time() - t0) * 1000), "page": replays.page(page)})
            self._changed()

    async def _human(self, b: Browser, t: Turn, name: str, args: dict) -> dict | None:
        """click, hover and drag asked with `human: true` (human.py): the pointer travels to the element (the wheel
        first when it is out of sight), then presses, as a person's hand does. The answers are the tools child's own
        words. None = the child does it its usual way: an element in a frame, covered by another, of no size, or
        the page not ready. Called with t.lock held."""
        if not b.watcher or not b.watcher.cdp or t.child is None:
            return None
        child, cdp = t.child, b.watcher.cdp

        async def script(fn: str, uid: str) -> object:
            """evaluate_script on the element of a uid; its JSON answer (None when it failed)."""
            r = await child.call("tools/call", {"name": "evaluate_script", "arguments": {"function": fn, "args": [uid]}})
            text = "".join(c.get("text", "") for c in r.get("content") or [] if c.get("type") == "text")
            if r.get("isError") or "```json" not in text:
                return None
            with contextlib.suppress(ValueError):
                return json.loads(text.split("```json", 1)[1].split("```", 1)[0])
            return None

        def seen(box: object) -> bool:
            return (isinstance(box, dict) and 4 <= box["y"] + box["h"] / 2 <= box["vh"] - 4
                    and 4 <= box["x"] + box["w"] / 2 <= box["vw"] - 4)

        async def reach(hand: human_mod.Hand, uid: object) -> tuple[float, float] | None:
            """Brings the element of `uid` in sight (the wheel, notch after notch) and gives the point to aim at."""
            if not isinstance(uid, str) or not uid:
                return None
            box = await script(human_mod.BOX_FN, uid)
            if not isinstance(box, dict) or not box.get("top") or box["w"] < 1 or box["h"] < 1:
                return None
            for _ in range(8):
                if seen(box):
                    break
                before = box["y"]
                await hand.wheel(box["y"] + box["h"] / 2 - box["vh"] * random.uniform(0.38, 0.58))
                box = await script(human_mod.BOX_FN, uid)
                if not isinstance(box, dict):
                    return None
                if abs(box["y"] - before) < 2:          # the wheel does not move it (a list of its own, a fixed bar)
                    await script(human_mod.SCROLL_FN, uid)
                    box = await script(human_mod.BOX_FN, uid)
                    break
            if not seen(box):
                return None
            x, y = human_mod.point_in(box)              # type: ignore[arg-type]
            return (x, y) if await script(human_mod.hit_fn(x, y), uid) is True else None

        tid = t.last_target or b.watcher.front(t.nav)
        if not tid:
            return None
        try:
            s = await b.watcher._session(tid)
            hand = human_mod.Hand(cdp, s, t.mouse.get(tid))
            if name == "drag":
                a = await reach(hand, args.get("from_uid"))
                if a is None:
                    return None
                # the target must be in sight with the source: a drag does not turn the wheel on its way
                box = await script(human_mod.BOX_FN, str(args.get("to_uid") or ""))
                if not isinstance(box, dict) or not box.get("top") or not seen(box) or box["w"] < 1 or box["h"] < 1:
                    return None
                await hand.drag(a, human_mod.point_in(box))
                said = "Successfully dragged an element"
            else:
                at = await reach(hand, args.get("uid"))
                if at is None:
                    return None
                if name == "hover":
                    await hand.move(*at)
                    said = "Successfully hovered over the element"
                else:
                    await hand.click(*at, count=2 if args.get("dblClick") else 1)
                    said = "Successfully double clicked on the element" if args.get("dblClick") else \
                        "Successfully clicked on the element"
            if hand.pos:
                t.mouse[tid] = hand.pos
                for k in [k for k in t.mouse if k not in b.watcher.pages]:
                    t.mouse.pop(k, None)
        except (RuntimeError, asyncio.TimeoutError) as e:
            return _error(f"The pointer stopped on its way: {e or 'timed out'}. Take a snapshot to see the page.")
        if name != "hover":                             # what the action started (a page that loads) settles
            await asyncio.sleep(0.25)
            for _ in range(32):
                with contextlib.suppress(Exception):
                    r = await cdp.call("Runtime.evaluate", {"expression": "document.readyState", "returnByValue": True},
                                       session=s, timeout=3)
                    if (r.get("result") or {}).get("value") in ("complete", "interactive"):
                        break
                await asyncio.sleep(0.25)
        content = [{"type": "text", "text": said}]
        if args.get("includeSnapshot"):
            snap = await child.call("tools/call", {"name": "take_snapshot", "arguments": {}})
            content += list(snap.get("content") or [])
        return {"content": content}

    async def _keyed(self, b: Browser, t: Turn, name: str, args: dict, human: bool = False) -> dict:
        """type_text (by default), fill and fill_form with mode "keys": every character is a real key press sent
        through the live view's session of the tab (keys.Typist), so pages that listen to the keys see them. The
        field is clicked first (the tools child, by its uid); selects, checkboxes and files stay with fill.
        Called with t.lock held."""
        if not b.watcher or not b.watcher.cdp:
            return _error("The browser is not ready: try again in a moment.")
        child = t.child

        async def tool(tool_name: str, arguments: dict) -> dict:
            if human and tool_name == "click":          # the field is clicked by the human-like hand
                r = await self._human(b, t, "click", arguments)
                if r is not None:
                    return r
            return await child.call("tools/call", {"name": tool_name, "arguments": arguments})  # type: ignore[union-attr]

        async def script(fn: str, uid: str) -> object:
            """evaluate_script on the element of a uid; its JSON answer (None when it failed)."""
            r = await tool("evaluate_script", {"function": fn, "args": [uid]})
            text = "".join(c.get("text", "") for c in r.get("content") or [] if c.get("type") == "text")
            if r.get("isError") or "```json" not in text:
                return None
            with contextlib.suppress(ValueError):
                return json.loads(text.split("```json", 1)[1].split("```", 1)[0])
            return None

        try:
            delay = int(args.get("delayMs", human_mod.TYPE_DELAY_MS if human else 40))
        except (TypeError, ValueError):
            return _error("delayMs: a number of milliseconds (0 to 1000).")

        async def typist() -> tuple[keys.Typist, str]:
            # the tab the tools child acts on (its last target), else the one in front
            tid = t.last_target or b.watcher.front(t.nav)        # type: ignore[union-attr]
            if not tid:
                raise RuntimeError("no page to type in")
            s = await b.watcher._session(tid)                   # type: ignore[union-attr]
            return keys.Typist(b.watcher.cdp, s, delay, human=human), s      # type: ignore[union-attr]

        async def focused_kind(s: str) -> str:
            r = await b.watcher.cdp.call("Runtime.evaluate", {"expression": keys.FOCUSED_JS,  # type: ignore[union-attr]
                                                               "returnByValue": True}, session=s, timeout=5)
            return str((r.get("result") or {}).get("value") or "none")

        async def into(uid: str, value: str, clear: bool) -> str | None:
            """Clicks the field of `uid`, clears it (or puts the caret at its end), types `value`. An error text."""
            kind = await script(keys.KIND_FN, uid)
            if kind not in ("line", "multiline"):
                return "other"
            r = await tool("click", {"uid": uid})
            if r.get("isError"):
                return "Could not click the field " + uid + ": " + "".join(
                    c.get("text", "") for c in r.get("content") or [] if c.get("type") == "text")[:300]
            had = await script(keys.caret_fn(clear), uid)
            ty, _ = await typist()
            if clear and isinstance(had, int) and had > 0:
                await ty.press("Backspace")                    # the selected text goes, as a person removes it
            await ty.type(value, multiline=kind == "multiline")
            return None

        try:
            if name == "type_text":
                text = args.get("text")
                if not isinstance(text, str) or len(text) > 10_000:
                    return _error("text: the text to type (10,000 characters at most).")
                uid = args.get("uid")
                if isinstance(uid, str) and uid:
                    r = await tool("click", {"uid": uid})
                    if r.get("isError"):
                        return r
                    await script(keys.caret_fn(False), uid)
                ty, s = await typist()
                kind = await focused_kind(s)
                n = await ty.type(text, multiline=kind == "multiline")
                msg = f"Typed {n} characters as key presses"
                if kind == "none":                              # pages that listen to the keys of the whole page
                    msg += " (no field had the focus: the keys went to the page; give a uid to type in a field)"
                if ty.fallbacks:
                    msg += f" ({ty.fallbacks} without a key, inserted as text)"
                if isinstance(args.get("submitKey"), str) and args["submitKey"]:
                    r = await tool("press_key", {"key": args["submitKey"]})
                    if r.get("isError"):
                        return r
                    msg += f", then pressed {args['submitKey']}"
                return {"content": [{"type": "text", "text": msg + "."}]}
            elements = ([{"uid": args.get("uid"), "value": args.get("value")}] if name == "fill"
                        else args.get("elements"))
            if not isinstance(elements, list) or not elements:
                return _error("Nothing to fill.")
            done: list[str] = []
            for e in elements:
                uid, value = (e or {}).get("uid"), (e or {}).get("value")
                if not isinstance(uid, str) or not isinstance(value, str):
                    return _error("Each element needs a uid and a value.")
                err = await into(uid, value, clear=True)
                if err == "other":                              # a select, a checkbox...: the usual fill
                    r = await tool("fill", {"uid": uid, "value": value})
                    if r.get("isError"):
                        return _error(f"{uid}: " + "".join(c.get("text", "") for c in r.get("content") or []
                                                           if c.get("type") == "text")[:300]
                                      + (f" (already filled: {', '.join(done)})" if done else ""))
                elif err:
                    return _error(err + (f" (already filled: {', '.join(done)})" if done else ""))
                done.append(uid)
            return {"content": [{"type": "text", "text": f"Filled {', '.join(done)} with real key presses "
                                                         "(text fields; the others the usual way). "
                                                         "Take a snapshot to check."}]}
        except (RuntimeError, asyncio.TimeoutError) as e:
            return _error(f"Typing stopped: {e or 'timed out'}. Take a snapshot to see what was typed.")

    async def _upload(self, b: Browser, t: Turn, uid: str, staged: list[str], before: dict, snapshot: bool = False,
                      handed: dict | None = None) -> dict:
        """upload_file, done here so that the tools child never gets a file path (it keeps its own path checks, and
        the staged copies only exist inside the browser's unit): a click on `uid` (the <input type=file> or the
        button / zone that opens the picker) opens the page's file picker, which the watcher catches and fills with
        the staged copies. A click that opens nothing (a styled zone over a hidden <input>): the page's only file
        field gets them; a click that failed (a uid gone with the page) gives nothing. handed["files"]: the page was
        given the copies (they stay). Called with t.lock held."""
        handed = {} if handed is None else handed
        if not b.watcher or not b.watcher.cdp or t.child is None:
            return _error("The browser is not ready: try again.")
        if not uid:
            return _error(UPLOAD_NO_UID)
        tid = t.last_target or b.watcher.front(t.nav)
        if tid:
            with contextlib.suppress(Exception):
                await b.watcher._session(tid)          # attached = its file pickers are caught
        res = await t.child.call("tools/call", {"name": "click", "arguments": {"uid": uid}})
        if res.get("isError"):                          # never another field than the one asked for
            return res
        out = await self._chooser_upload(b, t, staged, before, None, handed)
        if out is None:
            out = await self._only_file_field(b, t, staged, handed)
        if out is None:
            return _error("No file picker opened: give the uid of the file field itself, or of the button that opens "
                          "the picker (take_snapshot to find it).")
        if snapshot and not out.get("isError"):
            snap = await t.child.call("tools/call", {"name": "take_snapshot", "arguments": {}})
            out = {**out, "content": [*out["content"], *(snap.get("content") or [])]}
        return out

    async def _only_file_field(self, b: Browser, t: Turn, staged: list[str], handed: dict | None = None) -> dict | None:
        """The files go to the page's only <input type=file> (hidden ones too, as many pages have), None when the
        page has none or several (then the uid of the right button is needed). The relay still checks the paths."""
        tid = t.last_target or (b.watcher.front(t.nav) if b.watcher else None)
        if not tid or not b.watcher or not b.watcher.cdp:
            return None
        cdp = b.watcher.cdp
        try:
            s = await b.watcher._session(tid)
            doc = await cdp.call("DOM.getDocument", {"depth": 0}, session=s, timeout=5)
            q = await cdp.call("DOM.querySelectorAll", {"nodeId": doc["root"]["nodeId"],
                                                        "selector": "input[type=file]"}, session=s, timeout=5)
            nodes = q.get("nodeIds") or []
            if len(nodes) != 1:
                return None
            attrs = (await cdp.call("DOM.getAttributes", {"nodeId": nodes[0]}, session=s, timeout=5)).get("attributes") or []
            multiple = "multiple" in attrs[::2]
            kept = staged if multiple else staged[:1]
            if handed is not None:
                handed["files"] = True
            await cdp.call("DOM.setFileInputFiles", {"files": kept, "nodeId": nodes[0]}, session=s, timeout=15)
        except Exception as e:  # noqa: BLE001 - a page that changed meanwhile
            log.info("Harness Browser %s: upload to the file field failed: %s", b.pid, e)
            return None
        note = "" if len(kept) == len(staged) else " This field takes one file: only the first was given."
        return {"content": [{"type": "text", "text": f"File field filled with {', '.join(kept)}.{note} "
                                                     "Take a snapshot to check the page shows it."}]}

    async def _chooser_upload(self, b: Browser, t: Turn, staged: list[str], before: dict, res: dict | None,
                              handed: dict | None = None) -> dict | None:
        """upload_file on a button that opens the file picker: the live view intercepts every picker (for the person),
        so chrome-devtools-mcp never sees it. The picker this click opened (a new one in the watcher) gets the files."""
        if not b.watcher:
            return res
        for _ in range(10):                             # the event may land just after the tool gave up
            c = b.watcher.chooser_of(t.nav)
            if c and before.get(c["tid"]) != {"node": c["node"], "multiple": c["multiple"]}:
                break
            await asyncio.sleep(0.2)
        else:
            return res
        if handed is not None:
            handed["files"] = True
        try:
            await b.watcher.give_files(t.nav, staged)
        except (RuntimeError, asyncio.TimeoutError) as e:
            return _error(f"The page opened its file picker but did not take the files: {e}")
        kept = staged if c["multiple"] else staged[:1]
        note = "" if len(kept) == len(staged) else " This picker takes one file: only the first was given."
        return {"content": [{"type": "text", "text": f"File picker filled with {', '.join(kept)}.{note} "
                                                     "Take a snapshot to check the page shows it."}]}

    async def _keep_to(self, b: Browser, t: Turn, sites: list[str]) -> list[str]:
        """A sandboxed agent's tabs stay on its domains: a page it reached another way (a link, a redirect, a script)
        goes back to a blank page; what to tell Claude."""
        out: list[str] = []
        if not b.watcher:
            return out
        for tab in b.tabs.awake(t.nav):
            url = (b.watcher.pages.get(tab["target"]) or {}).get("url") or ""
            if not url or url == "about:blank" or not rules.page_refusal(url, sites):
                continue
            try:
                await b.watcher.cdp_navigate(tab["target"], "about:blank")
            except Exception as e:  # noqa: BLE001
                log.info("Harness Browser %s: page outside the domains not left: %s", b.pid, e)
                await b.watcher.close_tab(tab["target"])
            await asyncio.to_thread(domains.blocked, t.owner, url, sites)
            out.append(f"[Harness Maxxing] A tab of yours reached {replays.page(url)}, outside this agent's domains: "
                       "it was emptied. " + DOMAINS_HINT.split("] ", 1)[1].format(sites=", ".join(sites) or "none yet"))
        return out

    async def exit_ready(self, p: dict, sid: str, owner: str) -> str | None:
        """None when the profile's exit carries traffic (or it has none); else, after waiting `exit_wait_s` for it,
        what to tell Claude (the session gets a card and the user a notification)."""
        if p["exit"] == browser.DIRECT or p["on_exit_down"] == "vps":
            return None
        e = exits.get(p["exit"])
        if e is None:
            return (f"The browser profile \"{p['name'] or p['id']}\" goes out by an exit that no longer exists "
                    f"({p['exit']}). Stop using the browser and tell the user to choose an exit in the profile's "
                    "settings (Browser page).")
        rt = exits.runtime()
        st = rt.state.get(e["id"]) or {}
        if st.get("ok") and time.time() - st.get("at", 0) < exits.CHECK_EVERY:
            return None
        deadline = time.monotonic() + browser.settings()["exit_wait_s"]
        while True:
            if await rt.check(e["id"]):
                if exits.waiting_for(sid):
                    await asyncio.to_thread(exits.drop_waiter, sid)
                return None
            if time.monotonic() >= deadline:
                break
            await asyncio.sleep(min(EXIT_POLL, max(0.0, deadline - time.monotonic())))
        why = (rt.state.get(e["id"]) or {}).get("error") or "offline"
        await asyncio.to_thread(exits.wait_down, sid, owner, e, p)
        return (f"The exit \"{e['name']}\" of the browser profile \"{p['name'] or p['id']}\" is offline ({why}). "
                "The browser waits for it and never uses this server's address instead (the sites would see another "
                "address and could block the accounts). Stop using the browser now, finish what you can without it "
                "and tell the user it is waiting for its exit; they can go on from the card in this session once it "
                "is back.")

    async def _turn(self, b: Browser, sid: str, owner: str, sites: list[str] | None) -> Turn:
        """The turn's tools, started if needed, with at least one tab in its navigator."""
        t = b.turns.get(sid)
        if t is None or t.owner != owner:
            if t is not None:
                await t.stop()
            t = b.turns[sid] = Turn(sid, owner)
            self._changed()
        else:                                    # a session that stayed running (a queued message): its next turn
            f = read_turn(sid)                   # is a new use of the browser (a hidden line comes back: `since`)
            at = f.get("at") if f else None
            if isinstance(at, (int, float)) and at > t.started:
                t.started = time.time()
                self._changed()
        t.sites = sites
        async with t.starting:
            if t.child is not None and t.child.alive:
                return t
            await t.stop()
            if not b.tabs.awake(t.nav) and b.watcher:
                asleep = b.tabs.asleep(t.nav)                        # its last tab again, else an empty one
                tid = await self.create(b, asleep[-1]["by"] if asleep else t.by,
                                        asleep[-1]["url"] if asleep else "about:blank", t.nav,
                                        key=asleep[-1]["key"] if asleep else None)
                t.last_target = tid or t.last_target
            from ..config import local_host, local_port
            t.child = await cdm.Child.start(f"ws://{local_host()}:{local_port()}/api/browser/cdp/{b.pid}", t.secret,
                                            **({"max_width": unit.VNC_SCREEN[0]} if b.display == "vnc" else {}))
            if t.child.tools:
                await asyncio.to_thread(cdm.remember_tools, t.child.tools)
            return t

    async def create(self, b: Browser, by: dict, url: str, nav: str, key: str | None = None) -> str:
        """A new tab in a navigator (in its window). One at a time per profile: the page Chromium announces next is
        this one (tabs.resolve: its opener, a page of that navigator, else the claim), whoever hears of it first (the
        watcher, a turn's relay)."""
        assert b.watcher
        async with b.create_lock:
            if key and (woken := b.tabs.items.get(key)) and woken.get("target"):
                return woken["target"]                     # woken up meanwhile (a double click): never a 2nd page
            c = b.tabs.claim(by, nav, key)
            try:
                tid = await b.watcher.open_tab(url or "about:blank", nav)
                if tid and b.tabs.of_target(tid) is None:      # answered before Chromium told about the page
                    b.tabs.resolve({"targetId": tid, "type": "page", "url": url or "about:blank"})
            finally:
                b.tabs.unclaim(c)
            if tid:
                b.tabs.assign(tid, by, nav, key)
        b.last_use = time.time()
        return tid

    async def _drop_blank(self, b: Browser, t: Turn) -> None:
        """The empty tab a turn got at its start, once it opened a page of its own."""
        for tab in b.tabs.awake(t.nav):
            if tab["url"] in ("", "about:blank") and tab["target"] != t.last_target \
                    and b.watcher:
                await b.watcher.close_tab(tab["target"])

    def view_for(self, b: Browser, t: Turn) -> View:
        """What this turn's tools see: the tabs of its navigator."""
        def nav_of(info: dict) -> str | None:
            if info.get("type") == "page":
                tab = b.tabs.resolve(info)
                return tab["nav"] if tab else None
            return b.tabs.nav_of(str(info.get("targetId") or ""))

        async def page_of(tab: str, wait: float) -> str | None:
            return await b.watcher.page_of(tab, wait) if b.watcher else None

        async def create(params: dict) -> str:
            url = params.get("url") if isinstance(params.get("url"), str) else ""
            return await self.create(b, t.by, url or "about:blank", t.nav)

        def on_use(target: str) -> None:
            b.claude_at[target] = time.time()
            t.last_target = target
            b.tabs.used(target)
        return View(t.nav, nav_of, page_of, create, on_use)

    async def wait_tab(self, b: Browser, target: str) -> str | None:
        """Claude's command on a tab the person has: wait until they let it go (or give up)."""
        deadline = time.monotonic() + TAB_WAIT
        while any(c["tab"] == target for c in b.control.values()) and b.state == "running":
            left = deadline - time.monotonic()
            if left <= 0:
                return "The person is using this tab right now: try again later, use another tab, or call ask_human."
            b.released.clear()
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(b.released.wait(), min(left, 5))
        return None

    def _tabs_note(self, b: Browser, t: Turn) -> list[dict]:
        """With list_pages: the tabs the person opened in this browser, the one they are using, the asleep ones."""
        notes = []
        theirs = [x for x in b.tabs.awake(t.nav) if x["by"].get("kind") == "you"]
        if theirs:
            notes.append("Tabs the person opened in your browser: " + "; ".join(
                replays.page(x["url"]) or "about:blank" for x in theirs) + " (read them if useful, do not close them "
                "without a reason).")
        c = b.control.get(t.nav)
        if c:
            page = b.watcher.pages.get(c["tab"], {}) if b.watcher else {}
            notes.append(f"The person is using the tab {replays.page(page.get('url', ''))} right now: commands on it "
                         "wait until they let it go.")
        sleeping = b.tabs.asleep(t.nav)
        if sleeping:
            notes.append("Asleep tabs (open one again with new_page and its address if you need it): " + "; ".join(
                f"{x['title'] or x['url']} ({replays.page(x['url'])})" for x in sleeping[-10:]))
        return [{"type": "text", "text": "[Harness Maxxing] " + " ".join(notes)}] if notes else []

    def _untold(self, b: Browser, t: Turn) -> list[dict]:
        out: list[dict] = []
        for target, entries in b.trail.items():
            tab = b.tabs.of_target(target)
            if (tab and tab["nav"] == t.nav) or target == t.last_target:
                out += [e for e in entries if e["at"] > t.told_at]
        t.told_at = time.time()
        return sorted(out, key=lambda e: e["at"])

    async def tools(self) -> list[dict]:
        return cdm.offered(cdm.shipped_tools())

    # ---- people ----------------------------------------------------------------------------------------------
    def _may_follow(self, b: Browser, target: str) -> bool:
        """Show a page Claude opened / moved to the people watching its navigator, unless the person is busy in it."""
        tab = b.tabs.of_target(target)
        if not tab or tab["by"].get("kind") == "you" or b.control.get(tab["nav"]):
            return False
        return time.time() - b.last_input.get(tab["nav"], 0) > 30

    def _moved(self, b: Browser, target: str, url: str, title: str) -> None:
        if not any(c["tab"] == target for c in b.control.values()):
            return
        tab = b.tabs.of_target(target)
        if not tab or tab["by"].get("kind") == "you":
            return                                     # a tab of the person: never told to Claude
        url = replays.page(url)
        if title and title in url:
            title = ""
        lst = b.trail.setdefault(target, [])
        if lst and lst[-1]["url"] == url:
            lst[-1]["title"] = (title or lst[-1]["title"])[:120]
            return
        lst.append({"url": url, "title": (title or "")[:120], "at": time.time()})
        b.trail[target] = lst[-TRAIL_MAX:]

    def input(self, b: Browser, vid: int, nav: str, name: str = "web") -> None:
        """The person used the tab shown in a navigator: it is theirs until they let it go (or CONTROL_IDLE)."""
        front = b.watcher.front(nav) if b.watcher else None
        if not front:
            return
        now = time.time()
        b.last_input[nav] = b.last_use = now
        c = b.control.get(nav)
        if not c or c["tab"] != front or c["vid"] != vid:
            b.control[nav] = {"tab": front, "vid": vid, "name": name, "at": now}
            b.released.clear()
            b.tabs.used(front)
            self._changed()
        else:
            c["at"] = now

    def _release(self, b: Browser, nav: str | None = None) -> None:
        if nav is None:
            gone = bool(b.control)
            b.control = {}
        else:
            gone = b.control.pop(nav, None) is not None
        if gone:
            b.released.set()
            self._changed()

    async def release(self, pid: str | None = None, vid: int | None = None, nav: str | None = None) -> None:
        for b in ([self.browsers.get(pid)] if pid else list(self.browsers.values())):
            if not b:
                continue
            for n, c in list(b.control.items()):
                if (vid is None or c["vid"] == vid) and (nav is None or n == nav):
                    self._release(b, n)

    def busy(self, b: Browser, target: str | None) -> bool:
        """Is Claude using this tab (a command a moment ago)?"""
        return bool(target and time.time() - b.claude_at.get(target, 0) < CLAUDE_BUSY)

    def profile_of(self, sid: str | None) -> str | None:
        """The profile a turn uses (its turn file; the running profiles when it has none)."""
        turn = read_turn(sid) if sid else None
        if turn and turn.get("profile"):
            return str(turn["profile"])
        return next((b.pid for b in self.browsers.values() if sid in b.turns), None)

    async def hand_back(self, sid: str | None, owner: str = "") -> dict:
        """What Claude gets with a hand-back: the pages the person went to, the page now and a picture of it."""
        pid = self.profile_of(sid)
        b = self.get(pid) if pid else None
        if not b or not b.watcher:
            return {}
        t = b.turns.get(sid or "")
        nav = t.nav if t else navs.of_turn(sid or "", owner)
        target = (t.last_target if t else None) or b.watcher.front(nav)
        entries = b.trail.get(target or "", [])
        since = t.told_at if t else 0
        out: dict = {"trail": [e for e in entries if e["at"] > since][-15:]}
        if t:
            t.told_at = time.time()
        page = b.watcher.pages.get(target or "", {})
        out["page"] = {"url": replays.page(page.get("url", "")), "title": (page.get("title") or "")[:120]}
        try:
            jpeg = await b.watcher.picture(quality=55, width=1024, tid=target)
        except Exception:  # noqa: BLE001
            jpeg = None
        if jpeg and len(jpeg) <= PICTURE_MAX:
            out["picture"] = base64.b64encode(jpeg).decode()
        return out

    # ---- tabs of the person ----------------------------------------------------------------------------------
    async def open_for_person(self, pid: str, nav: str = navs.ME) -> Browser:
        """Start a navigator for the person (the live view): its tab in front, else its last one asleep, else the
        an empty tab."""
        if not browser.feature_on():
            raise browser.BrowserError(409, "off", "The browser is off (Settings -> Features)")
        p = browser.profile(pid)
        if p is None:
            raise browser.BrowserError(404, "no_profile", "No such browser profile")
        b = await self.ensure(pid)
        if b.watcher and not b.tabs.awake(nav):
            sleeping = b.tabs.asleep(nav)
            if sleeping:
                await self.wake(pid, sleeping[-1]["key"])
            else:
                tid = await self.create(b, {"kind": "you"}, "about:blank", nav)
                if tid:
                    await b.watcher.show(tid)
        b.last_use = time.time()
        return b

    async def new_tab(self, pid: str, url: str = "", nav: str = navs.ME) -> None:
        b = await self.ensure(pid)
        if url:
            url = url if "://" in url else "https://" + url
            why = rules.page_refusal(url)
            if why:
                raise browser.BrowserError(400, "refused", why)
        tid = await self.create(b, {"kind": "you"}, url or "about:blank", nav)
        if tid and b.watcher:
            await b.watcher.show(tid)
        await self._sleep_tabs(b, browser.settings(), time.time())

    async def wake(self, pid: str, key: str) -> None:
        """Show a tab: awake, it is shown; asleep, its page opens again."""
        t = self.tabs(pid).items.get(key)
        if not t:
            raise browser.BrowserError(404, "no_tab", "No such tab")
        b = await self.ensure(pid)
        nav = t["nav"]
        c = b.control.get(nav)
        if t.get("target") and b.watcher:
            await b.watcher.show(t["target"])
            if c and c["tab"] != t["target"]:
                self._release(b, nav)                  # the hand goes with the tab shown
            return
        tid = await self.create(b, t["by"], t["url"], nav, key=key)
        if tid and b.watcher:
            await b.watcher.show(tid)
        self._release(b, nav)
        await self._sleep_tabs(b, browser.settings(), time.time())

    async def close_tab(self, pid: str, key: str) -> None:
        tabs = self.tabs(pid)
        t = tabs.items.get(key)
        if not t:
            return
        b = self.browsers.get(pid)
        if t.get("target") and b and b.watcher:
            await b.watcher.close_tab(t["target"])
        tabs.drop(key)
        self._changed()

    async def sleep_now(self, pid: str) -> int:
        """The person asks: every tab of the profile not shown to someone goes to sleep."""
        b = self.get(pid)
        if not b:
            return 0
        return await self._sleep_tabs(b, browser.settings(), time.time(), force=len(b.tabs.awake()))

    async def forget(self, pid: str) -> None:
        """Sign-ins (the profile's Chromium folder), its tabs and its journal erased."""
        import shutil
        await self.stop(pid, "forget")
        await asyncio.to_thread(shutil.rmtree, browser.profile_dir(pid), True)
        tabs = self.tabs(pid)
        for key in list(tabs.items):
            tabs.drop(key)
        tabs.file().unlink(missing_ok=True)
        tabs.dirty = False
        await asyncio.to_thread(replays.forget, pid)
        self._changed()

    async def thumb(self, pid: str, nav: str, width: int = 480) -> bytes | None:
        """A small picture for a card (the agent's panel): the tab in front of a navigator, else its tab used last.
        Only while the profile runs (never starts it)."""
        b = self.get(pid)
        if not b or not b.watcher:
            return None
        tid = b.watcher.front(nav)
        if not tid:
            mine_ = b.tabs.awake(nav)
            tid = max(mine_, key=lambda t: t.get("used") or 0)["target"] if mine_ else None
        return await b.watcher.picture(quality=55, width=max(160, min(960, width)), tid=tid)

    # ---- navigators ------------------------------------------------------------------------------------------
    def profile_with(self, nav: str) -> str | None:
        """The profile whose tabs belong to this navigator (a running one first)."""
        for b in self.running():
            if b.tabs.of_nav(nav):
                return b.pid
        for p in browser.profiles():
            if self.tabs(p["id"]).of_nav(nav):
                return p["id"]
        return None

    async def drop_nav(self, pid: str, nav: str) -> None:
        """Close every tab of a navigator (a session's, once idle)."""
        tabs = self.tabs(pid)
        for t in tabs.of_nav(nav):
            await self.close_tab(pid, t["key"])
        b = self.browsers.get(pid)
        if b:
            self._release(b, nav)
            if b.watcher:
                b.watcher.screens.pop(nav, None)
        await asyncio.to_thread(tabs.save)

    async def move_nav(self, nav: str, old: str, new: str) -> None:
        """A navigator now uses another profile: its tabs go there, asleep (its pages open again with the other
        profile's sign-ins)."""
        if old == new:
            return
        src = self.tabs(old)
        b = self.browsers.get(old)
        keys = [t["key"] for t in src.of_nav(nav)]
        for t in src.of_nav(nav):
            if t.get("target") and b and b.watcher:
                await b.watcher.close_tab(t["target"], sleep=True)
        if b:
            self._release(b, nav)
            if b.watcher:
                b.watcher.screens.pop(nav, None)
        moved = src.take(keys)
        dst = self.tabs(new)
        dst.put(moved)
        await asyncio.to_thread(dst.save)           # where they go first: a failed save never loses them
        await asyncio.to_thread(src.save)
        self._changed()

    # ---- what the UI shows -----------------------------------------------------------------------------------
    def public(self, pid: str, nav: str | None = None) -> dict:
        """One profile, or one navigator of it: its state, tabs, who has the hand, its turns, memory, traffic."""
        b = self.browsers.get(pid)
        s = browser.settings()
        tabs = self.tabs(pid)
        front = b.watcher.front(nav) if b and b.watcher and nav else None
        rows = tabs.of_nav(nav) if nav else tabs.ordered()
        c = (b.control.get(nav) if nav else next(iter(b.control.values()), None)) if b else None
        turns = [t for t in (b.turns.values() if b else []) if nav is None or t.nav == nav]
        return {"profile": pid, "nav": nav, "state": b.state if b else "stopped",
                "display": b.display if b else browser.display(),
                "started": b.started if b else None, "last_use": b.last_use if b else None,
                "stops_at": (b.last_use + s["idle_min"] * 60) if b else None,
                "tabs": [tab_public(t, front) for t in rows],
                "front": next((t["key"] for t in rows if t.get("target") and t["target"] == front), None),
                "page": b.watcher.front_page(nav) if b and b.watcher and nav else None,
                **(b.watcher.asking(nav) if b and b.watcher and nav else {"dialog": None, "chooser": None}),
                "control": bool(c), "control_by": c.get("name") if c else None,
                "busy": bool(b and self.busy(b, front)),
                "turns": [{"session": t.sid, "path": t.path, "kind": t.by["kind"], "nav": t.nav} for t in turns],
                "mem": b.mem if b else 0, "level": b.level if b else "",
                "bytes": (b.proxy.bytes_in + b.proxy.bytes_out) if b and b.proxy else 0,
                "blocked": [h for _, h in list(b.proxy.blocked)[-5:]] if b and b.proxy else []}

    def navigators(self) -> list[dict]:
        """Every navigator to show: the person's, the agents' with a browser, the sessions' with tabs lately."""
        out: list[dict] = []
        seen: set[str] = set()

        def add(nav: str, pid: str | None) -> None:
            if nav in seen:
                return
            seen.add(nav)
            b = self.browsers.get(pid) if pid else None
            rows = self.tabs(pid).of_nav(nav) if pid else []
            page = b.watcher.front_page(nav) if b and b.watcher else None
            if page is None and rows:
                last = max(rows, key=lambda t: t["used"])
                page = {"url": tab_public(last)["url"], "title": last["title"][:120]}
            out.append({"id": nav, **navs.label(nav), "profile": pid,
                        "running": bool(b and b.state == "running"), "tabs": len(rows),
                        "awake": len([t for t in rows if t.get("target")]), "page": page,
                        "control": bool(b and b.control.get(nav)),
                        "watched": bool(b and b.watcher and b.watcher.watched(nav)),
                        "turns": len([t for t in b.turns.values() if t.nav == nav]) if b else 0,
                        "used": max((t["used"] for t in rows), default=0)})
        for n in navs.person():
            add(n["id"], n["profile"])
        for a, pid in navs.agents_on():
            add(a, pid)
        for b in self.running():
            for t in b.turns.values():
                add(t.nav, b.pid)
        for p in browser.profiles():
            tabs = self.tabs(p["id"])
            for nav in sorted(tabs.navs()):
                rows = tabs.of_nav(nav)
                if rows:
                    add(nav, p["id"])
        return out

    def summary(self) -> dict:
        """All profiles at a glance (the page's list, a session's browser line)."""
        used, total = self.server_mem
        running = self.running()
        return {"running": [b.pid for b in running], "mem": sum(b.mem for b in running),
                "turns": {sid: b.pid for b in running for sid in b.turns},
                "since": {sid: t.started for b in running for sid, t in b.turns.items()},
                "tabs": {pid: len([t for t in self.tabs(pid).awake()]) for pid in [b.pid for b in running]},
                "cap": unit.MEMORY_MAX_BYTES, "server_used": used, "server_total": total, "level": self.mem_level()}


_pool: Pool | None = None


def pool() -> Pool:
    global _pool
    if _pool is None:
        _pool = Pool()
    return _pool


BLOCKED_HINT = ("[Harness Maxxing] ERR_BLOCKED_BY_ADMINISTRATOR = this page, or the page it redirected to, is never "
                "opened by this browser: a page of this server or of a local network, a file, or a page of the browser "
                "itself. Do not try to get around it.")
DOMAINS_HINT = ("[Harness Maxxing] This agent runs in its sandbox: its browser opens only its domains ({sites}). "
                "The owner got a notification to add the site for the next runs: go on another way, or end the run "
                "and say what you needed it for.")


def _explain(res: dict, b: Browser | None = None, sites: list[str] | None = None) -> dict:
    """A page Chromium refused comes back as a cryptic error: say why."""
    texts = [c.get("text") or "" for c in res.get("content") or [] if isinstance(c, dict)]
    if any("ERR_BLOCKED_BY_ADMINISTRATOR" in x or "This page is blocked" in x for x in texts):
        return {**res, "content": list(res.get("content") or []) + [{"type": "text", "text": BLOCKED_HINT}]}
    return res


def trail_text(trail: list[dict]) -> str:
    """"A (title) -> B (title)" of the pages a person went to; "" for none."""
    return " -> ".join(f"{x['url']}" + (f" ({x['title']})" if x.get("title") else "") for x in trail)


# ---- files given to a page ---------------------------------------------------------------------------------------
def stage(b: Browser, name: str, data: bytes | None = None, src: BinaryIO | None = None,
          limit: int | None = None) -> str:
    """Copy a file into the profile's uploads folder (emptied at each start); returns its path as Chromium sees it.
    `src` is a file already opened and checked by the caller: at most UPLOAD_MAX bytes of it are copied (413 above).
    run/<profile> belongs to the browser's user, who could put a link in place of `uploads`: every step goes through
    folders opened without following links, `uploads` and below belong to the server (the browser's group reads)."""
    ids = None if unit._direct() else unit.user_ids()
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    b.run.mkdir(parents=True, exist_ok=True)
    run = os.open(b.run, flags)
    fds = [run]
    try:
        try:
            st = os.lstat("uploads", dir_fd=run)
            if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.geteuid():    # a link, a file, a folder of the browser
                if stat.S_ISDIR(st.st_mode):
                    shutil.rmtree("uploads", dir_fd=run)
                else:
                    os.unlink("uploads", dir_fd=run)
                raise FileNotFoundError
        except FileNotFoundError:
            os.mkdir("uploads", 0o750, dir_fd=run)
        root = os.open("uploads", flags, dir_fd=run)
        fds.append(root)
        if os.fstat(root).st_uid != os.geteuid():         # swapped in between: never written into
            raise browser.BrowserError(409, "upload", "The uploads folder of this browser changed: try again.")
        _prune_uploads(root)
        sub = secrets.token_hex(6)
        os.mkdir(sub, 0o750, dir_fd=root)
        d = os.open(sub, flags, dir_fd=root)
        fds.append(d)
        safe = re.sub(r"[^\w.\- ]", "_", Path(name).name).strip(" .")[:120] or "file"
        fd = os.open(safe, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o640, dir_fd=d)
        with os.fdopen(fd, "wb") as out:
            if src is not None:
                limit = UPLOAD_MAX if limit is None else limit  # read at call time (CLAUDE_UPLOAD_MAX for upload_file)
                left = limit + 1                                # the file may grow after the caller's check
                while left and (chunk := src.read(min(left, 1 << 20))):
                    out.write(chunk)
                    left -= len(chunk)
                if not left:
                    os.unlink(safe, dir_fd=d)
                    os.rmdir(sub, dir_fd=root)          # its folder too: unstage() never sees a refused copy
                    raise browser.BrowserError(413, "upload", f"{safe} is larger than {limit // 1024 // 1024} MB.")
            else:
                out.write(data or b"")
            os.fchmod(out.fileno(), 0o640)
            if ids:
                os.fchown(out.fileno(), -1, ids[1])
        for x in (root, d):
            os.fchmod(x, 0o750)
            if ids:
                os.fchown(x, -1, ids[1])                # the browser's group: it reads, it cannot write
    finally:
        for x in fds:
            os.close(x)
    f = b.run / "uploads" / sub / safe
    return str(f) if unit._direct() else f"/mxrun/uploads/{sub}/{safe}"


def unstage(b: Browser, staged: list[str]) -> None:
    """Remove copies made by stage() that no page was given (a failed or refused upload_file): a big video must not
    wait for the next pruning. Through folders opened without following links, like stage()."""
    subs = {x for x in (Path(p).parent.name for p in staged) if re.fullmatch(r"[0-9a-f]{12}", x)}
    if not subs:
        return
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    fds: list[int] = []
    try:
        fds.append(os.open(b.run, flags))
        fds.append(os.open("uploads", flags, dir_fd=fds[0]))
        if os.fstat(fds[1]).st_uid != os.geteuid():
            return
        for sub in subs:
            with contextlib.suppress(OSError):
                shutil.rmtree(sub, dir_fd=fds[1])
    except OSError:
        pass
    finally:
        for x in fds:
            os.close(x)


def _prune_uploads(root: int) -> None:
    """Remove the staged copies older than UPLOAD_KEEP (`root` = the uploads folder, opened without following links):
    big videos must not pile up while a browser runs for days (the folder is also emptied at each start)."""
    now = time.time()
    for sub in os.listdir(root):
        try:
            st = os.lstat(sub, dir_fd=root)
            if stat.S_ISDIR(st.st_mode) and now - st.st_mtime > UPLOAD_KEEP:
                shutil.rmtree(sub, dir_fd=root)
        except OSError:
            pass


def claude_file(b: Browser, owner_path: str, raw: str) -> str:
    """A file Claude gives to a page (upload_file): one of its folder (the topic, or the project), at most
    CLAUDE_UPLOAD_MAX (copied on disk, never read in memory). Returns the staged copy as Chromium sees it."""
    rel = browser.topic_of(owner_path) or browser.project_of(owner_path)
    if not rel:
        raise browser.BrowserError(403, "upload", "Files can only be given to a page from a project or topic folder.")
    root = (config.workspace() / rel).resolve()
    p = Path(raw).expanduser()
    try:
        p = (p if p.is_absolute() else (config.workspace() / owner_path / p)).resolve()
    except (OSError, RuntimeError, ValueError):             # a link removed while it is read, a link loop, a NUL
        raise browser.BrowserError(404, "upload", f"No such file: {raw!r}") from None
    if not p.is_relative_to(root):
        raise browser.BrowserError(403, "upload", f"Only files of this folder ({root}) can be given to a page: copy the "
                                                  "file there first.")
    try:            # opened once, then checked on the descriptor: a folder of the path swapped for a link in between
        fd = os.open(p, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)    # cannot carry another file
    except OSError:
        raise browser.BrowserError(404, "upload", f"No such file: {p}") from None
    with os.fdopen(fd, "rb") as f:
        st = os.fstat(f.fileno())
        if not Path(os.readlink(f"/proc/self/fd/{f.fileno()}")).is_relative_to(root):
            raise browser.BrowserError(403, "upload", f"Only files of this folder ({root}) can be given to a page: copy "
                                                      "the file there first.")
        if not stat.S_ISREG(st.st_mode):
            raise browser.BrowserError(404, "upload", f"No such file: {p}")
        if st.st_size > CLAUDE_UPLOAD_MAX:
            raise browser.BrowserError(413, "upload", f"{p.name} is larger than {CLAUDE_UPLOAD_MAX // 1024 ** 3} GB.")
        b.run.mkdir(parents=True, exist_ok=True)
        if shutil.disk_usage(b.run).free - st.st_size < UPLOAD_FREE_MIN:
            raise browser.BrowserError(507, "upload", f"Not enough disk space to give {p.name} to the browser.")
        return stage(b, p.name, src=f, limit=CLAUDE_UPLOAD_MAX)


UPLOAD_NO_UID = ("upload_file: give the uid (take_snapshot) of the file field or of the button that opens the file "
                 "picker.")


def _error(text: str) -> dict:
    return {"isError": True, "content": [{"type": "text", "text": text}]}
