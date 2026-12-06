"""messaging/net.py: the plumbing shared by the adapters."""
from __future__ import annotations

import asyncio

import httpx
import pytest

from maxxing.messaging import net
from maxxing.messaging.base import ChannelError


def run(coro):
    return asyncio.run(coro)


def _client(handler) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


def test_request_waits_retry_after_then_gives_the_answer():
    calls, waits = [], []

    def handler(req):
        calls.append(req)
        return httpx.Response(429, headers={"Retry-After": "2"}) if len(calls) < 3 else httpx.Response(200, json={})

    async def sleep(s):
        waits.append(s)

    async def go():
        async with _client(handler) as c:
            return await net.request(c, "GET", "https://x.test/a", who="X", sleep=sleep)
    assert run(go()).status_code == 200 and waits == [2.0, 2.0]


def test_request_gives_up_on_long_waits_and_after_the_last_try():
    def handler(req):
        return httpx.Response(429, headers={"Retry-After": "999"})

    async def go(tries):
        async with _client(handler) as c:
            return await net.request(c, "GET", "https://x.test/a", who="X", tries=tries, sleep=None)
    assert run(go(3)).status_code == 429                # 999 s > max_wait: not waited


def test_request_network_error_never_quotes_the_url():
    def handler(req):
        raise httpx.ConnectError("boom https://x.test/bot123:SECRET/getMe")

    async def go():
        async with _client(handler) as c:
            await net.request(c, "GET", "https://x.test/bot123:SECRET/getMe", who="X",
                              unreachable=("did not answer", "unreachable"))
    with pytest.raises(ChannelError) as e:
        run(go())
    assert e.value.code == "unreachable" and "SECRET" not in str(e.value) and str(e.value) == "X did not answer (ConnectError)"


def test_download_part_file_cap_and_token_dropped_off_host(tmp_path):
    seen = []

    def handler(req):
        seen.append(req)
        if req.url.host == "a.test":
            return httpx.Response(302, headers={"location": "https://cdn.test/f"})
        return httpx.Response(200, content=b"x" * 100)

    async def go(dest, cap, **kw):
        async with _client(handler) as c:
            return await net.download(c, "https://a.test/f", dest, who="X", max_bytes=cap,
                                      headers={"Authorization": "Bearer T"}, **kw)
    assert run(go(tmp_path / "f", 1000)).read_bytes() == b"x" * 100
    assert seen[0].headers["authorization"] == "Bearer T" and "authorization" not in seen[1].headers
    with pytest.raises(ChannelError) as e:
        run(go(tmp_path / "g", 10))
    assert e.value.code == "too_big" and not list(tmp_path.glob("g*"))
    with pytest.raises(ChannelError) as e:              # a redirect outside the allowed hosts
        run(go(tmp_path / "h", 1000, hops=lambda u: "a.test" in u))
    assert e.value.code == "bad_url"
    with pytest.raises(ChannelError):
        run(go(tmp_path / "i", 1000, allowed=lambda u: False))


def test_reconnect_backoff_fatal_and_again():
    sleeps, errors, runs = [], [], []

    async def once():
        runs.append(1)
        if len(runs) == 1:
            return "again"                              # no wait
        if len(runs) < 4:
            raise OSError("cut")
        raise net.Fatal("bad token")

    async def sleep(s):
        sleeps.append(s)
    run(net.reconnect(once, stopping=lambda: False, backoff=net.Backoff(first=1, cap=3, jitter=0),
                      on_error=errors.append, sleep=sleep))
    assert len(runs) == 4 and sleeps == [1, 2] and isinstance(errors[-1], net.Fatal)


def test_reconnect_on_error_true_stops():
    async def once():
        raise ValueError("refused")
    run(net.reconnect(once, stopping=lambda: False, backoff=net.Backoff(), on_error=lambda e: True))


def test_backoff_floor():
    b = net.Backoff(first=1, cap=8, jitter=0)
    b.floor(30)
    assert b.next() == 30 and b.next() == 2


def test_lru_and_throttle():
    seen = net.Lru(2)
    assert seen.first("a") and not seen.first("a") and seen.first("") and seen.first("")
    seen.first("b"), seen.first("c")
    assert "a" not in seen and list(seen) == ["b", "c"]
    t = net.Throttle(60)
    assert t.ready("c") and not t.ready("c") and t.forget("c") and t.ready("c") and not t.forget("x")


def test_serial_keeps_the_order_per_key():
    out = []

    async def work(name, delay):
        await asyncio.sleep(delay)
        out.append(name)

    async def go():
        s = net.Serial()
        a = s.run("chat", work("a1", 0.03))
        s.run("other", work("b1", 0))
        last = s.run("chat", work("a2", 0))
        await asyncio.gather(a, last)
        await asyncio.sleep(0)
        return s
    s = run(go())
    assert out.index("a1") < out.index("a2") and out[0] == "b1" and not s._last
