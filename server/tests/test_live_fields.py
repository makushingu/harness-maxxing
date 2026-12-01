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
