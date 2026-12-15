"""The devices' websockets (WS /api/devices/ws, out of each Harness Link): many devices at once, requests with ids.

Server -> device: `shot`, `input`, `tree`, `tap_node`, `set_text`, `apps`, `open`, `tcp`, and (v3) `stream`, `exec`,
`file_info`, `file_read`, `file_write`, `job`, `job_clean` (answered `ok` / `err` with the same `id`), `state` (no
answer: who is using it), `pty_size`, `unpair`. Device -> server: `hello` (with `allow`: the functions turned on on the
device), `paused`, answers. Binary frames, both ways: the bytes of the streams (a browser exit's TCP connections, a
model server of the computer, a terminal: relay.py). Protocol: link/PROTOCOL.md (v3).

Who has the device: Claude (its tools, `busy` while it acts), or the person (the live view: they take over, then hand
back with a word). While the person has it, Claude's input is refused.
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import math
import logging
import time
from typing import Any, Callable

from starlette.websockets import WebSocketDisconnect

from . import MODE_NAMES, store

log = logging.getLogger("maxxing.devices")
_ENDS: set[asyncio.Task] = set()     # "end" frames sent after a failed open (kept from the garbage collector)

MAX_FRAME = 16 * 1024 * 1024
CLAUDE_BUSY_S = 15.0                 # Claude's last action this long ago: the device stops showing "Claude is using it"
LIVE_FPS = 3.0
LIVE_MAX_W = 1280
LIVE_QUALITY = 55
LIVE_YIELD_S = 1.0                   # a request of Claude this recent (or still running): no live picture in between
HELLO_WRITE_S = 1.0                  # a device's hello is written to devices.json at most once a second, when it changed
MAX_SCREENS = 16                     # screen numbers 0..15 (store.update refuses others)
NOTE_MAX = 200
TIMEOUTS = {"tcp": 20.0, "stream": 20.0, "shot": 20.0, "input": 15.0, "tree": 20.0, "tap_node": 15.0, "set_text": 15.0,
            "apps": 20.0, "open": 20.0, "file_info": 30.0, "file_read": 120.0, "file_write": 120.0, "job_clean": 60.0,
            "blobs_have": 60.0}
STREAM_FUNCTION = {"tcp": "browser", "local": "models", "pty": "terminal"}
MAX_MODELS = 10


def finite(v) -> bool:
    """A real, finite number (a huge integer such as 10**400 is not: math.isfinite raises OverflowError on it)."""
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return False
    try:
        return math.isfinite(v)
    except OverflowError:
        return False


class Offline(Exception):
    pass


class DeviceError(Exception):
    """An `err` answer of the device (code: paused, protected, locked, unsupported, bad_request...)."""

    def __init__(self, code: str, message: str = ""):
        super().__init__(message or code)
        self.code, self.message = code, message or code


class Conn:
    def __init__(self, ws: Any, device_id: str) -> None:
        self.ws = ws
        self.id = device_id
        self.hello: dict = {}
        self.paused = False
        self.since = time.time()
        self.wait: dict[int, asyncio.Future] = {}
        self.lock = asyncio.Lock()
        self.busy: tuple[bool, str] = (False, "")
        self.access: tuple[bool, str] | None = None   # (accepted, mode) last told to the app
        self.display: int | None = None               # the screen last asked of the app
        self.watched = False                          # the app was told someone watches the live view
        self.stored: dict | None = None               # the hello fields last written to devices.json
        self.stored_at = 0.0                          # monotonic
        self.unstored: dict | None = None             # newer fields waiting for HELLO_WRITE_S
        self.flush: asyncio.Task | None = None
        self.resized = False                          # a picture showed a new screen size: Claude is told with it
        self.streams: dict[int, Any] = {}             # c -> relay.Stream: TCP connections of a browser exit
        self._cids = 0
        self.relay_at = 0.0                           # the last connection opened as a browser exit
        client = getattr(ws, "client", None)
        self.peer = str(getattr(client, "host", "") or "")   # the device's address as seen here (its house's)
        self.egress: asyncio.Task | None = None       # learning the addresses the device goes out with (relay.learn_egress)
        self.egress_retry = 0.0                       # nothing learned: asked again on a connection after this (monotonic)


class Hub:
    def __init__(self) -> None:
        self.conns: dict[str, Conn] = {}
        self.seen: dict[str, list[str]] = {}          # device id -> its own public addresses (websockets, egress)
        self.human: dict[str, tuple[int, float]] = {}          # device -> (viewer id, since): the person has it
        self.claude_at: dict[str, float] = {}                 # device -> Claude's last action
        self.used_by: dict[str, dict] = {}                    # device -> {session, owner, at}: who used it last
        self.shots: dict[tuple[str, str], tuple[int, int]] = {}  # (device, session) -> (w, h) of its last picture
        self.viewers: dict[str, dict[int, Callable[[Any], None]]] = {}
        self._frames: dict[str, asyncio.Task] = {}
        self._rid = 0                                         # request ids: one counter for every connection, never reused
        self.claude_busy: dict[str, int] = {}                 # device -> Claude's requests running now
        self.claude_done: dict[str, float] = {}               # device -> monotonic end of Claude's latest request
        self._ticker: asyncio.Task | None = None

    # ---- state ----
    def online(self, device_id: str) -> bool:
        return device_id in self.conns

    def conn(self, device_id: str) -> Conn | None:
        return self.conns.get(device_id)

    def paused(self, device_id: str) -> bool:
        c = self.conns.get(device_id)
        return bool(c and c.paused)

    def human_has(self, device_id: str) -> bool:
        return device_id in self.human

    def public(self, device_id: str) -> dict:
        c = self.conns.get(device_id)
        u = self.used_by.get(device_id)
        claude = time.time() - self.claude_at.get(device_id, 0) < CLAUDE_BUSY_S
        return {"online": c is not None, "paused": bool(c and c.paused), "human": device_id in self.human,
                "claude": claude, "used_by": u if u and claude else None, "watched": bool(self.viewers.get(device_id)),
                "relay": {"open": sum(1 for x in c.streams.values() if x.kind == "tcp"), "at": c.relay_at or None}
                if c else None,
                "hello": ({k: c.hello.get(k) for k in ("v", "os", "arch", "caps", "screen", "note", "screens", "display",
                                                       "allow", "models")}
                          if c else None)}

    # ---- functions (two keys: Harness and the device) ----
    def function(self, dev: dict, f: str) -> str:
        """"on", "harness_off", "device_off", "unsupported" (devices.function_state with the live hello)."""
        from . import function_state
        c = self.conns.get(dev["id"])
        return function_state(dev, c.hello if c else None, f)

    async def need(self, device_id: str, f: str) -> dict:
        """The device's record when function f is on for both keys; else DeviceError `off` (who turned it off)."""
        from . import function_state
        dev = await asyncio.to_thread(store.get, device_id)
        if dev is None:
            raise DeviceError("not_found", "no such device")
        c = self.conns.get(device_id)
        st = function_state(dev, c.hello if c else None, f)
        if st == "harness_off":
            from . import mode_of
            raise DeviceError("off", f"{f} is not allowed in the {MODE_NAMES[mode_of(dev)]} mode of this device (the "
                                     "person can change its mode in Settings -> Devices)")
        if st == "device_off":
            raise DeviceError("device_off", f"the {f} function is turned off on the device itself (there: "
                                            f"harness-link allow {f})")
        if st == "unsupported":
            raise DeviceError("unsupported", f"this Harness Link is too old for the {f} function: update it")
        return dev

    async def _functions_moved(self, c: Conn) -> None:
        """A function turned off (on the device or in Harness): its streams here end."""
        from . import function_state, relay
        if not c.streams:
            return
        dev = await asyncio.to_thread(store.get, c.id)
        if dev is None:
            return
        for cid, s in list(c.streams.items()):
            f = STREAM_FUNCTION.get(getattr(s, "kind", "tcp"), "browser")
            if function_state(dev, c.hello, f) != "on":
                c.streams.pop(cid, None)
                await s.close()

    async def functions_changed(self, device_id: str) -> None:
        """The device's functions changed in Harness."""
        c = self.conns.get(device_id)
        if c is not None:
            await self._functions_moved(c)

    # ---- the app's connection ----
    async def serve(self, ws: Any, dev: dict, early: list[str] | None = None) -> None:
        """`early`: frames the app sent while it waited for the person's OK (its hello), handled first."""
        old = self.conns.get(dev["id"])
        if old is not None:                            # a reconnect: the old socket is dead or a duplicate
            await self._close(old, 4000)
        c = Conn(ws, dev["id"])
        self.conns[dev["id"]] = c
        self.saw(dev["id"], c.peer)
        self._ensure_ticker()
        _invalidate()
        try:
            await self._state(c)
            await self._access(c, dev)
            await self._watch(c)
            pending = list(early or [])
            while True:
                if pending:
                    raw = pending.pop(0)
                else:
                    m = await ws.receive()
                    if m.get("type") == "websocket.disconnect":
                        raise WebSocketDisconnect(m.get("code") or 1000)
                    if m.get("bytes") is not None:     # a browser exit's bytes
                        self._on_bytes(c, m["bytes"])
                        continue
                    raw = m.get("text")
                if not isinstance(raw, str) or len(raw) > MAX_FRAME:
                    continue
                try:
                    msg = json.loads(raw)
                except (ValueError, RecursionError):
                    continue
                if isinstance(msg, dict):
                    try:
                        await self._on(c, msg)
                    except (TypeError, ValueError, AttributeError, KeyError) as e:   # a malformed frame only
                        log.warning("device %s: frame %r ignored: %s", c.id, msg.get("t"), e)
        finally:
            if self.conns.get(dev["id"]) is c:
                self._gone(c)

    async def _on(self, c: Conn, msg: dict) -> None:
        t = msg.get("t")
        if t == "hello":
            scr = msg.get("screen") if isinstance(msg.get("screen"), dict) else {}
            screen = {k: scr.get(k) for k in ("w", "h", "scale")
                      if finite(scr.get(k))} or None
            caps = [store._text(x, 16) for x in (msg.get("caps") or [])[:16] if isinstance(x, str)]
            screens = []
            for x in (msg.get("screens") or [])[:MAX_SCREENS] if isinstance(msg.get("screens"), list) else []:
                if isinstance(x, dict) and isinstance(x.get("i"), int) and not isinstance(x.get("i"), bool) \
                        and 0 <= x["i"] < MAX_SCREENS:
                    screens.append({"i": x["i"], "name": store._text(x.get("name"), 64),
                                    "w": x.get("w") if isinstance(x.get("w"), int) else 0,
                                    "h": x.get("h") if isinstance(x.get("h"), int) else 0, "main": bool(x.get("main"))})
            from . import FUNCTIONS
            allow = ([x for x in FUNCTIONS if x in msg["allow"]] if isinstance(msg.get("allow"), list) else None)
            models = []
            for x in (msg.get("models") or [])[:MAX_MODELS] if isinstance(msg.get("models"), list) else []:
                port = x.get("port") if isinstance(x, dict) else None
                if isinstance(port, int) and not isinstance(port, bool) and 0 < port < 65536:
                    models.append({"name": store._text(x.get("name"), 32), "port": port})
            c.hello = {"v": store._text(msg.get("v"), 32), "os": store._text(msg.get("os"), 16),
                       "arch": store._text(msg.get("arch"), 16), "name": store._text(msg.get("name"), 64),
                       "caps": caps, "screen": screen, "note": store._text(msg.get("note"), NOTE_MAX),
                       "screens": screens, "display": msg.get("display") if isinstance(msg.get("display"), int) else None,
                       "allow": allow, "models": models}
            await self._functions_moved(c)
            await self._access(c, await asyncio.to_thread(store.get, c.id))   # "power" once it says it knows it
            await self.store_hello(c)
        elif t == "paused":
            c.paused = bool(msg.get("on"))
            _invalidate()
        elif t in ("ok", "err"):
            fut = c.wait.get(msg.get("id")) if isinstance(msg.get("id"), int) else None
            if fut and not fut.done():
                fut.set_result(msg)

    async def store_hello(self, c: Conn) -> None:
        """What the hello says, into devices.json + the UI told: only when it changed, at most once per HELLO_WRITE_S
        (a flood of hellos costs no write; the latest one is written when the delay is over)."""
        h = c.hello
        fields = {"version": h.get("v"), "arch": h.get("arch"), "caps": h.get("caps"), "screen": h.get("screen"),
                  "note": h.get("note"), "screens": h.get("screens"), "allow": h.get("allow"), "models": h.get("models")}
        if fields == c.stored:
            c.unstored = None
            return
        c.unstored = fields
        if c.flush is not None and not c.flush.done():
            return                                     # already due: it writes the newest fields
        wait = HELLO_WRITE_S - (time.monotonic() - c.stored_at)
        if wait > 0:
            c.flush = asyncio.get_running_loop().create_task(self._flush_later(c, wait))
            return
        await self._write_hello(c)

    async def _flush_later(self, c: Conn, wait: float) -> None:
        await asyncio.sleep(wait)
        await self._write_hello(c)

    async def _write_hello(self, c: Conn) -> None:
        fields, c.unstored = c.unstored, None
        if fields is None or fields == c.stored:
            return
        c.stored, c.stored_at = fields, time.monotonic()
        try:
            await asyncio.to_thread(store.touch, c.id, **fields)
        except Exception:  # noqa: BLE001 - an unreadable file: the next change writes again
            c.stored = None
            log.exception("device %s: hello not recorded", c.id)
        _invalidate()

    def _on_bytes(self, c: Conn, raw: bytes) -> None:
        from . import relay
        f = relay.parse(raw)
        if f is None:
            return
        op, cid, data = f
        s = c.streams.get(cid)
        if s is None:
            return
        if op == relay.OP_DATA and data:
            s.feed(data)
        elif op == relay.OP_ACK and len(data) >= 4:
            s.acked(int.from_bytes(data[:4], "big"))
        elif op == relay.OP_END:
            c.streams.pop(cid, None)
            s.closed = True                            # the device knows: no end to send back
            s.feed(None)
            if not c.streams:
                _invalidate()

    def _gone(self, c: Conn) -> None:
        self.conns.pop(c.id, None)
        self.human.pop(c.id, None)
        for s in list(c.streams.values()):
            s.closed = True
            s.feed(None)
        c.streams.clear()
        for f in c.wait.values():
            if not f.done():
                f.set_exception(Offline())
        with contextlib.suppress(Exception):
            store.touch(c.id)                           # last seen
        _invalidate()

    async def _close(self, c: Conn, code: int) -> None:
        if self.conns.get(c.id) is c:
            self._gone(c)
        with contextlib.suppress(Exception):
            await c.ws.close(code=code)

    async def unpair(self, device_id: str) -> None:
        """Removed or refused: the app forgets this server and stops (its token is already revoked)."""
        c = self.conns.get(device_id)
        self.used_by.pop(device_id, None)
        for k in [k for k in self.shots if k[0] == device_id]:
            self.shots.pop(k, None)
        if c is None:
            return
        with contextlib.suppress(Exception):
            await self.send(c, {"t": "unpair"})
        await self._close(c, 4001)

    async def offer_update(self, device_id: str, version: str) -> str:
        """Tell a connected computer that `version` is available: its window asks the person to type `update`.
        "sent", "offline" or "unsupported" (an app without the `update` capability: it is added again by hand)."""
        c = self.conns.get(device_id)
        if c is None:
            return "offline"
        if "update" not in (c.hello.get("caps") or []):
            return "unsupported"
        await self.send(c, {"t": "update", "version": version})
        return "sent"

    # ---- requests ----
    async def send(self, c: Conn, msg: dict) -> None:
        async with c.lock:
            await c.ws.send_text(json.dumps(msg))

    async def send_bytes(self, c: Conn, data: bytes) -> None:
        async with c.lock:
            await c.ws.send_bytes(data)

    async def open_tcp(self, device_id: str, ip: str, port: int):
        """A TCP connection from the device to ip:port (a browser exit): a relay.Stream once the device connected.
        Offline / DeviceError (refused: not a public address; unsupported: too old a Harness Link) / TimeoutError."""
        from . import relay
        c = self.conns.get(device_id)
        if c is None:
            raise Offline()
        if "relay" not in (c.hello.get("caps") or []):
            raise DeviceError("unsupported", "this Harness Link is too old to be a browser exit: update it")
        await self.need(device_id, "browser")
        if not (c.access and c.access[0]):
            raise DeviceError("refused", "this device is not accepted yet")
        if not relay.public_ip(ip) or port in relay.BLOCKED_PORTS:
            raise DeviceError("refused", "not a public internet address")
        if c.paused:
            raise DeviceError("paused", "paused on the device")
        if c.egress is None and time.monotonic() >= c.egress_retry:   # first connection here: its own addresses first
            c.egress = asyncio.get_running_loop().create_task(relay.learn_egress(self, c))
        if c.egress is not None:
            task = c.egress
            learned = await asyncio.shield(task)
            if not learned and c.egress is task:       # paused meanwhile, 1.1.1.1 slow or blocked: asked again later
                c.egress, c.egress_retry = None, time.monotonic() + relay.EGRESS_RETRY
        if any(relay.same_network(ip, a) for a in self.seen.get(device_id, ())):
            raise DeviceError("refused", "the device's own network")    # its router (hairpin) or a machine of the house
        return await self.open_raw(c, ip, port)

    def saw(self, device_id: str, addr: str) -> None:
        """An address of the device's own network (a websocket came from it, or the device goes out with it)."""
        from . import relay
        if not relay.public_ip(addr):
            return
        l = self.seen.setdefault(device_id, [])
        if addr in l:
            l.remove(addr)
        l.append(addr)
        del l[:-16]

    async def open_raw(self, c: Conn, ip: str, port: int):
        """open_tcp without the checks of the device's own addresses (relay.learn_egress)."""
        return await self._open(c, {"t": "tcp", "ip": ip, "port": port}, "tcp")

    async def open_stream(self, device_id: str, kind: str, **fields):
        """A stream of protocol v3 (`local`: a model server of the computer, `pty`: a terminal), once its function is on
        for both keys: a relay.Stream. Offline / DeviceError / TimeoutError."""
        c = self.conns.get(device_id)
        if c is None:
            raise Offline()
        await self.need(device_id, STREAM_FUNCTION[kind])
        if not (c.access and c.access[0]):
            raise DeviceError("refused", "this device is not accepted yet")
        if c.paused:
            raise DeviceError("paused", "paused on the device")
        s = await self._open(c, {"t": "stream", "kind": kind, **fields}, kind)
        try:                                           # a mode changed while it opened found no stream to close
            await self.need(device_id, STREAM_FUNCTION[kind])
        except BaseException:
            await s.close()
            raise
        return s

    async def _open(self, c: Conn, msg: dict, kind: str):
        from . import relay
        device_id = c.id
        if self.conns.get(device_id) is not c:
            raise Offline()
        if len(c.streams) >= relay.MAX_STREAMS:
            raise DeviceError("busy", "too many connections through this device")
        c._cids = c._cids % 0xFFFFFFFF + 1
        cid = c._cids
        s = relay.Stream(self, c, cid)
        s.kind = kind
        c.streams[cid] = s                             # before the request: the device may send bytes right after ok
        try:
            await self.request(device_id, {**msg, "c": cid}, relay.OPEN_TIMEOUT)
        except BaseException:
            c.streams.pop(cid, None)
            s.closed = True
            if self.conns.get(device_id) is c:          # a late ok would leave it open on the device: end it
                t = asyncio.get_running_loop().create_task(self._end_quietly(c, cid))
                _ENDS.add(t)
                t.add_done_callback(_ENDS.discard)
            raise
        if kind == "tcp":
            fresh = time.time() - c.relay_at > 30 or len(c.streams) == 1   # the device line says "browser exit"
            c.relay_at = time.time()
            if fresh:
                _invalidate()
        return s

    async def _end_quietly(self, c: Conn, cid: int) -> None:
        from . import relay
        with contextlib.suppress(Exception):
            await self.send_bytes(c, relay.frame(relay.OP_END, cid))

    async def request(self, device_id: str, msg: dict, timeout: float | None = None, claude: bool = False) -> dict:
        """Send a request, wait for its answer. Offline / DeviceError / asyncio.TimeoutError. `claude`: one of Claude's
        (the live view leaves the device to it while it runs and LIVE_YIELD_S after)."""
        c = self.conns.get(device_id)
        if c is None:
            raise Offline()
        if c.paused:
            raise DeviceError("paused", "paused on the device")
        self._rid += 1                                 # unique across connections: a late answer of an old socket
        rid = self._rid                                # (the app's queue outlives it) never completes a new request
        fut = asyncio.get_running_loop().create_future()
        c.wait[rid] = fut
        if claude:
            self.claude_busy[device_id] = self.claude_busy.get(device_id, 0) + 1
        try:
            try:
                await self.send(c, {**msg, "id": rid})
            except Exception as e:  # noqa: BLE001 - the socket went away mid-send
                raise Offline() from e
            r = await asyncio.wait_for(fut, timeout or TIMEOUTS.get(str(msg.get("t")), 20.0))
        finally:
            c.wait.pop(rid, None)
            if claude:
                n = self.claude_busy.get(device_id, 1) - 1
                if n > 0:
                    self.claude_busy[device_id] = n
                else:
                    self.claude_busy.pop(device_id, None)
                self.claude_done[device_id] = time.monotonic()
        if r.get("t") == "err":
            raise DeviceError(str(r.get("code") or "error")[:40], store._text(r.get("message"), 1000))
        return r

    # ---- who has it ----
    async def _state(self, c: Conn) -> None:
        if c.id in self.human:
            want = (True, "human")
        elif time.time() - self.claude_at.get(c.id, 0) < CLAUDE_BUSY_S:
            want = (True, "claude")
        else:
            want = (False, "")
        if want != c.busy:
            c.busy = want
            with contextlib.suppress(Exception):
                await self.send(c, {"t": "state", "busy": want[0], "by": want[1] or None})

    async def _access(self, c: Conn, dev: dict | None) -> None:
        """Tell the app whether it is accepted and its mode, when that changed (its terminal says it)."""
        if dev is None:
            return
        from . import wire_mode
        want = (bool(dev.get("confirmed")), wire_mode(dev, c.hello))
        if want != c.access:
            c.access = want
            with contextlib.suppress(Exception):
                await self.send(c, {"t": "access", "ok": want[0], "mode": want[1]})
        if "follow" in (c.hello.get("caps") or []):       # it picks its screen by itself (link/screen.go)
            return
        disp = dev.get("display") if isinstance(dev.get("display"), int) else -1
        if disp != (c.display if c.display is not None else -1) or (c.display is None and disp >= 0):
            c.display = disp
            with contextlib.suppress(Exception):
                await self.send(c, {"t": "display", "i": disp})

    async def _watch(self, c: Conn) -> None:
        """Tell the app when the live view opens and closes (its terminal says so instead of listing pictures)."""
        on = bool(self.viewers.get(c.id))
        if on != c.watched:
            c.watched = on
            with contextlib.suppress(Exception):
                await self.send(c, {"t": "watch", "on": on})

    async def access_changed(self, device_id: str) -> None:
        """Accepted, or its mode changed: told to the app now (the ticker would within 3 s)."""
        c = self.conns.get(device_id)
        if c is not None:
            await self._access(c, await asyncio.to_thread(store.get, device_id))

    def other_session(self, device_id: str, session: str) -> dict | None:
        """Another session acted on this device less than CLAUDE_BUSY_S ago: {session, owner, at}."""
        u = self.used_by.get(device_id)
        if u and u.get("session") != session and time.time() - float(u.get("at") or 0) < CLAUDE_BUSY_S:
            return u
        return None

    async def claude_acted(self, device_id: str, session: str = "", owner: str = "", acting: bool = True) -> None:
        """`acting` False (a look: screenshot, wait...): it does not take the device from a session acting on it."""
        now = time.time()
        fresh = now - self.claude_at.get(device_id, 0) >= CLAUDE_BUSY_S or \
            (self.used_by.get(device_id) or {}).get("session") != session
        self.claude_at[device_id] = now
        if acting or not self.other_session(device_id, session):
            self.used_by[device_id] = {"session": session, "owner": owner, "at": now}
        c = self.conns.get(device_id)
        if c is not None:
            await self._state(c)
        if fresh:
            _invalidate()

    async def take(self, device_id: str, vid: int) -> None:
        cur = self.human.get(device_id)
        if cur is None or cur[0] != vid:
            self.human[device_id] = (vid, time.time())
            _invalidate()
        c = self.conns.get(device_id)
        if c is not None:
            await self._state(c)

    async def release(self, device_id: str, vid: int | None = None) -> bool:
        cur = self.human.get(device_id)
        if cur is None or (vid is not None and cur[0] != vid):
            return False
        self.human.pop(device_id, None)
        c = self.conns.get(device_id)
        if c is not None:
            await self._state(c)
        _invalidate()
        return True

    def _ensure_ticker(self) -> None:
        if self._ticker is None or self._ticker.done():
            self._ticker = asyncio.get_running_loop().create_task(self._tick())

    async def _tick(self) -> None:
        """Claude idle for a while: the device stops saying "Claude is using it". A device removed from elsewhere
        (`maxxing devices remove`): its app is told to forget this server."""
        while True:
            await asyncio.sleep(3)
            try:
                known = {d["id"]: d for d in await asyncio.to_thread(store.devices)} if self.conns else {}
            except Exception:  # noqa: BLE001 - an unreadable file: check again next time
                known = {i: None for i in self.conns}
            for c in list(self.conns.values()):
                if c.id not in known:
                    await self.unpair(c.id)
                    continue
                await self._access(c, known[c.id])    # accepted / mode changed from the CLI
                if c.streams:                         # a function turned off from the CLI: its streams end
                    await self._functions_moved(c)
                if c.busy == (True, "claude"):
                    await self._state(c)
                    if not c.busy[0]:
                        _invalidate()

    # ---- live pictures ----
    def watch(self, device_id: str, vid: int, push: Callable[[Any], None]) -> None:
        """`push(jpeg bytes)` never waits (the viewer keeps only the newest picture)."""
        self.viewers.setdefault(device_id, {})[vid] = push
        t = self._frames.get(device_id)
        if t is None or t.done():
            self._frames[device_id] = asyncio.get_running_loop().create_task(self._pictures(device_id))
        self._tell_watch(device_id)
        _invalidate()

    def unwatch(self, device_id: str, vid: int) -> None:
        v = self.viewers.get(device_id) or {}
        v.pop(vid, None)
        if not v:
            self.viewers.pop(device_id, None)
            t = self._frames.pop(device_id, None)
            if t is not None:
                t.cancel()
        self._tell_watch(device_id)
        _invalidate()

    def _tell_watch(self, device_id: str) -> None:
        c = self.conns.get(device_id)
        if c is not None and c.watched != bool(self.viewers.get(device_id)):
            asyncio.get_running_loop().create_task(self._watch(c))

    async def _pictures(self, device_id: str) -> None:
        """~3 pictures a second while someone watches; nothing asked of the device otherwise."""
        import base64
        while self.viewers.get(device_id):
            t0 = time.monotonic()
            if self.claude_busy.get(device_id) or t0 - self.claude_done.get(device_id, -1e9) < LIVE_YIELD_S:
                await asyncio.sleep(0.1)               # Claude is using the device's one queue: its turn first
                continue
            try:
                r = await self.request(device_id, {"t": "shot", "max_w": LIVE_MAX_W, "quality": LIVE_QUALITY,
                                                   "live": True})
                data = base64.b64decode(str(r.get("jpeg") or ""), validate=False)
                if data:
                    for push in list((self.viewers.get(device_id) or {}).values()):
                        push(data)
            except (Offline, DeviceError, asyncio.TimeoutError, ValueError):
                await asyncio.sleep(1.0)
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001
                log.exception("live pictures of %s", device_id)
                await asyncio.sleep(1.0)
            await asyncio.sleep(max(0.05, 1.0 / LIVE_FPS - (time.monotonic() - t0)))

    async def shutdown(self) -> None:
        for t in [self._ticker, *self._frames.values()]:
            if t is not None:
                t.cancel()
        for c in list(self.conns.values()):
            with contextlib.suppress(Exception):
                await c.ws.close(code=1001)


def _invalidate() -> None:
    from .. import bus
    bus.invalidate("devices")


_hub = Hub()


def hub() -> Hub:
    return _hub
