"""The Telegram bridge's read caches (state.json, the telegram config section) and the long-text splits stay exact."""
from __future__ import annotations

import asyncio
import time

from maxxing import config
from maxxing.telegram import format as fmt
from maxxing.telegram import gateway
from _conn_helpers import mx_state  # noqa: F401  (fixture)


def test_state_cache_sees_every_write_and_hands_out_copies(mx_state):
    assert gateway.load_state() == {}
    gateway.update_state(last={"sid": "a", "at": 1.0})
    st = gateway.load_state()
    st["last"]["sid"] = "changed by the caller"
    assert gateway.load_state()["last"]["sid"] == "a"
    gateway.update_state(last={"sid": "b", "at": 2.0})
    assert gateway.load_state()["last"]["sid"] == "b"
    gateway._state_path().unlink()
    assert gateway.load_state() == {}


def test_tg_config_is_a_fresh_copy_and_follows_saves(mx_state):
    tg = gateway.tg_config()
    tg["session_threads"]["x"] = {"tid": 1, "name": "n"}
    assert "x" not in (gateway.tg_config().get("session_threads") or {})
    gateway.mutate_tg(lambda t: t.__setitem__("chat_id", 4242))
    assert gateway.tg_config()["chat_id"] == 4242
    cfg = config.load_config()
    cfg["telegram"]["chat_id"] = 7
    config.save_config(cfg)
    assert gateway.tg_config()["chat_id"] == 7


def test_quiet_waits_for_the_last_piece_and_stops_when_taken():
    async def run() -> tuple[bool, bool, float]:
        due = {"at": time.monotonic() + 0.05}
        t0 = time.monotonic()
        ok = await gateway._quiet(lambda: due.get("at"))
        waited = time.monotonic() - t0
        due.clear()
        return ok, await gateway._quiet(lambda: due.get("at")), waited
    ok, gone, waited = asyncio.run(run())
    assert ok and not gone and waited >= 0.04


def test_long_outputs_split_within_the_limit():
    out = "\n".join(f"line {i}: & <tag> 😀 output" for i in range(5000)) + "\n" + "&" * 20000
    for limit in (4096, 500):
        parts = fmt.code(out, limit)
        assert all(fmt._u16(p) <= limit for p in parts)
        assert fmt.strip_tags("".join(p.removeprefix("<pre>").removesuffix("</pre>") + "\n" for p in parts)) \
            .replace("\n", "") == out.replace("\n", "")
    md = "\n".join(f"> quoted {i} **b** &" for i in range(2000)) + "\n\n" + "\n".join(f"- item {i}" for i in range(3000))
    parts = fmt.render(md)
    assert all(fmt._u16(p) <= fmt.LIMIT for p in parts) and len(parts) > 5
    assert fmt.plain("a\n\nb") == ["a\n\nb"] and fmt.plain("") == [""]
