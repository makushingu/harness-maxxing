"""WeChat adapter (maxxing/messaging/channels/wechat.py) against a mock iLink Bot API and CDN: AES-128-ECB, the QR
login (scan, digits, IDC redirect, expiry), credentials and owner stored, the long poll (mapping, cursor, duplicates),
context tokens on sends, an expired session, typing, media upload and download."""
from __future__ import annotations

import asyncio
import base64
import json
import os
import time

import httpx
import pytest

from maxxing.messaging import adapter_class, store
from maxxing.messaging.base import ChannelError, FileIn
from maxxing.messaging.channels import wechat

API = "http://ilink.test"
CDN = "http://cdn.test/c2c"


class Ilink:
    """The mock iLink API + CDN: scripted answers per endpoint, records every request."""

    def __init__(self):
        self.calls: list[tuple[str, dict, httpx.Request]] = []
        self.statuses: list[dict] = []
        self.updates: list[dict] = []
        self.sends: list[dict] = []
        self.qr = 0
        self.cdn: dict[str, bytes] = {}
        self.cursor = ""

    async def handler(self, req: httpx.Request) -> httpx.Response:
        path = req.url.path
        if req.url.host == "cdn.test":
            if path.endswith("/upload"):
                self.cdn["DL1"] = req.content
                return httpx.Response(200, headers={"x-encrypted-param": "DL1"})
            return httpx.Response(200, content=self.cdn.get(req.url.params.get("encrypted_query_param"), b""))
        body = json.loads(req.content) if req.content else {}
        name = path.rsplit("/", 1)[-1]
        self.calls.append((name, body, req))
        if name == "get_bot_qrcode":
            self.qr += 1
            return httpx.Response(200, json={"qrcode": f"qr{self.qr}",
                                             "qrcode_img_content": f"https://liteapp.weixin.qq.com/q/x{self.qr}"})
        if name == "get_qrcode_status":
            if self.statuses:
                return httpx.Response(200, json=self.statuses.pop(0))
            await asyncio.sleep(0.01)
            return httpx.Response(200, json={"status": "wait"})
        if name == "getupdates":
            self.cursor = body.get("get_updates_buf")
            if self.updates:
                u = self.updates.pop(0)
                return httpx.Response(200, content=u) if isinstance(u, bytes) else httpx.Response(200, json=u)
            await asyncio.sleep(0.01)
            return httpx.Response(200, json={"ret": 0, "msgs": [], "get_updates_buf": self.cursor})
        if name == "sendmessage":
            ans = self.sends.pop(0) if self.sends else {"ret": 0, "message_id": 9007199254740993}
            return httpx.Response(200, json=ans)
        if name == "getconfig":
            return httpx.Response(200, json={"ret": 0, "typing_ticket": "TICKET"})
        if name == "getuploadurl":
            return httpx.Response(200, json={"upload_param": "UP"})
        return httpx.Response(200, json={"ret": 0})

    def of(self, name: str) -> list[dict]:
        return [b for n, b, _ in self.calls if n == name]


class StubCore:
    def __init__(self):
        self.received = []
        self.tasks = []

    async def receive(self, ch, inc):
        self.received.append(inc)

    def spawn(self, coro, name="x"):
        t = asyncio.ensure_future(coro)
        self.tasks.append(t)
        return t


@pytest.fixture
def ilink(mx, monkeypatch):
    api = Ilink()
    monkeypatch.setenv("MAXXING_WECHAT_API", API)
    monkeypatch.setenv("MAXXING_WECHAT_CDN", CDN)
    monkeypatch.setattr(wechat, "_transport", httpx.MockTransport(api.handler))
    monkeypatch.setattr(wechat, "_login", wechat._Login())

    async def fast(s):
        await asyncio.sleep(0 if s < 100 else 3600)                             # the 30 min retry waits for good
    monkeypatch.setattr(wechat, "_sleep", fast)
    store.update("wechat", enabled=True)
    return api


def connected():
    store.set_secret("wechat", "token", "BOT-SECRET")
    store.update("wechat", options={"account_id": "b1@im.bot", "base_url": "https://ilinkai.weixin.qq.com"})


async def until(cond, timeout=3.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return
        await asyncio.sleep(0.01)
    raise AssertionError("condition not met in time")


def test_registered_and_caps():
    cls = adapter_class("wechat")
    assert cls is wechat.WeChatChannel and cls.id == "wechat" and cls.docs == "messaging.md#wechat"
    assert not cls.caps.threads and not cls.caps.edit and cls.caps.buttons == 0 and cls.caps.typing
    assert cls.caps.markdown == "plain" and cls.caps.max_chars == 2000
    assert all(not f.required for f in cls.fields())


def test_aes_128_ecb():
    key = bytes(range(16))
    pt = bytes.fromhex("00112233445566778899aabbccddeeff")
    ct = wechat.aes_ecb(pt, key)
    assert ct.hex() == "69c4e0d86a7b0430d8cdb78070b4c55a"                  # FIPS-197 C.1
    assert wechat.aes_ecb(ct, key, decrypt=True) == pt
    for n in (0, 1, 15, 16, 17, 1000):
        data = os.urandom(n)
        k = os.urandom(16)
        c = wechat.encrypt(data, k)
        assert len(c) == (n // 16 + 1) * 16 and wechat.decrypt(c, k) == data
    assert wechat._media_key({"key": base64.b64encode(key).decode()}) == key
    assert wechat._media_key({"key": base64.b64encode(key.hex().encode()).decode()}) == key
    assert wechat._media_key({"hex": key.hex(), "key": "junk"}) == key


async def test_qr_login_digits_redirect_and_owner(ilink):
    ilink.statuses = [{"status": "scaned"}, {"status": "need_verifycode"}]
    ch = wechat.WeChatChannel(StubCore())
    assert (await ch.check({}))["name"] == "WeChat"                         # nothing to type: check passes
    await ch.start()
    await until(lambda: ch.setup_info()["state"] == "need_code")
    info = ch.setup_info()
    assert info["qr"] == "https://liteapp.weixin.qq.com/q/x1" and info["steps"] and info["code_wrong"] is False
    assert ilink.of("get_bot_qrcode")[0] == {"local_token_list": []}
    qr_req = next(r for n, _, r in ilink.calls if n == "get_bot_qrcode")
    assert "Authorization" not in qr_req.headers and qr_req.headers["iLink-App-Id"] == "bot"
    with pytest.raises(ChannelError):
        await ch.check({"verify_code": "12ab"})
    ilink.statuses = [{"status": "scaned"}, {"status": "scaned_but_redirect", "redirect_host": "idc2.weixin.qq.com"},
                      {"status": "confirmed", "bot_token": "BOT-SECRET", "ilink_bot_id": "b1@im.bot",
                       "baseurl": "https://ilink2.weixin.qq.com", "ilink_user_id": "owner@im.wechat"}]
    await ch.check({"verify_code": " 4321 "})
    await until(lambda: ch.setup_info()["state"] == "connected")
    polls = [r for n, _, r in ilink.calls if n == "get_qrcode_status"]
    assert any(r.url.params.get("verify_code") == "4321" for r in polls)
    assert polls[-1].url.host == "idc2.weixin.qq.com"                          # polled at the redirect host
    assert store.secret("wechat", "token") == "BOT-SECRET"
    st = store.settings("wechat")
    assert st["options"]["account_id"] == "b1@im.bot" and st["options"]["base_url"] == "https://ilink2.weixin.qq.com"
    assert st["owners"] == ["owner@im.wechat"] and st["home"] == "owner@im.wechat"   # the scanner is the owner
    await until(lambda: ilink.of("getupdates"))                                # then it receives
    req = next(r for n, _, r in ilink.calls if n == "getupdates")
    assert req.headers["Authorization"] == "Bearer BOT-SECRET" and req.headers["AuthorizationType"] == "ilink_bot_token"
    assert ilink.of("getupdates")[0]["base_info"]["channel_version"].startswith("2.4.10")
    assert ch.health()["ok"] and ch.health()["state"] == "connected"
    await ch.stop()
    assert ilink.of("notifystop")


async def test_qr_expires_three_times_then_gives_up(ilink):
    ilink.statuses = [{"status": "expired"}, {"status": "expired"}, {"status": "expired"}]
    ch = wechat.WeChatChannel(StubCore())
    await ch.start()
    await until(lambda: ch._task.done())
    assert ilink.qr == 3                                                       # first QR + 2 refreshes
    info = ch.setup_info()
    assert info["state"] == "expired" and info["qr"] == "" and "Restart" in info["error"]
    assert ch.health()["state"] == "expired" and not ch.health()["ok"]
    assert not store.secret("wechat", "token")
    await ch.stop()


async def test_login_survives_an_adapter_restart(ilink):
    ch = wechat.WeChatChannel(StubCore())
    await ch.start()
    await until(lambda: ch.setup_info()["state"] == "waiting_scan")
    await ch.stop()                                                            # "save" restarts the adapter
    ch2 = wechat.WeChatChannel(StubCore())
    await ch2.start()
    await asyncio.sleep(0.05)
    assert ilink.qr == 1 and ch2.setup_info()["qr"].endswith("x1")             # the same QR code, not a new one
    ilink.statuses = [{"status": "confirmed", "bot_token": "T2", "ilink_bot_id": "b2@im.bot",
                       "ilink_user_id": "u@im.wechat"}]
    await until(lambda: ch2.setup_info()["state"] == "connected")
    assert store.settings("wechat")["options"]["base_url"] == wechat.DEFAULT_API      # no baseurl: the default
    await ch2.stop()


async def test_receive_mapping_cursor_and_context(ilink):
    connected()
    store.change("wechat", lambda d: d.__setitem__("cursor", "C0"))
    text = {"message_id": 101, "from_user_id": "u@im.wechat", "to_user_id": "b1@im.bot", "message_type": 1,
            "context_token": "CTX1",
            "item_list": [{"type": 1, "text_item": {"text": "hello"},
                           "ref_msg": {"title": "earlier", "svr_id": "77",
                                       "message_item": {"type": 1, "text_item": {"text": "the quoted text"}}}}]}
    voice = {"message_id": 102, "from_user_id": "u@im.wechat", "message_type": 1,
             "item_list": [{"type": 3, "voice_item": {"text": "said aloud", "media": {"aes_key": "x"}}}]}
    media = {"message_id": 103, "from_user_id": "u@im.wechat", "message_type": 1, "context_token": "CTX2",
             "item_list": [{"type": 2, "image_item": {"aeskey": "00" * 16, "media": {"encrypt_query_param": "P1"}}},
                           {"type": 4, "file_item": {"file_name": "a.pdf", "len": "1234",
                                                     "media": {"encrypt_query_param": "P2", "aes_key": "QUJD"}}}]}
    raw_voice = {"message_id": 104, "from_user_id": "u@im.wechat", "message_type": 1,
                 "item_list": [{"type": 3, "voice_item": {"media": {"encrypt_query_param": "P3", "aes_key": "QUJD"}}}]}
    own = {"message_id": 105, "from_user_id": "b1@im.bot", "message_type": 2, "item_list": []}
    group = {"message_id": 106, "from_user_id": "x@im.wechat", "group_id": "g1", "item_list": []}
    ilink.updates = [{"ret": 0, "msgs": [text, voice, own, group], "get_updates_buf": "C1",
                      "longpolling_timeout_ms": 30000},
                     {"ret": 0, "msgs": [text, media, raw_voice], "get_updates_buf": "C2"}]
    core = StubCore()
    ch = wechat.WeChatChannel(core)
    await ch.start()
    await until(lambda: len(core.received) == 4)
    assert ilink.of("getupdates")[0]["get_updates_buf"] == "C0"                # the saved cursor
    assert ilink.of("getupdates")[1]["get_updates_buf"] == "C1"
    a, b, c, d = core.received
    assert (a.chat, a.user, a.text, a.msg_id, a.private) == ("u@im.wechat", "u@im.wechat", "hello", "101", True)
    assert a.reply_to == "77" and a.quote == "the quoted text"
    assert b.text == "said aloud" and not b.files                             # WeChat's transcript, no download
    assert c.text == "" and [f.name for f in c.files] == ["image-103.jpg", "a.pdf"] and c.files[1].size == 1234
    assert c.files[0].ref["hex"] == "00" * 16 and c.files[1].ref["param"] == "P2"
    assert d.files[0].name.endswith(".silk") and not d.files[0].voice        # SILK: a plain file for Claude
    await until(lambda: store.load("wechat").get("cursor") == "C2")
    assert store.load("wechat")["ctx"] == {"u@im.wechat": "CTX2"}
    await ch.stop()


async def test_send_echoes_context_token(ilink):
    connected()
    store.change("wechat", lambda d: d.__setitem__("ctx", {"u@im.wechat": "CTX1"}))
    ch = wechat.WeChatChannel(StubCore())                                      # a fresh adapter: sends only
    sent = await ch.send("u@im.wechat", "Hi there")
    assert sent.chat == "u@im.wechat" and sent.msg_id == "9007199254740993"
    msg = ilink.of("sendmessage")[-1]["msg"]
    assert msg["to_user_id"] == "u@im.wechat" and msg["context_token"] == "CTX1" and msg["message_type"] == 2
    assert msg["item_list"] == [{"type": 1, "text_item": {"text": "Hi there"}}] and msg["client_id"].startswith("hm-")
    # a stale conversation token: sent again once without it, and forgotten
    ilink.sends = [{"ret": -14, "errmsg": "session timeout"}, {"ret": 0}]
    await ch.send("u@im.wechat", "again")
    a, b = ilink.of("sendmessage")[-2:]
    assert a["msg"]["context_token"] == "CTX1" and "context_token" not in b["msg"]
    assert "u@im.wechat" not in store.load("wechat")["ctx"]
    # no open conversation: a clear refusal
    ilink.sends = [{"ret": -2, "errmsg": "unknown error"}]
    with pytest.raises(ChannelError) as e:
        await ch.send("new@im.wechat", "hello")
    assert e.value.code == "no_context" and "write to the bot" in str(e.value)
    ilink.sends = [{"ret": -2, "errmsg": "freq limit"}, {"ret": 0}]
    await ch.send("u@im.wechat", "rate limited once")                         # waits, then goes
    store.set_secret("wechat", "token", None)
    with pytest.raises(ChannelError) as e:
        await ch.send("u@im.wechat", "x")
    assert e.value.code == "not_configured"


async def test_expired_session(ilink):
    connected()
    ilink.updates = [{"ret": -14, "errcode": -14, "errmsg": "session timeout"}]
    ch = wechat.WeChatChannel(StubCore())
    await ch.start()
    await until(lambda: ch.health()["state"] == "expired")
    h = ch.health()
    assert not h["ok"] and "scan again" in h["error"] and store.load("wechat").get("expired")
    with pytest.raises(ChannelError) as e:
        await wechat.WeChatChannel(StubCore()).send("u@im.wechat", "x")
    assert e.value.code == "expired"
    await ch.stop()
    ch2 = wechat.WeChatChannel(StubCore())                                     # Restart: a new QR code
    await ch2.start()
    await until(lambda: ch2.setup_info()["state"] == "waiting_scan")
    assert ilink.of("get_bot_qrcode")[-1] == {"local_token_list": ["BOT-SECRET"]}
    ilink.statuses = [{"status": "confirmed", "bot_token": "NEW", "ilink_bot_id": "b1@im.bot",
                       "baseurl": "https://ilinkai.weixin.qq.com", "ilink_user_id": "owner@im.wechat"}]
    await until(lambda: ch2.health()["state"] == "connected")
    assert store.secret("wechat", "token") == "NEW" and not store.load("wechat").get("expired")
    await ch2.stop()


async def test_typing(ilink):
    connected()
    ch = wechat.WeChatChannel(StubCore())
    await ch.typing("u@im.wechat")
    await ch.typing("u@im.wechat")                                             # throttled
    assert ilink.of("getconfig") == [{"ilink_user_id": "u@im.wechat", "base_info": wechat._base_info()}]
    assert [b["status"] for b in ilink.of("sendtyping")] == [1]
    assert ilink.of("sendtyping")[0]["typing_ticket"] == "TICKET"
    await ch.send("u@im.wechat", "done")                                       # the answer stops "typing…"
    assert [b["status"] for b in ilink.of("sendtyping")] == [1, 2]


async def test_media_upload_and_download(ilink, tmp_path):
    connected()
    ch = wechat.WeChatChannel(StubCore())
    src = tmp_path / "pic.png"
    payload = os.urandom(5000)
    src.write_bytes(payload)
    sent = await ch.send_file("u@im.wechat", src, caption="look")
    assert sent is not None
    up = ilink.of("getuploadurl")[0]
    assert up["media_type"] == 1 and up["rawsize"] == 5000 and up["filesize"] == len(ilink.cdn["DL1"])
    key = bytes.fromhex(up["aeskey"])
    assert wechat.decrypt(ilink.cdn["DL1"], key) == payload                     # the CDN only saw ciphertext
    cap, img = ilink.of("sendmessage")[-2:]
    assert cap["msg"]["item_list"][0]["text_item"]["text"] == "look"
    media = img["msg"]["item_list"][0]["image_item"]["media"]
    assert media["encrypt_query_param"] == "DL1" and base64.b64decode(media["aes_key"]).decode() == key.hex()
    # download it back as an incoming file
    f = FileIn(ref={"kind": 4, "param": "DL1", "url": "", "key": media["aes_key"], "hex": ""}, name="pic.png")
    out = await ch.download(f, tmp_path / "in.png")
    assert out.read_bytes() == payload
    bad = FileIn(ref={"kind": 4, "url": "http://169.254.169.254/x", "key": media["aes_key"]}, name="x")
    with pytest.raises(ChannelError):
        await ch.download(bad, tmp_path / "x")
    big = tmp_path / "big.bin"
    big.touch()
    os.truncate(big, (wechat.MAX_SEND_MB + 1) * 1024 * 1024)
    with pytest.raises(ChannelError):
        await ch.send_file("u@im.wechat", big)



async def test_two_files_of_the_same_name_without_extension_are_both_kept(ilink):
    """A file without an extension was written to `<name>.bin`, a name never reserved: the next file of the same name
    in the same topic and month replaced it."""
    from maxxing import config
    from maxxing.messaging import core
    from maxxing.messaging.base import Incoming
    (config.workspace() / "p" / "t").mkdir(parents=True, exist_ok=True)
    ilink.cdn.update(DL2=b"FIRST", DL3=b"SECOND")
    ch = wechat.WeChatChannel(StubCore())
    got = []
    for n, param in enumerate(("DL2", "DL3")):
        f = FileIn(ref={"kind": wechat.ITEM_IMAGE, "param": param, "url": "", "key": "", "hex": ""}, name="report",
                   mime="application/octet-stream")
        got.append(await core.Core._download(None, ch, f, "p/t", Incoming(chat="c", user="u", msg_id=str(n))))
    assert got[0] != got[1] and got[0].suffix == got[1].suffix == ".bin"
    assert [p.read_bytes() for p in got] == [b"FIRST", b"SECOND"]
    assert sorted(p.name for p in got[0].parent.iterdir()) == ["report-2.bin", "report.bin"]    # no empty name left


def test_setup_route_starts_the_qr_login(ilink, client):
    r = client.put("/api/messaging/wechat/setup", json={"values": {}})
    assert r.status_code == 200, r.text
    end = time.monotonic() + 3
    app = {}
    while time.monotonic() < end:
        app = client.get("/api/messaging/wechat").json()
        if app["setup"].get("state") == "waiting_scan":
            break
        time.sleep(0.02)
    assert app["setup"]["state"] == "waiting_scan" and app["setup"]["qr"].startswith("https://liteapp.")
    assert app["configured"] and app["running"] and not app["linked"]
    ilink.statuses = [{"status": "confirmed", "bot_token": "BOT-SECRET", "ilink_bot_id": "b1@im.bot",
                       "baseurl": "https://ilinkai.weixin.qq.com", "ilink_user_id": "owner@im.wechat"}]
    while time.monotonic() < end + 3:
        app = client.get("/api/messaging/wechat").json()
        if app["linked"]:
            break
        time.sleep(0.02)
    assert app["linked"] and app["health"]["state"] == "connected" and "BOT-SECRET" not in json.dumps(app)


async def test_damaged_state_file_never_stops_receiving(ilink):
    """wechat.json unreadable (kept as it is): the message reaches the core, the long poll goes on with the cursor
    in memory, and the reply still carries the conversation token."""
    connected()
    p = store._path("wechat")
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text('{"cursor": "C0", "ctx": {"u@im.wechat": "CT')               # truncated
    one = {"message_id": 201, "from_user_id": "u@im.wechat", "message_type": 1, "context_token": "CTX9",
           "item_list": [{"type": 1, "text_item": {"text": "hello"}}]}
    two = {"message_id": 202, "from_user_id": "u@im.wechat", "message_type": 1,
           "item_list": [{"type": 1, "text_item": {"text": "again"}}]}
    ilink.updates = [{"ret": 0, "msgs": [one], "get_updates_buf": "C1"},
                     {"ret": 0, "msgs": [two], "get_updates_buf": "C2"}]
    core = StubCore()
    ch = wechat.WeChatChannel(core)
    await ch.start()
    await until(lambda: len(core.received) == 2)
    assert [i.text for i in core.received] == ["hello", "again"]
    assert ilink.of("getupdates")[1]["get_updates_buf"] == "C1"
    assert ch.health()["state"] != "failed"
    await ch.send("u@im.wechat", "Hi")
    assert ilink.of("sendmessage")[-1]["msg"]["context_token"] == "CTX9"
    await ch.stop()
    assert p.read_text().startswith('{"cursor": "C0"')                        # never written over


async def test_msgs_that_is_not_a_list_never_stops_receiving(ilink):
    """A getupdates answer whose msgs is not a list is skipped: the long poll goes on to the next batch."""
    connected()
    nxt = {"message_id": 301, "from_user_id": "u@im.wechat", "message_type": 1,
           "item_list": [{"type": 1, "text_item": {"text": "next poll"}}]}
    ilink.updates = [{"ret": 0, "msgs": 5, "get_updates_buf": "C1"},
                     {"ret": 0, "msgs": [nxt], "get_updates_buf": "C2"}]
    core = StubCore()
    ch = wechat.WeChatChannel(core)
    await ch.start()
    await until(lambda: [i.text for i in core.received] == ["next poll"])
    assert ch.health()["state"] != "failed"
    await ch.stop()


async def test_deeply_nested_answer_never_stops_receiving(ilink):
    """A getupdates body nested too deep for the JSON decoder (RecursionError) is a bad answer: retried, not fatal."""
    connected()
    nxt = {"message_id": 302, "from_user_id": "u@im.wechat", "message_type": 1,
           "item_list": [{"type": 1, "text_item": {"text": "after"}}]}
    ilink.updates = [b"[" * 200000 + b"]" * 200000, {"ret": 0, "msgs": [nxt], "get_updates_buf": "C2"}]
    core = StubCore()
    ch = wechat.WeChatChannel(core)
    await ch.start()
    await until(lambda: [i.text for i in core.received] == ["after"])
    assert ch.health()["state"] != "failed"
    await ch.stop()
