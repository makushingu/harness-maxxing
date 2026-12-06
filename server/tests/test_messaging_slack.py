"""Slack adapter (maxxing/messaging/channels/slack.py) against a mock Web API and a local Socket Mode server: token
checks, manifest, sending (buttons, threads), edits, uploads, downloads, event mapping, dedupe, slash commands,
buttons, the connection loop (ack, reconnect)."""
from __future__ import annotations

import asyncio
import json

import httpx
import pytest
import yaml

from maxxing import config
from maxxing.messaging import store
from maxxing.messaging.base import Button, ChannelError, FileIn, Sent
from maxxing.messaging.channels import slack

API = "http://slack.test/api"


class Api:
    """The mock Web API: answers per method, records every request."""

    def __init__(self):
        self.calls: list[tuple[str, dict, httpx.Request]] = []
        self.answers: dict[str, object] = {
            "auth.test": {"ok": True, "user": "harness", "team": "Acme", "user_id": "UBOT", "bot_id": "BBOT"},
            "apps.connections.open": {"ok": True, "url": "wss://example.invalid/link"},
            "chat.postMessage": {"ok": True, "ts": "111.222", "channel": "C1"},
            "chat.update": {"ok": True},
            "users.info": {"ok": True, "user": {"profile": {"display_name": "Ann"}}},
            "files.getUploadURLExternal": {"ok": True, "upload_url": "http://files.slack.test/upload/x", "file_id": "F1"},
            "files.completeUploadExternal": {"ok": True, "files": [{"id": "F1"}]},
            "reactions.add": {"ok": True},
        }
        self.uploaded = b""
        self.downloads: list[httpx.Request] = []

    def handler(self, req: httpx.Request) -> httpx.Response:
        if req.url.host in ("files.slack.test", "files.slack.com"):
            if req.method == "POST":
                self.uploaded = req.read()
                return httpx.Response(200, text="OK")
            self.downloads.append(req)
            if req.url.path.endswith("login"):
                return httpx.Response(200, text="<html>sign in</html>", headers={"content-type": "text/html"})
            return httpx.Response(200, content=b"PDFDATA", headers={"content-type": "application/pdf"})
        method = req.url.path.rsplit("/", 1)[-1]
        if req.headers.get("content-type", "").startswith("application/json"):
            body = json.loads(req.content or b"{}")
        else:
            body = dict(httpx.QueryParams(req.content.decode()))
        self.calls.append((method, body, req))
        ans = self.answers.get(method, {"ok": False, "error": "unknown_method"})
        if callable(ans):
            return ans(req)
        return httpx.Response(200, json=ans)

    def last(self, method: str) -> dict:
        return [b for m, b, _ in self.calls if m == method][-1]


class StubCore:
    def __init__(self):
        self.received = []
        self.buttons = []
        self.tasks = []

    async def receive(self, ch, inc):
        self.received.append(inc)

    async def button(self, ch, chat, user, data, sent=None, incoming=None):
        self.buttons.append((chat, user, data, sent, incoming))
        return "✓"

    def spawn(self, coro, name="x"):
        t = asyncio.ensure_future(coro)
        self.tasks.append(t)
        return t


@pytest.fixture
def api(mx, monkeypatch):
    a = Api()
    monkeypatch.setenv("MAXXING_SLACK_API", API)
    monkeypatch.setattr(slack, "_transport", httpx.MockTransport(a.handler))
    monkeypatch.setattr(slack, "_sleep", _fast_sleep)
    config.set_secrets({store.secret_name("slack", "bot_token"): "xoxb-test-1",
                        store.secret_name("slack", "app_token"): "xapp-test-1"})
    return a


_real_sleep = asyncio.sleep


async def _fast_sleep(s, *a, **k):
    await _real_sleep(0)


def run(coro):
    return asyncio.run(coro)


def chan(core=None):
    ch = slack.SlackChannel(core or StubCore())
    ch.bot_user = "UBOT"
    return ch


# ---- setup -------------------------------------------------------------------------------------
def test_check_validates_both_tokens(api):
    ch = chan()
    with pytest.raises(ChannelError, match="xoxb-"):
        run(ch.check({"bot_token": "xapp-1", "app_token": "xapp-2"}))
    with pytest.raises(ChannelError, match="xapp-"):
        run(ch.check({"bot_token": "xoxb-1", "app_token": "xoxb-2"}))
    out = run(ch.check({"bot_token": "xoxb-1", "app_token": "xapp-2"}))
    assert out["name"] == "harness (Acme)"
    auths = [(m, r.headers["authorization"]) for m, _, r in api.calls]
    assert auths == [("auth.test", "Bearer xoxb-1"), ("apps.connections.open", "Bearer xapp-2")]
    api.answers["auth.test"] = {"ok": False, "error": "invalid_auth"}
    with pytest.raises(ChannelError, match="OAuth & Permissions") as e:
        run(ch.check({"bot_token": "xoxb-bad", "app_token": "xapp-2"}))
    assert "xoxb-bad" not in str(e.value) and e.value.code == "invalid_auth"
    api.answers["auth.test"] = {"ok": True, "user": "h", "team": "T"}
    api.answers["apps.connections.open"] = {"ok": False, "error": "invalid_auth"}
    with pytest.raises(ChannelError, match="App-Level Tokens"):
        run(ch.check({"bot_token": "xoxb-1", "app_token": "xapp-bad"}))


def test_manifest_has_everything_needed(mx):
    info = chan().setup_info()
    for m in (yaml.safe_load(info["manifest"]), json.loads(info["manifest_json"])):
        assert m["display_information"]["name"] == "Harness Maxxing"
        assert m["settings"]["socket_mode_enabled"] is True and m["settings"]["interactivity"]["is_enabled"] is True
        assert set(m["settings"]["event_subscriptions"]["bot_events"]) == {
            "message.im", "app_mention", "message.channels", "message.groups", "channel_archive", "channel_deleted",
            "group_archive", "group_deleted", "group_left", "member_left_channel"}
        assert {"groups:write", "groups:read", "groups:history", "channels:read"} <= set(m["oauth_config"]["scopes"]["bot"])
        assert {"chat:write", "im:history", "files:read", "files:write", "commands", "reactions:write"} <= set(
            m["oauth_config"]["scopes"]["bot"])
        cmd = m["features"]["slash_commands"][0]
        assert cmd["command"] == "/harness" and "open N" in cmd["usage_hint"]
        home = m["features"]["app_home"]
        assert home["messages_tab_enabled"] is True and home["messages_tab_read_only_enabled"] is False
        assert m["features"]["bot_user"]["display_name"]
    assert info["steps"] and any("xapp-" in s for s in info["steps"])


# ---- sending -----------------------------------------------------------------------------------
def test_send_with_buttons_in_a_thread(api):
    ch = chan()
    sent = run(ch.send("C1", "*Allow?*", thread="100.1", reply_to="99.9",
                       buttons=[[Button("Allow", "al:5:allow", style="primary"), Button("Deny", "al:5:deny", style="danger"),
                                 Button("Open", url="https://hm.example/s/1")]]))
    assert sent == Sent("111.222", "C1", "100.1")
    body = api.last("chat.postMessage")
    assert body["channel"] == "C1" and body["thread_ts"] == "100.1" and body["unfurl_links"] is False
    assert "reply_to" not in body and body["text"] == "*Allow?*"
    sec, act = body["blocks"]
    assert sec["text"] == {"type": "mrkdwn", "text": "*Allow?*"}
    els = act["elements"]
    assert [e.get("value") for e in els] == ["al:5:allow", "al:5:deny", None]
    assert [e.get("style") for e in els] == ["primary", "danger", None]
    assert els[2]["url"] == "https://hm.example/s/1"
    assert len({e["action_id"] for e in els}) == 3


def test_send_plain_has_no_blocks_and_works_without_start(api):
    sent = run(slack.SlackChannel(StubCore()).send("D1", "hello"))
    body = api.last("chat.postMessage")
    assert "blocks" not in body and "thread_ts" not in body and sent.msg_id == "111.222"


def test_rate_limit_waits_and_retries(api):
    n = {"k": 0}

    def limited(req):
        n["k"] += 1
        if n["k"] == 1:
            return httpx.Response(429, headers={"Retry-After": "1"}, json={"ok": False, "error": "ratelimited"})
        return httpx.Response(200, json={"ok": True, "ts": "5.5", "channel": "C1"})
    api.answers["chat.postMessage"] = limited
    assert run(chan().send("C1", "x")).msg_id == "5.5" and n["k"] == 2


def test_edit_removes_buttons(api):
    ch = chan()
    assert run(ch.edit(Sent("1.1", "C1"), "✅ Allowed", None)) is True
    body = api.last("chat.update")
    assert body["ts"] == "1.1" and body["channel"] == "C1"
    assert [b["type"] for b in body["blocks"]] == ["section"]
    api.answers["chat.update"] = {"ok": False, "error": "message_not_found"}
    assert run(ch.edit(Sent("1.1", "C1"), "x")) is False


def test_long_text_is_cut_in_sections(api):
    text = "\n".join(f"line {k} " + "x" * 60 for k in range(80))
    run(chan().send("C1", text, buttons=[[Button("Ok", "x")]]))
    secs = [b for b in api.last("chat.postMessage")["blocks"] if b["type"] == "section"]
    assert len(secs) >= 2 and all(len(s["text"]["text"]) <= slack.SECTION_MAX for s in secs)


def test_send_file_uploads_and_completes(api, tmp_path):
    p = tmp_path / "report.pdf"
    p.write_bytes(b"%PDF-1.4 data")
    sent = run(chan().send_file("C1", p, "the report", thread="100.1"))
    assert sent.msg_id == "F1" and api.uploaded == b"%PDF-1.4 data"
    assert api.last("files.getUploadURLExternal") == {"filename": "report.pdf", "length": str(len(b"%PDF-1.4 data"))}
    done = api.last("files.completeUploadExternal")
    assert json.loads(done["files"]) == [{"id": "F1", "title": "report.pdf"}]
    assert done["channel_id"] == "C1" and done["thread_ts"] == "100.1" and done["initial_comment"] == "the report"


def test_download_sends_the_bot_token_only_to_slack(api, tmp_path):
    ch = chan()
    out = run(ch.download(FileIn(ref="https://files.slack.com/files-pri/T-F/a.pdf"), tmp_path / "a.pdf"))
    assert out.read_bytes() == b"PDFDATA"
    assert api.downloads[-1].headers["authorization"] == "Bearer xoxb-test-1"
    with pytest.raises(ChannelError, match="sign-in"):
        run(ch.download(FileIn(ref="https://files.slack.com/login"), tmp_path / "b.pdf"))
    assert not (tmp_path / "b.pdf").exists() and not (tmp_path / "b.pdf.part").exists()
    n = len(api.downloads)
    with pytest.raises(ChannelError):
        run(ch.download(FileIn(ref="https://evil.example/steal"), tmp_path / "c.pdf"))
    assert len(api.downloads) == n


def test_new_thread_and_react(api):
    ch = chan()
    assert run(ch.new_thread("C1", "Title", Sent("123.4", "C1"))) == "123.4"
    assert run(ch.new_thread("C1", "Title", None)) is None
    run(ch.react("C1", "1.1", "✅"))
    assert api.last("reactions.add") == {"channel": "C1", "timestamp": "1.1", "name": "white_check_mark"}


# ---- incoming ----------------------------------------------------------------------------------
def _ev(event, kind="events_api"):
    return {"envelope_id": "e1", "type": kind, "payload": {"event": event}}


def test_dm_message_maps_to_incoming(api):
    core = StubCore()
    ch = chan(core)
    run(ch.dispatch(_ev({"type": "message", "channel": "D1", "channel_type": "im", "user": "U1", "ts": "1.0",
                         "text": "fix <https://x.io|the site> &amp; deploy"})))
    inc = core.received[0]
    assert (inc.chat, inc.user, inc.msg_id, inc.private, inc.mentioned) == ("D1", "U1", "1.0", True, True)
    assert inc.text == "fix the site (https://x.io) & deploy" and inc.thread is None and inc.user_name == "Ann"


def test_channel_message_mention_thread_and_dedupe(api):
    core = StubCore()
    ch = chan(core)
    msg = {"type": "message", "channel": "C1", "channel_type": "channel", "user": "U1", "ts": "2.0",
           "thread_ts": "1.5", "text": "<@UBOT> go on"}
    run(ch.dispatch(_ev(msg)))
    run(ch.dispatch(_ev({**msg, "type": "app_mention"})))        # the same message twice: answered once
    assert len(core.received) == 1
    inc = core.received[0]
    assert inc.text == "go on" and inc.mentioned and not inc.private
    assert inc.thread == "1.5" and inc.reply_to == "1.5"
    run(ch.dispatch(_ev({"type": "app_mention", "channel": "C1", "user": "U1", "ts": "3.0", "thread_ts": "3.0",
                         "text": "<@UBOT> hi"})))
    inc = core.received[-1]
    assert inc.text == "hi" and inc.mentioned and inc.thread is None     # thread_ts == ts: the parent itself
    run(ch.dispatch(_ev({"type": "message", "channel": "C1", "channel_type": "channel", "user": "U1", "ts": "4.0",
                         "text": "chatting"})))
    assert core.received[-1].mentioned is False


def test_ignored_events(api):
    core = StubCore()
    ch = chan(core)
    for ev in ({"type": "message", "channel": "D1", "user": "U1", "ts": "1", "bot_id": "B9", "text": "x"},
               {"type": "message", "channel": "D1", "user": "UBOT", "ts": "2", "text": "x"},
               {"type": "message", "subtype": "message_changed", "channel": "D1", "ts": "3"},
               {"type": "message", "subtype": "channel_join", "channel": "C1", "user": "U1", "ts": "4"},
               {"type": "reaction_added", "user": "U1"}):
        run(ch.dispatch(_ev(ev)))
    assert core.received == []


def test_files_and_voice_clip(api):
    core = StubCore()
    ch = chan(core)
    run(ch.dispatch(_ev({"type": "message", "subtype": "file_share", "channel": "D1", "channel_type": "im",
                         "user": "U1", "ts": "5.0", "text": "",
                         "files": [{"name": "a.pdf", "mimetype": "application/pdf", "size": 10,
                                    "url_private_download": "https://files.slack.com/a.pdf"},
                                   {"name": "audio_message.m4a", "mimetype": "audio/mp4", "subtype": "slack_audio",
                                    "url_private_download": "https://files.slack.com/v.m4a"},
                                   {"name": "gone", "mode": "tombstone"}]})))
    files = core.received[0].files
    assert [(f.name, f.voice) for f in files] == [("a.pdf", False), ("audio_message.m4a", True)]
    assert files[0].ref == "https://files.slack.com/a.pdf" and files[0].mime == "application/pdf"


def test_slash_commands(api):
    core = StubCore()
    ch = chan(core)
    for text, want in (("sessions", "/sessions"), ("open 2", "/open 2"), ("", "/help"), ("NEW fix it", "/new fix it"),
                       ("what time is it", "what time is it")):
        run(ch.dispatch({"envelope_id": "e", "type": "slash_commands",
                         "payload": {"command": "/harness", "text": text, "user_id": "U1", "user_name": "ann",
                                     "channel_id": "D9"}}))
        inc = core.received[-1]
        assert inc.text == want and inc.chat == "D9" and inc.private and inc.mentioned
    run(ch.dispatch({"type": "slash_commands", "payload": {"text": "status", "user_id": "U1", "channel_id": "C7"}}))
    assert core.received[-1].private is False


def test_block_actions_go_to_core_button(api):
    core = StubCore()
    ch = chan(core)
    run(ch.dispatch({"envelope_id": "e", "type": "interactive", "payload": {
        "type": "block_actions", "user": {"id": "U1"}, "channel": {"id": "C1"},
        "container": {"type": "message", "message_ts": "7.7", "channel_id": "C1"},
        "message": {"ts": "7.7", "thread_ts": "6.6"},
        "actions": [{"action_id": "hm_0_0", "value": "al:5:allow", "type": "button"}]}}))
    chat, user, data, sent, incoming = core.buttons[0]
    assert (chat, user, data, incoming) == ("C1", "U1", "al:5:allow", None)
    assert sent == Sent("7.7", "C1", "6.6")
    run(ch.dispatch({"type": "interactive", "payload": {"type": "block_actions", "user": {"id": "U1"},
                                                        "channel": {"id": "C1"}, "message": {"ts": "8"},
                                                        "actions": [{"action_id": "hm_0_2", "type": "button"}]}}))
    assert len(core.buttons) == 1                                   # a link button: nothing to do


# ---- connection --------------------------------------------------------------------------------
class FakeWs:
    def __init__(self):
        self.sent = []

    async def send(self, data):
        self.sent.append(json.loads(data))


def test_frames_are_acked_first(api):
    core = StubCore()
    ch = chan(core)
    ws = FakeWs()

    async def go():
        assert await ch._frame(ws, json.dumps({"type": "hello"})) == ""
        assert ch.health()["ok"]
        env = _ev({"type": "message", "channel": "D1", "channel_type": "im", "user": "U1", "ts": "1", "text": "hi"})
        env["envelope_id"] = "env-42"
        await ch._frame(ws, json.dumps(env))
        assert ws.sent == [{"envelope_id": "env-42"}]
        await asyncio.gather(*core.tasks)
        assert core.received[0].text == "hi"
        assert await ch._frame(ws, json.dumps({"type": "disconnect", "reason": "refresh_requested"})) == "reconnect"
        with pytest.raises(ChannelError):
            await ch._frame(ws, json.dumps({"type": "disconnect", "reason": "link_disabled"}))
        assert await ch._frame(ws, "not json") == ""
    run(go())


def test_socket_mode_loop_against_a_local_server(api, monkeypatch):
    """start() -> apps.connections.open -> WebSocket; envelopes acked and handled; a disconnect reconnects; stop()."""
    from websockets.asyncio.server import serve

    core = StubCore()
    acks: list[str] = []
    conns = {"n": 0}

    async def go():
        async def handler(ws):
            conns["n"] += 1
            await ws.send(json.dumps({"type": "hello"}))
            if conns["n"] == 1:
                await ws.send(json.dumps({"type": "disconnect", "reason": "refresh_requested"}))
                await ws.wait_closed()
                return
            await ws.send(json.dumps({"envelope_id": f"env-{conns['n']}", "type": "events_api", "payload": {"event": {
                "type": "message", "channel": "D1", "channel_type": "im", "user": "U1", "ts": "9.9", "text": "yo"}}}))
            async for raw in ws:
                acks.append(json.loads(raw)["envelope_id"])

        async with serve(handler, "127.0.0.1", 0) as server:
            port = server.sockets[0].getsockname()[1]
            api.answers["apps.connections.open"] = {"ok": True, "url": f"ws://127.0.0.1:{port}/"}
            ch = slack.SlackChannel(core)
            await ch.start()
            for _ in range(400):
                if core.received and acks:
                    break
                await _real_sleep(0.01)
            assert ch.bot_user == "UBOT" and conns["n"] == 2
            assert acks == ["env-2"] and core.received[0].text == "yo"
            assert ch.health()["ok"]
            await ch.stop()
            assert ch._task is None and not ch.health()["ok"]
    run(go())


def test_bad_token_does_not_crash_the_loop(api):
    api.answers["auth.test"] = {"ok": False, "error": "invalid_auth"}

    async def go():
        ch = slack.SlackChannel(StubCore())
        await ch.start()
        for _ in range(50):
            if ch.health()["error"]:
                break
            await _real_sleep(0.01)
        h = ch.health()
        assert not h["ok"] and "invalid_auth" in h["error"] and "xoxb" not in h["error"]
        assert not ch._task.done()
        await ch.stop()
    run(go())
