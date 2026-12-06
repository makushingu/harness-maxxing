"""Slack session places (option "places"): a private channel per session (default) or a thread per session, driven
by the real core and sync against a mock Web API: creation (name, topic, invite, name taken), a message in a channel
reaching its session without a mention, rename, close, a channel archived / deleted by the user (event, or a send
refused -> a new channel), /harness close, missing scopes, and switching the option."""
from __future__ import annotations

import asyncio
import json
import time

import httpx
import pytest

from maxxing.messaging import core as mcore
from maxxing.messaging import store
from maxxing.messaging import sync as msync
from maxxing.messaging.base import ChannelError
from maxxing.messaging.channels import slack
from tests.test_messaging_core import FakeService
from tests.test_messaging_slack import _ev, api, run  # noqa: F401 (fixture)


class Service(FakeService):
    """Sessions with what the sync reads (updated, archived) and what /close writes."""

    def create_session(self, path, source="web", title=None, auto_title=False, **kw):
        s = super().create_session(path, source, title, auto_title, **kw)
        s["updated"] = time.time()
        return s

    def list_sessions(self, path=None, archived=None):
        return [s for s in super().list_sessions() if archived is None or bool(s.get("archived")) == archived
                or archived is False and not s.get("archived")]

    def update_session(self, sid, **kw):
        self.sessions[sid].update(kw)
        return self.sessions[sid]

    def session_exists(self, sid):
        return sid in self.sessions


class Rooms:
    """The channel part of the mock API: creates channels C1, C2..., refuses names listed in `taken`."""

    def __init__(self, mock):
        self.api, self.n, self.ts = mock, 0, 100
        self.taken: set[str] = set()
        self.names: dict[str, str] = {}
        self.archived: set[str] = set()
        self.gone: set[str] = set()
        a = mock.answers
        a["auth.test"] = {"ok": True, "user": "harness", "team": "Acme", "team_id": "T1", "user_id": "UBOT"}
        a["conversations.create"] = self.create
        a["conversations.rename"] = self.rename
        a["conversations.info"] = lambda req: self.ok(channel={"id": self.body(req)["channel"],
                                                               "name": self.names.get(self.body(req)["channel"], "")})
        a["conversations.archive"] = self.archive
        for m in ("conversations.setTopic", "conversations.setPurpose", "conversations.invite"):
            a[m] = {"ok": True}
        a["chat.postMessage"] = self.post

    @staticmethod
    def body(req):
        return json.loads(req.content or b"{}")

    @staticmethod
    def ok(**kw):
        return httpx.Response(200, json={"ok": True, **kw})

    @staticmethod
    def err(e, **kw):
        return httpx.Response(200, json={"ok": False, "error": e, **kw})

    def create(self, req):
        b = self.body(req)
        assert b["is_private"] is True
        if b["name"] in self.taken or b["name"] in self.names.values():
            return self.err("name_taken")
        self.n += 1
        cid = f"C{self.n}"
        self.names[cid] = b["name"]
        return self.ok(channel={"id": cid, "name": b["name"], "is_private": True})

    def rename(self, req):
        b = self.body(req)
        if b["channel"] in self.gone:
            return self.err("channel_not_found")
        if b["name"] in self.taken or b["name"] in self.names.values():
            return self.err("name_taken")
        self.names[b["channel"]] = b["name"]
        return self.ok()

    def archive(self, req):
        b = self.body(req)
        if b["channel"] in self.archived:
            return self.err("already_archived")
        self.archived.add(b["channel"])
        return self.ok()

    def post(self, req):
        b = self.body(req)
        if b["channel"] in self.gone or b["channel"] in self.archived:
            return self.err("is_archived" if b["channel"] in self.archived else "channel_not_found")
        self.ts += 1
        return self.ok(ts=f"{self.ts}.0", channel=b["channel"])

    def calls(self, method):
        return [b for m, b, _ in self.api.calls if m == method]


@pytest.fixture
def env(api, monkeypatch):  # noqa: F811 (fixture)
    svc = Service()
    monkeypatch.setattr(mcore, "_service", lambda: svc)
    monkeypatch.setattr("maxxing.messaging.sync._service", lambda: svc)
    monkeypatch.setattr("maxxing.messaging.sync.web_url", lambda sid: f"https://hm.test/sessions/{sid}")
    c = mcore.Core()
    ch = slack.SlackChannel(c)
    ch.bot_user = "UBOT"
    c.channels["slack"] = ch
    store.update("slack", owners=["U1"], home="D1", enabled=True, mode="threads")
    return c, ch, svc, Rooms(api)


async def _settle(c):
    for _ in range(20):
        await asyncio.sleep(0)
    pending = [t for t in list(c._tasks) if not t.done()]
    if pending:
        await asyncio.wait(pending, timeout=2)


def _stop(c):
    for t in list(c._tasks):
        t.cancel()


def test_channel_names():
    assert slack.channel_name("📁 acme/blog · Fix the Build!") == "hm-acme-blog-fix-the-build"
    assert slack.channel_name("Café  déjà vu") == "hm-cafe-deja-vu"
    assert slack.channel_name("日本語") == "hm-session"
    long = slack.channel_name("x" * 300)
    assert len(long) == 80
    names = slack._names(long)
    assert names[1].endswith("-2") and all(len(n) <= 80 for n in names) and len(set(names)) == len(names)


def test_caps_and_kind_follow_the_option(env):
    c, ch, svc, rooms = env
    assert ch.place_kind == "channels" and ch.caps.rooms and ch.caps.threads and ch.caps.max_threads == 50
    assert slack.SlackChannel.caps.rooms                    # read on the class: the default
    store.update("slack", options={"places": "threads"})
    assert ch.place_kind == "threads" and not ch.caps.rooms and ch.caps.threads
    store.update("slack", options={"places": "nonsense"})
    assert ch.place_kind == "channels"
    assert [f for f in slack.SlackChannel.fields() if f.key == "places"][0].options == ["channels", "threads"]


def test_channels_created_named_invited_and_used_without_mention(env):
    c, ch, svc, rooms = env
    s1 = svc.create_session("/w/acme/topics/blog", title="Fix the build")
    base = slack.channel_name(msync.label(s1))
    rooms.taken |= {base, base + "-2"}

    async def go():
        c.loop = asyncio.get_running_loop()
        res = await c.sync.sync_app("slack")
        assert res["created"] == 1, res
        t = store.thread_of("slack", s1["id"])
        assert t["chat"] == "slack-rooms:T1" and t["thread"] == "C1" and t["kind"] == "channels"
        assert rooms.names["C1"].endswith("-3")                     # two names taken: the third
        topic = rooms.calls("conversations.setTopic")[-1]
        assert topic["channel"] == "C1" and "/sessions/" + s1["id"] in topic["topic"]
        assert rooms.calls("conversations.invite")[-1] == {"channel": "C1", "users": "U1"}
        intro = rooms.calls("chat.postMessage")[-1]
        assert intro["channel"] == "C1" and "thread_ts" not in intro      # top level of the channel
        # a plain message in the channel (no mention): that session
        await ch.dispatch(_ev({"type": "message", "channel": "C1", "channel_type": "group", "user": "U1",
                               "ts": "500.0", "text": "go on please"}))
        await _settle(c)
        assert svc.messages[-1][:2] == (s1["id"], "go on please")
        await c.on_turn_end({"id": s1["id"], "last_turn": {"refs": [svc.messages[-1][4]]}}, {"ok": True})
        await _settle(c)
        answer = rooms.calls("chat.postMessage")[-1]
        assert answer["channel"] == "C1" and "thread_ts" not in answer and "Hello" in answer["text"]
        # a stranger's message there is refused by the core (owners only)
        n = len(svc.messages)
        await ch.dispatch(_ev({"type": "message", "channel": "C1", "channel_type": "group", "user": "U9",
                               "ts": "501.0", "text": "hi"}))
        assert len(svc.messages) == n
        _stop(c)
    run(go())


def test_incoming_in_a_channel_maps_to_its_place(env):
    c, ch, svc, rooms = env
    store.set_thread("slack", "s1", "slack-rooms:T1", "C7", "x", None, "channels")
    inc = run(ch.incoming({"type": "message", "channel": "C7", "channel_type": "group", "user": "U1", "ts": "1.0",
                           "thread_ts": "0.5", "text": "hello"}))
    assert (inc.chat, inc.thread, inc.mentioned, inc.private, inc.reply_to) == ("slack-rooms:T1", "C7", True, False,
                                                                               None)
    other = run(ch.incoming({"type": "message", "channel": "C8", "channel_type": "channel", "user": "U1",
                             "ts": "2.0", "text": "hello"}))
    assert other.chat == "C8" and not other.mentioned


def test_rename_and_close_with_the_session(env):
    c, ch, svc, rooms = env
    s1 = svc.create_session("/w/acme/topics/blog", title="Old title")

    async def go():
        c.loop = asyncio.get_running_loop()
        await c.sync.sync_app("slack")
        s1["title"] = "New title"
        res = await c.sync.sync_app("slack")
        assert res["renamed"] == 1
        assert rooms.names["C1"].endswith("new-title")
        # same name again (only punctuation changed): taken by this very channel -> nothing more
        s1["title"] = "New title!"
        store.set_thread("slack", s1["id"], "slack-rooms:T1", "C1", "x", 0)
        rooms.taken.add(rooms.names["C1"])
        res = await c.sync.sync_app("slack")
        assert res["renamed"] == 1 and rooms.calls("conversations.info")
        s1["archived"] = True
        res = await c.sync.sync_app("slack")
        assert res["closed"] == 1 and "C1" in rooms.archived and store.thread_of("slack", s1["id"]) is None
        # already archived on Slack: not an error
        await ch.close_thread("slack-rooms:T1", "C1")
        _stop(c)
    run(go())


def test_channel_archived_by_the_user_is_opened_again(env):
    c, ch, svc, rooms = env
    s1 = svc.create_session("/w/acme/topics/blog", title="Keep me")

    async def go():
        c.loop = asyncio.get_running_loop()
        await c.sync.sync_app("slack")
        # the event of an archive we made ourselves is no news
        await ch.close_thread("slack-rooms:T1", "C99")
        await ch.dispatch(_ev({"type": "group_archive", "channel": "C99"}))
        # the user archives the session channel: a new one
        rooms.archived.add("C1")
        await ch.dispatch(_ev({"type": "group_archive", "channel": "C1", "user": "U1"}))
        await _settle(c)
        assert store.thread_of("slack", s1["id"])["thread"] == "C2"
        # deleted without an event: the next message is refused, a new channel gets it
        rooms.gone.add("C2")
        with pytest.raises(ChannelError) as e:
            await ch.send("slack-rooms:T1", "x", thread="C2")
        assert e.value.code == "thread_gone"
        await c.say(ch, "slack-rooms:T1", "after", thread="C2")
        assert store.thread_of("slack", s1["id"])["thread"] == "C3"
        assert rooms.calls("chat.postMessage")[-1] == {"channel": "C3", "text": "after", "unfurl_links": False,
                                                       "unfurl_media": False}
        # the bot removed from the channel
        await ch.dispatch(_ev({"type": "member_left_channel", "channel": "C3", "user": "UBOT"}))
        await _settle(c)
        assert store.thread_of("slack", s1["id"])["thread"] == "C4"
        await ch.dispatch(_ev({"type": "member_left_channel", "channel": "C4", "user": "U1"}))   # someone else
        await _settle(c)
        assert store.thread_of("slack", s1["id"])["thread"] == "C4"
        _stop(c)
    run(go())


def test_harness_close_in_a_session_channel(env):
    c, ch, svc, rooms = env
    s1 = svc.create_session("/w/acme/topics/blog", title="Done soon")

    async def go():
        c.loop = asyncio.get_running_loop()
        await c.sync.sync_app("slack")
        await ch.dispatch({"envelope_id": "e", "type": "slash_commands",
                           "payload": {"channel_id": "C1", "user_id": "U1", "text": "close", "command": "/harness"}})
        await _settle(c)
        assert svc.sessions[s1["id"]]["archived"] is True
        await c.sync.sync_app("slack")
        assert "C1" in rooms.archived
        _stop(c)
    run(go())


def test_missing_scope_says_to_reinstall(env):
    c, ch, svc, rooms = env
    svc.create_session("/w/acme/topics/blog", title="A")
    rooms.api.answers["conversations.create"] = {"ok": False, "error": "missing_scope", "needed": "groups:write"}

    async def go():
        c.loop = asyncio.get_running_loop()
        res = await c.sync.sync_app("slack")
        assert "reinstall the app" in res["error"] and "groups:write" in res["error"]
        with pytest.raises(ChannelError) as e:
            await ch.new_thread("slack-rooms:T1", "x")
        assert e.value.code == "forbidden"
        _stop(c)
    run(go())


def test_invite_refused_archives_the_new_channel(env):
    c, ch, svc, rooms = env
    rooms.api.answers["conversations.invite"] = {"ok": False, "error": "missing_scope", "needed": "groups:write"}
    with pytest.raises(ChannelError) as e:
        run(ch.new_thread("slack-rooms:T1", "a session", about="x"))
    assert e.value.code == "forbidden" and "C1" in rooms.archived


def test_option_threads_moves_places_into_threads(env):
    c, ch, svc, rooms = env
    s1 = svc.create_session("/w/acme/topics/blog", title="Thread me")

    async def go():
        c.loop = asyncio.get_running_loop()
        await c.sync.sync_app("slack")
        assert store.thread_of("slack", s1["id"])["thread"] == "C1"
        store.update("slack", options={"places": "threads"})
        await c.sync.sync_app("slack")
        assert "C1" in rooms.archived                          # the channel closed...
        t = store.thread_of("slack", s1["id"])
        intro = [b for b in rooms.calls("chat.postMessage") if b["channel"] == "D1"][-1]
        assert t["kind"] == "threads"
        assert t["chat"] == "D1" and "thread_ts" not in intro     # ...a thread hung from an intro in the DM
        root = t["thread"]
        # a reply in the thread: that session (no mention needed in a DM anyway)
        await ch.dispatch(_ev({"type": "message", "channel": "D1", "channel_type": "im", "user": "U1",
                               "ts": "900.0", "thread_ts": root, "text": "in the thread"}))
        await _settle(c)
        assert svc.messages[-1][:2] == (s1["id"], "in the thread")
        await c.on_turn_end({"id": s1["id"], "last_turn": {"refs": [svc.messages[-1][4]]}}, {"ok": True})
        await _settle(c)
        answer = rooms.calls("chat.postMessage")[-1]
        assert answer["thread_ts"] == root and "Hello" in answer["text"]       # the answer in the thread
        # rename = the first message edited; close = marked archived
        s1["title"] = "Renamed"
        await c.sync.sync_app("slack")
        up = rooms.calls("chat.update")[-1]
        assert up["ts"] == root and "Renamed" in up["text"] and "/sessions/" in up["text"]
        assert ch.place_link("D1", root) == ""
        s1["archived"] = True
        await c.sync.sync_app("slack")
        up = rooms.calls("chat.update")[-1]
        assert up["ts"] == root and up["text"].startswith("📦") and "Renamed" in up["text"]
        _stop(c)
    run(go())


def test_thread_root_deleted_is_place_gone(env):
    c, ch, svc, rooms = env
    store.update("slack", options={"places": "threads"})
    s1 = svc.create_session("/w/acme/topics/blog", title="T")

    async def go():
        c.loop = asyncio.get_running_loop()
        await c.sync.sync_app("slack")
        root = store.thread_of("slack", s1["id"])["thread"]
        await ch.dispatch(_ev({"type": "message", "subtype": "message_deleted", "channel": "D1",
                               "deleted_ts": root, "previous_message": {"ts": root}}))
        await _settle(c)
        assert store.thread_of("slack", s1["id"])["thread"] != root
        _stop(c)
    run(go())


def test_place_link_and_rate_limit_code(env):
    c, ch, svc, rooms = env
    assert ch.place_link("slack-rooms:T1", "C5") == "<#C5>"
    rooms.api.answers["conversations.create"] = lambda req: httpx.Response(
        429, headers={"Retry-After": "120"}, json={"ok": False, "error": "ratelimited"})
    with pytest.raises(ChannelError) as e:
        run(ch.new_thread("slack-rooms:T1", "x"))
    assert e.value.code == "rate_limited"
