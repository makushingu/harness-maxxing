"""Matrix: syncs handed over in the background keep each room's messages in order, even when an earlier sync waits
on an invite; the stored next_batch is read once."""
from __future__ import annotations

import asyncio

from maxxing.messaging import store

from test_messaging_matrix import StubCore, chan, hs, msg, room, run, sync  # noqa: F401 - hs is a fixture
from test_messaging_matrix import _invite


class SlowCore(StubCore):
    async def receive(self, ch, inc):
        await asyncio.sleep(0.01 if inc.text == "one" else 0)
        self.received.append(inc)


def test_two_syncs_of_one_room_are_handled_in_order(hs):
    core = SlowCore()
    ch = chan(core)

    async def go():
        first = asyncio.ensure_future(ch.handle_sync(sync({"!r:hs": room(msg("$1", "one"))},
                                                          invite={"!i:hs": _invite("@x:hs.test", True)})))
        second = asyncio.ensure_future(ch.handle_sync(sync({"!r:hs": room(msg("$2", "two"))})))
        await asyncio.gather(first, second)
    run(go())
    assert [i.text for i in core.received] == ["one", "two"]


def test_since_is_read_from_the_store_once(hs, monkeypatch):
    store.change("matrix", lambda d: d.__setitem__("since", "s1"))
    hs.answers[("GET", "/_matrix/client/v3/sync")] = sync(nb="s2")
    ch = chan()
    run(ch.sync_once())
    reads = []
    real = store.load
    monkeypatch.setattr(store, "load", lambda cid: reads.append(cid) or real(cid))
    hs.answers[("GET", "/_matrix/client/v3/sync")] = sync(nb="s3")
    run(ch.sync_once())
    req = [r for m, p, _, r in hs.calls if p.endswith("/sync")][-1]
    assert req.url.params["since"] == "s2" and len(reads) == 1 and real("matrix")["since"] == "s3"   # the write only
