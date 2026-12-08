"""Mechanics every adapter (channels/*.py) needs, written once: an HTTP call that respects rate limits, a capped
download, a reconnect loop with backoff, a filter of redelivered ids, in-order delivery per chat, a typing throttle.
Each adapter keeps its platform's own words (error messages, codes): these only replace copies of the same plumbing.
"""
from __future__ import annotations

import asyncio
import collections
import contextlib
import os
import random
import tempfile
import time
from pathlib import Path
from typing import Any, Awaitable, Callable

import httpx

from .base import ChannelError

Sleep = Callable[[float], Awaitable[Any]]
DOWNLOAD_TIMEOUT = httpx.Timeout(300.0, connect=10.0)
REDIRECTS = 5


# ---- HTTP --------------------------------------------------------------------------------------
def retry_after(resp: httpx.Response, default: float = 1.0) -> float:
    """The seconds a refusal asks to wait (Retry-After in seconds), `default` when absent or unreadable."""
    try:
        return max(0.0, float(resp.headers.get("Retry-After") or default))
    except ValueError:
        return default


def _on_429(resp: httpx.Response) -> float | None:
    return retry_after(resp) if resp.status_code == 429 else None


def json_of(resp: httpx.Response, default: Any = None) -> Any:
    """The JSON body, `default` when empty or not JSON (an HTML error page of a proxy...)."""
    if not resp.content:
        return default
    try:
        return resp.json()
    except ValueError:
        return default


async def request(client: httpx.AsyncClient, method: str, url: str, *, who: str, tries: int = 3,
                  max_wait: float = 30.0, limited: Callable[[httpx.Response], float | None] = _on_429,
                  sleep: Sleep | None = None, unreachable: tuple[str, str] = ("unreachable", "network"),
                  **kw: Any) -> httpx.Response:
    """One call with the platform's rate limit respected: while `limited(resp)` gives a wait (default: a 429's
    Retry-After) and tries are left, sleep that long and try again; a wait above `max_wait` is not waited (the
    refusal comes back). Returns the last response: the adapter maps statuses to its own ChannelError.
    A network error -> ChannelError("<who> <unreachable[0]> (<exception type>)", unreachable[1]): only the type,
    never the exception's text (httpx quotes the URL or a header: a token can be in either).
    `sleep`: the adapter's module-level `_sleep` (tests replace it), read at call time."""
    tries = max(1, tries)
    for attempt in range(tries):
        try:
            resp = await client.request(method, url, **kw)
        except (httpx.HTTPError, httpx.InvalidURL) as e:
            raise ChannelError(f"{who} {unreachable[0]} ({type(e).__name__})", unreachable[1]) from None
        wait = limited(resp)
        if wait is None or attempt == tries - 1 or wait > max_wait:
            return resp
        await (sleep or asyncio.sleep)(wait)
    return resp                                         # pragma: no cover - the loop always returns


def same_origin(a: str, b: str) -> bool:
    """Same scheme, host and port: the headers (a token) may follow a redirect (as httpx's own redirects: never to
    plain http, never to another port)."""
    x, y = httpx.URL(a), httpx.URL(b)
    return (x.scheme, x.host.lower(), x.port) == (y.scheme, y.host.lower(), y.port)


@contextlib.asynccontextmanager
async def stream(client: httpx.AsyncClient, url: str, *, headers: dict | None = None,
                 allowed: Callable[[str], bool] | None = None, hops: Callable[[str], bool] | None = None,
                 timeout: Any = DOWNLOAD_TIMEOUT, who: str = "", redirects: int = REDIRECTS):
    """GET `url` as a stream, following redirects here. `allowed`: the first address must pass it (the host the
    token is meant for); `hops`: each redirect must pass it (None: any host). The headers (the token) are dropped
    as soon as a redirect leaves the first origin (host, scheme or port). Yields the final response (any status).
    Redirects are always followed here, never by the client (a client made with follow_redirects=True would skip
    `hops` and keep the token)."""
    hdrs = dict(headers or {})
    first = url
    for hop in range(redirects + 1):
        check = allowed if hop == 0 else hops
        if check is not None and not check(url):
            raise ChannelError(f"{who or 'The app'}: refused a file address outside the platform", "bad_url")
        if not same_origin(url, first):
            hdrs = {}
        resp = await client.send(client.build_request("GET", url, headers=hdrs, timeout=timeout), stream=True,
                                 follow_redirects=False)
        if not (resp.is_redirect and resp.headers.get("location")):
            try:
                yield resp
            finally:
                await resp.aclose()
            return
        url = str(resp.url.join(resp.headers["location"]))
        await resp.aclose()
    raise ChannelError(f"{who or 'The app'}: too many redirects", "redirects")


async def save(resp: httpx.Response, dest: Path, max_bytes: int, too_big: str = "file is too big") -> Path:
    """Write a streamed body to `dest` through `dest.part` (renamed at the end: never half a file under the real
    name), stopping at `max_bytes` (ChannelError "too_big"). File writes are short and local: on the loop, as the
    adapters always did."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    # a name of its own, made here (O_EXCL, 0600): never a file or link already there
    fd, name = tempfile.mkstemp(prefix=f".{dest.name[:60]}.", suffix=".part", dir=dest.parent)
    tmp = Path(name)
    try:
        size = 0
        with os.fdopen(fd, "wb") as out:
            async for chunk in resp.aiter_bytes():
                size += len(chunk)
                if size > max_bytes:
                    raise ChannelError(too_big, "too_big")
                out.write(chunk)
        os.replace(tmp, dest)
    finally:
        tmp.unlink(missing_ok=True)
    return dest


async def read_capped(resp: httpx.Response, max_bytes: int, too_big: str = "file is too big") -> bytes:
    """A streamed body in memory (a file to decrypt), stopping at `max_bytes`."""
    buf = bytearray()
    async for chunk in resp.aiter_bytes():
        buf += chunk
        if len(buf) > max_bytes:
            raise ChannelError(too_big, "too_big")
    return bytes(buf)


async def download(client: httpx.AsyncClient, url: str, dest: Path, *, who: str, max_bytes: int,
                   headers: dict | None = None, allowed: Callable[[str], bool] | None = None,
                   hops: Callable[[str], bool] | None = None, check: Callable[[httpx.Response], None] | None = None, timeout: Any = DOWNLOAD_TIMEOUT,
                   too_big: str = "file is too big", unreachable: tuple[str, str] = ("download failed", "network")) -> Path:
    """`stream` + `save`: a status other than 200 -> ChannelError("<who> download failed (HTTP n)", "http_<n>");
    `check(resp)` may refuse more (raise ChannelError: Slack's HTML sign-in page). A network error ->
    ChannelError("<who> <unreachable[0]> (<type>)", unreachable[1])."""
    try:
        async with stream(client, url, headers=headers, allowed=allowed, hops=hops, timeout=timeout, who=who) as r:
            if r.status_code != 200:
                raise ChannelError(f"{who} download failed (HTTP {r.status_code})", f"http_{r.status_code}")
            if check is not None:
                check(r)
            return await save(r, dest, max_bytes, too_big)
    except (httpx.HTTPError, httpx.InvalidURL) as e:
        raise ChannelError(f"{who} {unreachable[0]} ({type(e).__name__})", unreachable[1]) from None


# ---- connection loops --------------------------------------------------------------------------
class Fatal(Exception):
    """Raised by one connection attempt when the user must act (bad token, unlinked account): the loop stops."""


class Backoff:
    """Exponential backoff with jitter. A connection that lived `healthy` seconds starts again from `first`."""

    def __init__(self, first: float = 1.0, cap: float = 120.0, jitter: float = 0.25, healthy: float = 60.0):
        self.first, self.cap, self.jitter, self.healthy = first, cap, jitter, healthy
        self.delay = first
        self._floor = 0.0

    def reset(self) -> None:
        self.delay = self.first

    def floor(self, seconds: float) -> None:
        """The platform asked for a longer pause (Matrix retry_after_ms): the next wait is at least this."""
        self._floor = max(self._floor, seconds)

    def next(self) -> float:
        d = max(self.delay, self._floor)
        self.delay, self._floor = min(self.delay * 2, self.cap), 0.0
        return d + random.uniform(0, d * self.jitter)


async def reconnect(once: Callable[[], Awaitable[Any]], *, stopping: Callable[[], bool], backoff: Backoff,
                    on_error: Callable[[BaseException], Any], sleep: Sleep | None = None) -> None:
    """Run `once()` (connect, read until the connection drops) until `stopping()`. Never raises but cancellation.
    - `Fatal` -> on_error(e), the loop ends;
    - another exception -> on_error(e) (returning True ends the loop: a refusal the user must fix), then a wait;
    - once() returning "again" reconnects at once (the platform asked to);
    - a connection that lived `backoff.healthy` seconds resets the backoff."""
    while not stopping():
        began = time.monotonic()
        again = False
        try:
            again = await once() == "again"
        except asyncio.CancelledError:
            raise
        except Fatal as e:
            on_error(e)
            return
        except Exception as e:  # noqa: BLE001 - network, platform down: retry later, never crash the server
            if on_error(e):
                return
        if stopping():
            return
        if time.monotonic() - began >= backoff.healthy:
            backoff.reset()
        if not again:
            await (sleep or asyncio.sleep)(backoff.next())


# ---- memory of ids, order, throttles -----------------------------------------------------------
class Lru(collections.OrderedDict):
    """A bounded map, oldest dropped first: redelivered event ids, message id -> author / quote token..."""

    def __init__(self, keep: int):
        super().__init__()
        self.keep = keep

    def put(self, key: Any, value: Any = None) -> None:
        self.pop(key, None)
        self[key] = value
        while len(self) > self.keep:
            self.popitem(last=False)

    def first(self, key: Any) -> bool:
        """True the first time `key` is seen (then remembered); an empty key is always new (nothing to compare)."""
        if not key:
            return True
        if key in self:
            return False
        self.put(key)
        return True


class Serial:
    """Coroutines run one after the other per key, in the order handed in. For adapters that must await something
    between receiving and `core.receive` (LINE reads the sender's name) or that order buttons with messages: the
    core's own per-(app, chat, thread) lock orders `receive` calls only from the moment they reach it."""

    def __init__(self, spawn: Callable[..., asyncio.Future] | None = None):
        self._spawn = spawn
        self._last: dict[Any, asyncio.Future] = {}

    def run(self, key: Any, coro: Awaitable[Any], name: str = "msg-in") -> asyncio.Future:
        prev = self._last.get(key)

        async def after() -> Any:
            if prev is not None and not prev.done():
                await asyncio.wait([prev])
            return await coro
        t = self._spawn(after(), name) if self._spawn else asyncio.ensure_future(after())
        self._last[key] = t

        def done(f: asyncio.Future) -> None:
            if self._last.get(key) is f:
                self._last.pop(key)
            if f.cancelled() and asyncio.iscoroutine(coro):
                coro.close()                            # cancelled before its turn (stop): never "never awaited"
        t.add_done_callback(done)
        return t


class Throttle:
    """At most once per `every` seconds per key ("typing…" indicators)."""
    KEEP = 2000

    def __init__(self, every: float):
        self.every = every
        self._at: dict[Any, float] = {}

    def ready(self, key: Any) -> bool:
        now = time.monotonic()
        if now - self._at.get(key, -self.every) < self.every:
            return False
        if len(self._at) >= self.KEEP:                 # old keys only: they would be ready anyway
            self._at = {k: t for k, t in self._at.items() if now - t < self.every}
        self._at[key] = now
        return True

    def forget(self, key: Any) -> bool:
        """The next `ready(key)` is True (a new message came); True when `key` was throttled."""
        return self._at.pop(key, None) is not None
