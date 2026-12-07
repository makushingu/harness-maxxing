"""Slack adapter, bug hunt: reconnect backoff after a working connection, retried events, subtypes, Block Kit limits,
rate limits, file token, and the adapter driven end to end through the real core (fake sessions service)."""
from __future__ import annotations

import asyncio
import json

import httpx
import pytest

from maxxing.messaging import core as mcore
from maxxing.messaging import format as mfmt
from maxxing.messaging import store
from maxxing.messaging.base import Button, ChannelError, FileIn
from maxxing.messaging.channels import slack
from tests.test_messaging_core import FakeService
from tests.test_messaging_slack import StubCore, _ev, _real_sleep, api, chan, run  # noqa: F401 (fixture)


def test_backoff_is_reset_once_a_connection_worked(api, monkeypatch):
    """Four failed opens grow the delay to 16 s; a connection that then says hello and drops abnormally (no close
    frame: ping timeout, network cut) used to wait those 16 s+ (growing to 120 s for every later drop)."""
    from websockets.asyncio.server import serve

    sleeps: list[float] = []
    state = {"opens": 0, "conns": 0}

    async def rec_sleep(s, *a, **k):
        sleeps.append(s)
        await _real_sleep(0)
    monkeypatch.setattr(slack, "_sleep", rec_sleep)
    monkeypatch.setattr(slack.random, "uniform", lambda a, b: 0.0)

    async def go():
        async def handler(ws):
            state["conns"] += 1
            await ws.send(json.dumps({"type": "hello"}))
            await _real_sleep(0.05)
            ws.transport.abort()                                   # abnormal drop (1006)

        async with serve(handler, "127.0.0.1", 0) as server:
            port = server.sockets[0].getsockname()[1]

            def opens(req):
                state["opens"] += 1
                if state["opens"] <= 4:
                    return httpx.Response(200, json={"ok": False, "error": "internal_error"})
                return httpx.Response(200, json={"ok": True, "url": f"ws://127.0.0.1:{port}/"})
            api.answers["apps.connections.open"] = opens
            ch = slack.SlackChannel(StubCore())
            await ch.start()
            for _ in range(500):
                if len(sleeps) >= 6:
                    break
                await _real_sleep(0.01)
            await ch.stop()
        assert sleeps[:4] == [1.0, 2.0, 4.0, 8.0]
        assert state["conns"] >= 1 and sleeps[4] == 1.0, sleeps
    run(go())


def test_fatal_error_after_hello_keeps_the_long_backoff(api, monkeypatch):
    sleeps: list[float] = []

    async def rec_sleep(s, *a, **k):
        sleeps.append(s)
        await _real_sleep(0)
    monkeypatch.setattr(slack, "_sleep", rec_sleep)
    monkeypatch.setattr(slack.random, "uniform", lambda a, b: 0.0)
    from websockets.asyncio.server import serve

    async def go():
        async def handler(ws):
            await ws.send(json.dumps({"type": "hello"}))
            await ws.send(json.dumps({"type": "disconnect", "reason": "link_disabled"}))
            await ws.wait_closed()

        async with serve(handler, "127.0.0.1", 0) as server:
            api.answers["apps.connections.open"] = {"ok": True, "url": f"ws://127.0.0.1:{server.sockets[0].getsockname()[1]}/"}
            ch = slack.SlackChannel(StubCore())
            await ch.start()
            for _ in range(300):
                if sleeps:
                    break
                await _real_sleep(0.01)
            await ch.stop()
        assert sleeps[0] == slack.FATAL_BACKOFF
    run(go())


def test_retried_envelopes_reach_the_core_once(api):
    """Slack re-sends an envelope (retry_attempt) when the ack is late, and sends message + app_mention for a mention."""
    core = StubCore()
    ch = chan(core)
    ev = {"type": "app_mention", "channel": "C1", "user": "U1", "ts": "5.5", "text": "<@UBOT> hi"}

    async def go():
        for attempt in range(3):
            env = _ev(ev)
            env["retry_attempt"] = attempt
            await ch.dispatch(env)
        await ch.dispatch(_ev({**ev, "type": "message", "channel_type": "channel"}))
    run(go())
    assert len(core.received) == 1 and core.received[0].text == "hi" and core.received[0].mentioned


@pytest.mark.parametrize("sub", ["message_changed", "message_deleted", "bot_message", "channel_join", "channel_leave",
                                 "me_message", "message_replied", "channel_topic"])
def test_subtypes_are_ignored(api, sub):
    core = StubCore()
    run(chan(core).dispatch(_ev({"type": "message", "subtype": sub, "channel": "C1", "user": "U1", "ts": "1.1",
                                 "text": "x"})))
    assert not core.received


def test_block_kit_limits():
    row = [Button("x" * 200, "d" * 3000, style="weird"), *[Button(f"b{k}", f"v{k}") for k in range(9)]]
    blocks = slack._blocks("t", [row, [Button("open", url="https://h/x")], []])
    acts = [b for b in blocks if b["type"] == "actions"]
    assert len(acts) == 2 and len(acts[0]["elements"]) == 5            # caps.buttons; Slack: 25 per block
    e = acts[0]["elements"][0]
    assert len(e["text"]["text"]) <= 75 and len(e["value"]) <= 2000 and "style" not in e
    ids = [el["action_id"] for a in acts for el in a["elements"]]
    assert len(ids) == len(set(ids)) and all(len(i) <= 255 for i in ids)
    assert "value" not in acts[1]["elements"][0] and acts[1]["elements"][0]["url"] == "https://h/x"
    sections = slack._sections("a\n" * 4000)
    assert all(0 < len(s["text"]["text"]) <= 3000 for s in sections)


def test_long_retry_after_is_not_slept(api):
    api.answers["chat.postMessage"] = lambda req: httpx.Response(429, headers={"Retry-After": "3600"},
                                                                 json={"ok": False, "error": "ratelimited"})
    with pytest.raises(ChannelError) as e:
        run(chan().send("C1", "hi"))
    assert e.value.code == "rate_limited" and len([m for m, _, _ in api.calls if m == "chat.postMessage"]) == 1


def test_download_redirect_to_another_host_drops_the_token(api, monkeypatch, tmp_path):
    seen: list[httpx.Request] = []

    def handler(req):
        seen.append(req)
        if req.url.host == "files.slack.com":
            return httpx.Response(302, headers={"location": "https://cdn.elsewhere.test/f"})
        return httpx.Response(200, content=b"X", headers={"content-type": "application/octet-stream"})
    monkeypatch.setattr(slack, "_transport", httpx.MockTransport(handler))
    run(chan().download(FileIn(ref="https://files.slack.com/files-pri/T-F/x"), tmp_path / "x"))
    assert seen[0].headers["authorization"] == "Bearer xoxb-test-1"
    assert "authorization" not in seen[1].headers
    for bad in ("https://evil.test/x", "https://files.slack.com.evil.test/x", "http://files.slack.com/x"):
        with pytest.raises(ChannelError):
            run(chan().download(FileIn(ref=bad), tmp_path / "y"))


# ---- end to end: Socket Mode envelope -> adapter -> real core -> chat.postMessage ----------------------------
@pytest.fixture
def e2e(api, monkeypatch):
    svc = FakeService()
    monkeypatch.setattr(mcore, "_service", lambda: svc)
    c = mcore.Core()
    ch = slack.SlackChannel(c)
    ch.bot_user = "UBOT"
    c.channels["slack"] = ch
    return c, ch, svc


def test_link_then_dm_goes_to_a_session_and_the_answer_comes_back(api, e2e):
    c, ch, svc = e2e

    async def go():
        c.loop = asyncio.get_running_loop()
        code = store.new_link("slack")["code"]
        await ch.dispatch(_ev({"type": "message", "channel": "D1", "channel_type": "im", "user": "U1", "ts": "1.0",
                               "text": f"code {code}"}))
        assert store.settings("slack")["owners"] == ["U1"] and store.settings("slack")["home"] == "D1"
        await ch.dispatch(_ev({"type": "message", "channel": "D1", "channel_type": "im", "user": "U1", "ts": "2.0",
                               "text": "fix &lt;div&gt; &amp; go"}))
        assert svc.messages[-1][1] == "fix <div> & go"
        sid = svc.messages[-1][0]
        await c.on_turn_end({"id": sid, "last_turn": {"refs": [svc.messages[-1][4]]}}, {"ok": True})
        for t in list(c._tasks):
            t.cancel()
    run(go())
    posted = [b for m, b, _ in api.calls if m == "chat.postMessage"]
    assert posted[-1]["channel"] == "D1" and posted[-1]["text"] == "*Hello* from Claude"


def test_stranger_in_a_channel_gets_nothing(api, e2e):
    c, ch, svc = e2e
    store.update("slack", owners=["U1"], home="D1", enabled=True)

    async def go():
        c.loop = asyncio.get_running_loop()
        await ch.dispatch(_ev({"type": "app_mention", "channel": "C9", "user": "U666", "ts": "3.0",
                               "text": "<@UBOT> rm -rf"}))
    run(go())
    assert not svc.messages and not [m for m, _, _ in api.calls if m == "chat.postMessage"]


def test_button_tap_of_a_stranger_does_nothing(api, e2e):
    c, ch, svc = e2e
    store.update("slack", owners=["U1"], home="D1", enabled=True)
    payload = {"type": "block_actions", "user": {"id": "U666"}, "channel": {"id": "D1"},
               "message": {"ts": "9.9"}, "actions": [{"action_id": "hm_0_0", "value": "al:1:approve"}]}

    async def go():
        c.loop = asyncio.get_running_loop()
        await ch.dispatch({"type": "interactive", "payload": payload})
    run(go())
    assert not [m for m, _, _ in api.calls if m in ("chat.postMessage", "chat.update")]


# ---- outside slack.py (format.py): reported to the integrator ----------------------------------------------
def test_mrkdwn_escapes_control_characters_in_code_and_links():
    out = mfmt.render("run `a<b && c>d`\n```\n<div>x & y</div>\n```\n[a>b](https://x.test)", "slack", 3500)[0]
    assert "<div>" not in out and "a<b" not in out and "|a>b>" not in out


def test_slack_link_address_cannot_inject_a_mention():
    from maxxing.messaging.format import convert
    for md in ("[docs](https://a.io><!channel)", "[x](https://a><!here)", "[x](https://a><@U012ABCDEF)",
               "[x](https://a|<!everyone>)", "[x](javascript:alert(1))"):
        out = convert(md, "slack")
        assert "<!" not in out and "<@" not in out and "javascript" not in out, out
    assert convert("[docs](https://a.io/?a=1&b=2)", "slack") == "<https://a.io/?a=1&amp;b=2|docs>"
    assert convert("[mail](mailto:a@b.io)", "slack") == "<mailto:a@b.io|mail>"
