"""Final bug pass on the shared messaging plumbing (net.py) and the core's settings cache."""
from __future__ import annotations

import asyncio
import gc
import json
import warnings

import httpx
import pytest

from maxxing import config
from maxxing.messaging import net, store
from maxxing.messaging.base import ChannelError


def run(coro):
    return asyncio.run(coro)


def _redirecting(target: str, seen: list):
    def handler(req):
        seen.append(req)
        if req.url.path == "/start":
            return httpx.Response(302, headers={"location": target})
        return httpx.Response(200, content=b"ok")
    return handler


@pytest.mark.parametrize("target", ["http://a.test/f", "https://a.test:8443/f"])
def test_token_dropped_when_a_redirect_changes_scheme_or_port(tmp_path, target):
    seen: list = []

    async def go():
        async with httpx.AsyncClient(transport=httpx.MockTransport(_redirecting(target, seen))) as c:
            return await net.download(c, "https://a.test/start", tmp_path / "f", who="X", max_bytes=100,
                                      headers={"Authorization": "Bearer T"})
    assert run(go()).read_bytes() == b"ok"
    assert seen[0].headers.get("authorization") == "Bearer T" and "authorization" not in seen[1].headers


def test_same_origin_redirect_keeps_the_token(tmp_path):
    seen: list = []

    async def go():
        async with httpx.AsyncClient(transport=httpx.MockTransport(_redirecting("/f", seen))) as c:
            return await net.download(c, "https://a.test/start", tmp_path / "f", who="X", max_bytes=100,
                                      headers={"Authorization": "Bearer T"})
    run(go())
    assert seen[1].headers.get("authorization") == "Bearer T"


def test_a_client_that_follows_redirects_itself_cannot_skip_the_checks(tmp_path):
    seen: list = []

    async def go():
        async with httpx.AsyncClient(transport=httpx.MockTransport(_redirecting("https://evil.test/f", seen)),
                                     follow_redirects=True) as c:
            await net.download(c, "https://a.test/start", tmp_path / "f", who="X", max_bytes=100,
                               headers={"Authorization": "Bearer T"}, hops=lambda u: "a.test" in u)
    with pytest.raises(ChannelError) as e:
        run(go())
    assert e.value.code == "bad_url" and [r.url.host for r in seen] == ["a.test"]


def test_request_with_no_tries_never_sleeps():
    waits: list = []

    async def sleep(s):
        waits.append(s)

    async def go():
        async with httpx.AsyncClient(transport=httpx.MockTransport(
                lambda r: httpx.Response(429, headers={"Retry-After": "2"}))) as c:
            return await net.request(c, "GET", "https://x.test/", who="X", tries=0, sleep=sleep)
    assert run(go()).status_code == 429 and waits == []


def test_request_invalid_url_is_a_channel_error_without_the_url():
    async def go():
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(200))) as c:
            await net.request(c, "GET", "https://x.test/bot1:SECRET/\x01", who="X")
    with pytest.raises(ChannelError) as e:
        run(go())
    assert "SECRET" not in str(e.value) and e.value.code == "network"


def test_save_cancelled_midway_leaves_no_part_file(tmp_path):
    class Slow(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b"a" * 10
            await asyncio.sleep(10)
            yield b"b"

    async def go():
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(200, stream=Slow()))) as c:
            t = asyncio.ensure_future(net.download(c, "https://x.test/f", tmp_path / "f", who="X", max_bytes=100))
            for _ in range(50):
                await asyncio.sleep(0.01)
                if (tmp_path / "f.part").exists():
                    break
            t.cancel()
            with pytest.raises(asyncio.CancelledError):
                await t
    run(go())
    assert list(tmp_path.iterdir()) == []


def test_serial_failure_does_not_block_and_cancelled_items_are_closed():
    out: list = []

    async def boom():
        raise ValueError("x")

    async def ok(name):
        out.append(name)

    async def slow():
        await asyncio.sleep(10)

    async def go():
        s = net.Serial()
        s.run("k", boom())
        b = s.run("k", ok("b"))
        await b
        assert out == ["b"] and not s._last
        first = s.run("k", slow())
        waiting = s.run("k", ok("never"))
        await asyncio.sleep(0)
        first.cancel()
        waiting.cancel()
        await asyncio.gather(first, waiting, return_exceptions=True)
        return s
    with warnings.catch_warnings(record=True) as got:
        warnings.simplefilter("always")
        s = run(go())
        gc.collect()
    assert out == ["b"] and not s._last
    assert not [w for w in got if "never awaited" in str(w.message)]


def test_settings_see_a_config_written_by_another_process():
    store.update("slack", enabled=True, home="C1")
    assert store.settings("slack")["home"] == "C1"
    raw = json.loads(config.config_path().read_text())    # the CLI / a cron rewrites config.json
    raw["messaging"]["slack"]["home"] = "C2-from-the-cli"
    config.config_path().write_text(json.dumps(raw))
    st = store.settings("slack")
    assert st["home"] == "C2-from-the-cli"
    st["options"]["x"] = 1                                # a caller's copy never leaks into the shared cache
    st["owners"].append("u")
    assert store.settings("slack")["options"] == {} and store.settings("slack")["owners"] == []
