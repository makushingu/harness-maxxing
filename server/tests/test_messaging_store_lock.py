"""messaging/<id>.json is written by the server and by the `maxxing messaging` command: a file lock keeps both."""
from __future__ import annotations

import multiprocessing as mp

from maxxing.messaging import store


def _hammer(n: int, key: str, q) -> None:
    errs = 0
    for i in range(n):
        try:
            store.change("wechat", lambda d, i=i: d.setdefault(key, []).append(i))
        except Exception:  # noqa: BLE001
            errs += 1
    q.put(errs)


def test_two_processes_lose_no_write(mx):
    store.change("wechat", lambda d: None)
    ctx = mp.get_context("fork")
    q = ctx.Queue()
    ps = [ctx.Process(target=_hammer, args=(200, k, q)) for k in ("server", "cli")]
    for p in ps:
        p.start()
    for p in ps:
        p.join(120)
    assert [q.get(timeout=5) for _ in ps] == [0, 0]
    d = store.load("wechat")
    assert (len(d.get("server", [])), len(d.get("cli", []))) == (200, 200)


def test_link_code_survives_a_concurrent_cursor_write(mx):
    """The CLI's new link code and the server's cursor, written at once: both are kept."""
    ctx = mp.get_context("fork")
    q = ctx.Queue()
    p = ctx.Process(target=_hammer, args=(100, "cursor", q))
    p.start()
    link = store.new_link("wechat")
    p.join(120)
    assert q.get(timeout=5) == 0
    assert store.pending_link("wechat")["code"] == link["code"]
