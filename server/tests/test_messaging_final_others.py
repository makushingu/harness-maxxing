"""Final bug pass on Discord, Teams, Slack, Signal and Matrix after they moved onto messaging/net.py: rate limits,
network errors as ChannelError, per-chat ordering, caches (tokens, serviceUrl, account, since), redirects.
No real platform: httpx.MockTransport and in-memory fakes."""
from __future__ import annotations

import asyncio
import errno
import json
import time

import httpx
import pytest

from maxxing import config
from maxxing.messaging import net, store
from maxxing.messaging.base import ChannelError, FileIn, Sent
from maxxing.messaging.channels import discord as dc
from maxxing.messaging.channels import matrix, slack, teams
from maxxing.messaging.channels import signal as sig


def run(coro):
    return asyncio.run(coro)


_real_sleep = asyncio.sleep
SLEPT: list[float] = []


async def _fast_sleep(s, *a, **k):
    SLEPT.append(s)
    await _real_sleep(0)


class Core:
    def __init__(self, block: asyncio.Event | None = None):
        self.received, self.tasks, self.channels, self.block = [], [], {}, block

    def spawn(self, coro, name="x"):
        t = asyncio.ensure_future(coro)
        self.tasks.append(t)
        return t

    async def receive(self, ch, inc):
        self.received.append(inc)
        if self.block is not None and inc.text == "slow":
            await self.block.wait()

    async def button(self, ch, chat, user, data, sent=None, incoming=None):
        return "✓"


# ---- Discord ---------------------------------------------------------------------------------------
@pytest.fixture
def dapi(mx, monkeypatch):
    calls: list[httpx.Request] = []
    routes: dict = {}

    def handler(req):
        calls.append(req)
        path = req.url.path.removeprefix("/api")
        got = routes.get((req.method, path))
        if callable(got):
            return got(req)
        if got is not None:
            return got
        if path.endswith("/messages") and req.method == "POST":
            return httpx.Response(200, json={"id": f"m{len(calls)}"})
        return httpx.Response(204)
    monkeypatch.setenv("MAXXING_DISCORD_API", "https://discord.test/api")
    monkeypatch.setattr(dc, "_TRANSPORT", httpx.MockTransport(handler))
    monkeypatch.setattr(dc, "_sleep", _fast_sleep)
    SLEPT.clear()
    store.set_secret("discord", "token", "tok-1")
    return calls, routes


def _dm(text, mid, channel="c1"):
    return {"id": mid, "type": 0, "channel_id": channel, "content": text, "author": {"id": "u1", "username": "ann"}}


def test_discord_button_ack_never_waits_behind_a_slow_message_of_its_channel(dapi):
    calls, _ = dapi

    async def go():
        block = asyncio.Event()
        ch = dc.DiscordChannel(Core(block))
        ch._app = "app"
        ch.dispatch("MESSAGE_CREATE", _dm("slow", "1"))
        ch.dispatch("MESSAGE_CREATE", _dm("next", "2"))
        ch.dispatch("INTERACTION_CREATE", {"id": "i1", "token": "itok", "type": 3, "channel_id": "c1",
                                           "user": {"id": "u1"}, "data": {"custom_id": "x"}, "message": {"id": "m"}})
        for _ in range(50):
            await asyncio.sleep(0)
        acked = [r for r in calls if r.url.path.endswith("/callback")]
        texts = [i.text for i in ch.core.received]
        block.set()
        await asyncio.gather(*ch.core.tasks)
        return acked, texts, [i.text for i in ch.core.received], ch._order._last
    acked, during, after, pending = run(go())
    assert len(acked) == 1                              # acknowledged while the message still runs
    assert during == ["slow"]                           # the second message of the channel waits its turn
    assert after == ["slow", "next"] and pending == {}  # in order, and the order memory is freed


def test_discord_long_429_is_refused_at_once_and_network_errors_are_channel_errors(dapi):
    calls, routes = dapi
    routes[("POST", "/channels/c1/messages")] = httpx.Response(
        429, json={"retry_after": 120, "global": False}, headers={"x-ratelimit-remaining": "0",
                                                                   "x-ratelimit-reset-after": "120"})
    ch = dc.DiscordChannel(Core())
    with pytest.raises(ChannelError) as e:
        run(ch.send("c1", "hi"))
    assert e.value.code == "rate_limited" and len(calls) == 1 and not SLEPT
    # the empty bucket is waited (capped) before the next call of the same route
    routes[("POST", "/channels/c1/messages")] = httpx.Response(200, json={"id": "m9"})
    assert run(ch.send("c1", "again")).msg_id == "m9"
    assert SLEPT and 60 >= SLEPT[0] > 50

    def down(req):
        raise httpx.ConnectError("boom tok-1")
    routes[("PATCH", "/channels/c1/messages/m9")] = down
    routes[("POST", "/channels/c1/typing")] = down
    assert run(ch.edit(Sent("m9", "c1"), "x")) is False
    run(ch.typing("c1"))                                # never raises
    routes[("POST", "/channels/c2/messages")] = down
    with pytest.raises(ChannelError) as e:
        run(ch.send("c2", "x"))
    assert e.value.code == "network" and "tok-1" not in str(e.value)


def test_discord_short_429_is_retried_after_retry_after(dapi):
    calls, routes = dapi
    answers = [httpx.Response(429, json={"retry_after": 1.5}), httpx.Response(200, json={"id": "ok"})]
    routes[("POST", "/channels/c1/messages")] = lambda req: answers.pop(0)
    assert run(dc.DiscordChannel(Core()).send("c1", "hi")).msg_id == "ok"
    assert SLEPT == [1.5] and len(calls) == 2


def test_discord_sends_only_adapter_uses_the_token_saved_last(dapi):
    calls, _ = dapi
    ch = dc.DiscordChannel(Core())                      # core.channel(): not started, sends only
    run(ch.send("c1", "a"))
    store.set_secret("discord", "token", "tok-2")       # the user saved a new token
    run(ch.send("c1", "b"))
    assert [r.headers["authorization"] for r in calls] == ["Bot tok-1", "Bot tok-2"]


def test_discord_gateway_retries_a_network_error_and_stops_on_a_refused_token(dapi, monkeypatch):
    calls, routes = dapi
    answers = [httpx.ConnectError("x"), httpx.Response(401, json={"message": "401: Unauthorized"})]

    def gw(req):
        a = answers.pop(0)
        if isinstance(a, Exception):
            raise a
        return a
    routes[("GET", "/gateway/bot")] = gw
    real_backoff = net.Backoff
    monkeypatch.setattr(net, "Backoff", lambda **k: real_backoff(first=0.01, cap=0.01))
    ch = dc.DiscordChannel(Core())

    async def go():
        await ch.start()
        await asyncio.wait_for(ch._task, 5)
        await ch.stop()
    run(go())
    assert not answers and "refused the bot token" in ch._error


# ---- Teams -----------------------------------------------------------------------------------------
from tests.test_messaging_teams import APP, E, N, SVC, _uint, activity, claims, hook, sign, tm  # noqa: E402,F401


def test_teams_unauthenticated_activity_leaves_no_service_url(tm):
    ch, core, _ = tm
    act = activity(serviceUrl="https://evil.example/", conversation={"id": "a:x", "conversationType": "personal"})
    assert run(hook(ch, core, act, token=sign(claims(), kid="k1", d=3, n=N)))[0] == 401
    assert "a:x" not in ch._conv and "a:x" not in (store.load("teams").get("conv") or {})
    with pytest.raises(ChannelError):
        run(ch.send("a:x", "hi"))


def test_teams_new_service_url_replaces_the_cached_one(tm):
    ch, core, net_ = tm
    run(hook(ch, core, activity()))
    other = "https://smba.trafficmanager.net/amer/"
    run(hook(ch, core, activity(id="2", serviceUrl=other), token=sign(claims(serviceUrl=other))))
    run(ch.send("a:personal1", "hi"))
    assert str(net_.calls[-1].url).startswith(other)
    assert store.load("teams")["conv"]["a:personal1"]["url"] == other


def test_teams_rotated_signing_key_is_fetched(tm, monkeypatch):
    ch, core, _ = tm
    from tests.test_messaging_teams import D2, E2, N2
    teams._keys.update(at=time.time(), tried=time.time() - teams.KEYS_RETRY - 1,
                       keys={"k1": {"kty": "RSA", "kid": "k1", "n": _uint(N), "e": _uint(E)}})
    rotated = {"keys": [{"kty": "RSA", "kid": "k2", "n": _uint(N2), "e": _uint(E2), "endorsements": ["msteams"]}]}
    base = ch.transport.handler

    def h(req):
        if str(req.url) == "https://openid.test/keys":
            return httpx.Response(200, json=rotated)
        return base(req)
    ch.transport = httpx.MockTransport(h)
    assert run(hook(ch, core, activity(), token=sign(claims(), kid="k2", d=D2, n=N2)))[0] == 200


def test_teams_download_redirect_drops_the_token_and_refuses_http(tm, tmp_path):
    ch, core, net_ = tm
    seen: list[httpx.Request] = []

    def h(req):
        seen.append(req)
        if req.url.host == "login.test":
            return net_(req)
        if req.url.path.endswith("/attachments/1/views/original"):
            return httpx.Response(302, headers={"location": "https://cdn.example/f.png"})
        if req.url.path.endswith("/attachments/2/views/original"):
            return httpx.Response(302, headers={"location": "http://cdn.example/f.png"})
        return httpx.Response(200, content=b"IMG")
    ch.transport = httpx.MockTransport(h)
    run(ch.download(FileIn(ref="https://smba.trafficmanager.net/emea/v3/attachments/1/views/original"),
                    tmp_path / "a.png"))
    first, cdn = [r for r in seen if r.url.host != "login.test"]
    assert first.headers["authorization"].startswith("Bearer ") and "authorization" not in cdn.headers
    assert (tmp_path / "a.png").read_bytes() == b"IMG"
    with pytest.raises(ChannelError):
        run(ch.download(FileIn(ref="https://smba.trafficmanager.net/emea/v3/attachments/2/views/original"),
                        tmp_path / "b.png"))
    assert not (tmp_path / "b.png").exists()


def test_teams_send_waits_a_short_429(tm, monkeypatch):
    ch, core, net_ = tm
    run(hook(ch, core, activity()))
    monkeypatch.setattr(net.asyncio, "sleep", _fast_sleep)
    SLEPT.clear()
    answers = [httpx.Response(429, headers={"Retry-After": "2"})]

    def h(req):
        if req.url.host == "smba.trafficmanager.net" and answers:
            return answers.pop(0)
        return net_(req)
    ch.transport = httpx.MockTransport(h)
    ch._client = None
    assert run(ch.send("a:personal1", "hi")).msg_id
    assert SLEPT == [2.0]


# ---- Slack -----------------------------------------------------------------------------------------
@pytest.fixture
def sl(mx, monkeypatch):
    monkeypatch.setenv("MAXXING_SLACK_API", "https://slack.test/api")
    monkeypatch.setattr(slack, "_sleep", _fast_sleep)
    SLEPT.clear()
    config.set_secrets({store.secret_name("slack", "bot_token"): "xoxb-1",
                        store.secret_name("slack", "app_token"): "xapp-1"})
    seen: list[httpx.Request] = []

    def use(handler):
        def h(req):
            seen.append(req)
            return handler(req)
        monkeypatch.setattr(slack, "_transport", httpx.MockTransport(h))
    return seen, use


def test_slack_long_429_is_not_waited_and_network_error_is_a_channel_error(sl):
    seen, use = sl
    use(lambda req: httpx.Response(429, json={"ok": False, "error": "ratelimited"}, headers={"Retry-After": "45"}))
    with pytest.raises(ChannelError) as e:
        run(slack.SlackChannel(Core()).call("chat.postMessage", channel="C1", text="x"))
    assert e.value.code == "rate_limited" and len(seen) == 1 and not SLEPT

    def down(req):
        raise httpx.ReadTimeout("xoxb-1")
    use(down)
    with pytest.raises(ChannelError) as e:
        run(slack.SlackChannel(Core()).call("auth.test"))
    assert e.value.code == "network" and "xoxb" not in str(e.value)


def test_slack_download_token_stays_on_slack(sl, tmp_path):
    seen, use = sl

    def h(req):
        if req.url.host == "files.slack.com":
            return httpx.Response(302, headers={"location": "https://cdn.example/f"})
        return httpx.Response(200, content=b"DATA", headers={"content-type": "image/png"})
    use(h)
    ch = slack.SlackChannel(Core())
    run(ch.download(FileIn(ref="https://files.slack.com/files-pri/T/F/a.png"), tmp_path / "a.png"))
    assert seen[0].headers["authorization"] == "Bearer xoxb-1" and "authorization" not in seen[1].headers
    with pytest.raises(ChannelError):
        run(ch.download(FileIn(ref="https://evil.example/a.png"), tmp_path / "b.png"))
    assert len(seen) == 2


# ---- Signal ----------------------------------------------------------------------------------------
def test_signal_attachment_moved_across_disks_and_only_once(mx, monkeypatch, tmp_path):
    d = sig.data_dir() / "attachments"
    d.mkdir(parents=True, exist_ok=True)
    (d / "abc.jpg").write_bytes(b"JPEG")
    real = sig.os.replace

    def exdev(a, b):
        if str(a).endswith("abc.jpg"):
            raise OSError(errno.EXDEV, "cross-device link")
        return real(a, b)
    monkeypatch.setattr(sig.os, "replace", exdev)
    (tmp_path / "topic").mkdir()
    ch = sig.SignalChannel(Core())
    out = run(ch.download(FileIn(ref="abc.jpg", mime="image/jpeg"), tmp_path / "topic" / "f"))
    assert out.read_bytes() == b"JPEG" and not (d / "abc.jpg").exists()
    with pytest.raises(ChannelError) as e:
        run(ch.download(FileIn(ref="abc.jpg", mime="image/jpeg"), tmp_path / "topic" / "g"))
    assert e.value.code == "missing"


def test_signal_account_cache_follows_link_and_register(mx):
    ch = sig.SignalChannel(Core())
    assert ch._account() == {}                          # read once: no account yet
    run(ch._linked({"number": "+33611111111", "aci": ""}))
    assert ch._acct_id() == "+33611111111"
    assert sig.SignalChannel(Core())._acct_id() == "+33611111111"   # what the next instance reads
    assert store.settings("signal")["owners"] == ["+33611111111"]


# ---- Matrix ----------------------------------------------------------------------------------------
from tests.test_messaging_matrix_hunt import OWNER, chan, hs, msg, room, sync  # noqa: E402,F401


def test_matrix_one_failing_room_handling_never_blocks_its_next_sync(hs, monkeypatch):
    core = Core()
    ch = chan(core)
    real = ch._state
    boom = {"n": 1}

    def state(room_id, ev, summary):
        if boom["n"]:
            boom["n"] -= 1
            raise RuntimeError("bad state")
        return real(room_id, ev, summary)
    monkeypatch.setattr(ch, "_state", state)
    ev = {"type": "m.room.member", "state_key": OWNER, "content": {"membership": "join"}}

    async def go():
        await ch.handle_sync(sync({"!r:hs": room(msg("$1", "first"), state=[ev])}))
        await ch.handle_sync(sync({"!r:hs": room(msg("$2", "second"), state=[ev])}, nb="s3"))
        return ch._order._last
    assert run(go()) == {}
    assert [i.text for i in core.received] == ["second"]


def test_matrix_since_cached_but_still_saved(hs):
    since: list = []

    def h(req):
        since.append(req.url.params.get("since"))
        return httpx.Response(200, json={"next_batch": f"s{len(since)}", "rooms": {}})
    hs.answers[("GET", "/_matrix/client/v3/sync")] = h
    ch = chan()

    async def go():
        for _ in range(3):
            await ch.sync_once()
    run(go())
    assert since == [None, "s1", "s2"] and store.load("matrix")["since"] == "s3"
    assert chan()._since is None                        # a new instance reads the store


def test_matrix_long_rate_limit_on_send_is_not_waited(hs):
    hs.answers[("PUT", "/_matrix/client/v3/rooms/")] = (429, {"errcode": "M_LIMIT_EXCEEDED", "retry_after_ms": 120000})
    with pytest.raises(ChannelError) as e:
        run(chan().send("!r:hs", "hi"))
    assert e.value.code == "M_LIMIT_EXCEEDED" and e.value.retry_after == 120.0
    assert len(hs.sent()) == 1 and not [s for s in SLEPT if s > 1]


def test_matrix_network_error_on_sync_is_retried(hs):
    n = {"k": 0}
    ch = chan()

    def h(req):
        n["k"] += 1
        if n["k"] == 1:
            raise httpx.ConnectError("syt_tok")
        ch._stopping = True
        return httpx.Response(200, json={"next_batch": "s9", "rooms": {}})
    hs.answers[("GET", "/_matrix/client/v3/sync")] = h

    async def go():
        await ch.start()
        await asyncio.wait_for(ch._task, 2)
    run(go())
    assert n["k"] == 2 and ch._error == "" and "syt_tok" not in json.dumps(SLEPT)
