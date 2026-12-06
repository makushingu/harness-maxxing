"""The Discord adapter (maxxing/messaging/channels/discord.py) against a mocked REST API (httpx.MockTransport) and a
local fake Gateway (websockets on 127.0.0.1): never the real Discord."""
from __future__ import annotations

import asyncio
import json

import httpx
import pytest
from websockets.asyncio.server import serve

from maxxing.messaging import store
from maxxing.messaging.base import Button, ChannelError, Sent
from maxxing.messaging.channels import discord as dc

ME = "999"


class FakeCore:
    def __init__(self):
        self.received = []
        self.buttons = []
        self.tasks = []
        self.button_result = "✓"

    def spawn(self, coro, name="x"):
        t = asyncio.ensure_future(coro)
        self.tasks.append(t)
        return t

    async def receive(self, ch, inc):
        self.received.append(inc)

    async def button(self, ch, chat, user, data, sent=None, incoming=None):
        self.buttons.append((chat, user, data, sent, incoming))
        return self.button_result


class Api:
    """A fake Discord REST API: records the calls, answers from `routes` ((method, path) -> (status, json))."""

    def __init__(self):
        self.calls: list[tuple[str, str, dict, httpx.Request]] = []
        self.routes: dict[tuple[str, str], list] = {}

    def on(self, method, path, *answers):
        self.routes[(method, path)] = list(answers)

    def __call__(self, req: httpx.Request) -> httpx.Response:
        path = req.url.path.removeprefix("/api")
        body = {}
        if req.headers.get("content-type", "").startswith("application/json"):
            body = json.loads(req.content or b"{}")
        self.calls.append((req.method, path, body, req))
        answers = self.routes.get((req.method, path))
        if answers:
            status, data = answers.pop(0) if len(answers) > 1 else answers[0]
            return httpx.Response(status, json=data)
        if req.method == "POST" and path.endswith("/messages"):
            return httpx.Response(200, json={"id": f"m{len(self.calls)}"})
        if req.method in ("PUT", "DELETE") or path.endswith(("/typing", "/callback")):
            return httpx.Response(204)
        return httpx.Response(200, json={})


@pytest.fixture
def api(mx, monkeypatch):
    a = Api()
    monkeypatch.setenv("MAXXING_DISCORD_API", "https://discord.test/api")
    monkeypatch.setattr(dc, "_TRANSPORT", httpx.MockTransport(a))
    store.set_secret("discord", "token", "tok-secret")
    return a


@pytest.fixture
def ch(api):
    c = dc.DiscordChannel(FakeCore())
    c._me = ME
    return c


def run(coro):
    return asyncio.run(coro)


def test_check_returns_the_bot_and_stores_the_app(api):
    api.on("GET", "/users/@me", (200, {"id": ME, "username": "hm-bot"}))
    api.on("GET", "/oauth2/applications/@me", (200, {"id": "4242", "flags": 1 << 19}))
    ch = dc.DiscordChannel(FakeCore())
    out = run(ch.check({"token": "Bot new-token"}))
    assert out["name"] == "hm-bot" and out["app_id"] == "4242" and "warning" not in out
    assert api.calls[0][3].headers["authorization"] == "Bot new-token"
    info = ch.setup_info()
    assert "client_id=4242" in info["invite_url"] and f"permissions={dc.PERMISSIONS}" in info["invite_url"]
    assert "Message Content" in info["intent"]
    # view channels, send, send in threads, create public threads, manage threads, history, files, reactions, commands,
    # manage channels (the session channels); never Manage Roles nor Administrator
    assert dc.PERMISSIONS == 1024 + 2048 + 2**38 + 2**35 + 2**34 + 65536 + 32768 + 64 + 2**31 + 16
    assert not dc.PERMISSIONS & (1 << 28) and not dc.PERMISSIONS & (1 << 3)


def test_check_warns_without_the_content_intent_and_refuses_a_bad_token(api):
    api.on("GET", "/users/@me", (200, {"id": ME, "username": "b"}))
    api.on("GET", "/oauth2/applications/@me", (200, {"id": "1", "flags": 0}))
    assert "Message Content" in run(dc.DiscordChannel(FakeCore()).check({"token": "t"}))["warning"]
    api.on("GET", "/users/@me", (401, {"message": "401: Unauthorized", "code": 0}))
    with pytest.raises(ChannelError) as e:
        run(dc.DiscordChannel(FakeCore()).check({"token": "SeCrEt.42"}))
    assert e.value.code == "bad_token" and "SeCrEt" not in str(e.value)


def test_send_with_reply_buttons_and_silent(ch, api):
    sent = run(ch.send("c1", "hello", thread="t1", reply_to="m0", silent=True,
                       buttons=[[Button("Allow", "al:5:allow", style="primary"), Button("Deny", "al:5:deny", style="danger"),
                                 Button("Open", url="https://hm.example/s")]]))
    method, path, body, req = api.calls[-1]
    assert (method, path) == ("POST", "/channels/t1/messages")
    assert req.headers["authorization"] == "Bot tok-secret"
    assert body["content"] == "hello" and body["allowed_mentions"] == {"parse": []}
    assert body["message_reference"] == {"message_id": "m0", "fail_if_not_exists": False}
    assert body["flags"] == 1 << 12
    comps = body["components"][0]["components"]
    assert [(b["style"], b.get("custom_id"), b.get("url")) for b in comps] == [
        (1, "al:5:allow", None), (4, "al:5:deny", None), (5, None, "https://hm.example/s")]
    assert sent.chat == "c1" and sent.thread == "t1" and sent.msg_id


def test_plain_send_has_no_extras(ch, api):
    run(ch.send("c1", "x"))
    body = api.calls[-1][2]
    assert api.calls[-1][1] == "/channels/c1/messages"
    assert "flags" not in body and "components" not in body and "message_reference" not in body


def test_rate_limit_is_retried(ch, api, monkeypatch):
    waits = []

    async def fake_sleep(s):
        waits.append(s)
    monkeypatch.setattr(dc, "_sleep", fake_sleep)
    api.on("POST", "/channels/c1/messages", (429, {"retry_after": 0.25, "global": False}), (200, {"id": "ok"}))
    assert run(ch.send("c1", "x")).msg_id == "ok"
    assert waits == [0.25] and len(api.calls) == 2


def test_edit_removes_buttons(ch, api):
    assert run(ch.edit(Sent("m1", "c1", "t1"), "done"))
    method, path, body, _ = api.calls[-1]
    assert (method, path) == ("PATCH", "/channels/t1/messages/m1") and body["components"] == []
    api.on("PATCH", "/channels/c1/messages/m2", (404, {"message": "Unknown Message", "code": 10008}))
    assert run(ch.edit(Sent("m2", "c1"), "x")) is False


def test_send_file_typing_thread_and_react(ch, api, tmp_path):
    f = tmp_path / "r.pdf"
    f.write_bytes(b"%PDF")
    run(ch.send_file("c1", f, "the report"))
    method, path, _, req = api.calls[-1]
    assert (method, path) == ("POST", "/channels/c1/messages")
    raw = req.content
    assert b"payload_json" in raw and b"the report" in raw and b'name="files[0]"; filename="r.pdf"' in raw
    run(ch.typing("c1", "t1"))
    assert api.calls[-1][:2] == ("POST", "/channels/t1/typing")
    store.update("discord", options={"places": "threads"})
    api.on("GET", "/channels/c1", (200, {"id": "c1", "type": 0}))
    api.on("POST", "/channels/c1/messages/m7/threads", (201, {"id": "th9", "parent_id": "c1", "type": 11}))
    assert run(ch.new_thread("c1", "A" * 150, Sent("m7", "c1"))) == "th9"
    assert len(api.calls[-1][2]["name"]) == 100 and api.calls[-1][2]["auto_archive_duration"] == 10080
    api.on("GET", "/channels/dm1", (200, {"id": "dm1", "type": 1}))
    assert run(ch.new_thread("dm1", "x", Sent("m8", "dm1"))) is None
    run(ch.rename_thread("c1", "th9", "New name"))
    assert api.calls[-1][:3] == ("PATCH", "/channels/th9", {"name": "New name"})
    run(ch.react("c1", "m7", "✅"))
    assert api.calls[-1][0] == "PUT" and api.calls[-1][3].url.raw_path.endswith(b"/reactions/%E2%9C%85/@me")


def _msg(**kw):
    d = {"id": "m1", "type": 0, "channel_id": "c1", "content": "hello", "author": {"id": "u1", "username": "feu"},
         "mentions": [], "attachments": [], "flags": 0}
    d.update(kw)
    return d


def test_dm_message(ch):
    inc = run(ch.to_incoming(_msg(channel_id="dm1")))
    assert (inc.chat, inc.user, inc.text, inc.private, inc.mentioned, inc.thread) == ("dm1", "u1", "hello", True, True, None)
    assert run(ch.to_incoming(_msg(author={"id": "b", "bot": True}))) is None
    assert run(ch.to_incoming(_msg(author={"id": ME}))) is None
    assert run(ch.to_incoming(_msg(type=7))) is None


def test_guild_mention_reply_and_quote(ch, api):
    api.on("GET", "/channels/c1", (200, {"id": "c1", "type": 0}))
    inc = run(ch.to_incoming(_msg(guild_id="g1", content=f"<@{ME}> do it", mentions=[{"id": ME}])))
    assert inc.text == "do it" and inc.mentioned and not inc.private and inc.chat == "c1" and inc.thread is None
    inc = run(ch.to_incoming(_msg(guild_id="g1", content="chat with friends")))
    assert not inc.mentioned
    inc = run(ch.to_incoming(_msg(guild_id="g1", type=19, content="and this",
                                  message_reference={"message_id": "m0", "channel_id": "c1"},
                                  referenced_message={"id": "m0", "content": "the answer", "author": {"id": ME}})))
    assert inc.mentioned and inc.reply_to == "m0" and inc.quote == "the answer"
    assert sum(1 for c in api.calls if c[1] == "/channels/c1") == 1          # the channel type is cached


def test_thread_message_maps_to_parent(ch, api):
    ch.dispatch("THREAD_CREATE", {"id": "th1", "parent_id": "c1", "type": 11})
    inc = run(ch.to_incoming(_msg(guild_id="g1", channel_id="th1")))
    assert inc.chat == "c1" and inc.thread == "th1"
    api.on("GET", "/channels/th2", (200, {"id": "th2", "type": 11, "parent_id": "c2"}))
    inc = run(ch.to_incoming(_msg(guild_id="g1", channel_id="th2")))
    assert inc.chat == "c2" and inc.thread == "th2"


def test_voice_and_files(ch):
    inc = run(ch.to_incoming(_msg(channel_id="dm1", content="", flags=1 << 13, attachments=[
        {"id": "a1", "url": "https://cdn.discordapp.com/v.ogg", "filename": "voice-message.ogg",
         "content_type": "audio/ogg", "size": 1234, "waveform": "AAA=", "duration_secs": 2.0}])))
    f = inc.files[0]
    assert f.voice and f.ref == "https://cdn.discordapp.com/v.ogg" and f.name == "voice-message.ogg" and f.size == 1234
    inc = run(ch.to_incoming(_msg(channel_id="dm1", attachments=[
        {"id": "a2", "url": "https://cdn.discordapp.com/a.pdf", "filename": "a.pdf", "content_type": "application/pdf"}])))
    assert not inc.files[0].voice


def test_download_sends_no_token(ch, api, tmp_path):
    api.on("GET", "/f/a.pdf", (200, {"x": 1}))
    dest = run(ch.download(dc.FileIn(ref="https://discord.test/api/f/a.pdf"), tmp_path / "a.pdf"))
    assert dest.read_bytes() and "authorization" not in api.calls[-1][3].headers


def test_message_create_reaches_the_core(ch):
    async def go():
        ch.dispatch("MESSAGE_CREATE", _msg(channel_id="dm1"))
        await asyncio.gather(*ch.core.tasks)
    run(go())
    assert ch.core.received[0].text == "hello"


def test_component_interaction_goes_to_core_button(ch, api):
    ch.core.button_result = "⛔"
    store.change("discord", lambda d: d.update(app_id="4242"))

    async def go():
        ch.dispatch("INTERACTION_CREATE", {
            "id": "i1", "token": "itok", "type": 3, "channel_id": "dm1", "user": {"id": "u1"},
            "message": {"id": "m5"}, "data": {"custom_id": "al:5:allow", "component_type": 2}})
        await asyncio.gather(*ch.core.tasks)
    run(go())
    assert api.calls[0][:3] == ("POST", "/interactions/i1/itok/callback", {"type": 6})
    assert "authorization" not in api.calls[0][3].headers
    chat, user, data, sent, incoming = ch.core.buttons[0]
    assert (chat, user, data, sent.msg_id, incoming) == ("dm1", "u1", "al:5:allow", "m5", None)
    assert api.calls[-1][1] == "/webhooks/4242/itok" and api.calls[-1][2]["flags"] == 64   # the refusal, ephemeral


def test_slash_command_becomes_incoming(ch, api):
    async def go():
        ch.dispatch("INTERACTION_CREATE", {
            "id": "i2", "token": "t2", "type": 2, "guild_id": "g1", "channel_id": "th1", "locale": "fr",
            "channel": {"id": "th1", "type": 11, "parent_id": "c1"},
            "member": {"user": {"id": "u1", "username": "feu"}},
            "data": {"name": "new", "options": [{"name": "text", "type": 3, "value": "fix the bug"}]}})
        await asyncio.gather(*ch.core.tasks)
    run(go())
    cb = api.calls[0]
    assert cb[1] == "/interactions/i2/t2/callback" and cb[2]["type"] == 4 and cb[2]["data"]["flags"] == 64
    inc = ch.core.received[0]
    assert inc.text == "/new fix the bug" and inc.chat == "c1" and inc.thread == "th1" and inc.mentioned
    assert not inc.private and inc.user == "u1"


def test_ready_registers_commands_once(ch, api):
    async def go():
        ch.dispatch("READY", {"session_id": "s", "resume_gateway_url": "wss://r", "user": {"id": ME},
                              "application": {"id": "4242"}})
        await asyncio.gather(*ch.core.tasks)
        await ch._register_commands("4242")
    run(go())
    puts = [c for c in api.calls if c[0] == "PUT"]
    assert len(puts) == 1 and puts[0][1] == "/applications/4242/commands"
    assert {c["name"] for c in puts[0][2]} == {"new", "sessions", "open", "stop", "status", "close", "help"}
    assert ch.health()["ok"]


def test_close_codes():
    ch = dc.DiscordChannel(FakeCore())
    ch._session_id, ch._seq = "s", 4
    with pytest.raises(dc._Fatal, match="Message Content Intent"):
        ch._closed(4014)
    ch._session_id, ch._resume_url, ch._seq = "s", "wss://r", 4
    ch._closed(4000)
    assert ch._session_id == "s"                    # resumable
    ch._closed(4009)
    assert ch._session_id == "" and ch._seq is None


def test_gateway_identify_resume_and_4014(ch, api, monkeypatch):
    """A local fake gateway: identify -> READY -> cut -> RESUME with the session -> 4014 stops the retries."""
    monkeypatch.setattr(dc.random, "random", lambda: 0.0)
    seen: list[dict] = []
    conns = []

    async def recv(ws):
        while True:
            m = json.loads(await ws.recv())
            if m["op"] != 1:
                return m

    async def gateway(ws):
        conns.append(ws)
        await ws.send(json.dumps({"op": 10, "d": {"heartbeat_interval": 60000}}))
        m = await recv(ws)
        seen.append(m)
        if len(conns) == 1:
            await ws.send(json.dumps({"op": 0, "s": 1, "t": "READY", "d": {
                "session_id": "sess", "resume_gateway_url": url, "user": {"id": ME}, "application": {"id": "1"}}}))
            await asyncio.sleep(0.1)
            await ws.close(4000, "cut")
        else:
            await ws.close(4014, "Disallowed intent(s).")

    async def go():
        nonlocal url
        async with serve(gateway, "127.0.0.1", 0) as srv:
            port = srv.sockets[0].getsockname()[1]
            url = f"ws://127.0.0.1:{port}"
            api.on("GET", "/gateway/bot", (200, {"url": url, "shards": 1}))
            await ch.start()
            await asyncio.wait_for(asyncio.shield(ch._task), 10)
            await ch.stop()

    url = ""
    run(go())
    assert seen[0]["op"] == 2 and seen[0]["d"]["intents"] == dc.INTENTS and seen[0]["d"]["token"] == "tok-secret"
    assert seen[1]["op"] == 6 and seen[1]["d"]["session_id"] == "sess" and seen[1]["d"]["seq"] == 1
    h = ch.health()
    assert not h["ok"] and "Message Content Intent" in h["error"] and h["seen"]
