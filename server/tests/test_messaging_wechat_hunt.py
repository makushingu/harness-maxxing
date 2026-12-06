"""WeChat adapter, bug hunt: AES against more vectors, a malformed message never stops the long poll, messages of one
batch reach the core in order (one session, not two), the typing ticket is not asked for again and again, a file
decrypted with the wrong key is refused, an expired session waits instead of looping, network errors back off, a
stranger is refused by the real core. Mock iLink API only (tests/test_messaging_wechat.py): no network."""
from __future__ import annotations

import asyncio
import os

import httpx
import pytest

from maxxing.messaging import core as mcore
from maxxing.messaging import store
from maxxing.messaging.base import ChannelError, FileIn
from maxxing.messaging.channels import wechat

from test_messaging_core import FakeService
from test_messaging_wechat import Ilink, StubCore, connected, ilink, until  # noqa: F401 - fixture


def _msg(mid, text, sender="u@im.wechat"):
    return {"message_id": mid, "from_user_id": sender, "message_type": 1, "context_token": f"CTX{mid}",
            "item_list": [{"type": 1, "text_item": {"text": text}}]}


def test_aes_sp800_38a_vectors():
    key = bytes.fromhex("2b7e151628aed2a6abf7158809cf4f3c")
    pt = bytes.fromhex("6bc1bee22e409f96e93d7e117393172aae2d8a571e03ac9c9eb76fac45af8e51"
                       "30c81c46a35ce411e5fbc1191a0a52eff69f2445df4f9b17ad2b417be66c3710")
    ct = ("3ad77bb40d7a3660a89ecaf32466ef97f5d3d58503b9699de785895a96fdbaaf"
          "43b1cd7f598ece23881b00e3ed0306887b0c785e27e8ad3f8223207104725dd4")
    assert wechat.aes_ecb(pt, key).hex() == ct
    assert wechat.aes_ecb(bytes.fromhex(ct), key, decrypt=True) == pt
    # PKCS#7: a whole block of 16 is added to a 16-byte message and taken off again
    k = os.urandom(16)
    c = wechat.encrypt(b"A" * 16, k)
    assert len(c) == 32 and wechat.aes_ecb(c, k, decrypt=True)[16:] == bytes([16]) * 16
    assert wechat.decrypt(c, k) == b"A" * 16


def test_decrypt_with_the_wrong_key_is_refused():
    data = os.urandom(1000)
    c = wechat.encrypt(data, os.urandom(16))
    with pytest.raises(ChannelError) as e:                 # garbage would be saved as the user's file
        wechat.decrypt(c, os.urandom(16))
    assert e.value.code == "bad_media"
    with pytest.raises(ChannelError):
        wechat.decrypt(b"\x00" * 15, os.urandom(16))


async def test_a_malformed_message_never_stops_the_long_poll(ilink):
    connected()
    bad = {"message_id": 1, "from_user_id": "u@im.wechat", "message_type": 1,
           "item_list": [{"type": 1, "text_item": "not an object"},
                         {"type": 2, "image_item": {"media": "nope"}}]}
    ilink.updates = [{"ret": 0, "msgs": [bad, _msg(2, "after")], "get_updates_buf": "C1"},
                     {"ret": 0, "msgs": [_msg(3, "next poll")], "get_updates_buf": "C2"}]
    core = StubCore()
    ch = wechat.WeChatChannel(core)
    await ch.start()
    await until(lambda: [i.text for i in core.received] == ["after", "next poll"])
    await until(lambda: store.load("wechat").get("cursor") == "C2")
    assert ch.health()["state"] == "connected"
    await ch.stop()


async def test_one_batch_reaches_the_core_in_order(ilink, monkeypatch):
    """Two messages written quickly come in one getupdates: one session, in the order written."""
    connected()
    store.update("wechat", owners=["u@im.wechat"], home="u@im.wechat")
    svc = FakeService()
    monkeypatch.setattr(mcore, "_service", lambda: svc)
    core = mcore.Core()
    ch = wechat.WeChatChannel(core)
    core.channels["wechat"] = ch
    ilink.updates = [{"ret": 0, "msgs": [_msg(10, "first"), _msg(11, "second"), _msg(12, "third")],
                      "get_updates_buf": "C1"}]
    await ch.start()
    await until(lambda: len(svc.messages) == 3)
    assert [m[1] for m in svc.messages] == ["first", "second", "third"]
    assert len(svc.sessions) == 1
    await ch.stop()
    await core.stop()


async def test_a_stranger_is_refused_by_the_core(ilink, monkeypatch):
    connected()
    store.update("wechat", owners=["owner@im.wechat"], home="owner@im.wechat")
    svc = FakeService()
    monkeypatch.setattr(mcore, "_service", lambda: svc)
    core = mcore.Core()
    ch = wechat.WeChatChannel(core)
    core.channels["wechat"] = ch
    ilink.updates = [{"ret": 0, "msgs": [_msg(20, "let me in", sender="x@im.wechat")], "get_updates_buf": "C1"}]
    await ch.start()
    await until(lambda: len(ilink.of("sendmessage")) == 1)
    sent = ilink.of("sendmessage")[0]["msg"]
    assert sent["to_user_id"] == "x@im.wechat" and sent["context_token"] == "CTX20"
    assert not svc.messages and not svc.sessions
    await ch.stop()
    await core.stop()


async def test_typing_without_a_ticket_is_not_asked_every_time(ilink, monkeypatch):
    connected()
    orig = ilink.handler

    async def h(req):
        if req.url.path.endswith("/getconfig"):
            ilink.calls.append(("getconfig", {}, req))
            return httpx.Response(200, json={"ret": 0})            # no typing_ticket for this user
        return await orig(req)
    monkeypatch.setattr(wechat, "_transport", httpx.MockTransport(h))
    ch = wechat.WeChatChannel(StubCore())
    for _ in range(5):                                             # the core calls typing every 4 s
        await ch.typing("u@im.wechat")
    assert len(ilink.of("getconfig")) == 1 and not ilink.of("sendtyping")
    await ch.send("u@im.wechat", "done")                           # nothing to stop: no ticket
    assert not ilink.of("sendtyping")


async def test_expired_session_waits_instead_of_looping(ilink, monkeypatch):
    connected()
    waits: list[float] = []

    async def sleep(s):
        waits.append(s)
        await asyncio.sleep(0 if s < 100 else 3600)
    monkeypatch.setattr(wechat, "_sleep", sleep)
    from maxxing import feed
    notes: list[tuple] = []
    monkeypatch.setattr(feed, "system", lambda *a, **k: notes.append(a))
    ilink.updates = [{"ret": -14, "errmsg": "session timeout"}] * 5
    ch = wechat.WeChatChannel(StubCore())
    await ch.start()
    await until(lambda: ch.health()["state"] == "expired")
    await asyncio.sleep(0.1)
    assert len(ilink.of("getupdates")) == 1 and waits == [wechat.EXPIRED_RETRY]
    assert [n[0] for n in notes] == ["WeChat disconnected"] and "scan again" in notes[0][1]   # the owner is told
    await ch.stop()
    ch2 = wechat.WeChatChannel(StubCore())                         # still expired after a restart: not told twice
    store.set_secret("wechat", "token", "BOT-SECRET")
    ch2._stopping = False
    task = asyncio.ensure_future(ch2._poll())
    await until(lambda: len(ilink.of("getupdates")) == 2)
    await asyncio.sleep(0.05)
    task.cancel()
    assert len(notes) == 1


async def test_network_errors_back_off(ilink, monkeypatch):
    connected()
    waits: list[float] = []

    async def sleep(s):
        waits.append(s)
        await asyncio.sleep(0)
    monkeypatch.setattr(wechat, "_sleep", sleep)
    orig = ilink.handler
    fails = {"n": 0}

    async def h(req):
        if req.url.path.endswith("/getupdates") and fails["n"] < 8:
            fails["n"] += 1
            raise httpx.ConnectError("down")
        return await orig(req)
    monkeypatch.setattr(wechat, "_transport", httpx.MockTransport(h))
    ch = wechat.WeChatChannel(StubCore())
    await ch.start()
    await until(lambda: ch.health()["state"] == "connected")
    assert waits[:8] == [2.0, 4.0, 8.0, 16.0, 32.0, 60.0, 60.0, 60.0]
    await ch.stop()


async def test_download_checks(ilink, tmp_path):
    connected()
    ch = wechat.WeChatChannel(StubCore())
    key = os.urandom(16)
    ilink.cdn["P9"] = wechat.encrypt(b"x" * 100, key)
    f = FileIn(ref={"kind": 4, "param": "P9", "url": "", "key": "", "hex": ""}, name="a.pdf")
    with pytest.raises(ChannelError) as e:                         # a file without a key: refused, not saved raw
        await ch.download(f, tmp_path / "a.pdf")
    assert e.value.code == "no_media"
    f.ref["key"] = __import__("base64").b64encode(key).decode()
    out = await ch.download(f, tmp_path / "a.pdf")
    assert out.read_bytes() == b"x" * 100
    lan = FileIn(ref={"kind": 4, "url": "http://10.0.0.1/api/x", "key": f.ref["key"]}, name="y")
    with pytest.raises(ChannelError) as e:
        await ch.download(lan, tmp_path / "y")
    assert e.value.code == "bad_url"


async def test_connected_right_after_the_scan_not_after_the_first_long_poll(ilink, monkeypatch):
    orig = ilink.handler

    async def h(req):
        if req.url.path.endswith("/getupdates"):
            await asyncio.sleep(5)                                 # iLink holds an empty long poll up to 35 s
        return await orig(req)
    monkeypatch.setattr(wechat, "_transport", httpx.MockTransport(h))
    ch = wechat.WeChatChannel(StubCore())
    await ch.start()
    await until(lambda: ch.setup_info()["state"] == "waiting_scan")
    ilink.statuses = [{"status": "confirmed", "bot_token": "T", "ilink_bot_id": "b1@im.bot",
                       "ilink_user_id": "owner@im.wechat"}]
    await until(lambda: ch.health()["state"] == "connected", timeout=2.0)
    await ch.stop()
