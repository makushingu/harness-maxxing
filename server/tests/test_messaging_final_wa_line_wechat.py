"""Final pass on WhatsApp / LINE / WeChat after the move onto messaging/net.py: kept HTTP clients, settings read live,
per-chat ordering, reply-token age, the QR-mode reconnect loop, the chunked AES and the CDN redirect allowlist.
httpx.MockTransport and fakes only: no network, no Node."""
from __future__ import annotations

import asyncio
import base64
import json
import os
import time

import httpx
import pytest

from maxxing.messaging import store
from maxxing.messaging.base import ChannelError, FileIn, Incoming
from maxxing.messaging.channels import line, wechat
from maxxing.messaging.channels import whatsapp as wa


class FakeCore:
    def __init__(self):
        self.received: list[Incoming] = []
        self.tasks: list[asyncio.Task] = []

    def spawn(self, coro, name="x"):
        t = asyncio.ensure_future(coro)
        self.tasks.append(t)
        return t

    async def receive(self, ch, inc):
        self.received.append(inc)

    async def button(self, ch, chat, user, data, sent=None, incoming=None):
        return "✓"

    async def settle(self):
        while any(not t.done() for t in self.tasks):
            await asyncio.gather(*self.tasks, return_exceptions=True)


# ---- WhatsApp ----------------------------------------------------------------------------------
@pytest.fixture
def wcloud(mx, monkeypatch):
    monkeypatch.setenv("MAXXING_WHATSAPP_API", "https://graph.test/v21.0")
    store.update("whatsapp", enabled=True, options={"mode": "cloud", "phone_id": "111222333444"})
    store.set_secret("whatsapp", "token", "tok-xyz")
    store.set_secret("whatsapp", "app_secret", "s")
    return wa.WhatsAppChannel(FakeCore())


def _wa_payload(pid: str) -> dict:
    return {"object": "whatsapp_business_account", "entry": [{"changes": [{"value": {
        "metadata": {"phone_number_id": pid}, "contacts": [],
        "messages": [{"id": f"wamid.{pid}", "from": "33600000001", "type": "text", "text": {"body": "hi"}}]}}]}]}


def test_wa_phone_number_changed_in_settings_is_followed_without_restart(wcloud):
    """PUT /settings changes options (phone_id is a plain field) without restarting the app: the running adapter
    must send from, and accept webhooks for, the new number (it was read once in __init__)."""
    ch = wcloud
    seen: list[str] = []

    def h(req):
        seen.append(req.url.path)
        return httpx.Response(200, json={"messages": [{"id": "wamid.out"}]})
    ch.transport = httpx.MockTransport(h)
    store.update("whatsapp", options={"mode": "cloud", "phone_id": "999888777666"})
    asyncio.run(ch.send("33600000001", "hello"))
    assert seen == ["/v21.0/999888777666/messages"]
    got = ch._parse(_wa_payload("999888777666"))
    assert [i.text for i, _ in got] == ["hi"]
    assert ch._parse(_wa_payload("111222333444")) == []                 # the old number is another number now


def test_wa_429_is_waited_then_sent(wcloud):
    ch = wcloud
    n = {"calls": 0}

    def h(req):
        n["calls"] += 1
        if n["calls"] == 1:
            return httpx.Response(429, headers={"Retry-After": "0"}, json={"error": {"message": "slow down"}})
        return httpx.Response(200, json={"messages": [{"id": "wamid.ok"}]})
    ch.transport = httpx.MockTransport(h)
    sent = asyncio.run(ch.send("33600000001", "hello"))
    assert sent.msg_id == "wamid.ok" and n["calls"] == 2


def test_wa_check_closes_its_client_even_on_refusal(wcloud):
    ch = wcloud
    ch.transport = httpx.MockTransport(lambda r: httpx.Response(401, json={"error": {"message": "bad", "code": 190}}))
    with pytest.raises(ChannelError):
        asyncio.run(ch.check({"mode": "cloud", "phone_id": "111222333444", "token": "t", "app_secret": "s"}))
    assert ch._http is None


@pytest.fixture
def wweb(mx):
    store.update("whatsapp", enabled=True, options={"mode": "web"})
    return wa.WhatsAppChannel(FakeCore())


async def test_wa_web_install_failure_stops_the_loop(wweb, monkeypatch):
    ch = wweb
    tries = {"n": 0}

    async def bad_install():
        tries["n"] += 1
        raise ChannelError("npm missing", "no_npm")
    monkeypatch.setattr(ch, "install", bad_install)
    await asyncio.wait_for(ch._web_loop(), 2)
    assert tries["n"] == 1 and ch._state == "error" and ch._error == "npm missing"


async def test_wa_web_logged_out_stops_and_forgets_but_a_stop_does_not(wweb, monkeypatch, tmp_path):
    ch = wweb
    monkeypatch.setattr(wa, "installed", lambda: True)

    async def ok_install():
        return {"ok": True}
    monkeypatch.setattr(ch, "install", ok_install)
    auth = wa.web_dir() / "auth"
    auth.mkdir(parents=True, exist_ok=True)
    runs = {"n": 0}

    async def once():
        runs["n"] += 1
        return "logged_out"
    monkeypatch.setattr(ch, "_bridge_once", once)
    await asyncio.wait_for(ch._web_loop(), 2)
    assert runs["n"] == 1 and ch._state == "logged_out" and not auth.exists()

    auth.mkdir(parents=True)                                           # stopped meanwhile: credentials kept
    ch._state = "connected"

    async def once_stopping():
        ch._stopping = True
        return "logged_out"
    monkeypatch.setattr(ch, "_bridge_once", once_stopping)
    await asyncio.wait_for(ch._web_loop(), 2)
    assert auth.exists() and ch._state == "connected"


# ---- LINE --------------------------------------------------------------------------------------
SECRET = "0123456789abcdef0123456789abcdef"


@pytest.fixture
def ln(mx, monkeypatch):
    monkeypatch.setenv("MAXXING_LINE_API", "https://api.line.test")
    monkeypatch.setenv("MAXXING_LINE_DATA_API", "https://data.line.test")
    store.update("line", enabled=True)
    store.set_secret("line", "token", "tok-line")
    store.set_secret("line", "channel_secret", SECRET)
    core = FakeCore()
    return core, line.LineChannel(core)


def _line_hook(ch, *events):
    raw = json.dumps({"destination": "Ubot", "events": list(events)}).encode()
    return ch.on_webhook("POST", {"x-line-signature": line.signature(SECRET, raw)}, {}, raw)


def _line_ev(eid: str, user: str = "U1", text: str = "hi") -> dict:
    return {"type": "message", "webhookEventId": eid, "timestamp": 1, "replyToken": f"rt-{eid}",
            "source": {"type": "user", "userId": user}, "message": {"type": "text", "id": f"m{eid}", "text": text}}


async def test_line_reply_token_age_counts_from_the_webhook_not_the_queue(ln):
    """A chat's second event waits for the first one (net.Serial): its reply token was already ageing meanwhile.
    Stamped when handled, a token LINE already expired was taken as fresh (one refused call, then a push)."""
    core, ch = ln
    ch._names.put("U1", ("Ann", "en"))                                 # no profile call
    gate = asyncio.Event()
    got: list[Incoming] = []

    async def slow_receive(c, inc):
        got.append(inc)
        if len(got) == 1:
            await gate.wait()
    core.receive = slow_receive
    t0 = time.time()
    await _line_hook(ch, _line_ev("e1"))
    await _line_hook(ch, _line_ev("e2"))
    await asyncio.sleep(0.05)
    assert len(got) == 1                                               # the second one waits, in order
    await asyncio.sleep(0.3)
    gate.set()
    await core.settle()
    assert [i.text for i in got] == ["hi", "hi"]
    assert got[1].extra["reply_at"] < t0 + 0.2                         # stamped on arrival, not after the wait


async def test_line_a_failing_event_never_blocks_the_chat(ln):
    core, ch = ln
    ch._names.put("U1", ("Ann", "en"))
    calls: list[str] = []

    async def receive(c, inc):
        calls.append(inc.text)
        if inc.text == "boom":
            raise RuntimeError("core failed")
    core.receive = receive
    await _line_hook(ch, _line_ev("e1", text="boom"))
    await _line_hook(ch, _line_ev("e2", text="after"))
    await core.settle()
    assert calls == ["boom", "after"]


async def test_line_client_closed_on_stop_and_made_again_after(ln):
    _, ch = ln
    ch.transport = httpx.MockTransport(lambda r: httpx.Response(200, json={"sentMessages": [{"id": "1"}]}))
    await ch.send("U1", "a")
    first = ch._http
    assert first is not None and not first.is_closed
    await ch.stop()
    assert first.is_closed and ch._http is None
    await ch.send("U1", "b")                                           # a send after a stop still works
    assert ch._http is not None and ch._http is not first
    await ch.stop()


def test_line_check_closes_its_client_on_failure(ln):
    _, ch = ln
    ch.transport = httpx.MockTransport(lambda r: httpx.Response(401, json={"message": "Authentication failed"}))
    with pytest.raises(ChannelError):
        asyncio.run(ch.check({"token": "tok-line", "channel_secret": SECRET}))
    assert ch._http is None


# ---- WeChat ------------------------------------------------------------------------------------
@pytest.mark.parametrize("n", [16, 16 * 3, wechat.CHUNK - 16, wechat.CHUNK, wechat.CHUNK + 16,
                               2 * wechat.CHUNK + 48, 3 * wechat.CHUNK])
def test_wechat_chunked_aes_equals_block_by_block(n):
    """Whole chunks of blocks at once must give exactly the block-by-block result, across chunk boundaries and with a
    short last chunk (its own masks / round keys)."""
    key, data = os.urandom(16), os.urandom(n)
    enc = wechat.aes_ecb(data, key)
    assert enc == b"".join(wechat.aes_ecb(data[i:i + 16], key) for i in range(0, n, 16))
    assert wechat.aes_ecb(enc, key, decrypt=True) == data


@pytest.mark.parametrize("n", [0, 1, 15, 16, 17, wechat.CHUNK - 1, wechat.CHUNK, wechat.CHUNK + 1])
def test_wechat_padding_round_trip(n):
    key, data = os.urandom(16), os.urandom(n)
    c = wechat.encrypt(data, key)
    assert len(c) % 16 == 0 and len(c) > n and wechat.decrypt(c, key) == data
    with pytest.raises(ChannelError):
        wechat.decrypt(c[:-16] + wechat.aes_ecb(b"\x00" * 16, key), key)   # bad padding: refused, not truncated


@pytest.fixture
def wc(mx, monkeypatch):
    monkeypatch.setenv("MAXXING_WECHAT_API", "http://ilink.test")
    monkeypatch.setenv("MAXXING_WECHAT_CDN", "http://cdn.test/c2c")
    store.update("wechat", enabled=True, options={"account_id": "b1@im.bot"})
    store.set_secret("wechat", "token", "BOT")
    return wechat.WeChatChannel(FakeCore())


async def test_wechat_download_redirects_stay_on_the_cdn(wc, monkeypatch, tmp_path):
    key = os.urandom(16)
    blob = wechat.encrypt(b"photo" * 10, key)

    def h(req):
        if req.url.host == "cdn.test" and "encrypted_query_param" in str(req.url):
            to = "https://evil.test/x" if req.url.params["encrypted_query_param"] == "OUT" else \
                "https://novac2c.cdn.weixin.qq.com/c2c/x"
            return httpx.Response(302, headers={"location": to})
        if req.url.host == "novac2c.cdn.weixin.qq.com":
            return httpx.Response(200, content=blob)
        return httpx.Response(200, content=b"leak")
    monkeypatch.setattr(wechat, "_transport", httpx.MockTransport(h))
    ref = {"kind": 4, "param": "IN", "url": "", "key": base64.b64encode(key).decode(), "hex": ""}
    out = await wc.download(FileIn(ref=ref, name="a.bin"), tmp_path / "a.bin")
    assert out.read_bytes() == b"photo" * 10
    with pytest.raises(ChannelError) as e:
        await wc.download(FileIn(ref={**ref, "param": "OUT"}, name="b.bin"), tmp_path / "b.bin")
    assert e.value.code == "bad_url" and not (tmp_path / "b.bin").exists()
    await wc.stop()


async def test_wechat_context_token_written_again_after_a_drop(wc):
    """The memory of tokens already saved must forget a dropped one: else the same token, sent again by WeChat,
    is never written back and every answer fails with no_context."""
    ch = wc
    m = {"from_user_id": "u1@im.wechat", "message_id": 1, "context_token": "CTX1",
         "item_list": [{"type": 1, "text_item": {"text": "hi"}}]}
    await ch.incoming(m)
    assert store.load("wechat")["ctx"]["u1@im.wechat"] == "CTX1"
    await asyncio.to_thread(ch._drop_ctx, "u1@im.wechat")
    assert "u1@im.wechat" not in store.load("wechat").get("ctx", {})
    await ch.incoming({**m, "message_id": 2})
    assert store.load("wechat")["ctx"]["u1@im.wechat"] == "CTX1"


async def test_wechat_messages_of_one_chat_reach_the_core_in_order(wc):
    ch = wc
    core = ch.core
    gate = asyncio.Event()
    order: list[str] = []

    async def receive(c, inc):
        if inc.text == "1":
            await gate.wait()
        order.append(inc.text)
    core.receive = receive
    for i in ("1", "2", "3"):
        inc = await ch.incoming({"from_user_id": "u1@im.wechat", "message_id": int(i),
                                 "item_list": [{"type": 1, "text_item": {"text": i}}]})
        ch._inbox.run(inc.chat, core.receive(ch, inc), "t")
    other = await ch.incoming({"from_user_id": "u2@im.wechat", "message_id": 9,
                               "item_list": [{"type": 1, "text_item": {"text": "other"}}]})
    ch._inbox.run(other.chat, core.receive(ch, other), "t")
    await asyncio.sleep(0.05)
    assert order == ["other"]                                          # another chat is not held up
    gate.set()
    await core.settle()
    assert order == ["other", "1", "2", "3"]

