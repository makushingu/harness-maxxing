"""The screen of the Harness Browser (browser.display() is "vnc" once Xvfb, x11vnc and noVNC are installed - no setting:
without them the browser runs headless with the live view).

Chromium runs with a real window on a virtual screen inside the profile's unit (unit.py, host.sh: Xvfb + x11vnc on
`run/<pid>/vnc.sock`), so everything else of the Harness Browser stays as it is: profiles, sign-ins, exits, the tools of
the turns, the memory cap of the unit, the sleep of tabs and profiles, `max_active_profiles`. What changes is how the
person watches and takes over: the noVNC page, served by this server behind the sign-in (api/browser.py):

    GET /api/browser/vnc/<pid>?nav=<navigator>     the link given in chats: opens the noVNC page on that navigator
    GET /api/browser/novnc/<file>                  noVNC itself (unit.novnc_dir(), pinned release)
    WS  /api/browser/vnc/<pid>/ws?nav=<navigator>&t=<token>  the VNC stream (this module's `relay`): cookie + same
                                                   origin + a one-use token (POST /api/browser/live-token)

Several sessions on one screen: each navigator has its own Chromium window (navs.py) and there is no window manager.
The screen is `unit.VNC_TILES` tiles wide, each tile with its own x11vnc (host.sh: vnc.sock, vnc1.sock...). `Layout`
gives a tile to every navigator being watched and keeps every other window beside the screen: a window there keeps
working (Claude's tools, pictures), it is just not on a picture. So the link of a session shows that session's window,
several sessions of a profile are watched at once (one per tile), and what Claude does in another session never comes
in front. More navigators watched than tiles: the last one opened takes the tile nobody looks at, else the oldest
(its viewers are told, `Layout.evicted`).
"""
from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from pathlib import Path
from typing import Awaitable, Callable
from urllib.parse import quote

from .. import config
from . import unit

log = logging.getLogger("maxxing.browser")

SOCK = "vnc.sock"
VNC_MIN = (480, 400)                # the smallest window a viewer may ask for (a phone held upright)
SOCK_WAIT = 15.0                    # x11vnc starts a moment after Chromium
CHUNK = 64 * 1024
KEY_EVENT, POINTER_EVENT = 4, 5     # RFB client messages (their first byte)
DEFAULTS = {"autoconnect": True, "resize": "scale", "reconnect": True, "reconnect_delay": 2000, "show_dot": True,
            "shared": True}         # noVNC's defaults.json: the link needs only its path


def link(pid: str, nav: str) -> str:
    """The link to give to the person (chats, notifications): short, it redirects to the noVNC page. Empty without a
    public address (then the person opens it from the interface)."""
    base = str(config.load_config().get("public_url") or "").rstrip("/")
    return f"{base}/api/browser/vnc/{quote(pid, safe='')}?nav={quote(nav, safe=':/')}" if base else ""


def static_file(rel: str) -> Path | None:
    """A file of the installed noVNC, never outside its folder."""
    root = unit.novnc_dir().resolve()
    try:
        f = (root / rel).resolve()
        return f if f.is_file() and root in f.parents else None
    except (OSError, ValueError):   # a name too long (ENAMETOOLONG) is not swallowed by is_file()
        return None


def sock_name(tile: int) -> str:
    """The socket of the x11vnc of a tile (host.sh)."""
    return SOCK if tile <= 0 else f"vnc{tile}.sock"


class Layout:
    """Which navigators' windows are on the tiles of the virtual screen of one running profile (see the module's text)."""

    def __init__(self, watcher, run: Path | None = None) -> None:
        self.w = watcher
        self.run = run                              # the run folder (its sockets say how many tiles the screen has)
        self.viewers: dict[int, str] = {}           # viewer -> the navigator it watches
        self.tiles: list[str | None] = [None]       # tile -> the navigator on it (grown at the first join)
        self.evicted: set[str] = set()              # navigators that lost their tile to another while watched
        self.kicks: dict[int, asyncio.Event] = {}   # viewer -> set when its navigator lost its tile
        self._age: dict[str, float] = {}            # navigator -> when it was last opened
        self._win: dict[str, int] = {}              # targetId -> its windowId
        self._left: dict[int, tuple[int, int, int]] = {}    # windowId -> where we put it, and its size
        self.sizes: dict[str, tuple[int, int]] = {}  # navigator -> the size of its window, fitted to who watches it
        self._lock = asyncio.Lock()
        self._pending: asyncio.Task | None = None
        self._again = False                         # a window opened since the placing in progress started

    def _count(self) -> int:
        """How many tiles this screen has: the x11vnc sockets of its run folder (a browser started before the tiles
        existed has one), unit.VNC_TILES without a run folder."""
        if self.run is None:
            return unit.VNC_TILES
        n = 1
        while n < unit.VNC_TILES and (self.run / sock_name(n)).exists():
            n += 1
        return n

    def watched(self, nav: str | None = None) -> bool:
        return bool(self.viewers) if nav is None else nav in self.viewers.values()

    def tile_of(self, nav: str) -> int | None:
        return self.tiles.index(nav) if nav in self.tiles else None

    def fronts(self) -> list[str]:
        """The tabs on the screen while someone watches them (never put to sleep)."""
        out = []
        for nav in self.tiles:
            tid = self.w.front(nav) if nav and self.watched(nav) else None
            if tid:
                out.append(tid)
        return out

    def front(self) -> str | None:
        f = self.fronts()
        return f[0] if f else None

    async def join(self, vid: int, nav: str) -> int:
        """The viewer `vid` opens `nav`: its tile (the one it has, a free one, one nobody watches, else the oldest)."""
        n = self._count()
        if len(self.tiles) < n:
            self.tiles += [None] * (n - len(self.tiles))
        self.viewers[vid] = nav
        self.kicks[vid] = asyncio.Event()
        self._age[nav] = time.monotonic()
        self.evicted.discard(nav)
        if nav not in self.tiles:
            free = [i for i, x in enumerate(self.tiles) if x is None]
            idle = [i for i, x in enumerate(self.tiles) if x is not None and not self.watched(x)]
            if free:
                tile = free[0]
            elif idle:
                tile = min(idle, key=lambda i: self._age.get(self.tiles[i] or "", 0.0))
            else:
                tile = min(range(len(self.tiles)), key=lambda i: self._age.get(self.tiles[i] or "", 0.0))
                lost = self.tiles[tile]
                self.evicted.add(lost)              # its viewers are told: their window left the screen
                for v in [v for v, x in self.viewers.items() if x == lost]:
                    self.viewers.pop(v, None)
                    self.kicks[v].set()
            self.tiles[tile] = nav
        self._win.clear()                            # a tab may have changed window since
        front = self.w.front(nav)
        if front and self.w.cdp:                     # its tab is the selected one of its window
            with contextlib.suppress(Exception):
                await self.w.cdp.call("Target.activateTarget", {"targetId": front}, timeout=5)
        await self.arrange()
        return self.tiles.index(nav)

    def size_of(self, nav: str | None) -> tuple[int, int]:
        """The size of the windows of a navigator: the whole tile unless its viewer asked for its own shape."""
        return self.sizes.get(nav or "", unit.VNC_SCREEN)

    async def resize(self, nav: str, w: int, h: int) -> tuple[int, int]:
        """The window of `nav` takes the shape of the place its viewer has for it (so the picture fills that place,
        no bands beside it), inside the tile. 0 = back to the whole tile."""
        width, height = unit.VNC_SCREEN
        if w <= 0 or h <= 0:
            self.sizes.pop(nav, None)
        else:
            self.sizes[nav] = (max(VNC_MIN[0], min(width, int(w))), max(VNC_MIN[1], min(height, int(h))))
        await self.arrange()
        return self.size_of(nav)

    async def leave(self, vid: int) -> None:
        self.viewers.pop(vid, None)                  # the screen stays as it is: nobody looks at it
        self.kicks.pop(vid, None)

    def gone(self, tid: str) -> None:
        self._win.pop(tid, None)

    def soon(self) -> None:
        """A window may have just opened: place it (once, after the events of this moment; again after the placing in
        progress, which only sees the windows open when it started)."""
        self._again = True
        if self._pending is None or self._pending.done():
            self._pending = asyncio.get_running_loop().create_task(self._later())

    async def _later(self) -> None:
        while self._again:
            self._again = False
            await asyncio.sleep(0.15)
            with contextlib.suppress(Exception):
                await self.arrange()

    async def arrange(self) -> None:
        """The windows of each navigator of a tile on that tile, every other one beside the screen."""
        cdp = self.w.cdp
        if cdp is None or not any(self.tiles):
            return
        width = unit.VNC_SCREEN[0]
        async with self._lock:
            for tid in list(self.w.pages):
                try:
                    win = self._win.get(tid)
                    if win is None:
                        win = (await cdp.call("Browser.getWindowForTarget", {"targetId": tid}, timeout=5)).get("windowId")
                        if win is None:
                            continue
                        self._win[tid] = win
                    nav = self.w.nav_of(tid)
                    tile = self.tile_of(nav)
                    left = width * (len(self.tiles) if tile is None else tile)
                    w, h = self.size_of(nav)
                    if self._left.get(win) != (left, w, h):
                        await cdp.call("Browser.setWindowBounds", {"windowId": win, "bounds": {
                            "left": left, "top": 0, "width": w, "height": h}}, timeout=5)
                        self._left[win] = (left, w, h)
                except Exception:  # noqa: BLE001 - a page closed meanwhile, or not in a window (yet)
                    self._win.pop(tid, None)
            alive = set(self._win.values())
            for win in [k for k in self._left if k not in alive]:
                self._left.pop(win, None)


def is_input(data: bytes) -> bool:
    """A key, or the mouse with a button down, in a message of the noVNC page (not its moves or picture requests)."""
    if not data:
        return False
    if data[0] == KEY_EVENT and len(data) == 8:
        return True
    return data[0] == POINTER_EVENT and len(data) == 6 and data[1] != 0


async def wait_sock(run: Path, timeout: float = SOCK_WAIT, tile: int = 0) -> Path | None:
    sock = run / sock_name(tile)
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if sock.exists():
            return sock
        await asyncio.sleep(0.2)
    return None


async def relay(sock: Path, recv: Callable[[], Awaitable[bytes | None]], send: Callable[[bytes], Awaitable[None]],
                on_input: Callable[[], None] | None = None) -> None:
    """Bytes between the noVNC page (a WebSocket: `recv` gives None when it closed) and x11vnc's socket."""
    r, w = await asyncio.wait_for(asyncio.open_unix_connection(str(sock)), 5)

    async def down() -> None:
        while True:
            data = await r.read(CHUNK)
            if not data:
                return
            await send(data)

    async def up() -> None:
        while True:
            data = await recv()
            if data is None:
                return
            if on_input is not None and is_input(data):
                on_input()
            w.write(data)
            await w.drain()

    tasks = [asyncio.create_task(down()), asyncio.create_task(up())]
    try:
        await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for t in tasks:
            t.cancel()
        with contextlib.suppress(Exception):
            w.close()
        for t in tasks:
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await t
