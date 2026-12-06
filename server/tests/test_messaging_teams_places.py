"""Teams session places (modes threads / mirror): "posts" (a post per session in one team channel) and "channels" (a
channel per session, made with Microsoft Graph). No real network: httpx.MockTransport plays Microsoft."""
from __future__ import annotations

import asyncio
import io
import json
import time
import zipfile

import httpx
import pytest

from maxxing.messaging import store
from maxxing.messaging import sync as msync
from maxxing.messaging.base import ChannelError
from maxxing.messaging.channels import teams
from tests.test_messaging_teams import (  # noqa: F401 (fixture)
    APP,
    CHAN,
    SVC,
    E,
    FakeCore,
    N,
    _uint,
    activity,
    hook,
    tm,
)

GROUP = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
TEAMID = "19:team@thread.tacv2"
OWNER = "aad-user"


class Microsoft:
    """Login, Bot Connector and Graph, with switches for the failures."""

    def __init__(self):
        self.calls: list[httpx.Request] = []
        self.taken: set[str] = set()          # channel names already used in the team
        self.gone: set[str] = set()           # deleted channels / posts
        self.graph_status = 0                 # forced Graph status (403: permissions not accepted)
        self.n = 0

    def __call__(self, req: httpx.Request) -> httpx.Response:
        self.calls.append(req)
        self.n += 1
        path = req.url.raw_path.decode()
        if req.url.host == "login.test":
            return httpx.Response(200, json={"access_token": f"tok-{req.content.decode().count('graph')}",
                                             "expires_in": 3599})
        if req.url.host == "graph.test":
            if self.graph_status:
                return httpx.Response(self.graph_status, json={"error": {"code": "Forbidden", "message": "no"}})
            if req.method == "POST":
                name = json.loads(req.content)["displayName"]
                if name in self.taken:
                    return httpx.Response(400, json={"error": {"code": "NameAlreadyExists",
                                                               "message": "Channel name already existed"}})
                self.taken.add(name)
                return httpx.Response(201, json={"id": f"19:ch{self.n}@thread.tacv2", "displayName": name})
            chan = path.rsplit("/", 1)[-1]
            if any(g.replace(":", "%3A").replace("@", "%40") == chan for g in self.gone):
                return httpx.Response(404, json={"error": {"code": "NotFound", "message": "Channel not found"}})
            return httpx.Response(204 if req.method == "DELETE" else 200, json={})
        if req.url.host == "smba.trafficmanager.net":
            if "/v3/teams/" in path:
                return httpx.Response(200, json={"id": TEAMID, "name": "Mine", "aadGroupId": GROUP})
            if any(g.replace(":", "%3A").replace("@", "%40").replace(";", "%3B").replace("=", "%3D") in path
                   for g in self.gone):
                return httpx.Response(404, json={"error": {"code": "ConversationNotFound", "message": "gone"}})
            return httpx.Response(200, json={"id": f"m{self.n}"})
        return httpx.Response(404)


@pytest.fixture
def ms(tm, monkeypatch):
    ch, core, _ = tm
    net = Microsoft()
    monkeypatch.setattr(teams.TeamsChannel, "transport", httpx.MockTransport(net))
    monkeypatch.setenv("MAXXING_TEAMS_GRAPH", "https://graph.test/v1.0")
    teams._keys.update(at=time.time(), tried=time.time(), keys={"k1": {
        "kty": "RSA", "kid": "k1", "n": _uint(N), "e": _uint(E), "endorsements": ["msteams"]}})
    store.update("teams", owners=[OWNER], home="a:personal1", mode="threads")
    return ch, core, net


def _opts(**kw):
    store.update("teams", options={"app_id": APP, "tenant_id": "t1", **kw})


def _in_channel(ch, core, conv=f"{CHAN};messageid=1699", user=OWNER, mention=True, team=None, text="hi bot"):
    ents = [{"type": "mention", "text": "<at>Harness</at>", "mentioned": {"id": f"28:{APP}"}}] if mention else []
    act = activity(text=("<at>Harness</at> " if mention else "") + text, entities=ents,
                   **{"from": {"id": "29:u", "aadObjectId": user, "name": "Ada"}},
                   conversation={"id": conv, "conversationType": "channel"},
                   channelData={"team": team or {"id": TEAMID}, "channel": {"id": conv.split(";")[0]}})
    act["id"] = f"act{len(core.received)}{conv}{text}"
    asyncio.run(hook(ch, core, act))


# ---- options --------------------------------------------------------------------------------------
def test_option_drives_caps_place_kind_and_manifest(ms):
    ch, _, _ = ms
    assert ch.place_kind == "posts" and ch.caps.threads and not ch.caps.rooms
    assert teams.TeamsChannel.caps.rooms is False                      # read on the class: the default
    m = teams.manifest(APP)
    assert [p["name"] for p in m["authorization"]["permissions"]["resourceSpecific"]] == ["ChannelMessage.Read.Group"]
    assert m["webApplicationInfo"]["id"] == APP
    _opts(places="channels")
    assert ch.place_kind == "channels" and ch.caps.rooms and ch.caps.max_threads == teams.MAX_CHANNELS
    z = zipfile.ZipFile(io.BytesIO(ch.manifest_zip()))
    rsc = [p["name"] for p in json.loads(z.read("manifest.json"))["authorization"]["permissions"]["resourceSpecific"]]
    assert set(teams.RSC_CHANNELS) <= set(rsc)
    _opts(places="nonsense")
    assert ch.place_kind == "posts"
    f = {x.key: x for x in teams.TeamsChannel.fields()}
    assert f["places"].kind == "select" and f["places"].options == ["posts", "channels"] and not f["places"].required
    assert not f["channel"].required and not f["channel"].secret


def test_parse_channel_and_channel_names():
    link = ("https://teams.microsoft.com/l/channel/19%3aAbC123%40thread.tacv2/General?groupId="
            f"{GROUP.upper()}&tenantId=t1")
    assert teams.parse_channel(link) == ("19:AbC123@thread.tacv2", GROUP)
    assert teams.parse_channel("19:x@thread.skype") == ("19:x@thread.skype", "")
    assert teams.parse_channel("nothing") == ("", "")
    name = teams.channel_name("🚀 acme/blog · Fix #12: a/b? \"quotes\" & more...")
    assert not set(name) & set("~#%&*{}+/\\:<>?|'\",") and ".." not in name and not name.endswith(".")
    assert name.startswith("🚀 acme - blog")
    assert len(teams.channel_name("x" * 80, " (2)")) == 50 and teams.channel_name("x" * 80, " (2)").endswith(" (2)")
    assert teams.channel_name("___...") == "session"


# ---- posts ----------------------------------------------------------------------------------------
def test_no_space_until_an_owner_writes_in_a_channel(ms):
    ch, core, _ = ms
    with pytest.raises(ChannelError) as e:
        asyncio.run(ch.space("a:personal1"))
    assert e.value.code == "no_space" and "mention it once" in str(e.value)
    _in_channel(ch, core, user="someone-else")                         # not an owner: not the space
    with pytest.raises(ChannelError):
        asyncio.run(ch.space("a:personal1"))
    _in_channel(ch, core)
    assert asyncio.run(ch.space("a:personal1")) == CHAN
    assert store.load("teams")["space"]["chat"] == CHAN


def test_option_channel_is_the_space_with_the_known_service_url(ms):
    ch, core, net = ms
    asyncio.run(hook(ch, core, activity()))                            # the personal chat: its serviceUrl
    _opts(channel="https://teams.microsoft.com/l/channel/19%3aopt%40thread.tacv2/X?groupId=" + GROUP)
    assert asyncio.run(ch.space("a:personal1")) == "19:opt@thread.tacv2"
    asyncio.run(ch.send("19:opt@thread.tacv2", "intro"))
    assert str(net.calls[-1].url).startswith(SVC.rstrip("/") + "/v3/conversations/19%3Aopt%40thread.tacv2/activities")


def test_post_place_rename_close_and_gone(ms):
    ch, core, net = ms
    _in_channel(ch, core)
    space = asyncio.run(ch.space("a:personal1"))
    first = asyncio.run(ch.send(space, "intro"))                       # what the sync posts first
    assert first.thread is None and "messageid" not in net.calls[-1].url.raw_path.decode()
    root = asyncio.run(ch.new_thread(space, "acme/blog · Old", first, about="acme/blog · https://hm/s/1"))
    assert root == first.msg_id
    asyncio.run(ch.rename_thread(space, root, "acme/blog · New"))
    put = net.calls[-1]
    assert put.method == "PUT" and put.url.raw_path.decode().endswith(f"%3Bmessageid%3D{root}/activities/{root}")
    assert json.loads(put.content)["text"] == "**acme/blog · New**\n\nacme/blog · https://hm/s/1"
    asyncio.run(ch.close_thread(space, root))
    assert json.loads(net.calls[-1].content)["text"] == "📦 **acme/blog · New** (archived)"
    assert root not in (store.load("teams").get("posts") or {})
    # a deleted post: rename -> thread_gone, a send in it -> thread_gone (the core opens a new place)
    root2 = asyncio.run(ch.new_thread(space, "t2", asyncio.run(ch.send(space, "intro2"))))
    net.gone.add(f"{CHAN};messageid={root2}")
    with pytest.raises(ChannelError) as e:
        asyncio.run(ch.rename_thread(space, root2, "t3"))
    assert e.value.code == "thread_gone"
    with pytest.raises(ChannelError) as e:
        asyncio.run(ch.send(space, "answer", thread=root2))
    assert e.value.code == "thread_gone"
    asyncio.run(ch.close_thread(space, root2))                         # already gone: no error


def test_a_users_post_is_never_edited(ms):
    """A post started by the owner (a mention in a new post) becomes a session place: Teams refuses edits of it."""
    ch, core, net = ms
    _in_channel(ch, core)
    n = len(net.calls)
    asyncio.run(ch.rename_thread(CHAN, "1699", "new"))
    asyncio.run(ch.close_thread(CHAN, "1699"))
    assert len(net.calls) == n


def test_reply_in_a_post_without_mention_carries_its_thread(ms):
    ch, core, _ = ms
    _in_channel(ch, core, conv=f"{CHAN};messageid=root9", mention=False, text="go on")
    inc = core.received[-1]
    assert (inc.chat, inc.thread, inc.mentioned, inc.private, inc.text) == (CHAN, "root9", False, False, "go on")


# ---- channels -------------------------------------------------------------------------------------
def _channels(ch, core):
    _opts(places="channels")
    _in_channel(ch, core)                                              # team id only, no aadGroupId
    return asyncio.run(ch.space("a:personal1"))


def test_channels_space_resolves_the_team_group(ms):
    ch, core, net = ms
    assert _channels(ch, core) == f"team:{GROUP}"
    assert any("/v3/teams/19%3Ateam%40thread.tacv2" in r.url.raw_path.decode() for r in net.calls)
    n = len(net.calls)
    assert asyncio.run(ch.space("a:personal1")) == f"team:{GROUP}"     # resolved once
    assert len(net.calls) == n
    # a group id in the activity: no lookup
    _opts(places="channels", channel=f"https://teams.microsoft.com/l/channel/19%3aq%40thread.tacv2/Q?groupId={GROUP}")
    assert asyncio.run(ch.space("a:personal1")) == f"team:{GROUP}" and len(net.calls) == n


def test_channel_place_create_send_receive_rename_close(ms):
    ch, core, net = ms
    space = _channels(ch, core)
    chan = asyncio.run(ch.new_thread(space, "🚀 acme/blog · Fix: x", about="acme/blog · https://hm/s/1"))
    post = net.calls[-1]
    assert post.method == "POST" and post.url.path == f"/v1.0/teams/{GROUP}/channels"
    assert post.headers["authorization"].startswith("Bearer tok-")
    body = json.loads(post.content)
    assert body == {"displayName": "🚀 acme - blog · Fix x", "description": "acme/blog · https://hm/s/1",
                    "membershipType": "standard", "layoutType": "chat"}
    # the sync posts in it: the Bot Connector, on the team's serviceUrl, the channel as the conversation
    sent = asyncio.run(ch.send(space, "intro", thread=chan))
    assert sent.chat == space and sent.thread == chan
    q = chan.replace(":", "%3A").replace("@", "%40")
    assert str(net.calls[-1].url) == f"{SVC.rstrip('/')}/v3/conversations/{q}/activities"
    assert asyncio.run(ch.edit(sent, "edited")) and net.calls[-1].url.raw_path.decode().endswith(f"{q}/activities/{sent.msg_id}")
    asyncio.run(ch.typing(space, chan))
    # a message in the channel, any post, no mention: the place itself
    store.set_thread("teams", "s1", space, chan, "t", None, "channels")
    _in_channel(ch, core, conv=f"{chan};messageid=777", mention=False, text="more")
    inc = core.received[-1]
    assert (inc.chat, inc.thread, inc.mentioned, inc.private) == (space, chan, True, False)
    assert store.load("teams")["space"]["chat"] == CHAN                 # a session's channel never becomes the space
    asyncio.run(ch.rename_thread(space, chan, "acme/blog · Renamed"))
    assert net.calls[-1].method == "PATCH" and json.loads(net.calls[-1].content) == {"displayName": "acme - blog · Renamed"}
    asyncio.run(ch.close_thread(space, chan))
    assert net.calls[-1].method == "DELETE" and net.calls[-1].url.path.endswith(f"/channels/{chan}")


def test_channel_name_taken_gets_a_suffix(ms):
    ch, core, net = ms
    space = _channels(ch, core)
    net.taken.add("acme - blog · Same")
    asyncio.run(ch.new_thread(space, "acme/blog · Same"))
    assert json.loads(net.calls[-1].content)["displayName"] == "acme - blog · Same (2)"


def test_channel_gone_and_forbidden(ms):
    ch, core, net = ms
    space = _channels(ch, core)
    chan = asyncio.run(ch.new_thread(space, "t"))
    net.gone.add(chan)
    for call in (ch.rename_thread(space, chan, "u"), ch.send(space, "x", thread=chan)):
        with pytest.raises(ChannelError) as e:
            asyncio.run(call)
        assert e.value.code == "thread_gone"
    asyncio.run(ch.close_thread(space, chan))                          # already gone: fine
    net.graph_status = 403
    with pytest.raises(ChannelError) as e:
        asyncio.run(ch.new_thread(space, "t"))
    assert e.value.code == "forbidden" and "Channel.Create.Group" in str(e.value)


def test_channel_deleted_by_hand_calls_place_gone(ms):
    ch, core, _ = ms
    gone = []

    class Sync:
        async def place_gone(self, cid, place):
            gone.append((cid, place))
    core.sync = Sync()
    store.set_thread("teams", "s1", f"team:{GROUP}", "19:dead@thread.tacv2", "t", None, "channels")
    act = activity(type="conversationUpdate", conversation={"id": TEAMID, "conversationType": "channel"},
                   channelData={"eventType": "channelDeleted", "channel": {"id": "19:dead@thread.tacv2"},
                                "team": {"id": TEAMID}})
    asyncio.run(_hook_and_drain(ch, core, act))
    assert gone == [("teams", "19:dead@thread.tacv2")]
    act["channelData"]["channel"]["id"] = "19:other@thread.tacv2"      # not ours: nothing
    asyncio.run(_hook_and_drain(ch, core, act))
    assert len(gone) == 1


async def _hook_and_drain(ch, core, act):
    from tests.test_messaging_teams import claims, sign
    status, _ = await ch.on_webhook("POST", {"authorization": f"Bearer {sign(claims())}"}, {}, json.dumps(act).encode())
    assert status == 200
    await asyncio.sleep(0)
    for t in list(core.tasks):
        await t


# ---- with the real sync ---------------------------------------------------------------------------
class SyncCore(FakeCore):
    def __init__(self):
        super().__init__()
        self.channels = {}
        self.loop = None

    async def say(self, ch, chat, md, *, thread=None, silent=False, bind=None, regone=True, **kw):
        s = await ch.send(chat, md, thread=thread, silent=silent)
        return [s] if s else []


@pytest.mark.parametrize("places", ["posts", "channels"])
def test_sync_opens_renames_and_switches_places(ms, monkeypatch, places):
    ch, _, net = ms
    core = SyncCore()
    ch.core = core
    core.channels["teams"] = ch
    sessions = [{"id": "s1", "title": "One", "path": "acme/blog", "updated": 9e9}]
    monkeypatch.setattr(msync, "open_sessions", lambda limit: list(sessions))
    monkeypatch.setattr(msync, "label", lambda s: f"acme/blog · {s['title']}")
    monkeypatch.setattr(msync, "topic_label", lambda p: p)
    monkeypatch.setattr(msync, "web_url", lambda sid: "")
    _opts(places=places)
    _in_channel(ch, core)
    sync = msync.Sync(core)
    res = asyncio.run(sync.sync_app("teams"))
    t = store.thread_of("teams", "s1")
    assert res["created"] == 1 and t["kind"] == places
    assert (t["chat"] == f"team:{GROUP}") == (places == "channels")
    sessions[0]["title"] = "Two"
    asyncio.run(sync.sync_app("teams"))
    assert net.calls[-1].method == ("PATCH" if places == "channels" else "PUT")
    # the other kind chosen: the place is closed and a new one opened
    other = "posts" if places == "channels" else "channels"
    _opts(places=other)
    res = asyncio.run(sync.sync_app("teams"))
    assert res["created"] == 1 and store.thread_of("teams", "s1")["kind"] == other
    assert any(r.method == ("DELETE" if places == "channels" else "PUT") for r in net.calls)
