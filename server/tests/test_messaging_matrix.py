"""Matrix adapter (maxxing/messaging/channels/matrix.py) against a mock homeserver: setup (well-known, password
sign-in, whoami), /sync parsing (first sync, invites, encrypted rooms), message mapping, reactions as numbered
choices, sending (HTML + plain body, replies, threads, notices), edits, media upload / download, rate limits."""
from __future__ import annotations

import asyncio
import json

import httpx
import pytest

from maxxing import config
from maxxing.messaging import store
from maxxing.messaging.base import ChannelError, FileIn, Sent
from maxxing.messaging.channels import matrix

HS = "http://hs.test"
ME = "@bot:hs.test"
OWNER = "@ann:hs.test"


class Server:
    """The mock homeserver: answers per (method, path prefix), records every request."""

    def __init__(self):
        self.calls: list[tuple[str, str, dict, httpx.Request]] = []
        self.answers: dict[tuple[str, str], object] = {
            ("GET", "/.well-known/matrix/client"): (404, {}),
            ("GET", "/_matrix/client/versions"): {"versions": ["v1.11"]},
            ("GET", "/_matrix/client/v3/account/whoami"): {"user_id": ME, "device_id": "DEV0"},
            ("POST", "/_matrix/client/v3/login"): {"user_id": ME, "access_token": "syt_new", "device_id": "DEV1"},
            ("GET", "/_matrix/client/v3/profile/"): {"displayname": "Harness"},
            ("PUT", "/_matrix/client/v3/rooms/"): {"event_id": "$sent1"},
            ("POST", "/_matrix/client/v3/rooms/"): {},
            ("GET", "/_matrix/client/v3/rooms/"): {"joined": {ME: {}, OWNER: {"display_name": "Ann"}}},
            ("POST", "/_matrix/media/v3/upload"): {"content_uri": "mxc://hs.test/up1"},
            ("GET", "/_matrix/client/v1/media/download/"): (200, b"PDFDATA"),
            ("GET", "/_matrix/client/v3/sync"): {"next_batch": "s1", "rooms": {}},
        }

    def handler(self, req: httpx.Request) -> httpx.Response:
        path = req.url.path
        body: dict = {}
        if req.method in ("PUT", "POST") and req.headers.get("content-type", "").startswith("application/json"):
            body = json.loads(req.content or b"{}")
        self.calls.append((req.method, path, body, req))
        for (m, prefix), ans in sorted(self.answers.items(), key=lambda kv: -len(kv[0][1])):
            if m == req.method and path.startswith(prefix):
                if callable(ans):
                    ans = ans(req)
                if isinstance(ans, httpx.Response):
                    return ans
                if isinstance(ans, tuple):
                    code, data = ans
                    if isinstance(data, bytes):
                        return httpx.Response(code, content=data, headers={"content-type": "application/pdf"})
                    return httpx.Response(code, json=data)
                return httpx.Response(200, json=ans)
        return httpx.Response(404, json={"errcode": "M_UNRECOGNIZED", "error": "no"})

    def sent(self, etype: str = "m.room.message") -> list[dict]:
        return [b for m, p, b, _ in self.calls if m == "PUT" and f"/send/{etype}/" in p]

    def paths(self, method: str) -> list[str]:
        return [p for m, p, _, _ in self.calls if m == method]


class StubCore:
    def __init__(self):
        self.received = []

    async def receive(self, ch, inc):
        self.received.append(inc)

    def spawn(self, coro, name="x"):
        return asyncio.ensure_future(coro)


_real_sleep = asyncio.sleep
SLEPT: list[float] = []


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
    config.set_secrets({store.secret_name("matrix", "token"): "syt_old"})
    return s


def run(coro):
    return asyncio.run(coro)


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


# ---- setup -------------------------------------------------------------------------------------
def test_check_password_login_stores_token(hs):
    config.set_secrets({store.secret_name("matrix", "token"): None})
    values = {"homeserver": "hs.test", "user_id": ME, "token": "", "password": "pw"}
    hs.answers[("GET", "/.well-known/matrix/client")] = {"m.homeserver": {"base_url": "http://hs.test"}}
    ch = chan()
    with pytest.raises(ChannelError, match="https://"):
        run(ch.check({**values, "homeserver": ""}))
    out = run(ch.check(values))                    # bare domain: https://hs.test -> its well-known
    assert out["user_id"] == ME and out["device_id"] == "DEV1" and "Harness" in out["name"]
    login = [b for m, p, b, _ in hs.calls if p.endswith("/login")][0]
    assert login["identifier"] == {"type": "m.id.user", "user": ME} and login["password"] == "pw"
    assert login["initial_device_display_name"] == "Harness Maxxing"
    assert values["token"] == "syt_new" and values["password"] == ""
    assert store.secret("matrix", "token") == "syt_new" and not store.secret("matrix", "password")
    who = [r for m, p, _, r in hs.calls if p.endswith("/whoami")][0]
    assert who.headers["authorization"] == "Bearer syt_new"
    st = store.load("matrix")
    assert st["device_id"] == "DEV1" and st["account"] == ME


def test_check_token_whoami_and_wrong_account(hs):
    ch = chan()
    out = run(ch.check({"homeserver": HS, "user_id": ME, "token": "syt_x", "password": ""}))
    assert out["user_id"] == ME and not [p for p in hs.paths("POST") if p.endswith("/login")]
    with pytest.raises(ChannelError, match="belongs to"):
        run(ch.check({"homeserver": HS, "user_id": "@other:hs.test", "token": "syt_x", "password": ""}))
    hs.answers[("GET", "/_matrix/client/v3/account/whoami")] = (401, {"errcode": "M_UNKNOWN_TOKEN", "error": "x"})
    with pytest.raises(ChannelError, match="refused the access token") as e:
        run(ch.check({"homeserver": HS, "user_id": ME, "token": "syt_bad", "password": ""}))
    assert "syt_bad" not in str(e.value)
    with pytest.raises(ChannelError, match="@name:server"):
        run(ch.check({"homeserver": HS, "user_id": "bot", "token": "syt_x"}))


# ---- sync --------------------------------------------------------------------------------------
def test_first_sync_skips_history_then_messages_come(hs):
    core = StubCore()
    ch = chan(core)
    hs.answers[("GET", "/_matrix/client/v3/sync")] = sync({"!r:hs": room(msg("$old", "old"))}, nb="s1")
    got = run(ch.sync_once())
    assert got["first"] and store.load("matrix")["since"] == "s1"
    req = [r for m, p, _, r in hs.calls if p.endswith("/sync")][0]
    assert req.url.params["timeout"] == "0" and "since" not in req.url.params
    flt = json.loads(req.url.params["filter"])
    assert "m.reaction" in flt["room"]["timeline"]["types"] and flt["room"]["state"]["lazy_load_members"]
    run(ch.handle_sync(got["data"], first=got["first"]))
    assert core.received == []
    hs.answers[("GET", "/_matrix/client/v3/sync")] = sync({"!r:hs": room(msg("$new", "hello"))}, nb="s2")
    got = run(ch.sync_once())
    req = [r for m, p, _, r in hs.calls if p.endswith("/sync")][-1]
    assert req.url.params["since"] == "s1" and req.url.params["timeout"] == "30000" and not got["first"]
    run(ch.handle_sync(got["data"]))
    assert [i.text for i in core.received] == ["hello"] and store.load("matrix")["since"] == "s2"
    run(ch.handle_sync(got["data"]))                # the same events again: dropped
    assert len(core.received) == 1


def _invite(sender, direct):
    return {"invite_state": {"events": [{"type": "m.room.member", "state_key": ME, "sender": sender,
                                         "content": {"membership": "invite", "is_direct": direct}}]}}


def test_invites_dm_before_linking_owner_only_after(hs):
    ch = chan()
    run(ch.handle_sync(sync(invite={"!dm:hs": _invite("@x:hs.test", True), "!grp:hs": _invite("@x:hs.test", False)})))
    posts = hs.paths("POST")
    assert any(p.endswith("!dm:hs/join") for p in posts)
    assert any(p.endswith("/leave") and "grp" in p for p in posts)
    store.update("matrix", owners=[OWNER])
    hs.calls.clear()
    run(ch.handle_sync(sync(invite={"!a:hs": _invite("@x:hs.test", True), "!b:hs": _invite(OWNER, False)})))
    posts = hs.paths("POST")
    assert any("a" in p.split("/rooms/")[1] and p.endswith("/leave") for p in posts)
    assert any("b" in p.split("/rooms/")[1] and p.endswith("/join") for p in posts)


def test_encrypted_room_notice_once_and_ignored(hs):
    core = StubCore()
    ch = chan(core)
    enc = {"type": "m.room.encryption", "state_key": "", "content": {"algorithm": "m.megolm.v1.aes-sha2"}}
    cipher = {"type": "m.room.encrypted", "event_id": "$c1", "sender": OWNER, "content": {}}
    run(ch.handle_sync(sync({"!e:hs": room(cipher, msg("$p", "plain"), state=[enc])})))
    run(ch.handle_sync(sync({"!e:hs": room({**cipher, "event_id": "$c2"})})))
    notices = hs.sent()
    assert len(notices) == 1 and notices[0]["msgtype"] == "m.notice" and "encryption" in notices[0]["body"]
    assert core.received == []
    ch2 = chan(core)                                 # restart: still only once (kept in state)
    run(ch2.handle_sync(sync({"!e:hs": room({**cipher, "event_id": "$c3"}, state=[enc])})))
    assert len(hs.sent()) == 1



def test_state_event_with_a_non_object_content_never_loses_the_timeline(hs):
    """A m.room.member state event whose content is not an object: the messages of the same /sync still arrive."""
    core = StubCore()
    ch = chan(core)
    bad = {"type": "m.room.member", "state_key": "@x:hs.test", "content": "oops"}
    run(ch.handle_sync(sync({"!p:hs": room(msg("$1", "hello"), state=[bad])})))
    assert [i.text for i in core.received] == ["hello"]

# ---- mapping -----------------------------------------------------------------------------------
def test_message_mapping(hs):
    ch = chan()
    reply = msg("$r", "> <@bot:hs.test> the answer\n> more\n\nthanks", **{
        "m.relates_to": {"m.in_reply_to": {"event_id": "$a"}},
        "formatted_body": "<mx-reply><blockquote>x</blockquote></mx-reply>thanks", "format": "org.matrix.custom.html"})
    inc = run(ch.incoming("!r:hs", reply))
    assert inc.text == "thanks" and inc.reply_to == "$a" and inc.quote.startswith("the answer")
    assert inc.private and inc.mentioned and inc.user == OWNER and inc.chat == "!r:hs" and inc.msg_id == "$r"
    assert inc.user_name == "Ann"                     # from joined_members
    th = msg("$t", "in thread", **{"m.relates_to": {"rel_type": "m.thread", "event_id": "$root", "is_falling_back": True,
                                                    "m.in_reply_to": {"event_id": "$last"}}})
    inc = run(ch.incoming("!r:hs", th))
    assert inc.thread == "$root" and inc.reply_to == "$root" and inc.text == "in thread"
    assert run(ch.incoming("!r:hs", msg("$e", "* x", **{"m.relates_to": {"rel_type": "m.replace",
                                                                          "event_id": "$t"}}))) is None
    # a group: mentioned only when named
    ch._rooms["!g:hs"] = {"count": 5, "enc": False, "names": {}}
    assert not run(ch.incoming("!g:hs", msg("$g1", "hello all"))).mentioned
    inc = run(ch.incoming("!g:hs", msg("$g2", "Harness: do it")))
    assert inc.mentioned and not inc.private and inc.text == "do it"
    assert run(ch.incoming("!g:hs", msg("$g3", "yo", **{"m.mentions": {"user_ids": [ME]}}))).mentioned
    # voice and files
    voice = {"type": "m.room.message", "event_id": "$v", "sender": OWNER, "content": {
        "msgtype": "m.audio", "body": "Voice message.ogg", "url": "mxc://hs.test/abc",
        "info": {"mimetype": "audio/ogg", "size": 1234}, "org.matrix.msc3245.voice": {}}}
    inc = run(ch.incoming("!r:hs", voice))
    f = inc.files[0]
    assert f.voice and f.ref == "mxc://hs.test/abc" and f.mime == "audio/ogg" and f.size == 1234 and inc.text == ""
    pic = {"type": "m.room.message", "event_id": "$i", "sender": OWNER, "content": {
        "msgtype": "m.image", "body": "look at this", "filename": "a.png", "url": "mxc://hs.test/img"}}
    inc = run(ch.incoming("!r:hs", pic))
    assert inc.files[0].name == "a.png" and not inc.files[0].voice and inc.text == "look at this"


def test_own_events_ignored(hs):
    core = StubCore()
    ch = chan(core)
    run(ch.handle_sync(sync({"!r:hs": room(msg("$m", "me", sender=ME))})))
    assert core.received == []


def test_reaction_answers_choice(hs):
    core = StubCore()
    ch = chan(core)
    sent = run(ch.send("!r:hs", "Pick: 1 = Yes · 2 = No"))
    assert sent.msg_id == "$sent1"
    react = lambda eid, key, target: {"type": "m.reaction", "event_id": eid, "sender": OWNER,
                                      "content": {"m.relates_to": {"rel_type": "m.annotation", "event_id": target,
                                                                   "key": key}}}
    run(ch.handle_sync(sync({"!r:hs": room(react("$x1", "2️⃣", "$sent1"), react("$x2", "👍", "$sent1"),
                                           react("$x3", "🎉", "$sent1"))})))
    assert [(i.text, i.mentioned, i.user) for i in core.received] == [("2", True, OWNER), ("1", True, OWNER)]
    # an unknown target: asked to the server, not ours -> nothing
    hs.answers[("GET", "/_matrix/client/v3/rooms/")] = {"sender": OWNER, "joined": {}}
    run(ch.handle_sync(sync({"!r:hs": room(react("$x4", "👎", "$other"))})))
    assert len(core.received) == 2
    assert matrix._choice_of("👍🏽") == "1" and matrix._choice_of("🔟") == "10" and matrix._choice_of("0️⃣") == ""


# ---- sending -----------------------------------------------------------------------------------
def test_send_html_reply_thread_notice(hs):
    ch = chan()
    s = run(ch.send("!r:hs", 'Hi <b>there</b> &amp; <a href="https://x.y">site</a>\nline2', reply_to="$q"))
    assert s == Sent("$sent1", "!r:hs", None)
    put = [r for m, _, _, r in hs.calls if m == "PUT"][-1]
    assert b"/rooms/%21r%3Ahs/send/m.room.message/" in put.url.raw_path
    c = hs.sent()[-1]
    assert c["msgtype"] == "m.text" and c["format"] == "org.matrix.custom.html"
    assert c["body"] == "Hi there & site (https://x.y)\nline2"
    assert c["formatted_body"] == 'Hi <b>there</b> &amp; <a href="https://x.y">site</a><br/>line2'
    assert c["m.relates_to"] == {"m.in_reply_to": {"event_id": "$q"}}
    run(ch.send("!r:hs", "<pre>a\nb</pre>", thread="$root", silent=True))
    c = hs.sent()[-1]
    assert c["msgtype"] == "m.notice" and c["formatted_body"] == "<pre>a\nb</pre>" and c["m.mentions"] == {}
    assert c["m.relates_to"] == {"rel_type": "m.thread", "event_id": "$root", "is_falling_back": True,
                                 "m.in_reply_to": {"event_id": "$root"}}
    hs.answers[("PUT", "/_matrix/client/v3/rooms/")] = {"event_id": "$sent2"}
    run(ch.send("!r:hs", "next", thread="$root"))
    assert hs.sent()[-1]["m.relates_to"]["m.in_reply_to"] == {"event_id": "$sent1"}   # the latest in the thread
    assert run(ch.new_thread("!r:hs", "t", Sent("$first", "!r:hs"))) == "$first"
    fresh = matrix.MatrixChannel(StubCore())          # a fresh instance, never started, can send
    assert run(fresh.send("!r:hs", "x")).msg_id == "$sent2"


def test_edit_react_typing(hs):
    ch = chan()
    run(ch.send("!r:hs", "working", silent=True))
    assert run(ch.edit(Sent("$sent1", "!r:hs"), "<b>done</b>"))
    c = hs.sent()[-1]
    assert c["m.relates_to"] == {"rel_type": "m.replace", "event_id": "$sent1"}
    assert c["m.new_content"] == {"msgtype": "m.notice", "body": "done", "format": "org.matrix.custom.html",
                                  "formatted_body": "<b>done</b>"}
    assert c["body"] == "* done"
    run(ch.react("!r:hs", "$m", "👀"))
    assert hs.sent("m.reaction")[-1] == {"m.relates_to": {"rel_type": "m.annotation", "event_id": "$m", "key": "👀"}}
    run(ch.typing("!r:hs"))
    m, _, b, r = hs.calls[-1]
    assert m == "PUT" and r.url.raw_path.endswith(b"/typing/%40bot%3Ahs.test") and b == {"typing": True, "timeout": 5000}
    hs.answers[("PUT", "/_matrix/client/v3/rooms/")] = (403, {"errcode": "M_FORBIDDEN", "error": "no"})
    assert run(ch.edit(Sent("$sent1", "!r:hs"), "x")) is False


def test_upload_and_download(hs, tmp_path):
    ch = chan()
    f = tmp_path / "note.ogg"
    f.write_bytes(b"OGGDATA")
    run(ch.send_file("!r:hs", f, voice=True, reply_to="$q"))
    up = [r for m, p, _, r in hs.calls if p == "/_matrix/media/v3/upload"][0]
    assert up.content == b"OGGDATA" and up.url.params["filename"] == "note.ogg"
    assert up.headers["content-type"] == "audio/ogg" and up.headers["authorization"] == "Bearer syt_old"
    c = hs.sent()[-1]
    assert c["msgtype"] == "m.audio" and c["url"] == "mxc://hs.test/up1" and "org.matrix.msc3245.voice" in c
    assert c["info"] == {"mimetype": "audio/ogg", "size": 7} and c["m.relates_to"]["m.in_reply_to"]["event_id"] == "$q"
    pdf = tmp_path / "a.pdf"
    pdf.write_bytes(b"%PDF")
    run(ch.send_file("!r:hs", pdf, caption="the report"))
    c = hs.sent()[-1]
    assert c["msgtype"] == "m.file" and c["body"] == "the report" and c["filename"] == "a.pdf"
    dest = tmp_path / "in" / "x.pdf"
    out = run(ch.download(FileIn(ref="mxc://hs.test/abc"), dest))
    assert out.read_bytes() == b"PDFDATA"
    req = [r for m, p, _, r in hs.calls if "/media/download/" in p][-1]
    assert req.url.path == "/_matrix/client/v1/media/download/hs.test/abc"
    assert req.headers["authorization"] == "Bearer syt_old"
    # an old server without authenticated media
    hs.answers[("GET", "/_matrix/client/v1/media/download/")] = (404, {"errcode": "M_UNRECOGNIZED"})
    hs.answers[("GET", "/_matrix/media/v3/download/")] = (200, b"OLD")
    assert run(ch.download(FileIn(ref="mxc://hs.test/abc"), tmp_path / "y.pdf")).read_bytes() == b"OLD"
    with pytest.raises(ChannelError):
        run(ch.download(FileIn(ref="https://evil.test/x"), tmp_path / "z"))


def test_rate_limit_retry(hs):
    ch = chan()
    n = {"k": 0}

    def limited(req):
        n["k"] += 1
        if n["k"] < 3:
            return httpx.Response(429, json={"errcode": "M_LIMIT_EXCEEDED", "retry_after_ms": 1500})
        return httpx.Response(200, json={"event_id": "$ok"})
    hs.answers[("PUT", "/_matrix/client/v3/rooms/")] = limited
    assert run(ch.send("!r:hs", "x")).msg_id == "$ok"
    assert SLEPT == [1.5, 1.5]
    n["k"] = -10
    with pytest.raises(ChannelError) as e:
        run(ch.send("!r:hs", "x"))
    assert e.value.code == "M_LIMIT_EXCEEDED"


def test_run_stops_on_unknown_token(hs):
    hs.answers[("GET", "/_matrix/client/v3/sync")] = (401, {"errcode": "M_UNKNOWN_TOKEN", "error": "gone"})
    ch = chan()

    async def go():
        await ch.start()
        await asyncio.wait_for(ch._task, 2)
    run(go())
    h = ch.health()
    assert not h["ok"] and "access token" in h["error"]
    assert [p for p in hs.paths("GET") if p.endswith("/sync")] == ["/_matrix/client/v3/sync"]   # no retry


def test_damaged_state_file_never_stops_receiving(hs):
    """matrix.json unreadable (kept as it is): the homeserver and `since` stay in memory, the owner's message reaches
    the core, and the health names the file."""
    p = store._path("matrix")
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("{not json")
    core = StubCore()
    ch = chan(core)
    ch._since = "s1"                                 # past the first sync: real messages come
    hs.answers[("GET", "/_matrix/client/v3/sync")] = sync({"!r:hs": room(msg("$m1", "hello"))}, nb="s9")
    got = run(ch.sync_once())
    run(ch.handle_sync(got["data"], first=got["first"]))
    assert [i.text for i in core.received] == ["hello"]
    assert "messaging/matrix.json cannot be read" in ch.health()["error"]
    run(ch.sync_once())
    req = [r for m, p_, _, r in hs.calls if p_.endswith("/sync")][-1]
    assert req.url.params["since"] == "s9"
    assert p.read_text() == "{not json"
