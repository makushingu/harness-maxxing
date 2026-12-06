"""A device as an exit of the Harness Browser: its TCP connections, through the device's websocket.

The Harness Browser's proxy sends a profile's connections out by an exit (browser/exits.py); an exit of type `device`
is one of the person's devices running Harness Link (a computer at home, a phone on 4G): the sites see the device's
address. Chromium and the pages stay on this server; the device only carries bytes.

    browser proxy --SOCKS5 127.0.0.1:<port>, user = device id, password = this process's token--> Socks (here)
      --{"t":"tcp", id, c, ip, port} then binary frames on the device's websocket--> Harness Link --TCP--> the site

Binary frame (both ways): 1 byte op (0 data, 1 end, 2 ack) + uint32 big-endian connection number `c` + the bytes (data,
at most CHUNK; ack: uint32 big-endian, the bytes of one data frame now handed to the site / the proxy). Each side keeps
at most WINDOW bytes and WINDOW_FRAMES data frames of a connection not acked yet: a slow side slows the other down
instead of being cut. The device itself refuses any address that is not on the public internet (never the house's
network, nor its own addresses and on-link networks) and port 25; this server refuses them first (the proxy checked
the address it sends, `ip` is never a name), and refuses the device's own public addresses (`Hub.seen`: where its
websockets came from, and where it goes out, asked through it by `learn_egress` before the first connection of each
websocket: its house's router, reachable by hairpin NAT). IPv4 exact, IPv6 by /56.

The SOCKS listener is on 127.0.0.1 only, with a password made at start (never written anywhere): another program of
this server cannot use a device's address without it.
"""
from __future__ import annotations

import asyncio
import contextlib
import hmac
import ipaddress
import logging
import secrets
import struct

from ..browser import rules

log = logging.getLogger("maxxing.devices")

CHUNK = 32 * 1024
OPEN_TIMEOUT = 12.0                   # the device dials for 10 s; the proxy gives up after 15 s
HANDSHAKE_TIMEOUT = 10.0              # the whole SOCKS handshake of a local client
MAX_STREAMS = 128                     # per device, at once
PENDING_MAX = 16 * 1024 * 1024        # bytes from the device not yet read by the proxy: more = that connection is cut
WINDOW = 1024 * 1024                  # bytes sent and not acked yet, per connection
WINDOW_FRAMES = 128                   # data frames sent and not acked yet (the device queues 256)
ACK_WAIT = 300.0                      # no ack for this long with a full window: the connection ends (the proxy's idle)
OP_DATA, OP_END, OP_ACK = 0, 1, 2
BLOCKED_PORTS = {0, 25}


def public_ip(ip: str) -> bool:
    """The browser proxy's own rule: an IPv4 address written as IPv6 (mapped, 6to4, NAT64 64:ff9b::/96) is judged as
    the IPv4 address it reaches (64:ff9b::c0a8:101 is 192.168.1.1)."""
    try:
        a = ipaddress.ip_address(ip)
    except ValueError:
        return False
    return rules.ip_public(a)


def _v4(a: ipaddress.IPv4Address | ipaddress.IPv6Address) -> ipaddress.IPv4Address | ipaddress.IPv6Address:
    if isinstance(a, ipaddress.IPv6Address):
        if a.ipv4_mapped:
            return a.ipv4_mapped
        if a in rules.NAT64:
            return ipaddress.IPv4Address(int(a) & 0xFFFFFFFF)
    return a


EGRESS_PROBES = ["1.1.1.1", "2606:4700:4700::1111"]   # answer /cdn-cgi/trace with "ip=<the caller's address>"
EGRESS_PORT = 80
EGRESS_TIMEOUT = 3.0
EGRESS_RETRY = 30.0                   # nothing learned: asked again after this long


async def learn_egress(hub, conn) -> int:
    """The addresses the device goes out with (its house's router, the phone's 4G): asked through the device itself,
    once per websocket, before its first browser connection, so that a page can never reach them (a name of the page's
    site pointed at the router: hairpin NAT). An address it cannot reach (no IPv6) is skipped. Returns how many
    addresses were learned."""
    learned = 0

    async def one(ip: str) -> None:
        nonlocal learned
        s = None
        try:
            s = await hub.open_raw(conn, ip, EGRESS_PORT)
            await s.write(b"GET /cdn-cgi/trace HTTP/1.1\r\nHost: one.one.one.one\r\nConnection: close\r\n\r\n")
            out = b""
            while len(out) < 8192 and (part := await s.read()):
                out += part
                await s.consumed(len(part))
            for line in out.decode("latin-1").splitlines():
                if line.startswith("ip="):
                    hub.saw(conn.id, line[3:].strip())
                    learned += 1
        except Exception:  # noqa: BLE001 - no answer: nothing learned
            pass
        finally:
            if s is not None:
                await s.close()
    with contextlib.suppress(asyncio.TimeoutError):
        await asyncio.wait_for(asyncio.gather(*(one(ip) for ip in EGRESS_PROBES)), EGRESS_TIMEOUT)
    return learned


def same_network(ip: str, peer: str) -> bool:
    """`ip` is the device's own public address (`peer`: where its websocket comes from, or where it goes out): the
    same IPv4 address, or the same IPv6 /56 (the house's networks, whose machines have public IPv6 addresses)."""
    try:
        a, b = ipaddress.ip_address(ip), ipaddress.ip_address(peer)
    except ValueError:
        return False
    a, b = _v4(a), _v4(b)                               # NAT64 too: a 4G network with IPv6 only writes them so
    if a.version != b.version:
        return False
    if a.version == 4:
        return a == b
    return ipaddress.ip_network(f"{b}/56", strict=False) == ipaddress.ip_network(f"{a}/56", strict=False)


def ack(c: int, n: int) -> bytes:
    return frame(OP_ACK, c, struct.pack(">I", n))


def frame(op: int, c: int, data: bytes = b"") -> bytes:
    return struct.pack(">BI", op, c) + data


def parse(raw: bytes) -> tuple[int, int, bytes] | None:
    if len(raw) < 5:
        return None
    op, c = struct.unpack(">BI", raw[:5])
    return op, c, raw[5:]


class Stream:
    """One TCP connection opened by the device. read() -> b"" once it ended."""

    def __init__(self, hub, conn, c: int) -> None:
        self.hub, self.conn, self.c = hub, conn, c
        self.kind = "tcp"             # tcp (a browser exit), local (a model server of the computer), pty (a terminal)
        self.q: asyncio.Queue[bytes | None] = asyncio.Queue()
        self.pending = 0
        self.ended = False            # the device said end (or went away)
        self.closed = False           # we said end
        self.unacked = 0              # bytes sent to the device, not acked yet
        self.frames = 0               # data frames sent to the device, not acked yet
        self.room = asyncio.Event()
        self.room.set()

    def acked(self, n: int) -> None:
        """The device handed one data frame (n bytes) to the site."""
        self.unacked = max(0, self.unacked - n)
        self.frames = max(0, self.frames - 1)
        self.room.set()

    def _full(self, n: int) -> bool:
        return self.frames >= WINDOW_FRAMES or (self.unacked > 0 and self.unacked + n > WINDOW)

    def feed(self, data: bytes | None) -> None:
        if self.ended:
            return
        if data is None:
            self.ended = True
            self.room.set()
            self.q.put_nowait(None)
            return
        self.pending += len(data)
        if self.pending > PENDING_MAX:  # the reader does not keep up: cut it rather than fill the memory
            self.ended = True
            self.q.put_nowait(None)
            from .hub import _ENDS
            t = asyncio.get_running_loop().create_task(self.close())
            _ENDS.add(t)
            t.add_done_callback(_ENDS.discard)
            return
        self.q.put_nowait(data)

    async def read(self) -> bytes:
        data = await self.q.get()
        if data is None:
            self.q.put_nowait(None)   # later reads say the end too
            return b""
        self.pending -= len(data)
        return data

    async def write(self, data: bytes) -> None:
        if self.closed or self.ended:
            raise ConnectionError("the connection through the device ended")
        for i in range(0, len(data), CHUNK):
            part = data[i:i + CHUNK]
            while self._full(len(part)) and not (self.closed or self.ended):
                self.room.clear()
                try:
                    await asyncio.wait_for(self.room.wait(), ACK_WAIT)
                except asyncio.TimeoutError:
                    raise ConnectionError("the device stopped taking bytes") from None
            if self.closed or self.ended:
                raise ConnectionError("the connection through the device ended")
            self.unacked += len(part)
            self.frames += 1
            await self.hub.send_bytes(self.conn, frame(OP_DATA, self.c, part))

    async def consumed(self, n: int) -> None:
        """The proxy took n bytes of one data frame of the device: the device may send more."""
        if self.closed or self.ended or self.hub.conns.get(self.conn.id) is not self.conn:
            return
        with contextlib.suppress(Exception):
            await self.hub.send_bytes(self.conn, ack(self.c, n))

    async def close(self) -> None:
        if self.closed:
            return
        self.closed = True
        self.room.set()
        if not self.ended:                            # the whole connection ends: the reader stops waiting
            self.ended = True
            self.q.put_nowait(None)
        self.conn.streams.pop(self.c, None)
        if not self.conn.streams:
            from .hub import _invalidate
            _invalidate()                             # the device line stops saying "browser exit"
        if self.hub.conns.get(self.conn.id) is self.conn:
            with contextlib.suppress(Exception):
                await self.hub.send_bytes(self.conn, frame(OP_END, self.c))


class Socks:
    """The loopback SOCKS5 (user/password) that the browser's proxy uses as the upstream of a device exit."""

    def __init__(self) -> None:
        self.token = secrets.token_urlsafe(24)
        self.port = 0
        self.loop: asyncio.AbstractEventLoop | None = None
        self._server: asyncio.base_events.Server | None = None
        self._locks: dict[int, asyncio.Lock] = {}

    def ready(self, loop) -> bool:
        return bool(self.port) and self.loop is loop and loop is not None and not loop.is_closed()

    async def ensure(self) -> int:
        loop = asyncio.get_running_loop()
        async with self._locks.setdefault(id(loop), asyncio.Lock()):
            if not self.ready(loop):                  # first use, or a new event loop (tests, a restart in place)
                self._server = await asyncio.start_server(self._client, "127.0.0.1", 0)
                self.port, self.loop = self._server.sockets[0].getsockname()[1], loop
        return self.port

    async def close(self) -> None:
        if self._server is not None:
            self._server.close()
            self._server = None

    async def _client(self, r: asyncio.StreamReader, w: asyncio.StreamWriter) -> None:
        from .hub import DeviceError, Offline, hub
        s: Stream | None = None
        try:
            got = await asyncio.wait_for(self._handshake(r, w), HANDSHAKE_TIMEOUT)
            if got is None:
                return
            user, ip, port = got
            try:
                s = await hub().open_tcp(user, ip, port)
            except Offline:
                w.write(b"\x05\x03\x00\x01" + bytes(6))      # network unreachable: the device is offline
                return
            except DeviceError as e:
                code = {"refused": 2, "paused": 3, "unsupported": 3}.get(e.code, 5)
                w.write(b"\x05" + bytes([code]) + b"\x00\x01" + bytes(6))
                return
            except asyncio.TimeoutError:
                w.write(b"\x05\x04\x00\x01" + bytes(6))
                return
            w.write(b"\x05\x00\x00\x01" + bytes(6))
            await w.drain()
            await asyncio.gather(self._up(r, s), self._down(s, w))
        except (asyncio.IncompleteReadError, asyncio.TimeoutError, ConnectionError, OSError, ValueError):
            pass
        except Exception:  # noqa: BLE001
            log.exception("device exit connection")
        finally:
            if s is not None:
                await s.close()
            with contextlib.suppress(Exception):
                w.close()

    async def _handshake(self, r: asyncio.StreamReader, w: asyncio.StreamWriter) -> tuple[str, str, int] | None:
        """SOCKS5 greeting, user/password, CONNECT: (device id, ip, port), or None once refused."""
        ver, n = await r.readexactly(2)
        methods = await r.readexactly(n)
        if ver != 5 or 2 not in methods:
            w.write(b"\x05\xff")
            return None
        w.write(b"\x05\x02")
        await w.drain()
        sub, ulen = await r.readexactly(2)
        user = (await r.readexactly(ulen)).decode("utf-8", "replace")
        plen = (await r.readexactly(1))[0]
        pw = await r.readexactly(plen)
        if sub != 1 or not hmac.compare_digest(pw, self.token.encode()):
            w.write(b"\x01\x01")
            return None
        w.write(b"\x01\x00")
        await w.drain()
        ver, cmd, _, atyp = await r.readexactly(4)
        if atyp not in (1, 4) or cmd != 1:      # CONNECT to an address only: the proxy resolved and checked it
            w.write(b"\x05\x08\x00\x01" + bytes(6))
            return None
        ip = str(ipaddress.ip_address(await r.readexactly(4 if atyp == 1 else 16)))
        port = struct.unpack(">H", await r.readexactly(2))[0]
        if not public_ip(ip) or port in BLOCKED_PORTS:
            w.write(b"\x05\x02\x00\x01" + bytes(6))
            return None
        return user, ip, port

    @staticmethod
    async def _up(r: asyncio.StreamReader, s: Stream) -> None:
        try:
            while True:
                data = await r.read(CHUNK)
                if not data:
                    break
                await s.write(data)
        except (ConnectionError, OSError):
            pass
        await s.close()

    @staticmethod
    async def _down(s: Stream, w: asyncio.StreamWriter) -> None:
        try:
            while True:
                data = await s.read()
                if not data:
                    break
                w.write(data)
                await w.drain()
                await s.consumed(len(data))
        except (ConnectionError, OSError):
            pass
        with contextlib.suppress(Exception):
            if w.can_write_eof():
                w.write_eof()
        if s.closed:                                  # both ways done
            with contextlib.suppress(Exception):
                w.close()


_socks = Socks()


def socks() -> Socks:
    return _socks


def ensure_sync(timeout: float = 10.0) -> int:
    """The listener's port, started on the server's event loop if needed (called from a worker thread)."""
    from .. import bus
    loop = bus._loop
    if _socks.ready(loop):
        return _socks.port
    if loop is None:
        raise RuntimeError("no event loop")
    try:
        running = asyncio.get_running_loop()
    except RuntimeError:
        running = None
    if running is loop:
        raise RuntimeError("ensure_sync from the event loop: await socks().ensure()")
    return asyncio.run_coroutine_threadsafe(_socks.ensure(), loop).result(timeout)
