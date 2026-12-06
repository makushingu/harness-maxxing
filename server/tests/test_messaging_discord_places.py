"""Discord session places (option "places"): a private channel per session in a "Harness Maxxing" category (default),
a post per session in a private forum, or a public thread per session in a server channel - driven by the real core
and sync against a fake guild behind httpx.MockTransport: the category created / checked / found again by name, the
overwrites (private), names, renames (a long 429 is not waited), closing (DELETE / archive + lock), a message in a
place reaching its session without a mention, a channel made by hand, a place deleted by the user (event, or a send
refused 404 -> a new place), /close, a missing permission, the choice of the server, and switching the option."""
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
from maxxing.messaging.channels import discord as dc
from tests.test_messaging_core import FakeService

ME, OWNER, G = "999", "u1", "g1"


class Service(FakeService):
    """Sessions with what the sync reads (updated, archived) and what /close writes."""

    def create_session(self, path, source="web", title=None, auto_title=False, **kw):
        s = super().create_session(path, source, title, auto_title, **kw)
        s["updated"] = time.time()
        return s

    def list_sessions(self, path=None, archived=None):
        return [s for s in super().list_sessions() if not (archived is False and s.get("archived"))]

    def update_session(self, sid, **kw):
        self.sessions[sid].update(kw)
        return self.sessions[sid]

    def session_exists(self, sid):
        return sid in self.sessions


class Guild:
    """A fake Discord REST API with one server: channels by id, created C1, C2... (posts P1, P2...)."""

    def __init__(self):
        self.calls: list[tuple[str, str, dict]] = []
        self.guilds = [{"id": G, "name": "Acme"}]
        self.members = {OWNER}
        self.channels: dict[str, dict] = {"home": {"id": "home", "type": 0, "guild_id": G}}
        self.n = 0
        self.refuse: dict[tuple[str, str], tuple[int, dict]] = {}   # (method, path) -> answer once
        self.posts: list[tuple[str, dict]] = []

    def __call__(self, req: httpx.Request) -> httpx.Response:
        path = req.url.path.removeprefix("/api")
        body = json.loads(req.content or b"{}") if req.headers.get("content-type", "").startswith(
            "application/json") else {}
        self.calls.append((req.method, path, body))
        if (req.method, path) in self.refuse:
            status, data = self.refuse.pop((req.method, path))
            return httpx.Response(status, json=data)
        parts = path.strip("/").split("/")
        if path == "/users/@me/guilds":
            return httpx.Response(200, json=self.guilds)
        if path == "/users/@me":
            return httpx.Response(200, json={"id": ME, "username": "hm"})
        if path == "/oauth2/applications/@me":
            return httpx.Response(200, json={"id": "4242"})
        if parts[:3] == ["guilds", G, "members"]:
            return httpx.Response(200, json={"user": {"id": parts[3]}}) if parts[3] in self.members else \
                httpx.Response(404, json={"message": "Unknown Member", "code": 10007})
        if path == f"/guilds/{G}/channels" and req.method == "GET":
            return httpx.Response(200, json=list(self.channels.values()))
        if path == f"/guilds/{G}/channels" and req.method == "POST":
            self.n += 1
            c = {**body, "id": f"C{self.n}", "guild_id": G}
            self.channels[c["id"]] = c
            return httpx.Response(201, json=c)
        if parts[0] == "channels":
            cid = parts[1]
            c = self.channels.get(cid)
            if c is None:
                return httpx.Response(404, json={"message": "Unknown Channel", "code": 10003})
            if len(parts) == 2:
                if req.method == "GET":
                    return httpx.Response(200, json=c)
                if req.method == "PATCH":
                    c.update(body)
                    return httpx.Response(200, json=c)
                if req.method == "DELETE":
                    del self.channels[cid]
                    return httpx.Response(200, json=c)
            if parts[2] == "threads" and req.method == "POST":          # a forum post
                self.n += 1
                c = {"id": f"P{self.n}", "type": 11, "parent_id": cid, "guild_id": G, "name": body["name"]}
                self.channels[c["id"]] = c
                self.posts.append((c["id"], body))
                return httpx.Response(201, json=c)
            if parts[2] == "messages" and len(parts) == 3:
                if c.get("archived"):
                    return httpx.Response(400, json={"message": "Thread is archived", "code": 50083})
                self.n += 1
                return httpx.Response(200, json={"id": f"m{self.n}"})
            if parts[2] == "messages" and parts[-1] == "threads":       # a thread hung from a message
                self.n += 1
                c = {"id": f"T{self.n}", "type": 11, "parent_id": cid, "guild_id": G, "name": body["name"]}
                self.channels[c["id"]] = c
                return httpx.Response(201, json=c)
            return httpx.Response(204)
        if req.method == "PUT" or path.endswith("/callback"):
            return httpx.Response(204)
        return httpx.Response(200, json={})

    def made(self, kind: int | None = None) -> list[dict]:
        return [c for c in self.channels.values() if c["id"] != "home" and (kind is None or c.get("type") == kind)]

    def texts(self, cid: str) -> list[str]:
        return [b.get("content", "") for m, p, b in self.calls if m == "POST" and p == f"/channels/{cid}/messages"]


@pytest.fixture
def env(mx, monkeypatch):
    guild = Guild()
    monkeypatch.setenv("MAXXING_DISCORD_API", "https://discord.test/api")
    monkeypatch.setattr(dc, "_TRANSPORT", httpx.MockTransport(guild))
    store.set_secret("discord", "token", "tok-secret")
    svc = Service()
    monkeypatch.setattr(mcore, "_service", lambda: svc)
    monkeypatch.setattr(msync, "_service", lambda: svc)
    monkeypatch.setattr(msync, "web_url", lambda sid: f"https://hm.test/sessions/{sid}")
    c = mcore.Core()
    ch = dc.DiscordChannel(c)
    ch._me = ME
    c.channels["discord"] = ch
    store.update("discord", owners=[OWNER], home="dm1", enabled=True, mode="threads")
    return c, ch, svc, guild


def run(coro):
    return asyncio.run(coro)


async def _settle(c):
    for _ in range(20):
        await asyncio.sleep(0)
    pending = [t for t in list(c._tasks) if not t.done()]
    if pending:
        await asyncio.wait(pending, timeout=2)


def _stop(c):
    for t in list(c._tasks):
        t.cancel()


def _msg(**kw):
    d = {"id": "m1", "type": 0, "channel_id": "c1", "guild_id": G, "content": "hello",
         "author": {"id": OWNER, "username": "feu"}}
    d.update(kw)
    return d


# ---- unit --------------------------------------------------------------------------------------
def test_channel_names_and_caps(env):
    c, ch, svc, guild = env
    assert dc.channel_name("🛒 acme/blog · Plan the Launch!") == "acme-blog-plan-the-launch"
    assert dc.channel_name("📁 général/idées · Réécrire") == "général-idées-réécrire"
    assert dc.channel_name("🛒") == "session" and len(dc.channel_name("x" * 300)) == 100
    assert ch.place_kind == "channels" and ch.caps.rooms and ch.caps.max_threads == 45   # 50 per category
    assert dc.DiscordChannel.caps.rooms                                                  # read on the class
    store.update("discord", options={"places": "forum"})
    assert ch.place_kind == "forum" and ch.caps.rooms
    store.update("discord", options={"places": "threads"})
    assert ch.place_kind == "threads" and not ch.caps.rooms and ch.caps.threads
    store.update("discord", options={"places": "nonsense"})
    assert ch.place_kind == "channels"
    assert ch.place_link("C1", "C7") == "<#C7>" and ch.place_link("C1", "") == ""
    assert any(f.key == "places" and f.kind == "select" and not f.required for f in dc.DiscordChannel.fields())
    assert any(x["name"] == "close" for x in dc.COMMANDS)


def test_space_creates_a_private_category_once_and_checks_it_again(env, monkeypatch):
    c, ch, svc, guild = env
    cat = run(ch.space("dm1"))
    made = guild.made(dc.CATEGORY)
    assert [x["id"] for x in made] == [cat] and made[0]["name"] == "Harness Maxxing"
    ow = {o["id"]: o for o in made[0]["permission_overwrites"]}
    assert ow[G]["type"] == 0 and int(ow[G]["deny"]) & dc.VIEW_CHANNEL                    # @everyone: no view
    for uid in (ME, OWNER):
        assert ow[uid]["type"] == 1 and int(ow[uid]["allow"]) & (dc.VIEW_CHANNEL | dc.SEND_MESSAGES)
    assert store.load("discord")["places"] == {"guild": G, "category": cat, "forum": "", "groups": {}}
    n = len(guild.calls)
    assert run(ch.space("dm1")) == cat and len(guild.calls) == n          # cached
    ch._space = None                                                      # time to check again: the saved id, no new
    assert run(ch.space("dm1")) == cat and ("GET", f"/channels/{cat}", {}) in guild.calls[n:]
    assert len(guild.made(dc.CATEGORY)) == 1
    # a fresh adapter (restart) with the id lost from the state: found again by its name
    store.change("discord", lambda d: d.pop("places"))
    ch2 = dc.DiscordChannel(c)
    assert run(ch2.space("dm1")) == cat and len(guild.made(dc.CATEGORY)) == 1
    # deleted on Discord: created again
    del guild.channels[cat]
    ch2._space = None
    assert run(ch2.space("dm1")) not in ("", cat) and len(guild.made(dc.CATEGORY)) == 1


def test_space_errors_server_choice_membership_and_dm_threads(env):
    c, ch, svc, guild = env
    guild.guilds = []
    with pytest.raises(ChannelError) as e:
        run(ch.space("dm1"))
    assert e.value.code == "no_server" and "invite link" in str(e.value)
    guild.guilds = [{"id": G, "name": "Acme"}, {"id": "g2", "name": "Other"}]
    with pytest.raises(ChannelError) as e:
        run(ch.space("dm1"))
    assert "several servers" in str(e.value) and "Acme (g1)" in str(e.value) and "Server" in str(e.value)
    store.update("discord", options={"server": "g3"})
    with pytest.raises(ChannelError) as e:
        run(ch.space("dm1"))
    assert "not in the server g3" in str(e.value)
    store.update("discord", options={"server": G})
    guild.members = set()
    with pytest.raises(ChannelError) as e:
        run(ch.space("dm1"))
    assert e.value.code == "not_member" and "Acme" in str(e.value)
    guild.members = {OWNER}
    assert run(ch.space("dm1"))
    # threads in a DM: refused clearly; in a server channel (option channel): that channel
    ch._kinds["dm1"] = 1
    store.update("discord", options={"places": "threads"})
    with pytest.raises(ChannelError) as e:
        run(ch.space("dm1"))
    assert e.value.code == "unsupported" and "direct message" in str(e.value)
    store.update("discord", options={"places": "threads", "channel": "home"})
    assert run(ch.space("dm1")) == "home"


def test_missing_manage_channels_gives_the_invite_link(env):
    c, ch, svc, guild = env
    store.change("discord", lambda d: d.update(app_id="4242"))
    guild.refuse[("POST", f"/guilds/{G}/channels")] = (403, {"message": "Missing Permissions", "code": 50013})
    with pytest.raises(ChannelError) as e:
        run(ch.space("dm1"))
    assert e.value.code == "forbidden" and "Manage Channels" in str(e.value)
    assert f"permissions={dc.PERMISSIONS}" in str(e.value) and "client_id=4242" in str(e.value)


# ---- channels, end to end -------------------------------------------------------------------------
def test_channels_created_private_and_used_without_mention(env):
    c, ch, svc, guild = env
    s1 = svc.create_session("/w/acme/topics/blog", title="Plan the launch")
    s2 = svc.create_session("/w/acme/topics/blog", title="Fix CI")

    async def go():
        c.loop = asyncio.get_running_loop()
        res = await c.sync.sync_app("discord")
        assert res["created"] == 2 and not res["error"]
        cat = store.load("discord")["places"]["category"]
        t1 = store.thread_of("discord", s1["id"])
        assert t1["chat"] == cat and t1["kind"] == "channels"
        made = guild.channels[t1["thread"]]
        assert made["type"] == 0 and made["parent_id"] == cat and "plan-the-launch" in made["name"]
        assert "https://hm.test/sessions/s1" in made["topic"]
        ow = {o["id"]: o for o in made["permission_overwrites"]}        # its own overwrites, not inherited
        assert int(ow[G]["deny"]) & dc.VIEW_CHANNEL and OWNER in ow and ME in ow
        assert any("Plan the launch" in x for x in guild.texts(t1["thread"]))   # the intro inside
        # a message in the channel, no mention: that session, answered there
        ch.dispatch("MESSAGE_CREATE", _msg(id="m50", channel_id=t1["thread"], content="ship it"))
        await _settle(c)
        assert svc.messages[-1][:2] == (s1["id"], "ship it")
        await c.on_turn_end(dict(svc.sessions[s1["id"]]), {"ok": True})
        await _settle(c)
        assert "Hello" in guild.texts(t1["thread"])[-1]
        assert not guild.texts(cat)                                     # never into the category
        _stop(c)
    run(go())
    assert s2["id"] in store.threads("discord")


def test_incoming_mapping_after_a_restart_and_a_stranger(env):
    c, ch, svc, guild = env
    cat = run(ch.space("dm1"))
    guild.channels["C9"] = {"id": "C9", "type": 0, "parent_id": cat, "guild_id": G}
    ch2 = dc.DiscordChannel(c)                    # nothing cached: the channel is asked, the category read from state
    ch2._me = ME
    inc = run(ch2.to_incoming(_msg(channel_id="C9")))
    assert (inc.chat, inc.thread, inc.mentioned, inc.private) == (cat, "C9", True, False)
    # a channel outside the category stays a plain channel (a mention needed)
    inc = run(ch2.to_incoming(_msg(channel_id="home")))
    assert (inc.chat, inc.thread, inc.mentioned) == ("home", None, False)


def test_channel_made_by_hand_in_the_category_is_a_new_session(env):
    c, ch, svc, guild = env

    async def go():
        c.loop = asyncio.get_running_loop()
        cat = await ch.space("dm1")
        guild.channels["C77"] = {"id": "C77", "type": 0, "parent_id": cat, "guild_id": G, "name": "my-idea"}
        ch.dispatch("CHANNEL_CREATE", guild.channels["C77"])
        ch.dispatch("MESSAGE_CREATE", _msg(id="m60", channel_id="C77", content="a brand new idea"))
        await _settle(c)
        assert svc.messages and svc.messages[-1][1] == "a brand new idea"
        sid = svc.messages[-1][0]
        assert store.thread_of("discord", sid)["thread"] == "C77"
        await c.on_turn_end(dict(svc.sessions[sid]), {"ok": True})
        await _settle(c)
        assert any("Hello" in x for x in guild.texts("C77")) and not guild.texts(cat)
        assert len(guild.made(dc.TEXT)) == 1                     # no second channel opened for it
        _stop(c)
    run(go())


def test_rename_close_and_slash_close(env, monkeypatch):
    c, ch, svc, guild = env
    s1 = svc.create_session("/w/acme/topics/blog", title="Old name")
    monkeypatch.setattr(msync, "RENAME_EVERY", 0)

    async def go():
        c.loop = asyncio.get_running_loop()
        await c.sync.sync_app("discord")
        t = store.thread_of("discord", s1["id"])["thread"]
        svc.sessions[s1["id"]]["title"] = "Brand New"
        res = await c.sync.sync_app("discord")
        assert res["renamed"] == 1 and guild.channels[t]["name"].endswith("brand-new")
        # /close in the channel: archived, then the channel is deleted (its CHANNEL_DELETE is no news)
        ch.dispatch("INTERACTION_CREATE", {"id": "i1", "token": "t1", "type": 2, "channel_id": t, "guild_id": G,
                                           "member": {"user": {"id": OWNER}}, "data": {"name": "close"}})
        await _settle(c)
        assert svc.sessions[s1["id"]]["archived"] is True
        res = await c.sync.sync_app("discord")
        assert res["closed"] == 1 and t not in guild.channels and ("DELETE", f"/channels/{t}", {}) in guild.calls
        gone = []
        c.sync.place_gone = lambda cid, th: gone.append(th) or asyncio.sleep(0)
        ch.dispatch("CHANNEL_DELETE", {"id": t, "type": 0, "parent_id": "x"})
        await _settle(c)
        assert not gone and not store.threads("discord")
        _stop(c)
    run(go())


def test_close_never_deletes_a_channel_outside_the_category(env):
    c, ch, svc, guild = env
    cat = run(ch.space("dm1"))
    run(ch.close_thread(cat, "home"))
    assert "home" in guild.channels
    run(ch.close_thread(cat, "gone-already"))                 # 404: nothing to do


def test_rename_rate_limited_is_not_waited(env, monkeypatch):
    c, ch, svc, guild = env
    waits = []

    async def fake_sleep(s):
        waits.append(s)
    monkeypatch.setattr(dc, "_sleep", fake_sleep)
    cat = run(ch.space("dm1"))
    cid = run(ch.new_thread(cat, "a/b · x", about="a/b"))
    guild.refuse[("PATCH", f"/channels/{cid}")] = (429, {"message": "rate limited", "retry_after": 480.0})
    with pytest.raises(ChannelError) as e:
        run(ch.rename_thread(cat, cid, "a/b · y"))
    assert e.value.code == "rate_limited" and not waits
    del guild.channels[cid]
    with pytest.raises(ChannelError) as e:
        run(ch.rename_thread(cat, cid, "a/b · z"))
    assert e.value.code == "thread_gone"


def test_channel_deleted_by_the_user_is_opened_again(env):
    c, ch, svc, guild = env
    s1 = svc.create_session("/w/acme/topics/blog", title="Keep me")

    async def go():
        c.loop = asyncio.get_running_loop()
        await c.sync.sync_app("discord")
        t = store.thread_of("discord", s1["id"])["thread"]
        del guild.channels[t]
        ch.dispatch("CHANNEL_DELETE", {"id": t, "type": 0})
        await _settle(c)
        t2 = store.thread_of("discord", s1["id"])["thread"]
        assert t2 != t and t2 in guild.channels
        # deleted without an event seen: the next send is refused 404 -> thread_gone -> a new channel, sent there
        del guild.channels[t2]
        with pytest.raises(ChannelError) as e:
            await ch.send(store.thread_of("discord", s1["id"])["chat"], "x", thread=t2)
        assert e.value.code == "thread_gone"
        sent = await c.say(ch, store.thread_of("discord", s1["id"])["chat"], "still here", thread=t2)
        t3 = store.thread_of("discord", s1["id"])["thread"]
        assert sent and t3 not in (t, t2) and "still here" in guild.texts(t3)
        _stop(c)
    run(go())


def test_category_deleted_is_made_again_and_places_move(env):
    c, ch, svc, guild = env
    s1 = svc.create_session("/w/acme/topics/blog", title="One")

    async def go():
        c.loop = asyncio.get_running_loop()
        await c.sync.sync_app("discord")
        cat = store.load("discord")["places"]["category"]
        old = store.thread_of("discord", s1["id"])["thread"]
        del guild.channels[cat]
        ch.dispatch("CHANNEL_DELETE", {"id": cat, "type": 4})
        await _settle(c)
        await c.sync.sync_app("discord")
        cat2 = store.load("discord")["places"]["category"]
        t = store.thread_of("discord", s1["id"])
        assert cat2 != cat and t["chat"] == cat2 and t["thread"] != old
        _stop(c)
    run(go())


def test_a_category_per_project_moved_renamed_and_removed_when_empty(env):
    c, ch, svc, guild = env
    a1 = svc.create_session("projects/acme/topics/blog", title="Plan the launch")
    a2 = svc.create_session("projects/acme/topics/shop", title="Prices")
    b1 = svc.create_session("projects/zeta/topics/inbox", title="Hello")
    assert dc.channel_name("🛒 acme/blog · Plan", True) == "blog-plan" and dc.channel_name("Crons", True) == "crons"

    async def go():
        c.loop = asyncio.get_running_loop()
        res = await c.sync.sync_app("discord")
        assert res["created"] == 3 and not res["error"]
        cat = store.load("discord")["places"]["category"]
        groups = store.load("discord")["places"]["groups"]
        assert set(groups) == {"acme", "zeta"}
        for g, cid in groups.items():                       # private like the main category
            made = guild.channels[cid]
            assert made["type"] == dc.CATEGORY and made["name"] == g
            assert int({o["id"]: o for o in made["permission_overwrites"]}[G]["deny"]) & dc.VIEW_CHANNEL
        t1 = store.thread_of("discord", a1["id"])
        assert t1["chat"] == cat                            # the key stays the main category
        assert guild.channels[t1["thread"]]["parent_id"] == groups["acme"]
        assert guild.channels[t1["thread"]]["name"] == "blog-plan-the-launch"
        assert guild.channels[store.thread_of("discord", b1["id"])["thread"]]["parent_id"] == groups["zeta"]
        # reports stay in the "Harness Maxxing" category
        sp = await c.sync.ensure_special("discord", "crons")
        assert guild.channels[sp[1]]["parent_id"] == cat
        # a message in a project channel goes to its session, no mention needed (after a restart too)
        ch2 = dc.DiscordChannel(c)
        ch2._me = ME
        inc = await ch2.to_incoming(_msg(channel_id=t1["thread"]))
        assert (inc.chat, inc.thread, inc.mentioned) == (cat, t1["thread"], True)
        # the project renamed: the channel moves (same channel), the old category goes once empty
        n = len(guild.channels)
        svc.sessions[b1["id"]]["path"] = "projects/omega/topics/inbox"
        tb = store.thread_of("discord", b1["id"])["thread"]
        res = await c.sync.sync_app("discord")
        assert res["moved"] == 1 and store.thread_of("discord", b1["id"])["thread"] == tb
        groups = store.load("discord")["places"]["groups"]
        assert set(groups) == {"acme", "omega"} and guild.channels[tb]["parent_id"] == groups["omega"]
        assert len(guild.channels) == n                    # one category made, one deleted
        # its last session archived: channel and category deleted
        svc.sessions[b1["id"]]["archived"] = True
        await c.sync.sync_app("discord")
        assert tb not in guild.channels and groups["omega"] not in guild.channels
        assert set(store.load("discord")["places"]["groups"]) == {"acme"}
        _stop(c)
    run(go())


def test_channels_of_an_older_version_move_to_their_project(env):
    c, ch, svc, guild = env
    s1 = svc.create_session("projects/acme/topics/blog", title="One")
    cat = run(ch.space("dm1"))
    guild.channels["C77"] = {"id": "C77", "type": 0, "parent_id": cat, "guild_id": G, "name": "acme-blog-one"}
    store.set_thread("discord", s1["id"], cat, "C77", msync.label(svc.sessions[s1["id"]]), None, "channels", True)

    async def go():
        c.loop = asyncio.get_running_loop()
        res = await c.sync.sync_app("discord")
        assert res["moved"] == 1 and res["created"] == 0
        g = store.load("discord")["places"]["groups"]["acme"]
        assert guild.channels["C77"]["parent_id"] == g
        assert guild.channels["C77"]["name"] == "blog-one"          # named without its project once moved
        # already moved by an earlier pass but still named with the project: renamed, title unchanged
        guild.channels["C77"]["name"] = "acme-blog-one"
        ch.dispatch("CHANNEL_UPDATE", guild.channels["C77"])
        store.set_thread("discord", s1["id"], cat, "C77", msync.label(svc.sessions[s1["id"]]), 1.0)
        res = await c.sync.sync_app("discord")
        assert res["renamed"] == 1 and guild.channels["C77"]["name"] == "blog-one"
        assert (await c.sync.sync_app("discord"))["renamed"] == 0
        # moved by hand out of our categories: left there
        guild.channels["C77"]["parent_id"] = "elsewhere"
        ch.dispatch("CHANNEL_UPDATE", guild.channels["C77"])
        assert (await c.sync.sync_app("discord"))["moved"] == 0
        _stop(c)
    run(go())


# ---- forum ---------------------------------------------------------------------------------------
def test_forum_posts(env):
    c, ch, svc, guild = env
    store.update("discord", options={"places": "forum"})
    s1 = svc.create_session("/w/acme/topics/blog", title="Forum one")

    async def go():
        c.loop = asyncio.get_running_loop()
        res = await c.sync.sync_app("discord")
        assert res["created"] == 1, res
        places = store.load("discord")["places"]
        forum = guild.channels[places["forum"]]
        assert forum["type"] == dc.FORUM and forum["parent_id"] == places["category"] and forum["name"] == "harness-maxxing"
        assert int({o["id"]: o for o in forum["permission_overwrites"]}[G]["deny"]) & dc.VIEW_CHANNEL
        t = store.thread_of("discord", s1["id"])
        assert t["chat"] == forum["id"] and t["kind"] == "forum"
        post_id, body = guild.posts[0]
        assert post_id == t["thread"] and "Forum one" in body["name"] and "Forum one" in body["message"]["content"]
        assert any("Forum one" in x for x in guild.texts(post_id))                   # the intro inside
        ch.dispatch("MESSAGE_CREATE", _msg(id="m70", channel_id=post_id, content="in the post"))
        await _settle(c)
        assert svc.messages[-1][:2] == (s1["id"], "in the post")
        # an archived post (idle a week) is opened again by a send
        guild.channels[post_id]["archived"] = True
        await ch.send(forum["id"], "back", thread=post_id)
        assert not guild.channels[post_id]["archived"] and "back" in guild.texts(post_id)
        # archived session: the post is archived and locked, not deleted
        svc.sessions[s1["id"]]["archived"] = True
        res = await c.sync.sync_app("discord")
        assert res["closed"] == 1 and guild.channels[post_id]["archived"] and guild.channels[post_id]["locked"]
        _stop(c)
    run(go())


def test_switching_channels_to_forum_reopens_the_places(env):
    c, ch, svc, guild = env
    s1 = svc.create_session("/w/acme/topics/blog", title="Moving")

    async def go():
        c.loop = asyncio.get_running_loop()
        await c.sync.sync_app("discord")
        old = store.thread_of("discord", s1["id"])["thread"]
        store.update("discord", options={"places": "forum"})
        await c.sync.sync_app("discord")
        t = store.thread_of("discord", s1["id"])
        assert old not in guild.channels and t["kind"] == "forum" and t["thread"].startswith("P")
        _stop(c)
    run(go())


# ---- threads -------------------------------------------------------------------------------------
def test_threads_option_in_a_server_channel_and_closing_archives(env):
    c, ch, svc, guild = env
    store.update("discord", options={"places": "threads", "channel": "home"})
    s1 = svc.create_session("/w/acme/topics/blog", title="Threaded")

    async def go():
        c.loop = asyncio.get_running_loop()
        res = await c.sync.sync_app("discord")
        assert res["created"] == 1, res
        t = store.thread_of("discord", s1["id"])
        assert t["chat"] == "home" and t["kind"] == "threads" and guild.channels[t["thread"]]["parent_id"] == "home"
        assert any("Threaded" in x for x in guild.texts("home"))                     # the intro it hangs from
        assert not guild.made(dc.CATEGORY)                                           # no category in this mode
        svc.sessions[s1["id"]]["archived"] = True
        await c.sync.sync_app("discord")
        assert guild.channels[t["thread"]]["archived"] and guild.channels[t["thread"]]["locked"]
        _stop(c)
    run(go())


def test_threads_with_a_dm_home_shows_the_error(env):
    c, ch, svc, guild = env
    store.update("discord", options={"places": "threads"})
    guild.channels["dm1"] = {"id": "dm1", "type": 1}
    svc.create_session("/w/acme/topics/blog", title="Nope")

    async def go():
        c.loop = asyncio.get_running_loop()
        res = await c.sync.sync_app("discord")
        assert "direct message" in res["error"] and c.sync.errors["discord"]
        _stop(c)
    run(go())
