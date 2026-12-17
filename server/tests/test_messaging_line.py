"""LINE adapter (maxxing/messaging/channels/line.py): the webhook (signature, Verify, event mapping, redeliveries),
sending (reply token once then push, quote tokens, quick replies, the monthly quota), the loading indicator and the
content download (202 while LINE prepares it). httpx.MockTransport only: no network."""
from __future__ import annotations

import asyncio
import json
import time

import httpx
import pytest

from maxxing import config
from maxxing.messaging import store
from maxxing.messaging.base import Button, ChannelError, FileIn, Incoming
from maxxing.messaging.channels import line

API = "https://api.line.test"
DATA = "https://data.line.test"
SECRET = "0123456789abcdef0123456789abcdef"
TOKEN = "tok-line-xyz"


class FakeCore:
    def __init__(self):
        self.received: list[Incoming] = []
        self.buttons: list[tuple] = []
        self.tasks: list[asyncio.Task] = []

    def spawn(self, coro, name="x"):
        t = asyncio.ensure_future(coro)
        self.tasks.append(t)
        return t

    async def receive(self, ch, inc):
        self.received.append(inc)

    async def button(self, ch, chat, user, data, sent=None, incoming=None):
        self.buttons.append((chat, user, data, incoming))
        return "✓"

    async def settle(self):
        while any(not t.done() for t in self.tasks):
            await asyncio.gather(*self.tasks, return_exceptions=True)


def run(coro):
    return asyncio.run(coro)


@pytest.fixture
def ln(mx, monkeypatch):
    monkeypatch.setenv("MAXXING_LINE_API", API)
    monkeypatch.setenv("MAXXING_LINE_DATA_API", DATA)
    store.update("line", enabled=True)
    store.set_secret("line", "token", TOKEN)
    store.set_secret("line", "channel_secret", SECRET)
    core = FakeCore()
    ch = line.LineChannel(core)
    ch.calls = []
    return core, ch


def mock(ch, handler):
    def h(req: httpx.Request) -> httpx.Response:
        ch.calls.append(req)
        assert req.headers.get("authorization") == f"Bearer {TOKEN}"
        return handler(req)
    ch.transport = httpx.MockTransport(h)


def body_of(req: httpx.Request) -> dict:
    return json.loads(req.content)


def hook(ch, payload: dict, secret: str = SECRET):
    raw = json.dumps(payload).encode()
    return ch.on_webhook("POST", {"x-line-signature": line.signature(secret, raw)}, {}, raw)


def ev(kind="message", source=None, eid="e1", **kw) -> dict:
    out = {"type": kind, "webhookEventId": eid, "timestamp": 1, "replyToken": f"rt-{eid}", "mode": "active",
           "deliveryContext": {"isRedelivery": False}, "source": source or {"type": "user", "userId": "U111"}}
    out.update(kw)
    return out


def text(t, mid="m1", **kw) -> dict:
    return {"type": "text", "id": mid, "text": t, "quoteToken": f"q-{mid}", **kw}


async def deliver(core, ch, *events):
    status, _ = await hook(ch, {"destination": "Ubot", "events": list(events)})
    await core.settle()
    return status


# ---- caps / setup ------------------------------------------------------------------------------
def test_caps_and_identity(mx):
    c = line.LineChannel.caps
    assert line.ADAPTER is line.LineChannel and line.LineChannel.id == "line" and line.LineChannel.webhook
    assert line.LineChannel.docs == "messaging.md#line"
    assert (c.buttons, c.button_chars, c.max_chars, c.max_file_mb, c.markdown) == (13, 20, 4900, 0, "plain")
    assert not c.edit and not c.threads and not c.voice_out and c.typing and c.reply
    assert [f.key for f in line.LineChannel.fields()] == ["token", "channel_secret"]
    assert all(f.secret for f in line.LineChannel.fields())


def test_check_reads_bot_and_quota(ln):
    _, ch = ln

    def h(req):
        return {"/v2/bot/info": httpx.Response(200, json={"userId": "Ubot", "basicId": "@123abcde",
                                                          "displayName": "Harness", "chatMode": "bot"}),
                "/v2/bot/message/quota": httpx.Response(200, json={"type": "limited", "value": 200}),
                "/v2/bot/message/quota/consumption": httpx.Response(200, json={"totalUsage": 12}),
                }[req.url.path]
    mock(ch, h)
    got = run(ch.check({"token": TOKEN, "channel_secret": SECRET}))
    assert got["name"] == "Harness" and got["basic_id"] == "@123abcde"
    assert got["quota"]["limit"] == 200 and got["quota"]["used"] == 12
    info = ch.setup_info()
    assert info["add_friend_url"] == "https://line.me/R/ti/p/@123abcde" and info["quota"] == {"used": 12, "limit": 200}
    assert "push" in info["quota_note"] and any("Auto-reply" in s for s in info["steps"])
    assert ch.health()["quota"]["limit"] == 200
    with pytest.raises(ChannelError):
        run(ch.check({"token": TOKEN, "channel_secret": "short"}))


def test_check_bad_token(ln):
    _, ch = ln
    mock(ch, lambda req: httpx.Response(401, json={"message": "Authentication failed"}))
    with pytest.raises(ChannelError) as e:
        run(ch.check({"token": TOKEN, "channel_secret": SECRET}))
    assert e.value.code == "auth" and TOKEN not in str(e.value)


def test_setup_info_webhook_url(ln):
    _, ch = ln
    info = ch.setup_info()
    assert info["webhook_url"] == "" and "public HTTPS" in info["webhook_note"]
    cfg = config.load_config()
    cfg["public_url"] = "https://hm.example.com"
    config.save_config(cfg)
    info = ch.setup_info()
    assert info["webhook_url"] == "https://hm.example.com/api/messaging/hook/line" and "webhook_note" not in info


# ---- webhook -----------------------------------------------------------------------------------
def test_signature_ok_bad_and_verify(ln):
    core, ch = ln
    assert run(hook(ch, {"destination": "Ubot", "events": []}))[0] == 200      # the console's Verify button
    raw = json.dumps({"events": [ev(message=text("hi"))]}).encode()
    assert run(ch.on_webhook("POST", {"x-line-signature": "bad"}, {}, raw))[0] == 401
    assert run(ch.on_webhook("POST", {}, {}, raw))[0] == 401
    assert run(hook(ch, {"events": []}, secret="f" * 32))[0] == 401
    assert run(ch.on_webhook("GET", {}, {}, b""))[0] == 405
    assert core.received == []


def test_text_message_mapping_and_dedupe(ln):
    core, ch = ln
    mock(ch, lambda req: httpx.Response(200, json={"displayName": "Ann", "language": "ja"}))

    async def go():
        e = ev(message=text("hello", mid="m1", quotedMessageId="m0"))
        assert await deliver(core, ch, e) == 200
        assert await deliver(core, ch, e) == 200                      # redelivery: dropped
    run(go())
    assert len(core.received) == 1
    inc = core.received[0]
    assert (inc.chat, inc.user, inc.text, inc.msg_id, inc.reply_to) == ("U111", "U111", "hello", "m1", "m0")
    assert inc.private and inc.mentioned and inc.user_name == "Ann" and inc.lang == "ja"
    assert inc.extra["reply_token"] == "rt-e1" and inc.extra["quote_token"] == "q-m1" and inc.extra["reply_at"] > 0


def test_image_and_audio_messages(ln):
    core, ch = ln
    mock(ch, lambda req: httpx.Response(404, json={"message": "Not found"}))     # no profile: name left empty
    run(deliver(core, ch, ev(eid="a", message={"type": "image", "id": "m2", "contentProvider": {"type": "line"}}),
                ev(eid="b", message={"type": "audio", "id": "m3", "duration": 4000}),
                ev(eid="c", message={"type": "file", "id": "m4", "fileName": "report.pdf", "fileSize": 10}),
                ev(eid="d", message={"type": "sticker", "id": "m5"})))
    img, aud, doc = core.received
    assert img.files[0].ref == "m2" and not img.files[0].voice and img.text == ""
    assert aud.files[0].ref == "m3" and aud.files[0].voice
    assert doc.files[0].name == "report.pdf" and doc.files[0].size == 10


def test_group_mention(ln):
    core, ch = ln
    mock(ch, lambda req: httpx.Response(500))
    src = {"type": "group", "groupId": "Cgrp", "userId": "U111"}
    msg = text("@Harness /new hi", mid="g1",
               mention={"mentionees": [{"index": 0, "length": 8, "type": "user", "userId": "Ubot", "isSelf": True}]})
    other = text("@Bob hello", mid="g2",
                 mention={"mentionees": [{"index": 0, "length": 4, "type": "user", "userId": "Ubob", "isSelf": False}]})
    emoji = text("😀 @Harness yo", mid="g3",
                 mention={"mentionees": [{"index": 3, "length": 8, "type": "user", "isSelf": True}]})
    run(deliver(core, ch, ev(eid="g1", source=src, message=msg), ev(eid="g2", source=src, message=other),
                ev(eid="g3", source={"type": "room", "roomId": "Rroom", "userId": "U111"}, message=emoji)))
    a, b, c = core.received
    assert (a.chat, a.user, a.private, a.mentioned, a.text) == ("Cgrp", "U111", False, True, "/new hi")
    assert not b.mentioned and b.text == "@Bob hello"
    assert c.chat == "Rroom" and c.mentioned and c.text == "😀  yo"
    assert ch.calls == []                                             # no profile lookup in groups


def test_a_mention_of_a_bot_with_an_emoji_in_its_name_keeps_the_command():
    """LINE counts the mention in UTF-16 units: "@Bot😀" is 6 of them, and the "/" after it is never eaten."""
    assert line._cut_mention("@Bot😀/help", 0, 6) == "/help"
    assert line._cut_mention("😀 @Bot😀 /help", 3, 6) == "😀  /help"


def test_postback_and_follow(ln):
    core, ch = ln
    run(deliver(core, ch, ev(kind="postback", eid="p1", postback={"data": "al:12:ok"}),
                ev(kind="follow", eid="f1"), ev(kind="unfollow", eid="u1")))
    assert core.received == []
    chat, user, data, inc = core.buttons[0]
    assert (chat, user, data) == ("U111", "U111", "al:12:ok") and inc.extra["reply_token"] == "rt-p1"


# ---- sending -----------------------------------------------------------------------------------
def test_reply_token_once_then_push(ln):
    _, ch = ln

    def h(req):
        if req.url.path.startswith("/v2/bot/message/quota"):
            return httpx.Response(200, json={"type": "none", "totalUsage": 3})
        n = len([r for r in ch.calls if r.url.path in ("/v2/bot/message/reply", "/v2/bot/message/push")])
        return httpx.Response(200, json={"sentMessages": [{"id": f"s{n}", "quoteToken": f"qs{n}"}]})
    mock(ch, h)
    inc = Incoming(chat="U111", user="U111", msg_id="m1", extra={"reply_token": "rt", "reply_at": time.time(),
                                                                  "quote_token": "q-m1"})

    async def go():
        a = await ch.send("U111", "part 1", reply_to="m1", incoming=inc)
        b = await ch.send("U111", "part 2", incoming=inc, silent=True)
        await asyncio.gather(*ch.core.tasks)
        return a, b
    a, b = run(go())
    sends = [r for r in ch.calls if not r.url.path.startswith("/v2/bot/message/quota")]
    assert [r.url.path for r in sends] == ["/v2/bot/message/reply", "/v2/bot/message/push"]
    first, second = body_of(sends[0]), body_of(sends[1])
    assert first["replyToken"] == "rt" and first["messages"][0] == {"type": "text", "text": "part 1", "quoteToken": "q-m1"}
    assert second["to"] == "U111" and second["notificationDisabled"] is True and "quoteToken" not in second["messages"][0]
    assert len(sends[1].headers["x-line-retry-key"]) == 36 and "x-line-retry-key" not in sends[0].headers
    assert (a.msg_id, b.msg_id) == ("s1", "s2") and ch._quotes["s1"] == "qs1"


def test_old_or_other_chat_token_pushes(ln):
    _, ch = ln
    ch._quota_at = 10 ** 12                                           # no quota refresh in this test
    mock(ch, lambda req: httpx.Response(200, json={"sentMessages": [{"id": "s"}]}))
    old = Incoming(chat="U111", user="U111", extra={"reply_token": "rt", "reply_at": 1.0})
    run(ch.send("U111", "late", incoming=old))
    run(ch.send("U222", "elsewhere", incoming=Incoming(chat="U111", user="U111",
                                                       extra={"reply_token": "rt2", "reply_at": 10 ** 12})))
    assert [r.url.path for r in ch.calls] == ["/v2/bot/message/push"] * 2


def test_expired_reply_token_falls_back_to_push(ln):
    _, ch = ln
    ch._quota_at = 10 ** 12

    def h(req):
        if req.url.path.endswith("/reply"):
            return httpx.Response(400, json={"message": "Invalid reply token"})
        return httpx.Response(200, json={"sentMessages": [{"id": "p1"}]})
    mock(ch, h)
    inc = Incoming(chat="U111", user="U111", extra={"reply_token": "rt", "reply_at": time.time()})
    assert run(ch.send("U111", "x", incoming=inc)).msg_id == "p1"
    assert [r.url.path for r in ch.calls] == ["/v2/bot/message/reply", "/v2/bot/message/push"]


def test_quota_exhausted(ln):
    _, ch = ln
    mock(ch, lambda req: httpx.Response(429, json={"message": "You have reached your monthly limit."}))
    with pytest.raises(ChannelError) as e:
        run(ch.send("U111", "alert"))
    assert e.value.code == "quota" and "monthly" in str(e.value) and ch.health()["ok"] is False


def test_push_retry_keeps_the_key_and_409_is_success(ln, monkeypatch):
    _, ch = ln
    ch._quota_at = 10 ** 12
    answers = [httpx.Response(503), httpx.Response(409, headers={"x-line-accepted-request-id": "r1"},
                                                   json={"message": "The retry key is already accepted"})]
    mock(ch, lambda req: answers.pop(0))
    monkeypatch.setattr(line, "RETRY_WAIT", 0)
    sent = run(ch.send("Cgrp", "hi"))
    keys = {r.headers["x-line-retry-key"] for r in ch.calls}
    assert len(ch.calls) == 2 and len(keys) == 1 and sent.msg_id == ""


def test_quick_reply_buttons(ln):
    _, ch = ln
    ch._quota_at = 10 ** 12
    mock(ch, lambda req: httpx.Response(200, json={"sentMessages": [{"id": "s"}]}))
    rows = [[Button("Approve this very long action", "al:1:ok"), Button("No", "al:1:no")],
            [Button("Open", url="https://hm.example.com/x")]] + [[Button(f"b{k}", f"d{k}")] for k in range(20)]
    run(ch.send("U111", "Choose", buttons=rows))
    items = body_of(ch.calls[0])["messages"][0]["quickReply"]["items"]
    assert len(items) == 13
    a = items[0]["action"]
    assert a == {"type": "postback", "label": "Approve this very lo", "data": "al:1:ok",
                 "displayText": "Approve this very long action"}
    assert items[2]["action"] == {"type": "uri", "label": "Open", "uri": "https://hm.example.com/x"}
    assert all(len(i["action"]["label"]) <= 20 for i in items)


def test_long_text_is_cut(ln):
    _, ch = ln
    ch._quota_at = 10 ** 12
    mock(ch, lambda req: httpx.Response(200, json={"sentMessages": [{"id": "s"}]}))
    run(ch.send("U111", "x" * 6000))
    assert len(body_of(ch.calls[0])["messages"][0]["text"]) == 5000


def test_loading_indicator(ln):
    _, ch = ln
    mock(ch, lambda req: httpx.Response(200, json={}))
    run(ch.typing("U111"))
    run(ch.typing("U111"))                                            # throttled
    run(ch.typing("Cgrp"))                                            # groups: nothing
    assert len(ch.calls) == 1
    assert ch.calls[0].url.path == "/v2/bot/chat/loading/start"
    assert body_of(ch.calls[0]) == {"chatId": "U111", "loadingSeconds": 20}
    ch._typed.clear()
    mock(ch, lambda req: httpx.Response(400, json={"message": "bad"}))
    run(ch.typing("U111"))                                            # errors ignored


def test_send_file_is_not_supported(ln, tmp_path):
    _, ch = ln
    p = tmp_path / "a.txt"
    p.write_text("x")
    assert run(ch.send_file("U111", p)) is None


# ---- download ----------------------------------------------------------------------------------
def test_download_waits_for_transcoding(ln, tmp_path, monkeypatch):
    _, ch = ln
    monkeypatch.setattr(line, "TRANSCODE_WAIT", 0)
    state = {"polls": 0}

    def h(req):
        assert req.url.host == "data.line.test"
        if req.url.path == "/v2/bot/message/m9/content/transcoding":
            state["polls"] += 1
            return httpx.Response(200, json={"status": "processing" if state["polls"] < 2 else "succeeded"})
        assert req.url.path == "/v2/bot/message/m9/content"
        if state["polls"] < 2:
            return httpx.Response(202)
        return httpx.Response(200, content=b"\x00audio", headers={"content-type": "audio/x-m4a"})
    mock(ch, h)
    got = run(ch.download(FileIn(ref="m9", voice=True), tmp_path / "voice-m9"))
    assert got.name == "voice-m9.m4a" and got.read_bytes() == b"\x00audio" and state["polls"] == 2


def test_download_keeps_file_name_and_refuses_bad_ref(ln, tmp_path):
    _, ch = ln
    mock(ch, lambda req: httpx.Response(200, content=b"%PDF", headers={"content-type": "application/pdf"}))
    got = run(ch.download(FileIn(ref="m4", name="report.pdf"), tmp_path / "report.pdf"))
    assert got.name == "report.pdf" and got.read_bytes() == b"%PDF"
    with pytest.raises(ChannelError):
        run(ch.download(FileIn(ref="../x"), tmp_path / "x"))
    mock(ch, lambda req: httpx.Response(404, json={"message": "Not found"}))
    with pytest.raises(ChannelError):
        run(ch.download(FileIn(ref="m5"), tmp_path / "gone"))
    assert not (tmp_path / "gone").exists()
