"""Signal session places (maxxing/messaging/channels/signal.py): a Signal GROUP per open session in the threads /
mirror modes - created, renamed, closed (owner removed, then left), messages written in one of our groups (also as the
SYNC messages of the owner's own linked account) reaching the core as that place's messages without a mention, the
owner's other groups still ignored, a group gone -> "thread_gone" / place_gone, the "places" option, and one pass of
the real sync engine. A fake signal-cli speaking JSON-RPC on its stdin/stdout: no binary, no network, no account."""
from __future__ import annotations

import asyncio
import json
import time

import pytest

from maxxing.messaging import store
from maxxing.messaging import sync as msync
from maxxing.messaging.base import ChannelError, Incoming
from maxxing.messaging.channels import signal as sig

ME = "+33611111111"
ACI = "11111111-1111-4111-8111-111111111111"
BOT = "+33633333333"
BOT_ACI = "33333333-3333-4333-8333-333333333333"
ANN = "+33622222222"
ANN_UUID = "22222222-2222-4222-8222-222222222222"


def run(coro):
    return asyncio.run(coro)


class FakeSync:
    def __init__(self):
        self.gone: list[tuple[str, str]] = []

    async def place_gone(self, cid, thread):
        self.gone.append((cid, thread))


class FakeCore:
    def __init__(self):
        self.received: list[Incoming] = []
        self.tasks: list[asyncio.Task] = []
        self.channels: dict = {}
        self._choices: dict = {}
        self.sync = FakeSync()

    def spawn(self, coro, name="x"):
        t = asyncio.ensure_future(coro)
        self.tasks.append(t)
        return t

    async def receive(self, ch, inc):
        self.received.append(inc)

    async def say(self, ch, chat, md, *, thread=None, silent=False, bind=None, regone=True, **kw):
        s = await ch.send(chat, md, thread=thread, silent=silent)
        return [s] if s else []

    async def settle(self):
        for _ in range(5):
            await asyncio.sleep(0)
        pending = [t for t in self.tasks if not t.done()]
        if pending:
            await asyncio.wait(pending, timeout=0.3)


class FakeStdin:
    def __init__(self, proc):
        self.proc = proc

    def write(self, b: bytes) -> None:
        req = json.loads(b)
        self.proc.requests.append(req)
        res = self.proc.handler(req)
        if res is not None:
            self.proc.feed({"jsonrpc": "2.0", "id": req["id"], **res})

    async def drain(self) -> None:
        pass

    def close(self) -> None:
        self.proc.end(0)


class FakeProc:
    def __init__(self, handler):
        self.stdout = asyncio.StreamReader()
        self.stderr = None
        self.returncode = None
        self.requests: list[dict] = []
        self.handler = handler
        self.stdin = FakeStdin(self)

    def feed(self, obj: dict) -> None:
        self.stdout.feed_data((json.dumps(obj) + "\n").encode())

    def end(self, code: int) -> None:
        if self.returncode is None:
            self.returncode = code
            self.stdout.feed_eof()

    async def wait(self) -> int:
        while self.returncode is None:
            await asyncio.sleep(0.01)
        return self.returncode

    def kill(self) -> None:
        self.end(-9)

    def calls(self, method: str) -> list[dict]:
        return [r["params"] for r in self.requests if r["method"] == method]


class Groups:
    """signal-cli's groups: updateGroup creates / renames / removes members, quitGroup leaves, send needs membership."""

    def __init__(self):
        self.groups: dict[str, dict] = {}
        self.n = 0
        self.ts = 5000

    def __call__(self, req: dict):
        m, p = req["method"], req["params"]
        gid = p.get(sig.RPC_GROUP_ID)
        if m == "updateGroup" and not gid:
            self.n += 1
            gid = f"R3JvdXA{self.n}="
            self.groups[gid] = {"id": gid, "name": p.get(sig.RPC_NAME), "isMember": True,
                                "members": [{"number": x} for x in p.get(sig.RPC_MEMBERS) or []]}
            return {"result": {"groupId": gid, "timestamp": 1}}
        if gid and isinstance(gid, str) and (gid not in self.groups or not self.groups[gid]["isMember"]):
            return {"error": {"code": -1, "message": f"Failed to send message: You're not a member of the group {gid}"}}
        if m == "updateGroup":
            g = self.groups[gid]
            if sig.RPC_NAME in p:
                g["name"] = p[sig.RPC_NAME]
            drop = set(p.get(sig.RPC_REMOVE) or [])
            g["members"] = [x for x in g["members"] if x["number"] not in drop]
            return {"result": {"timestamp": 2}}
        if m == "quitGroup":
            self.groups[gid]["isMember"] = False
            return {"result": {"timestamp": 3}}
        if m == "listGroups":
            want = set(gid or [])
            return {"result": [g for g in self.groups.values() if not want or g["id"] in want]}
        if m == "send":
            self.ts += 1
            return {"result": {"timestamp": self.ts, "results": []}}
        return {"result": {}}


def _setup(owners: list[str], acct: dict, home: str, places: str | None = None, mode: str = "threads"):
    opts = {"mode": acct["mode"], **({"places": places} if places else {})}
    store.update("signal", enabled=True, options=opts, owners=owners, home=home, mode=mode)
    store.change("signal", lambda d: d.__setitem__("account", acct))


@pytest.fixture
def own(mx):
    """The owner's own account linked (Note to Self): its session groups have no other member."""
    _setup([ACI], {"number": ME, "aci": ACI, "mode": "link"}, ME)
    core = FakeCore()
    return core, sig.SignalChannel(core)


@pytest.fixture
def bot(mx):
    """A dedicated number (register): the owner Ann is another account, a member of every session group."""
    _setup([ANN_UUID], {"number": BOT, "aci": BOT_ACI, "mode": "register"}, ANN_UUID)
    core = FakeCore()
    return core, sig.SignalChannel(core)


def attach(ch, handler) -> FakeProc:
    proc = FakeProc(handler)
    ch._proc = proc
    ch.core.spawn(ch._read(proc))
    return proc


def env(data=None, *, src=ANN, uuid=ANN_UUID, name="Ann", sync=None) -> dict:
    e = {"source": src, "sourceNumber": src, "sourceUuid": uuid, "sourceName": name, "sourceDevice": 1,
         "timestamp": (data or sync or {}).get("timestamp", 1700)}
    if data is not None:
        e["dataMessage"] = data
    if sync is not None:
        e["syncMessage"] = {"sentMessage": sync}
    return e


def receive(proc: FakeProc, e: dict, account: str = ME) -> None:
    proc.feed({"jsonrpc": "2.0", "method": "receive", "params": {"account": account, "envelope": e}})


# ---- caps and the option -------------------------------------------------------------------------------------------
def test_places_option_drives_caps_and_place_kind(own):
    _, ch = own
    assert (ch.places, ch.place_kind, ch.caps.threads, ch.caps.rooms, ch.caps.max_threads) == \
        ("groups", "groups", True, True, sig.MAX_GROUPS)
    store.update("signal", options={"mode": "link", "places": "none"})
    assert (ch.places, ch.place_kind, ch.caps.threads) == ("none", "", False)
    store.update("signal", options={"mode": "link", "places": "bogus"})
    assert ch.places == "groups"
    f = {x.key: x for x in sig.SignalChannel.fields()}["places"]
    assert (f.kind, f.options, f.secret, f.required) == ("select", ["groups", "none"], False, False)


def test_space_is_a_fixed_key(own):
    _, ch = own
    assert run(ch.space(ME)) == sig.SPACE == "signal:sessions"
    assert ch.place_link(sig.SPACE, "group:x") == ""


def test_group_names_fit_signals_32_characters():
    assert sig._group_name("acme/blog · Write the post") == "acme/blog · Write the post"
    long = sig._group_name("🚀 acme/website-redesign · Fix the checkout page totals")
    assert long.startswith("🚀 Fix the checkout") and len(long) <= sig.GROUP_NAME_MAX
    cut = sig._group_name("x" * 50)
    assert len(cut) == sig.GROUP_NAME_MAX and cut.endswith("…")


# ---- create / rename / close -------------------------------------------------------------------------------------
def test_own_account_group_has_no_other_member_and_closing_leaves_it(own):
    _, ch = own

    async def go():
        g = Groups()
        proc = attach(ch, g)
        place = await ch.new_thread(sig.SPACE, "acme/blog · Draft", None, about="acme/blog · https://x/s/1")
        create = proc.calls("updateGroup")[0]
        assert place == "group:R3JvdXA1=" and create["account"] == ME
        assert sig.RPC_MEMBERS not in create and create[sig.RPC_NAME] == "acme/blog · Draft"
        assert create[sig.RPC_ABOUT] == "acme/blog · https://x/s/1" and create[sig.RPC_ADD_PERM] == "only-admins"
        sent = await ch.send(sig.SPACE, "hello", thread=place)
        assert (sent.chat, sent.thread) == (sig.SPACE, place)
        assert proc.calls("send")[-1][sig.RPC_GROUP_ID] == "R3JvdXA1=" and "recipient" not in proc.calls("send")[-1]
        await ch.rename_thread(sig.SPACE, place, "acme/blog · Final")
        assert g.groups["R3JvdXA1="]["name"] == "acme/blog · Final"
        await ch.typing(sig.SPACE, place)                  # nobody else in the group: no "typing…"
        assert not proc.calls("sendTyping")
        await ch.close_thread(sig.SPACE, place)
        assert not proc.calls("updateGroup")[-1].get(sig.RPC_REMOVE)
        assert proc.calls("quitGroup")[-1] == {"account": ME, sig.RPC_GROUP_ID: "R3JvdXA1=", sig.RPC_DELETE: True}
        await ch.close_thread(sig.SPACE, place)            # already gone: not an error
        proc.end(0)
    run(go())


def test_dedicated_number_group_has_the_owner_and_closing_removes_them_first(bot):
    _, ch = bot

    async def go():
        g = Groups()
        proc = attach(ch, g)
        place = await ch.new_thread(sig.SPACE, "acme/blog · Draft")
        assert proc.calls("updateGroup")[0][sig.RPC_MEMBERS] == [ANN_UUID]
        await ch.typing(sig.SPACE, place)
        assert proc.calls("sendTyping")[-1] == {"account": BOT, sig.RPC_GROUP_ID: place[6:]}
        await ch.close_thread(sig.SPACE, place)
        methods = [r["method"] for r in proc.requests if r["method"] in ("updateGroup", "quitGroup")]
        assert methods == ["updateGroup", "updateGroup", "quitGroup"]
        assert proc.calls("updateGroup")[-1][sig.RPC_REMOVE] == [ANN_UUID]
        proc.end(0)
    run(go())


def test_place_operations_while_signal_cli_restarts_are_retried_later(own):
    _, ch = own
    for coro in (ch.new_thread(sig.SPACE, "x"), ch.rename_thread(sig.SPACE, "group:a", "y"),
                 ch.close_thread(sig.SPACE, "group:a")):
        with pytest.raises(ChannelError) as e:
            run(coro)
        assert e.value.code == "network"                   # in sync.SLOW: the place is not forgotten


def test_the_space_without_a_place_goes_to_the_home_conversation(own):
    _, ch = own

    async def go():
        proc = attach(ch, Groups())
        s = await ch.send(sig.SPACE, "report")
        assert proc.calls("send")[-1].get("noteToSelf") is True and (s.chat, s.thread) == (sig.SPACE, None)
        proc.end(0)
    run(go())


def test_a_rate_limit_stops_the_pass(own):
    _, ch = own

    async def go():
        proc = attach(ch, lambda req: {"error": {"code": -5, "message": "Rate limit exceeded: 413"}})
        with pytest.raises(ChannelError) as e:
            await ch.new_thread(sig.SPACE, "x")
        assert e.value.code == "rate_limited" and e.value.code in msync.SLOW
        proc.end(0)
    run(go())


# ---- gone --------------------------------------------------------------------------------------------------------
def test_sending_to_a_group_left_is_thread_gone_but_a_plain_group_keeps_its_refusal(bot):
    _, ch = bot

    async def go():
        g = Groups()
        proc = attach(ch, g)
        place = await ch.new_thread(sig.SPACE, "a/b · c")
        g.groups[place[6:]]["isMember"] = False
        for coro in (ch.send(sig.SPACE, "hi", thread=place), ch.rename_thread(sig.SPACE, place, "new")):
            with pytest.raises(ChannelError) as e:
                await coro
            assert e.value.code == "thread_gone"
        with pytest.raises(ChannelError) as e:              # simple mode, a group that is not a place: as before
            await ch.send("group:Other=", "hi")
        assert e.value.code == "refused"
        proc.end(0)
    run(go())


def test_the_owner_leaving_a_group_is_reported_to_the_sync(bot):
    core, ch = bot

    async def go():
        g = Groups()
        proc = attach(ch, g)
        place = await ch.new_thread(sig.SPACE, "a/b · c")
        store.set_thread("signal", "s1", sig.SPACE, place, "a/b · c")
        g.groups[place[6:]]["members"] = []                # Ann left the group on her phone
        receive(proc, env({"timestamp": 1800, "groupInfo": {"groupId": place[6:], "type": "UPDATE", "revision": 3}}),
                account=BOT)
        await core.settle()
        await core.settle()
        assert core.sync.gone == [("signal", place)] and not core.received
        assert proc.calls("quitGroup")                     # the bot leaves the empty group too
        proc.end(0)
    run(go())


def test_an_update_of_a_group_still_ours_changes_nothing(bot):
    core, ch = bot

    async def go():
        proc = attach(ch, Groups())
        place = await ch.new_thread(sig.SPACE, "a/b · c")
        store.set_thread("signal", "s1", sig.SPACE, place, "a/b · c")
        receive(proc, env({"timestamp": 1801, "groupInfo": {"groupId": place[6:], "type": "UPDATE"}}), account=BOT)
        await core.settle()
        assert proc.calls("listGroups") and core.sync.gone == [] and not proc.calls("quitGroup")
        proc.end(0)
    run(go())


# ---- receiving in a place ----------------------------------------------------------------------------------------
def test_owner_writes_in_a_session_group_of_their_own_account_as_sync(own):
    _, ch = own
    store.set_thread("signal", "s1", sig.SPACE, "group:R3JvdXA1=", "a/b · c")
    mine = {"timestamp": 1900, "message": "go on", "groupInfo": {"groupId": "R3JvdXA1=", "type": "DELIVER"}}
    inc, vote = ch._map(env(src=ME, uuid=ACI, name="Me", sync=mine))
    assert vote is None
    assert (inc.chat, inc.thread, inc.user, inc.text, inc.private, inc.mentioned) == \
        (sig.SPACE, "group:R3JvdXA1=", ACI, "go on", False, True)
    assert store.sid_of_thread("signal", inc.chat, inc.thread) == "s1"
    other = {**mine, "groupInfo": {"groupId": "RmFtaWx5=", "type": "DELIVER"}}
    assert ch._map(env(src=ME, uuid=ACI, sync=other)) is None          # the owner's family group: never read
    assert ch._map(env(src=ANN, uuid=ANN_UUID, sync=mine)) is None     # a sync only comes from the account


def test_owner_writes_in_a_session_group_of_a_dedicated_number(bot):
    _, ch = bot
    store.set_thread("signal", "s1", sig.SPACE, "group:R3JvdXA1=", "a/b · c")
    data = {"timestamp": 1901, "message": "and the tests?", "groupInfo": {"groupId": "R3JvdXA1=", "type": "DELIVER"},
            "quote": {"id": 1850, "text": "done"}}
    inc, _ = ch._map(env(data))
    assert (inc.chat, inc.thread, inc.user, inc.private, inc.mentioned, inc.reply_to) == \
        (sig.SPACE, "group:R3JvdXA1=", ANN_UUID, False, True, "1850")
    assert ch._allowed(inc)
    plain = {**data, "groupInfo": {"groupId": "T3RoZXI=", "type": "DELIVER"}}
    inc2, _ = ch._map(env(plain))                                       # another group: mention rules as before
    assert (inc2.chat, inc2.thread, inc2.mentioned) == ("group:T3RoZXI=", None, False)


def test_a_reply_in_a_place_quotes_the_message_answered(bot):
    _, ch = bot
    store.set_thread("signal", "s1", sig.SPACE, "group:R3JvdXA1=", "a/b · c")

    async def go():
        proc = attach(ch, Groups())
        ch._places.add("group:R3JvdXA1=")
        g = Groups()
        g.groups["R3JvdXA1="] = {"id": "R3JvdXA1=", "isMember": True, "members": []}
        proc.handler = g
        inc, _ = ch._map(env({"timestamp": 1902, "message": "?", "groupInfo": {"groupId": "R3JvdXA1="}}))
        await ch.send(inc.chat, "answer", thread=inc.thread, reply_to=inc.msg_id)
        p = proc.calls("send")[-1]
        assert (p["quoteTimestamp"], p["quoteAuthor"], p[sig.RPC_GROUP_ID]) == (1902, ANN_UUID, "R3JvdXA1=")
        proc.end(0)
    run(go())


# ---- the real sync engine ----------------------------------------------------------------------------------------
def test_one_sync_pass_opens_renames_and_closes_groups(bot, monkeypatch):
    core, ch = bot
    core.channels = {"signal": ch}
    sessions = {"s1": {"id": "s1", "title": "Draft", "path": "acme/blog", "updated": time.time()}}

    class Svc:
        @staticmethod
        def get_session(sid):
            return sessions.get(sid)

        @staticmethod
        def session_exists(sid):
            return sid in sessions

    monkeypatch.setattr(msync, "_service", lambda: Svc)
    monkeypatch.setattr(msync, "open_sessions", lambda limit: [s for s in sessions.values() if not s.get("archived")])
    monkeypatch.setattr(msync, "label", lambda s: f"{s['path']} · {s['title']}")
    monkeypatch.setattr(msync, "web_url", lambda sid: "")
    monkeypatch.setattr(msync, "w", lambda key, lang, **kw: f"{key} {kw}")
    s = msync.Sync(core)

    async def go():
        g = Groups()
        proc = attach(ch, g)
        res = await s.sync_app("signal")
        assert res["created"] == 1 and not res["error"]
        t = store.threads("signal")["s1"]
        assert t["chat"] == sig.SPACE and t["thread"].startswith("group:") and t.get("kind") == "groups"
        assert proc.calls("send")[0][sig.RPC_GROUP_ID] == t["thread"][6:]     # the intro, in the group
        sessions["s1"]["title"] = "Final"
        store.set_thread("signal", "s1", t["chat"], t["thread"], t["title"], 0)
        assert (await s.sync_app("signal"))["renamed"] == 1
        assert g.groups[t["thread"][6:]]["name"] == "acme/blog · Final"
        sessions["s1"]["archived"] = True
        assert (await s.sync_app("signal"))["closed"] == 1
        assert store.threads("signal") == {} and g.groups[t["thread"][6:]]["isMember"] is False
        proc.end(0)
    run(go())


def test_choosing_none_closes_nothing_by_itself_and_turns_places_off(bot):
    _, ch = bot
    store.update("signal", options={"mode": "register", "places": "none"})
    assert not msync.places_on(ch)
