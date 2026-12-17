"""WhatsApp adapter (maxxing/messaging/channels/whatsapp.py): the Cloud API webhook (verification, signature, message
mapping), sending (replies, buttons, long texts, the 24 h window), media download, and the QR code mode's bridge
protocol with a fake process (no Node, no network)."""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
from pathlib import Path

import httpx
import pytest

from maxxing.messaging import store
from maxxing.messaging.base import Button, ChannelError, FileIn, Incoming
from maxxing.messaging.channels import whatsapp as wa

API = "https://graph.test/v21.0"
SECRET = "app-secret-123"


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
def cloud(mx, monkeypatch):
    monkeypatch.setenv("MAXXING_WHATSAPP_API", API)
    store.update("whatsapp", enabled=True, options={"mode": "cloud", "phone_id": "111222333444"})
    store.set_secret("whatsapp", "token", "tok-xyz")
    store.set_secret("whatsapp", "app_secret", SECRET)
    store.set_secret("whatsapp", "verify_token", "verify-me")
    core = FakeCore()
    ch = wa.WhatsAppChannel(core)
    calls: list[httpx.Request] = []
    ch.calls = calls
    return core, ch, calls


def mock(ch, handler):
    def h(req: httpx.Request) -> httpx.Response:
        ch.calls.append(req)
        assert req.headers.get("authorization") == "Bearer tok-xyz"
        return handler(req)
    ch.transport = httpx.MockTransport(h)


def sign(body: bytes, secret: str = SECRET) -> dict:
    return {"x-hub-signature-256": "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()}


def payload(*messages, contacts=None, statuses=None, pid="111222333444") -> bytes:
    value = {"messaging_product": "whatsapp", "metadata": {"phone_number_id": pid},
             "contacts": contacts or [{"wa_id": "33600000001", "profile": {"name": "Ann"}}],
             "messages": list(messages)}
    if statuses:
        value["statuses"] = statuses
    return json.dumps({"object": "whatsapp_business_account",
                       "entry": [{"id": "x", "changes": [{"field": "messages", "value": value}]}]}).encode()


# ---- caps / setup ------------------------------------------------------------------------------
def test_caps_follow_the_mode(mx):
    assert wa.WhatsAppChannel.caps.buttons == 3                    # class level (api/messaging._view)
    store.update("whatsapp", options={"mode": "web"})
    ch = wa.WhatsAppChannel(FakeCore())
    assert ch.caps.buttons == 0 and ch.caps.markdown == "whatsapp" and not ch.caps.edit
    assert wa.ADAPTER is wa.WhatsAppChannel and ch.id == "whatsapp" and ch.docs == "messaging.md#whatsapp"


def test_check_cloud_reads_the_number(cloud):
    _, ch, _calls = cloud

    def h(req):
        assert req.url.path == "/v21.0/111222333444" and "verified_name" in req.url.params["fields"]
        return httpx.Response(200, json={"display_phone_number": "+33 6 00", "verified_name": "Acme", "id": "1"})
    mock(ch, h)
    got = run(ch.check({"mode": "cloud", "phone_id": "111222333444", "token": "tok-xyz", "app_secret": "s"}))
    assert got["name"] == "Acme" and got["phone"] == "+33 6 00"
    with pytest.raises(ChannelError):
        run(ch.check({"mode": "cloud", "phone_id": "111222333444", "token": "tok-xyz", "app_secret": ""}))


def test_check_cloud_bad_token(cloud):
    _, ch, _ = cloud
    mock(ch, lambda req: httpx.Response(401, json={"error": {"code": 190, "message": "Invalid OAuth access token"}}))
    with pytest.raises(ChannelError) as e:
        run(ch.check({"mode": "cloud", "phone_id": "111222333444", "token": "tok-xyz", "app_secret": "s"}))
    assert e.value.code == "auth" and "tok-xyz" not in str(e.value)


def test_check_web_without_node(mx, monkeypatch):
    monkeypatch.setattr(wa, "_node", lambda: None)
    with pytest.raises(ChannelError) as e:
        run(wa.WhatsAppChannel(FakeCore()).check({"mode": "web"}))
    assert "Node.js" in str(e.value)


def test_setup_info_cloud(cloud, monkeypatch):
    _, ch, _ = cloud
    info = ch.setup_info()
    assert info["verify_token"] == "verify-me" and info["subscribe"] == ["messages"]
    assert info["webhook_url"] == "" and "public HTTPS" in info["webhook_note"]
    from maxxing import config
    cfg = config.load_config()
    cfg["public_url"] = "https://hm.example.com"
    config.save_config(cfg)
    assert ch.setup_info()["webhook_url"] == "https://hm.example.com/api/messaging/hook/whatsapp"
    store.set_secret("whatsapp", "verify_token", None)
    assert len(ch.setup_info()["verify_token"]) > 20                # made when missing


# ---- webhook -----------------------------------------------------------------------------------
def test_webhook_verification(cloud):
    _, ch, _ = cloud
    ok = run(ch.on_webhook("GET", {}, {"hub.mode": "subscribe", "hub.verify_token": "verify-me",
                                       "hub.challenge": "1158201444"}, b""))
    assert ok == (200, "1158201444")
    bad = run(ch.on_webhook("GET", {}, {"hub.mode": "subscribe", "hub.verify_token": "nope", "hub.challenge": "1"}, b""))
    assert bad[0] == 403


def test_webhook_signature(cloud):
    core, ch, _ = cloud
    body = payload({"from": "33600000001", "id": "wamid.1", "type": "text", "text": {"body": "hi"}})

    async def go():
        assert (await ch.on_webhook("POST", sign(body, "wrong"), {}, body))[0] == 401
        assert (await ch.on_webhook("POST", {}, {}, body))[0] == 401
        assert not core.tasks
        assert (await ch.on_webhook("POST", sign(body), {}, body))[0] == 200
        await core.settle()
        # Meta retries: the same message is handled once
        assert (await ch.on_webhook("POST", sign(body), {}, body))[0] == 200
        await core.settle()
    run(go())
    assert len(core.received) == 1
    inc = core.received[0]
    assert (inc.chat, inc.user, inc.text, inc.msg_id, inc.user_name, inc.private) == \
        ("33600000001", "33600000001", "hi", "wamid.1", "Ann", True)


def test_webhook_message_mapping(cloud):
    core, ch, _ = cloud
    body = payload(
        {"from": "33600000001", "id": "wamid.2", "type": "text", "text": {"body": "and this"},
         "context": {"from": "111", "id": "wamid.bot"}},
        {"from": "33600000001", "id": "wamid.3", "type": "audio",
         "audio": {"id": "media-voice", "mime_type": "audio/ogg; codecs=opus", "voice": True}},
        {"from": "33600000001", "id": "wamid.4", "type": "image",
         "image": {"id": "media-img", "mime_type": "image/jpeg", "caption": "look"}},
        {"from": "33600000001", "id": "wamid.5", "type": "document",
         "document": {"id": "media-doc", "mime_type": "application/pdf", "filename": "a.pdf"}},
        {"from": "33600000001", "id": "wamid.6", "type": "interactive",
         "interactive": {"type": "button_reply", "button_reply": {"id": "al:7:allow", "title": "Allow"}},
         "context": {"id": "wamid.alert"}},
        {"from": "33600000001", "id": "wamid.7", "type": "reaction", "reaction": {"emoji": "👍"}},
        statuses=[{"id": "wamid.x", "status": "delivered"}],
    )

    async def go():
        assert (await ch.on_webhook("POST", sign(body), {}, body))[0] == 200
        await core.settle()
    run(go())
    texts = {i.msg_id: i for i in core.received}
    assert set(texts) == {"wamid.2", "wamid.3", "wamid.4", "wamid.5"}
    assert texts["wamid.2"].reply_to == "wamid.bot" and texts["wamid.2"].quote == ""
    v = texts["wamid.3"].files[0]
    assert v.voice and v.ref == "media-voice"
    img = texts["wamid.4"]
    assert img.text == "look" and img.files[0].ref == "media-img" and not img.files[0].voice
    assert texts["wamid.5"].files[0].name == "a.pdf"
    assert len(core.buttons) == 1
    chat, user, data, inc = core.buttons[0]
    assert (chat, user, data) == ("33600000001", "33600000001", "al:7:allow") and inc.reply_to == "wamid.alert"
    assert ch._last_in["33600000001"] == "wamid.6"


def test_webhook_other_number_and_failed_status(cloud):
    core, ch, _ = cloud
    other = payload({"from": "33600000001", "id": "wamid.9", "type": "text", "text": {"body": "x"}}, pid="999")
    failed = payload(statuses=[{"id": "wamid.y", "status": "failed", "errors": [{"code": 131047}]}])

    async def go():
        await ch.on_webhook("POST", sign(other), {}, other)
        await ch.on_webhook("POST", sign(failed), {}, failed)
        await core.settle()
    run(go())
    assert not core.received
    assert not ch.health()["ok"] and "24 hours" in ch.health()["error"]


# ---- sending -----------------------------------------------------------------------------------
_OUT = iter(range(1, 10**6))


def _ok(req):
    return httpx.Response(200, json={"messaging_product": "whatsapp", "messages": [{"id": f"wamid.out{next(_OUT)}"}]})


def test_send_text_with_reply(cloud):
    _, ch, calls = cloud
    mock(ch, _ok)
    sent = run(ch.send("33600000001", "Hello *you*", reply_to="wamid.1"))
    body = json.loads(calls[-1].content)
    assert calls[-1].url.path == "/v21.0/111222333444/messages"
    assert body["type"] == "text" and body["text"] == {"body": "Hello *you*", "preview_url": False}
    assert body["context"] == {"message_id": "wamid.1"} and body["to"] == "33600000001"
    assert sent.msg_id.startswith("wamid.out") and sent.chat == "33600000001"


def test_send_with_buttons(cloud):
    _, ch, calls = cloud
    mock(ch, _ok)
    rows = [[Button("Allow this command once please", "al:5:allow"), Button("Deny", "al:5:deny")],
            [Button("Always allow", "al:5:always"), Button("Fourth", "al:5:x"), Button("Open", url="https://x")]]
    run(ch.send("33600000001", "Run rm?", buttons=rows))
    body = json.loads(calls[-1].content)
    assert body["type"] == "interactive" and body["interactive"]["type"] == "button"
    btns = body["interactive"]["action"]["buttons"]
    assert len(btns) == 3 and all(len(b["reply"]["title"]) <= 20 for b in btns)
    assert btns[0]["reply"] == {"id": "al:5:allow", "title": "Allow this command o"}
    assert body["interactive"]["body"]["text"] == "Run rm?"


def test_long_text_with_buttons_is_split(cloud):
    _, ch, calls = cloud
    ids = iter(["wamid.text", "wamid.buttons"])
    mock(ch, lambda req: httpx.Response(200, json={"messages": [{"id": next(ids)}]}))
    text = "x" * 1500
    sent = run(ch.send("33600000001", text, reply_to="wamid.1", buttons=[[Button("Yes", "y"), Button("No", "n")]]))
    first, second = (json.loads(c.content) for c in calls[-2:])
    assert first["type"] == "text" and first["text"]["body"] == text and first["context"]["message_id"] == "wamid.1"
    assert second["type"] == "interactive" and len(second["interactive"]["body"]["text"]) <= 1024
    assert "context" not in second
    assert sent.msg_id == "wamid.text"                              # a reply to the long text continues the session


def test_window_error(cloud):
    _, ch, _ = cloud
    mock(ch, lambda req: httpx.Response(400, json={"error": {"code": 131047, "message": "Re-engagement message"}}))
    with pytest.raises(ChannelError) as e:
        run(ch.send("33600000001", "hi"))
    assert e.value.code == "window" and "24 hours" in str(e.value)


def test_typing_marks_read_once_in_a_while(cloud):
    _, ch, calls = cloud
    mock(ch, lambda req: httpx.Response(200, json={"success": True}))
    ch._last_in["33600000001"] = "wamid.1"
    run(ch.typing("33600000001"))
    run(ch.typing("33600000001"))
    assert len(calls) == 1
    body = json.loads(calls[0].content)
    assert body == {"messaging_product": "whatsapp", "status": "read", "message_id": "wamid.1",
                    "typing_indicator": {"type": "text"}}


def test_media_download(cloud, tmp_path):
    _, ch, _calls = cloud

    def h(req):
        if req.url.path == "/v21.0/media-voice":
            return httpx.Response(200, json={"url": "https://lookaside.test/m/1?x=1", "mime_type": "audio/ogg; codecs=opus",
                                             "id": "media-voice"})
        assert req.url.host == "lookaside.test"
        return httpx.Response(200, content=b"OggS-data")
    mock(ch, h)
    dest = tmp_path / "voice-wamid.HBgL"
    got = run(ch.download(FileIn(ref="media-voice", voice=True), dest))
    assert got.name == "voice-wamid.HBgL.ogg" and got.read_bytes() == b"OggS-data"
    named = run(ch.download(FileIn(ref="media-voice", name="note.ogg"), tmp_path / "note.ogg"))
    assert named.name == "note.ogg"


def test_send_file_uploads_then_sends(cloud, tmp_path):
    _, ch, calls = cloud

    def h(req):
        if req.url.path.endswith("/media"):
            assert b"OggS" in req.content
            return httpx.Response(200, json={"id": "up-1"})
        return _ok(req)
    mock(ch, h)
    f = tmp_path / "note.ogg"
    f.write_bytes(b"OggS")
    run(ch.send_file("33600000001", f, voice=True))
    body = json.loads(calls[-1].content)
    assert body["type"] == "audio" and body["audio"] == {"id": "up-1"}


# ---- QR code mode ------------------------------------------------------------------------------
class FakeStdin:
    def __init__(self, on_cmd):
        self.on_cmd = on_cmd
        self.cmds: list[dict] = []

    def write(self, data: bytes):
        for line in data.decode().splitlines():
            c = json.loads(line)
            self.cmds.append(c)
            self.on_cmd(c)

    async def drain(self):
        pass

    def close(self):
        pass


class FakeProc:
    """The bridge as the adapter sees it: stdout lines it reads, stdin commands it writes."""

    def __init__(self, events: list[dict]):
        self.stdout = asyncio.StreamReader()
        self.stderr = None
        self.returncode = None
        for ev in events:
            self.push(ev)
        self.stdin = FakeStdin(self.answer)

    def push(self, ev: dict):
        self.stdout.feed_data((json.dumps(ev) + "\n").encode())

    def answer(self, c: dict):
        if c["cmd"] == "send":
            self.push({"type": "result", "id": c["id"], "ok": True, "msg_id": f"OUT{c['id']}"})
        elif c["cmd"] == "download":
            Path(c["path"]).write_bytes(b"img")
            self.push({"type": "result", "id": c["id"], "ok": True, "path": c["path"]})

    def end(self):
        self.stdout.feed_eof()
        self.returncode = 0

    async def wait(self):
        return 0

    def kill(self):
        pass


@pytest.fixture
def web(mx):
    store.update("whatsapp", enabled=True, options={"mode": "web"})
    core = FakeCore()
    return core, wa.WhatsAppChannel(core)


def test_web_bridge_events_and_self_chat(web):
    import time as _t
    core, ch = web
    now = int(_t.time())
    me = "33611111111:7@s.whatsapp.net"
    async def go():
        proc = FakeProc([{"type": "qr", "qr": "2@abc,def"}])

        async def spawn():
            return proc
        ch._spawn = spawn
        task = asyncio.ensure_future(ch._bridge_once())
        await asyncio.sleep(0.05)
        assert ch.setup_info()["qr"] == "2@abc,def" and ch.health()["state"] == "waiting_qr"
        assert "ban the number" in ch.setup_info()["warning"]
        proc.push({"type": "ready", "me": me, "lid": "99887766@lid"})
        await asyncio.sleep(0.05)
        st = store.settings("whatsapp")
        assert st["owners"] == ["33611111111"] and st["home"] == "33611111111@s.whatsapp.net"
        assert st["home_name"] == "Message yourself" and st["enabled"]
        assert ch.health()["ok"] and ch.setup_info()["qr"] == ""
        base = {"type": "message", "upsert": "notify", "ts": now, "text": "hi", "media": None, "quoted": "",
                "quoted_text": ""}
        proc.push({**base, "id": "A1", "chat": "33611111111@s.whatsapp.net", "from_me": True})        # self chat
        proc.push({**base, "id": "A2", "chat": "33622222222@s.whatsapp.net", "from_me": False})       # a friend
        proc.push({**base, "id": "A3", "chat": "33622222222@s.whatsapp.net", "from_me": True})        # me to a friend
        proc.push({**base, "id": "A4", "chat": "120363@g.us", "from_me": False})                      # a group
        proc.push({**base, "id": "A5", "chat": "99887766@lid", "from_me": True, "quoted": "OUT9",
                   "quoted_text": "earlier answer",
                   "media": {"kind": "audio", "mime": "audio/ogg; codecs=opus", "voice": True}})        # self chat (lid)
        proc.push({**base, "id": "A6", "chat": "33611111111@s.whatsapp.net", "from_me": True, "own": True})  # ours
        proc.push({**base, "id": "A7", "chat": "33611111111@s.whatsapp.net", "from_me": True, "ts": now - 3600})  # old
        await asyncio.sleep(0.05)
        await core.settle()
        # Harness answers: the id it gets back is never taken for a message of the user
        sent = await ch.send("33611111111@s.whatsapp.net", "answer", reply_to="A1")
        assert sent.msg_id == "OUT1"
        assert proc.stdin.cmds[-1] == {"cmd": "send", "to": "33611111111@s.whatsapp.net", "text": "answer",
                                       "quoted": "A1", "id": 1}
        proc.push({**base, "id": "OUT1", "chat": "33611111111@s.whatsapp.net", "from_me": True})
        await asyncio.sleep(0.05)
        await core.settle()
        proc.push({"type": "closed", "reason": "restart", "code": 515})
        proc.end()
        return await asyncio.wait_for(task, 2)

    reason = run(go())
    assert reason == "restart"
    assert [i.msg_id for i in core.received] == ["A1", "A5"]
    a1, a5 = core.received
    assert a1.chat == a5.chat == "33611111111@s.whatsapp.net" and a1.user == a5.user == "33611111111"
    assert a5.reply_to == "OUT9" and a5.quote == "earlier answer" and a5.files[0].voice and a5.files[0].ref == "A5"


def test_web_other_chats_are_never_read(web):
    _core, ch = web
    store.update("whatsapp", options={"allow_others": "1"})      # an old option: no longer has any effect
    ch._me_user, ch._me_jid = "33611111111", "33611111111@s.whatsapp.net"
    assert ch._from_bridge({"id": "B1", "chat": "33622222222@s.whatsapp.net", "from_me": False, "text": "yo",
                            "push_name": "Bob"}) is None
    assert ch._from_bridge({"id": "B2", "chat": "120363@g.us", "from_me": False, "text": "yo"}) is None


def test_web_send_needs_the_bridge(web):
    _, ch = web
    with pytest.raises(ChannelError) as e:
        run(ch.send("x@s.whatsapp.net", "hi"))
    assert "not connected" in str(e.value)


def test_web_download_and_logged_out(web, tmp_path, monkeypatch):
    _core, ch = web
    async def go():
        proc = FakeProc([{"type": "ready", "me": "33611111111@s.whatsapp.net"}])

        async def spawn():
            return proc
        ch._spawn = spawn
        task = asyncio.ensure_future(ch._bridge_once())
        await asyncio.sleep(0.05)
        got = await ch.download(FileIn(ref="A5", mime="image/jpeg"), tmp_path / "file-A5")
        assert got.name == "file-A5.jpg" and got.read_bytes() == b"img"
        proc.push({"type": "closed", "reason": "logged_out", "code": 401})
        proc.end()
        return await asyncio.wait_for(task, 2)
    assert run(go()) == "logged_out"

    # the loop forgets the credentials and waits for the user (no restart storm)
    monkeypatch.setattr(wa, "installed", lambda: True)

    async def no_install():
        return {"ok": True}
    ch.install = no_install
    auth = wa.web_dir() / "auth"
    auth.mkdir(parents=True, exist_ok=True)
    (auth / "creds.json").write_text("{}")
    async def spawn2():
        proc2 = FakeProc([{"type": "closed", "reason": "logged_out"}])
        proc2.end()
        return proc2
    ch._spawn = spawn2
    run(asyncio.wait_for(ch._web_loop(), 2))
    assert ch.health()["state"] == "logged_out" and not auth.exists()


def test_web_install_needs_node(web, monkeypatch):
    _, ch = web
    monkeypatch.setattr(wa, "_node", lambda: None)
    with pytest.raises(ChannelError) as e:
        run(ch.install())
    assert "Node.js 20" in str(e.value)


def test_a_bridge_install_cut_in_the_middle_is_not_taken_for_done(web, monkeypatch):
    _, ch = web

    async def node():
        return "/usr/bin/node"
    monkeypatch.setattr(wa, "node_check", node)
    baileys = wa.web_dir() / "node_modules" / "@whiskeysockets" / "baileys"
    baileys.mkdir(parents=True)
    (baileys / "package.json").write_text("{}")                     # an older install

    async def cut(*args, **kw):
        raise ChannelError("npm ci: no answer after 900 s", "timeout")
    monkeypatch.setattr(wa, "_run", cut)
    with pytest.raises(ChannelError):
        run(ch.install())
    assert not wa.installed()
