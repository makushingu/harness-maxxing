"""Bug hunt on the Discord adapter: edge cases of the gateway (zombie, RECONNECT, INVALID_SESSION, fatal closes), the
REST calls (token as pasted, rate limits, deleted threads), components, and end to end with the real messaging core
and a fake sessions service. Never the real Discord: httpx.MockTransport + a local fake gateway (websockets)."""
from __future__ import annotations

import asyncio
import contextlib
import json

import httpx
import pytest
from websockets.asyncio.server import serve

from maxxing.messaging import core as mcore
from maxxing.messaging import store
from maxxing.messaging import sync as msync
from maxxing.messaging.base import Button, ChannelError
from maxxing.messaging.channels import discord as dc

ME = "999"


class FakeCore:
    def __init__(self):
        self.received, self.tasks = [], []

    def spawn(self, coro, name="x"):
        t = asyncio.ensure_future(coro)
        self.tasks.append(t)
        return t

    async def receive(self, ch, inc):
        self.received.append(inc)

    async def button(self, ch, chat, user, data, sent=None, incoming=None):
        return "✓"


class Api:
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
            a = answers.pop(0) if len(answers) > 1 else answers[0]
            if isinstance(a, Exception):
                raise a
            status, data = a[0], a[1]
            return httpx.Response(status, json=data, headers=a[2] if len(a) > 2 else None)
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


def _msg(**kw):
    d = {"id": "m1", "type": 0, "channel_id": "dm1", "content": "hello", "author": {"id": "u1", "username": "feu"},
         "mentions": [], "attachments": [], "flags": 0}
    d.update(kw)
    return d


# ---- REST ------------------------------------------------------------------------------------
def test_token_pasted_with_bot_prefix_works_after_setup(ch, api):
    """BUG (fixed): check() accepted "Bot <token>" but Settings stores the value as typed: every REST call then sent
    "Authorization: Bot Bot <token>" -> 401 -> the gateway stopped on bad_token right after a successful setup."""
    store.set_secret("discord", "token", "Bot tok-secret")
    run(ch.send("c1", "x"))
    assert api.calls[-1][3].headers["authorization"] == "Bot tok-secret"


def test_rate_limit_longer_than_a_minute_is_refused_not_waited(ch, api, monkeypatch):
    waits = []

    async def fake_sleep(s):
        waits.append(s)
    monkeypatch.setattr(dc, "_sleep", fake_sleep)
    api.on("PATCH", "/channels/th1", (429, {"retry_after": 590.0, "global": False}))
    with pytest.raises(ChannelError) as e:
        run(ch.rename_thread("c1", "th1", "x"))
    assert e.value.code == "rate_limited" and waits == [] and len(api.calls) == 1


def test_rate_limit_retries_three_times_then_gives_up(ch, api, monkeypatch):
    waits = []

    async def fake_sleep(s):
        waits.append(s)
    monkeypatch.setattr(dc, "_sleep", fake_sleep)
    api.on("POST", "/channels/c1/messages", (429, {"retry_after": 0.5, "global": True}))
    with pytest.raises(ChannelError) as e:
        run(ch.send("c1", "x"))
    assert e.value.code == "rate_limited" and waits == [0.5, 0.5, 0.5] and len(api.calls) == 4


def test_empty_bucket_waits_before_the_next_call(ch, api, monkeypatch):
    waits = []

    async def fake_sleep(s):
        waits.append(s)
    monkeypatch.setattr(dc, "_sleep", fake_sleep)
    api.on("POST", "/channels/c1/messages", (200, {"id": "a"}, {"x-ratelimit-remaining": "0",
                                                                "x-ratelimit-reset-after": "2.5"}))
    run(ch.send("c1", "x"))
    run(ch.send("c1", "y"))
    run(ch.send("c2", "z"))                     # another channel = another bucket
    assert len(waits) == 1 and 2.0 < waits[0] <= 2.5


def test_components_respect_discord_limits():
    rows = [[Button("L" * 100, "d" * 150) for _ in range(7)] for _ in range(7)]
    out = dc._components(rows)
    assert len(out) == 5 and all(len(r["components"]) == 5 for r in out)
    b = out[0]["components"][0]
    assert len(b["label"]) == 80 and len(b["custom_id"]) == 100
    assert dc._components([[Button("x")]]) == []          # neither data nor url: dropped, no empty action row


def test_long_text_is_cut_to_2000(ch, api):
    run(ch.send("c1", "é" * 5000))
    assert len(api.calls[-1][2]["content"]) == 2000


def test_send_into_a_deleted_thread_falls_back_to_the_channel(ch, api):
    """BUG (fixed): a session thread deleted on Discord kept receiving the answers (404 Unknown Channel): lost."""
    api.on("POST", "/channels/th1/messages", (404, {"message": "Unknown Channel", "code": 10003}))
    s = run(ch.send("c1", "the answer", thread="th1", reply_to="m0"))
    assert (s.chat, s.thread) == ("c1", None) and s.msg_id
    assert api.calls[-1][1] == "/channels/c1/messages" and api.calls[-1][2]["content"] == "the answer"
    assert "message_reference" not in api.calls[-1][2]
    # a missing channel (not a thread) still fails
    api.on("POST", "/channels/c9/messages", (404, {"message": "Unknown Channel", "code": 10003}))
    with pytest.raises(ChannelError):
        run(ch.send("c9", "x"))


def test_send_file_into_a_deleted_thread_falls_back(ch, api, tmp_path):
    f = tmp_path / "a.txt"
    f.write_text("x")
    api.on("POST", "/channels/th1/messages", (404, {"message": "Unknown Channel", "code": 10003}))
    s = run(ch.send_file("c1", f, "cap", thread="th1", reply_to="m0"))
    assert s.thread is None and api.calls[-1][1] == "/channels/c1/messages"
    assert b"message_reference" not in api.calls[-1][3].content and b"cap" in api.calls[-1][3].content


def test_send_file_too_big_is_refused_before_upload(ch, api, tmp_path):
    f = tmp_path / "big.bin"
    with f.open("wb") as out:
        out.truncate(10 * 1024 * 1024 + 1)
    with pytest.raises(ChannelError) as e:
        run(ch.send_file("c1", f))
    assert e.value.code == "too_big" and not api.calls


def test_download_stops_past_the_limit(ch, api, tmp_path, monkeypatch):
    monkeypatch.setattr(dc, "DOWNLOAD_MAX", 10)
    api.on("GET", "/f/big", (200, {"x": "y" * 50}))
    with pytest.raises(ChannelError) as e:
        run(ch.download(dc.FileIn(ref="https://discord.test/api/f/big"), tmp_path / "big"))
    assert e.value.code == "too_big"
    with pytest.raises(ChannelError):
        run(ch.download(dc.FileIn(ref="file:///etc/passwd"), tmp_path / "x"))


# ---- incoming --------------------------------------------------------------------------------
def test_thread_lookup_failure_is_not_cached(ch, api):
    """BUG (fixed): a failed GET /channels/<thread> (network, 5xx) was cached as "plain channel" for good: every later
    message of that session thread came as chat=<thread>, thread=None and was ignored (no mention)."""
    api.on("GET", "/channels/th1", (500, {"message": "oops"}), (200, {"id": "th1", "type": 11, "parent_id": "c1"}))
    inc = run(ch.to_incoming(_msg(guild_id="g1", channel_id="th1")))
    assert (inc.chat, inc.thread) == ("th1", None)
    inc = run(ch.to_incoming(_msg(guild_id="g1", channel_id="th1")))
    assert (inc.chat, inc.thread) == ("c1", "th1")


def test_guild_mention_variants(ch, api):
    api.on("GET", "/channels/c1", (200, {"id": "c1", "type": 0}))
    inc = run(ch.to_incoming(_msg(guild_id="g1", channel_id="c1", content=f"<@!{ME}>   hi <@{ME}>",
                                  mentions=[{"id": ME}])))
    assert inc.mentioned and inc.text == "hi"
    # another user mentioned: not for us
    inc = run(ch.to_incoming(_msg(guild_id="g1", channel_id="c1", content="<@123> hi", mentions=[{"id": "123"}])))
    assert not inc.mentioned
    # a forward (message_reference type 1) is not a reply
    inc = run(ch.to_incoming(_msg(guild_id="g1", channel_id="c1", message_reference={"type": 1, "message_id": "x"})))
    assert inc.reply_to is None


def test_dm_without_guild_is_private_and_never_needs_a_mention(ch):
    inc = run(ch.to_incoming(_msg(channel_id="dm7", content="yo")))
    assert inc.private and inc.mentioned and ch._kinds["dm7"] == 1


# ---- gateway ---------------------------------------------------------------------------------
class Gateway:
    """A local fake gateway: `script(n, ws, first_frame)` drives connection n (0-based)."""

    def __init__(self, script):
        self.script = script
        self.frames: list[list[dict]] = []
        self.paths: list[str] = []

    async def handler(self, ws):
        n = len(self.frames)
        self.frames.append([])
        self.paths.append(ws.request.path)
        await ws.send(json.dumps({"op": 10, "d": {"heartbeat_interval": self.interval}}))
        try:
            await self.script(n, ws, self)
        except Exception:  # noqa: BLE001 - the client went away
            pass

    async def recv(self, ws, n, ack=True):
        """The next non-heartbeat frame (heartbeats are ACKed unless ack=False)."""
        while True:
            m = json.loads(await ws.recv())
            self.frames[n].append(m)
            if m["op"] == 1:
                if ack:
                    await ws.send(json.dumps({"op": 11}))
                continue
            return m

    async def drain(self, ws, n, ack=True):
        """Record what the client still sends until it goes away."""
        with contextlib.suppress(Exception):
            while True:
                await self.recv(ws, n, ack)

    interval = 60000


def _ready(url):
    return json.dumps({"op": 0, "s": 1, "t": "READY", "d": {
        "session_id": "sess", "resume_gateway_url": url + "/resume", "user": {"id": ME}, "application": {"id": "1"}}})


async def _drive(ch, api, gw, until, timeout=10):
    async with serve(gw.handler, "127.0.0.1", 0) as srv:
        port = srv.sockets[0].getsockname()[1]
        gw.url = f"ws://127.0.0.1:{port}"
        api.on("GET", "/gateway/bot", (200, {"url": gw.url}))
        await ch.start()
        try:
            for _ in range(int(timeout / 0.05)):
                if until():
                    break
                await asyncio.sleep(0.05)
        finally:
            await ch.stop()


@pytest.fixture
def fast(monkeypatch):
    monkeypatch.setattr(dc.random, "random", lambda: 0.0)
    monkeypatch.setattr(dc, "BACKOFF_MAX", 0.05)


def test_zombie_connection_without_ack_resumes(ch, api, fast):
    """No HEARTBEAT_ACK: the client closes (not with 1000/1001, which would kill the session) and RESUMEs."""
    gw = Gateway(None)
    gw.interval = 150

    async def script(n, ws, g):
        await g.recv(ws, n, ack=False)
        if n == 0:
            await ws.send(_ready(g.url))
        await g.drain(ws, n, ack=False)
    gw.script = script
    run(_drive(ch, api, gw, lambda: len(gw.frames) >= 2 and any(f["op"] != 1 for f in gw.frames[1])))
    assert [f["op"] for f in gw.frames[0]][:2] in ([2, 1], [1, 2])
    resume = [f for f in gw.frames[1] if f["op"] != 1][0]
    assert resume["op"] == 6 and resume["d"] == {"token": "tok-secret", "session_id": "sess", "seq": 1}
    assert gw.paths[1].startswith("/resume")


def test_reconnect_invalid_session_then_4004_stops(ch, api, fast):
    """op 7 -> RESUME on resume_gateway_url; op 9 (d=false) -> a fresh IDENTIFY; close 4004 -> no more retries."""
    gw = Gateway(None)

    async def script(n, ws, g):
        await g.recv(ws, n)
        if n == 0:
            await ws.send(_ready(g.url))
            await ws.send(json.dumps({"op": 7, "d": None}))
        elif n == 1:
            await ws.send(json.dumps({"op": 9, "d": False}))
        else:
            await ws.close(4004, "Authentication failed.")
            return
        await g.drain(ws, n)
    gw.script = script
    run(_drive(ch, api, gw, lambda: ch._task is not None and ch._task.done(), timeout=15))
    ops = [[f["op"] for f in c if f["op"] != 1][0] for c in gw.frames]
    assert ops == [2, 6, 2]
    assert gw.paths[1].startswith("/resume") and not gw.paths[2].startswith("/resume")
    h = ch.health()
    assert not h["ok"] and "token" in h["error"]


def test_no_hello_reconnects(ch, api, fast):
    gw = Gateway(None)
    calls = []

    async def handler(ws):
        calls.append(1)
        if len(calls) == 1:
            await ws.send(json.dumps({"op": 0, "t": "X", "d": {}}))
            with contextlib.suppress(Exception):
                async for _ in ws:
                    pass
        else:
            await ws.close(4014, "Disallowed intent(s).")
    gw.handler = handler
    run(_drive(ch, api, gw, lambda: ch._task is not None and ch._task.done()))
    assert len(calls) == 2 and "Message Content" in ch.health()["error"]


def test_gateway_identifies_with_the_bare_token(ch, api, fast):
    store.set_secret("discord", "token", "Bot tok-secret")
    gw = Gateway(None)

    async def script(n, ws, g):
        await g.recv(ws, n)
        await ws.close(4004, "x")
    gw.script = script
    run(_drive(ch, api, gw, lambda: ch._task is not None and ch._task.done()))
    assert gw.frames[0][-1]["d"]["token"] == "tok-secret"
    assert api.calls[0][3].headers["authorization"] == "Bot tok-secret"


def test_bad_token_on_gateway_bot_stops(ch, api):
    api.on("GET", "/gateway/bot", (401, {"message": "401: Unauthorized"}))

    async def go():
        await ch.start()
        await asyncio.wait_for(asyncio.shield(ch._task), 5)
        await ch.stop()
    run(go())
    assert sum(1 for c in api.calls if c[1] == "/gateway/bot") == 1 and "token" in ch.health()["error"]


# ---- end to end with the real core -----------------------------------------------------------
class FakeService:
    def __init__(self):
        self.sessions: dict[str, dict] = {}
        self.messages: list[tuple] = []
        self.answer = "**Hello** from Claude"

    def create_session(self, path, source="web", title=None, auto_title=False, **kw):
        sid = f"s{len(self.sessions) + 1}"
        self.sessions[sid] = {"id": sid, "path": path, "title": title or "New", "state": "idle"}
        return self.sessions[sid]

    def get_session(self, sid):
        return self.sessions.get(sid)

    def list_sessions(self, path=None, archived=None):
        return list(reversed(self.sessions.values()))

    def send_message(self, sid, text, attachments=None, source="web", ref=None, **kw):
        self.messages.append((sid, text, attachments, source, ref))
        return {"queued": False}

    def end_offset(self, sid):
        return 0

    def read_events(self, sid, offset=0):
        return [], offset

    def last_assistant_text(self, sid, turn_only=False):
        return self.answer

    def ended_turn_text(self, sid, at=None, died=False):
        return self.answer

    def stop(self, sid):
        pass

    def on_turn_end(self, cb):
        pass


@pytest.fixture
def e2e(api, monkeypatch):
    svc = FakeService()
    monkeypatch.setattr(mcore, "_service", lambda: svc)
    monkeypatch.setattr(msync, "_service", lambda: svc)
    c = mcore.Core()
    d = dc.DiscordChannel(c)
    d._me = ME
    c.channels["discord"] = d
    store.update("discord", enabled=True, owners=["u1"], home="dm1")
    return c, d, svc


async def _settle(c):
    for _ in range(50):
        pending = [t for t in c._tasks if not t.get_name().startswith("msg-watch") and not t.done()]
        if not pending:
            return
        await asyncio.sleep(0.02)


def _posts(api, path=None):
    return [c for c in api.calls if c[0] == "POST" and c[1].endswith("/messages") and (path is None or c[1] == path)]


def test_dm_message_to_session_and_long_answer_split(e2e, api):
    c, d, svc = e2e
    svc.answer = "\n\n".join(f"Paragraph {k} " + "x" * 300 for k in range(20))

    async def go():
        c.loop = asyncio.get_running_loop()
        d.dispatch("MESSAGE_CREATE", _msg(content="do the thing"))
        await _settle(c)
        assert svc.messages and svc.messages[0][1] == "do the thing" and svc.messages[0][3] == "discord"
        await c.on_turn_end(dict(svc.sessions["s1"]), {"ok": True})
        await c.stop()
    run(go())
    parts = _posts(api, "/channels/dm1/messages")
    assert len(parts) >= 4 and all(len(p[2]["content"]) <= 2000 for p in parts)
    assert parts[0][2]["message_reference"]["message_id"] == "m1"
    assert "Paragraph 0" in parts[0][2]["content"] and "Paragraph 19" in parts[-1][2]["content"]
    # a reply to the last part continues the same session
    assert store.bound("discord", "dm1", "m" + str(api.calls.index(parts[-1]) + 1)) == "s1"


def test_guild_threads_mode_session_thread_end_to_end(e2e, api):
    """Places "threads": a public thread per session in a server channel (option channel; the home is a DM, where
    Discord has no threads), hung from the session's intro."""
    c, d, svc = e2e
    store.update("discord", mode="threads", options={"places": "threads", "channel": "c1"})
    api.on("GET", "/channels/c1", (200, {"id": "c1", "type": 0}))
    api.on("POST", "/channels/c1/messages", (200, {"id": "intro"}))
    api.on("POST", "/channels/c1/messages/intro/threads", (201, {"id": "th1", "parent_id": "c1", "type": 11}))

    async def go():
        c.loop = asyncio.get_running_loop()
        # not mentioned in a guild: ignored
        d.dispatch("MESSAGE_CREATE", _msg(guild_id="g1", channel_id="c1", content="chatting"))
        await _settle(c)
        assert not svc.messages
        d.dispatch("MESSAGE_CREATE", _msg(guild_id="g1", channel_id="c1", content=f"<@{ME}> build it",
                                          mentions=[{"id": ME}]))
        await _settle(c)
        assert svc.messages[-1][1] == "build it"
        await c.on_turn_end(dict(svc.sessions["s1"]), {"ok": True})
        # a message in the session thread, without mention, continues it
        d.dispatch("MESSAGE_CREATE", _msg(id="m9", guild_id="g1", channel_id="th1", content="and tests"))
        await _settle(c)
        await c.stop()
    run(go())
    assert [m[1] for m in svc.messages] == ["build it", "and tests"] and {m[0] for m in svc.messages} == {"s1"}
    assert _posts(api, "/channels/th1/messages"), "the answer goes into the thread"
    assert store.thread_of("discord", "s1")["thread"] == "th1"
    # the channel is told where the conversation goes on
    assert any("<#th1>" in p[2]["content"] for p in _posts(api, "/channels/c1/messages"))


def test_stranger_in_guild_is_silent_and_link_code_in_guild_is_refused(e2e, api):
    c, d, svc = e2e
    store.update("discord", owners=[])
    api.on("GET", "/channels/c1", (200, {"id": "c1", "type": 0}))

    async def go():
        c.loop = asyncio.get_running_loop()
        d.dispatch("MESSAGE_CREATE", _msg(guild_id="g1", channel_id="c1", author={"id": "evil"},
                                          content=f"<@{ME}> hi", mentions=[{"id": ME}]))
        await _settle(c)
        assert not _posts(api)
        code = store.new_link("discord")["code"]
        d.dispatch("MESSAGE_CREATE", _msg(guild_id="g1", channel_id="c1", content=f"code {code}"))
        await _settle(c)
        await c.stop()
    run(go())
    assert store.settings("discord")["owners"] == []
    assert len(_posts(api, "/channels/c1/messages")) == 1     # "send it in private"


def test_link_code_posted_in_a_guild_is_burnt(e2e, api):
    c, d, svc = e2e
    store.update("discord", owners=[])
    api.on("GET", "/channels/c1", (200, {"id": "c1", "type": 0}))

    async def go():
        c.loop = asyncio.get_running_loop()
        code = store.new_link("discord")["code"]
        d.dispatch("MESSAGE_CREATE", _msg(guild_id="g1", channel_id="c1", content=f"code {code}"))
        await _settle(c)
        d.dispatch("MESSAGE_CREATE", _msg(channel_id="dm-evil", author={"id": "evil"}, content=code))
        await _settle(c)
        await c.stop()
    run(go())
    assert store.settings("discord")["owners"] != ["evil"]


def test_slash_command_and_button_end_to_end(e2e, api):
    c, d, svc = e2e
    store.change("discord", lambda s: s.update(app_id="4242"))
    svc.create_session("p", title="One")

    async def go():
        c.loop = asyncio.get_running_loop()
        d.dispatch("INTERACTION_CREATE", {"id": "i1", "token": "t1", "type": 2, "channel_id": "dm1",
                                          "user": {"id": "u1"}, "data": {"name": "sessions"}})
        await _settle(c)
        d.dispatch("INTERACTION_CREATE", {"id": "i2", "token": "t2", "type": 3, "channel_id": "dm1",
                                          "user": {"id": "stranger"}, "message": {"id": "mx"},
                                          "data": {"custom_id": "open:s1", "component_type": 2}})
        await _settle(c)
        await c.stop()
    run(go())
    assert api.calls[0][1] == "/interactions/i1/t1/callback"                   # acked first (3 s deadline)
    lst = _posts(api, "/channels/dm1/messages")[0][2]
    assert "One" in lst["content"] and lst["components"][0]["components"][0]["custom_id"] == "open:s1"
    follow = [x for x in api.calls if x[1] == "/webhooks/4242/t2"]
    assert follow and follow[0][2]["content"] == "⛔" and follow[0][2]["flags"] == dc.EPHEMERAL


def test_open_button_in_a_thread_answers_in_the_thread(e2e, api):
    c, d, svc = e2e
    svc.create_session("p", title="One")
    d._threads["th1"] = "c1"

    async def go():
        c.loop = asyncio.get_running_loop()
        d.dispatch("INTERACTION_CREATE", {"id": "i2", "token": "t2", "type": 3, "channel_id": "th1", "guild_id": "g1",
                                          "member": {"user": {"id": "u1"}}, "message": {"id": "mx"},
                                          "data": {"custom_id": "open:s1", "component_type": 2}})
        await _settle(c)
        await c.stop()
    run(go())
    assert _posts(api, "/channels/th1/messages")


def test_sessions_list_shows_five_buttons(e2e, api):
    c, d, svc = e2e
    for k in range(6):
        svc.create_session("p", title=f"S{k}")

    async def go():
        c.loop = asyncio.get_running_loop()
        d.dispatch("MESSAGE_CREATE", _msg(content="/sessions"))
        await _settle(c)
        await c.stop()
    run(go())
    assert len(_posts(api, "/channels/dm1/messages")[0][2]["components"]) == 5


def test_two_quick_messages_make_one_session(e2e, api):
    c, d, svc = e2e

    async def go():
        c.loop = asyncio.get_running_loop()
        d.dispatch("MESSAGE_CREATE", _msg(id="a", content="first"))
        d.dispatch("MESSAGE_CREATE", _msg(id="b", content="second"))
        await _settle(c)
        await c.stop()
    run(go())
    assert len(svc.sessions) == 1


def test_a_slash_command_reaches_the_core_before_the_message_sent_after_it(ch, api):
    slow = asyncio.Event()
    real = ch._callback

    async def callback(iid, itoken, body):           # Discord is slow to take the acknowledgement
        await slow.wait()
        await real(iid, itoken, body)
    ch._callback = callback

    async def go():
        ch.dispatch("INTERACTION_CREATE", {"id": "i1", "token": "t", "type": 2, "channel_id": "dm1",
                                           "user": {"id": "u1", "username": "feu"}, "data": {"name": "new"}})
        ch.dispatch("MESSAGE_CREATE", _msg(id="m2", content="new work"))
        for _ in range(20):
            await asyncio.sleep(0)
        slow.set()
        for _ in range(5):
            pending = [t for t in ch.core.tasks if not t.done()]
            if pending:
                await asyncio.wait(pending, timeout=0.5)
            await asyncio.sleep(0.01)
    run(go())
    assert [i.text for i in ch.core.received] == ["/new", "new work"]
