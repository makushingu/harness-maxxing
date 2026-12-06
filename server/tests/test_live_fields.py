"""browser/live_fields: the fields' boxes for a touch screen, and the reveal of the focused one."""
import asyncio

from maxxing.browser import live_fields


class FakeCdp:
    def __init__(self, value=None, fail=False):
        self.value, self.fail, self.sent = value, fail, []

    async def call(self, method, params, session=None, timeout=None):
        if self.fail:
            raise RuntimeError("gone")
        return {"result": {"value": self.value}}

    async def send_nowait(self, method, params=None, session=None):
        self.sent.append((method, params["expression"], session))


def test_fields_are_returned():
    rects = [[0.1, 0.2, 0.5, 0.05, "password"]]
    assert asyncio.run(live_fields.handle(FakeCdp(rects), "s1", "fields")) == {"t": "fields", "rects": rects}


def test_a_page_that_fails_gives_no_fields():
    assert asyncio.run(live_fields.handle(FakeCdp(fail=True), "s1", "fields")) == {"t": "fields", "rects": []}
    assert asyncio.run(live_fields.handle(FakeCdp("nope"), "s1", "fields")) == {"t": "fields", "rects": []}


def test_reveal_scrolls_the_focused_field():
    cdp = FakeCdp()
    assert asyncio.run(live_fields.handle(cdp, "s1", "reveal")) is None
    assert cdp.sent[0][0] == "Runtime.evaluate" and "scrollIntoView" in cdp.sent[0][1] and cdp.sent[0][2] == "s1"


def test_fields_asks_never_hold_what_the_person_sends(client, mx):
    """A page that does not answer (a dialog open) while a phone asks for the fields every 1.5 s: the answer to the
    dialog is handled at once, and only one ask runs at a time."""
    import json
    import time
    from maxxing import browser
    from maxxing.browser import pool as pool_mod

    class HangCdp:
        async def call(self, method, params=None, session=None, timeout=30.0):
            await asyncio.wait_for(asyncio.get_running_loop().create_future(), timeout)

    p = pool_mod.pool()
    b = pool_mod.Browser(browser.profile("main") or {"id": "main"}, p.tabs("main"))
    b.state = "running"
    got: dict = {"fields": 0}

    class W:
        async def watch(self, vid, nav, send, q="auto"):
            pass

        async def unwatch(self, vid):
            pass

        async def input(self, nav, ev):
            if ev["t"] == "fields":
                got["fields"] += 1
                return await live_fields.handle(HangCdp(), "S1", "fields")
            if ev["t"] == "dialog":
                got["dialog"] = time.monotonic()
            return None
    b.watcher = W()
    p.browsers["main"] = b
    try:
        tok = client.post("/api/browser/live-token").json()["token"]
        with client.websocket_connect(f"/api/browser/live?t={tok}&profile=main&nav=me") as ws:
            t0 = time.monotonic()
            for _ in range(3):
                ws.send_text(json.dumps({"t": "fields"}))
            ws.send_text(json.dumps({"t": "dialog", "accept": True}))
            deadline = time.monotonic() + 15
            while "dialog" not in got and time.monotonic() < deadline:
                time.sleep(0.05)
        assert "dialog" in got and got["dialog"] - t0 < 1.0
        assert got["fields"] == 1
    finally:
        p.browsers.pop("main", None)
