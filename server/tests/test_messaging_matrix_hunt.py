"""Matrix adapter, bug hunt against a mock homeserver (httpx.MockTransport): rate limits longer than the in-request
wait, encrypted rooms after a restart, event size of long answers in CJK, transaction ids, the sync loop end to end
with the messaging core (fake session service), media redirects, invites and odd events. No network."""
from __future__ import annotations

import asyncio
import json

import httpx
import pytest

from maxxing import config
from maxxing.messaging import core as mcore
from maxxing.messaging import store
from maxxing.messaging.base import ChannelError, FileIn
from maxxing.messaging.channels import matrix

HS = "http://hs.test"
ME = "@bot:hs.test"
OWNER = "@ann:hs.test"


def run(coro):
    return asyncio.run(coro)


class Server:
    def __init__(self):
        self.calls: list[tuple[str, str, dict, httpx.Request]] = []
        self.answers: dict[tuple[str, str], object] = {
            ("GET", "/.well-known/matrix/client"): (404, {}),
            ("GET", "/_matrix/client/versions"): {"versions": ["v1.11"]},
            ("GET", "/_matrix/client/v3/account/whoami"): {"user_id": ME, "device_id": "DEV0"},
            ("GET", "/_matrix/client/v3/profile/"): {"displayname": "Harness"},
            ("PUT", "/_matrix/client/v3/rooms/"): self._put,
            ("POST", "/_matrix/client/v3/rooms/"): {},
            ("GET", "/_matrix/client/v3/rooms/"): {"joined": {ME: {}, OWNER: {"display_name": "Ann"}}},
            ("GET", "/_matrix/client/v3/sync"): {"next_batch": "s1", "rooms": {}},
        }
        self.n = 0

    def _put(self, req):
        self.n += 1
        return httpx.Response(200, json={"event_id": f"$sent{self.n}"})

    def handler(self, req: httpx.Request) -> httpx.Response:
        body: dict = {}
        if req.method in ("PUT", "POST") and req.headers.get("content-type", "").startswith("application/json"):
            body = json.loads(req.content or b"{}")
        self.calls.append((req.method, req.url.path, body, req))
        for (m, prefix), ans in sorted(self.answers.items(), key=lambda kv: -len(kv[0][1])):
            if m == req.method and req.url.path.startswith(prefix):
                if callable(ans):
                    ans = ans(req)
                if isinstance(ans, httpx.Response):
                    return ans
                if isinstance(ans, tuple):
                    code, data = ans
                    if isinstance(data, bytes):
                        return httpx.Response(code, content=data)
                    return httpx.Response(code, json=data)
                return httpx.Response(200, json=ans)
        return httpx.Response(404, json={"errcode": "M_UNRECOGNIZED", "error": "no"})

    def sent(self, etype="m.room.message"):
        return [(p, b, r) for m, p, b, r in self.calls if m == "PUT" and f"/send/{etype}/" in p]


class StubCore:
    def __init__(self):
        self.received = []

    async def receive(self, ch, inc):
        self.received.append(inc)

    def spawn(self, coro, name="x"):
        return asyncio.ensure_future(coro)


SLEPT: list[float] = []
_real_sleep = asyncio.sleep


async def _fast_sleep(s, *a, **k):
    SLEPT.append(s)
    await _real_sleep(0)


@pytest.fixture
def hs(mx, monkeypatch):
    s = Server()
    monkeypatch.setattr(matrix, "_transport", httpx.MockTransport(s.handler))
    monkeypatch.setattr(matrix, "_sleep", _fast_sleep)
    SLEPT.clear()
    store.update("matrix", enabled=True, options={"homeserver": HS, "user_id": ME})
    config.set_secrets({store.secret_name("matrix", "token"): "syt_tok"})
    return s


def chan(core=None):
    ch = matrix.MatrixChannel(core or StubCore())
    ch.me, ch.my_name = ME, "Harness"
    return ch


def msg(eid, body, sender=OWNER, **content):
    return {"type": "m.room.message", "event_id": eid, "sender": sender,
            "content": {"msgtype": "m.text", "body": body, **content}}


def sync(join=None, invite=None, nb="s2"):
    return {"next_batch": nb, "rooms": {"join": join or {}, "invite": invite or {}}}


def room(*events, count=2, state=()):
    return {"summary": {"m.joined_member_count": count}, "state": {"events": list(state)},
            "timeline": {"events": list(events)}}


# ---- rate limits: a wait longer than RATE_WAIT_MAX is still respected by the sync loop ---------------------------
def test_sync_loop_waits_the_retry_after_the_server_asked(hs):
    n = {"k": 0}
    ch = chan()

    def limited(req):
        n["k"] += 1
        if n["k"] == 1:
            return httpx.Response(429, json={"errcode": "M_LIMIT_EXCEEDED", "retry_after_ms": 90000})
        ch._stopping = True
        return httpx.Response(200, json={"next_batch": "s9", "rooms": {}})
    hs.answers[("GET", "/_matrix/client/v3/sync")] = limited

    async def go():
        await ch.start()
        await asyncio.wait_for(ch._task, 2)
    run(go())
    assert n["k"] == 2
    assert SLEPT and SLEPT[0] >= 90.0, SLEPT                 # not a retry after 1 s while the server said 90 s


# ---- encrypted rooms ---------------------------------------------------------------------------------------------
def test_an_encrypted_room_stays_ignored_after_a_restart(hs):
    core = StubCore()
    store.change("matrix", lambda d: d.__setitem__("e2ee", ["!e:hs"]))       # the notice went out before a restart
    ch = chan(core)
    cipher = {"type": "m.room.encrypted", "event_id": "$c1", "sender": OWNER, "content": {"algorithm": "x"}}
    run(ch.handle_sync(sync({"!e:hs": room(cipher, msg("$p", "plain text in an encrypted room"))})))
    assert core.received == [] and hs.sent() == []


def test_a_message_in_an_unencrypted_room_after_an_encrypted_one(hs):
    core = StubCore()
    ch = chan(core)
    enc = {"type": "m.room.encryption", "state_key": "", "content": {"algorithm": "m.megolm.v1.aes-sha2"}}
    run(ch.handle_sync(sync({"!e:hs": room(state=[enc]), "!p:hs": room(msg("$1", "hello"))})))
    assert [i.text for i in core.received] == ["hello"]
    assert len(hs.sent()) == 1 and "!e" in hs.sent()[0][0]


# ---- size of one event: Matrix refuses events over 65536 bytes -------------------------------------------------
def test_a_long_cjk_answer_fits_in_matrix_events(hs):
    ch = chan()
    core = mcore.Core()
    text = "\n\n".join("这是一个很长的中文段落，用来测试消息大小。" * 20 for _ in range(60))   # ~25 000 characters
    assert len(text) > 12000

    async def go():
        return await core.say(ch, "!r:hs", text)
    out = run(go())
    assert len(out) >= 2
    for _p, body, req in hs.sent():
        size = len(json.dumps({"type": "m.room.message", "room_id": "!r:hs", "sender": ME, "content": body,
                               "origin_server_ts": 1, "event_id": "$x" * 22, "auth_events": ["$a" * 22] * 3,
                               "prev_events": ["$p" * 22], "hashes": {"sha256": "h" * 43},
                               "signatures": {"hs.test": {"ed25519:a": "s" * 86}}, "depth": 10},
                              ensure_ascii=False, separators=(",", ":")).encode())
        assert size <= 65536, size


# ---- transaction ids ---------------------------------------------------------------------------------------------
def test_transaction_ids_are_unique_and_kept_on_a_rate_limit_retry(hs):
    ch, ch2 = chan(), chan()
    ids = {ch._txn_id() for _ in range(500)} | {ch2._txn_id() for _ in range(500)}
    assert len(ids) == 1000
    seen = []

    def limited(req):
        seen.append(req.url.path)
        if len(seen) == 1:
            return httpx.Response(429, json={"errcode": "M_LIMIT_EXCEEDED", "retry_after_ms": 10})
        return httpx.Response(200, json={"event_id": "$ok"})
    hs.answers[("PUT", "/_matrix/client/v3/rooms/")] = limited
    assert run(ch.send("!r:hs", "x")).msg_id == "$ok"
    assert len(seen) == 2 and seen[0] == seen[1]             # the retry is the same transaction (no duplicate)


# ---- events ------------------------------------------------------------------------------------------------------
def test_odd_events_are_dropped_without_stopping_the_room(hs):
    core = StubCore()
    ch = chan(core)
    events = [
        {"type": "m.room.message", "event_id": "$red", "sender": OWNER, "content": {}},                 # redacted
        msg("$edit", "* fixed", **{"m.relates_to": {"rel_type": "m.replace", "event_id": "$a"},
                                   "m.new_content": {"msgtype": "m.text", "body": "fixed"}}),
        {"type": "m.room.message", "event_id": "$enc", "sender": OWNER,
         "content": {"msgtype": "m.file", "body": "x.pdf", "file": {"url": "mxc://hs.test/e"}}},       # encrypted file
        {"type": "m.room.message", "event_id": "$size", "sender": OWNER,
         "content": {"msgtype": "m.file", "body": "y.pdf", "url": "mxc://hs.test/y", "info": {"size": "big"}}},
        {"type": "m.room.message", "event_id": "$loc", "sender": OWNER,
         "content": {"msgtype": "m.location", "body": "here", "geo_uri": "geo:1,2"}},
        {"type": "m.room.message", "event_id": "$own", "sender": ME, "content": {"msgtype": "m.text", "body": "me"}},
        {"type": "m.reaction", "event_id": "$re", "sender": OWNER, "content": {}},
        msg("$ok", "still here"),
        {"type": "m.room.message", "event_id": "$n", "sender": OWNER, "content": {"msgtype": "m.notice", "body": "n"}},
        {"type": "m.room.message", "event_id": "$em", "sender": OWNER, "content": {"msgtype": "m.emote", "body": "waves"}},
    ]
    run(ch.handle_sync(sync({"!r:hs": room(*events)})))
    assert [i.text for i in core.received] == ["still here", "n", "* waves"]


def test_reply_fallback_and_html_reply_are_stripped(hs):
    ch = chan()
    ev = msg("$r", "> <@ann:hs.test> original\n> line 2\n\nmy answer\n> not a quote", **{
        "m.relates_to": {"m.in_reply_to": {"event_id": "$o"}}, "format": "org.matrix.custom.html",
        "formatted_body": "<mx-reply><blockquote>original</blockquote></mx-reply>my answer"})
    inc = run(ch.incoming("!r:hs", ev))
    assert inc.text == "my answer\n> not a quote" and inc.reply_to == "$o" and inc.quote == "original\nline 2"
    # Matrix 1.13: no fallback in the body any more - a reply whose text starts with "> " is kept whole
    ev = msg("$r2", "> quoted by hand\nmine", **{"m.relates_to": {"m.in_reply_to": {"event_id": "$o"}}})
    assert run(ch.incoming("!r:hs", ev)).text == "> quoted by hand\nmine"


def test_end_to_end_sync_to_core_and_answer(hs, monkeypatch):
    """The sync loop -> core.receive with a fake session service -> the answer as a Matrix reply in the room."""
    from test_messaging_core import FakeService
    svc = FakeService()
    monkeypatch.setattr(mcore, "_service", lambda: svc)
    store.update("matrix", owners=[OWNER], home="!r:hs")
    store.change("matrix", lambda d: d.__setitem__("since", "s1"))
    core = mcore.Core()
    ch = matrix.MatrixChannel(core)
    n = {"k": 0}

    def syncs(req):
        n["k"] += 1
        if n["k"] == 1:
            return httpx.Response(200, json=sync({"!r:hs": room(msg("$m1", "hello"))}, nb="s2"))
        ch._stopping = True
        return httpx.Response(200, json={"next_batch": "s3"})
    hs.answers[("GET", "/_matrix/client/v3/sync")] = syncs

    async def go():
        core.loop = asyncio.get_running_loop()
        core.channels["matrix"] = ch
        await ch.start()
        await asyncio.wait_for(ch._task, 2)
        for _ in range(100):
            if svc.messages:
                break
            await _real_sleep(0.01)
        sid, ref = svc.messages[0][0], svc.messages[0][4]
        await core.on_turn_end({"id": sid, "state": "idle", "last_turn": {"refs": [ref]}}, {"ok": True})
        for p in list(core._pending.values()):
            if p.task:
                p.task.cancel()
    run(go())
    assert svc.messages[0][1] == "hello" and store.load("matrix")["since"] == "s3"
    answer = [b for p, b, _ in hs.sent() if "Hello" in b.get("body", "")][-1]
    assert answer["formatted_body"].startswith("<b>Hello</b>") and answer["body"].startswith("Hello from")
    assert answer["m.relates_to"] == {"m.in_reply_to": {"event_id": "$m1"}}


def test_media_redirect_to_another_host_does_not_carry_the_token(hs, tmp_path):
    hs.answers[("GET", "/_matrix/client/v1/media/download/")] = httpx.Response(
        302, headers={"Location": "http://cdn.test/blob"})
    seen = []
    orig = hs.handler

    def handler(req):
        if req.url.host == "cdn.test":
            seen.append(dict(req.headers))
            return httpx.Response(200, content=b"DATA")
        return orig(req)
    matrix._transport = httpx.MockTransport(handler)
    ch = chan()
    out = run(ch.download(FileIn(ref="mxc://hs.test/abc"), tmp_path / "f.bin"))
    assert out.read_bytes() == b"DATA"
    assert seen and "authorization" not in {k.lower() for k in seen[0]}
    p, req = [(p, r) for m, p, _, r in hs.calls if "/media/download/" in p][0]
    assert req.headers["authorization"] == "Bearer syt_tok" and p == "/_matrix/client/v1/media/download/hs.test/abc"


def test_download_over_the_size_limit_leaves_no_file(hs, tmp_path, monkeypatch):
    monkeypatch.setattr(matrix, "DOWNLOAD_MAX", 10)
    hs.answers[("GET", "/_matrix/client/v1/media/download/")] = (200, b"x" * 100)
    d = tmp_path / "dl"
    with pytest.raises(ChannelError, match="too big"):
        run(chan().download(FileIn(ref="mxc://hs.test/abc"), d / "f.bin"))
    assert list(d.iterdir()) == []
    with pytest.raises(ChannelError):
        run(chan().download(FileIn(ref="mxc://hs.test/../../etc"), d / "g.bin"))


def test_homeserver_validation_and_well_known(hs):
    ch = chan()
    for bad in ("ftp://hs.test", "javascript:alert(1)", " ", "hs.test:port"):
        with pytest.raises(ChannelError):
            run(ch.check({"homeserver": bad, "user_id": ME, "token": "t"}))
    # a well-known pointing an https server to plain http is refused (stays on the given address)
    hs.answers[("GET", "/.well-known/matrix/client")] = {"m.homeserver": {"base_url": "http://evil.test"}}
    assert run(ch._discover("https://hs.test")) == "https://hs.test"
    hs.answers[("GET", "/.well-known/matrix/client")] = {"m.homeserver": "not a dict"}
    assert run(ch._discover("https://hs.test")) == "https://hs.test"
