"""Matrix session places (maxxing/messaging/channels/matrix.py, option "places") against the mock homeserver of
test_messaging_matrix: the space made once, one restricted room per session (rename, close, gone), messages written
in a room -> its space + room, forced encryption refused, threads mode (root edits, root redacted), the option
switched through the sync engine."""
from __future__ import annotations

import asyncio
import json
from urllib.parse import unquote

import httpx
import pytest

from maxxing.messaging import store
from maxxing.messaging import sync as msync
from maxxing.messaging.base import ChannelError, Sent
from maxxing.messaging.channels import matrix
from tests.test_messaging_matrix import ME, OWNER, StubCore, chan, hs, msg, room, run, sync  # noqa: F401

DM = "!dm:hs.test"
SPACE = "!space:hs.test"


class PlaceCore(StubCore):
    """A core with a sync double: records place_gone."""

    def __init__(self):
        super().__init__()
        self.gone: list[str] = []
        core = self

        class _Sync:
            async def place_gone(self, cid, place):
                core.gone.append(place)
        self.sync = _Sync()


def setup_places(hs, places="rooms", rooms=(SPACE, "!r1:hs.test", "!r2:hs.test", "!r3:hs.test"), enc=()):
    """Owners linked, mode threads; createRoom hands out `rooms` in order; `enc`: rooms the server encrypted."""
    store.update("matrix", owners=[OWNER], home=DM, mode="threads", options={"places": places})
    made = list(rooms)
    hs.answers[("POST", "/_matrix/client/v3/createRoom")] = lambda req: {"room_id": made.pop(0)}
    joined = {"joined": {ME: {}, OWNER: {"display_name": "Ann"}}}

    def get_room(req):
        path = unquote(req.url.path)
        if path.endswith("/state/m.room.encryption/"):
            rid = path.split("/rooms/")[1].split("/")[0]
            return (200, {"algorithm": "m.megolm.v1.aes-sha2"}) if rid in enc else (404, {"errcode": "M_NOT_FOUND"})
        return joined
    hs.answers[("GET", "/_matrix/client/v3/rooms/")] = get_room
    hs.answers[("PUT", "/_matrix/client/v3/rooms/")] = {"event_id": "$sent1"}


def calls(hs, method, part=""):
    return [(unquote(p), b) for m, p, b, _ in hs.calls if m == method and part in unquote(p)]


async def _let_run():
    for _ in range(5):
        await asyncio.sleep(0)


# ---- option, caps --------------------------------------------------------------------------------
def test_places_option_drives_caps_and_kind(hs):
    ch = chan()
    assert matrix.MatrixChannel.caps.rooms                      # class read (setup screen): the default
    assert ch.place_kind == "rooms" and ch.caps.rooms and ch.caps.threads
    store.update("matrix", options={"places": "threads"})
    assert ch.place_kind == "threads" and not ch.caps.rooms and ch.caps.threads
    store.update("matrix", options={"places": "bogus"})
    assert ch.place_kind == "rooms"
    f = [f for f in matrix.MatrixChannel.fields() if f.key == "places"][0]
    assert f.kind == "select" and f.options == ["rooms", "threads"] and not f.required and not f.secret


# ---- rooms ---------------------------------------------------------------------------------------
def test_space_made_once_owners_invited_once(hs):
    setup_places(hs)
    ch = chan()
    assert run(ch.space(DM)) == SPACE
    assert run(ch.space(DM)) == SPACE
    made = calls(hs, "POST", "/createRoom")
    assert len(made) == 1
    body = made[0][1]
    assert body["creation_content"] == {"type": "m.space"} and body["invite"] == [OWNER]
    assert body["preset"] == "private_chat" and body["visibility"] == "private" and body["name"] == "Harness Maxxing"
    assert store.load("matrix")["space"] == {"room": SPACE, "invited": [OWNER]}
    store.update("matrix", owners=[OWNER, "@bob:hs.test"])      # a second owner linked later: invited once
    run(ch.space(DM))
    run(ch.space(DM))
    inv = calls(hs, "POST", "/invite")
    assert len(inv) == 1 and inv[0][0] == f"/_matrix/client/v3/rooms/{SPACE}/invite"
    assert inv[0][1] == {"user_id": "@bob:hs.test"}


def test_threads_mode_space_is_the_home_room(hs):
    setup_places(hs, places="threads")
    assert run(chan().space(DM)) == DM and not calls(hs, "POST", "/createRoom")


def test_new_room_restricted_to_the_space_and_listed(hs):
    setup_places(hs)
    ch = chan()
    space = run(ch.space(DM))
    rid = run(ch.new_thread(space, "📁 p/t · Fix the bug", None, about="p/t · https://hm/sessions/s1"))
    assert rid == "!r1:hs.test"
    body = calls(hs, "POST", "/createRoom")[1][1]
    assert body["preset"] == "private_chat" and body["name"] == "📁 p/t · Fix the bug" and body["invite"] == [OWNER]
    assert body["topic"] == "p/t · https://hm/sessions/s1" and "room_version" not in body
    assert {"type": "m.space.parent", "state_key": SPACE, "content": {"via": ["hs.test"], "canonical": True}} \
        in body["initial_state"]
    rules = [e for e in body["initial_state"] if e["type"] == "m.room.join_rules"][0]["content"]
    assert rules == {"join_rule": "restricted", "allow": [{"type": "m.room_membership", "room_id": SPACE}]}
    child = calls(hs, "PUT", "/state/m.space.child/")
    assert child == [(f"/_matrix/client/v3/rooms/{SPACE}/state/m.space.child/{rid}",
                      {"via": ["hs.test"], "suggested": True})]


def test_old_default_room_version_asks_a_restricted_one(hs):
    setup_places(hs)
    hs.answers[("GET", "/_matrix/client/v3/capabilities")] = {"capabilities": {"m.room_versions": {
        "default": "6", "available": {"6": "stable", "9": "stable", "10": "stable", "11": "unstable"}}}}
    ch = chan()
    run(ch.new_thread(run(ch.space(DM)), "t", None))
    assert calls(hs, "POST", "/createRoom")[1][1]["room_version"] == "10"


def test_restricted_refused_falls_back_to_invite_only(hs):
    setup_places(hs)
    ch = chan()
    space = run(ch.space(DM))
    seen = []

    def create(req):
        body = json.loads(req.content)
        seen.append(body)
        if any(e["type"] == "m.room.join_rules" for e in body.get("initial_state", [])):
            return (400, {"errcode": "M_UNSUPPORTED_ROOM_VERSION", "error": "no"})
        return {"room_id": "!r9:hs.test"}
    hs.answers[("POST", "/_matrix/client/v3/createRoom")] = create
    assert run(ch.new_thread(space, "t", None)) == "!r9:hs.test"
    assert len(seen) == 2 and [e["type"] for e in seen[1]["initial_state"]] == ["m.space.parent"]


def test_room_creation_forbidden_says_what_to_do(hs):
    setup_places(hs)
    ch = chan()
    space = run(ch.space(DM))
    hs.answers[("POST", "/_matrix/client/v3/createRoom")] = (403, {"errcode": "M_FORBIDDEN", "error": "nope"})
    with pytest.raises(ChannelError) as e:
        run(ch.new_thread(space, "t", None))
    assert e.value.code == "forbidden" and "threads" in str(e.value)


def test_rate_limit_on_creation_stops_the_pass(hs):
    setup_places(hs)
    ch = chan()
    space = run(ch.space(DM))
    hs.answers[("POST", "/_matrix/client/v3/createRoom")] = (429, {"errcode": "M_LIMIT_EXCEEDED",
                                                                    "retry_after_ms": 120000})
    with pytest.raises(ChannelError) as e:
        run(ch.new_thread(space, "t", None))
    assert e.value.code == "rate_limited"                       # sync.SLOW: the next pass goes on


def test_forced_encryption_is_refused_cleanly(hs):
    setup_places(hs, enc=("!r1:hs.test",))
    ch = chan()
    space = run(ch.space(DM))
    with pytest.raises(ChannelError) as e:
        run(ch.new_thread(space, "t", None))
    assert e.value.code == "e2ee_forced" and "threads" in str(e.value)
    posts = [p for p, _ in calls(hs, "POST", "/rooms/!r1:hs.test/")]
    assert any(p.endswith("/leave") for p in posts) and any(p.endswith("/forget") for p in posts)
    n = len(calls(hs, "POST", "/createRoom"))
    with pytest.raises(ChannelError, match="encryption"):       # not tried again for a while: no room spam
        run(ch.space(DM))
    with pytest.raises(ChannelError):
        run(ch.new_thread(space, "t2", None))
    assert len(calls(hs, "POST", "/createRoom")) == n


def test_forced_encryption_seen_on_the_space(hs):
    setup_places(hs, enc=(SPACE,))
    with pytest.raises(ChannelError) as e:
        run(chan().space(DM))
    assert e.value.code == "e2ee_forced" and "space" not in store.load("matrix")


def test_send_edit_typing_go_to_the_room(hs):
    setup_places(hs)
    ch = chan()
    s = run(ch.send(SPACE, "<b>hi</b>", thread="!r1:hs.test", silent=True))
    assert s == Sent("$sent1", SPACE, "!r1:hs.test")
    put = calls(hs, "PUT", "/send/m.room.message/")[-1]
    assert put[0].startswith("/_matrix/client/v3/rooms/!r1:hs.test/send/")
    assert "m.relates_to" not in put[1] and put[1]["msgtype"] == "m.notice"
    assert run(ch.edit(s, "done"))
    assert calls(hs, "PUT", "/send/m.room.message/")[-1][0].startswith("/_matrix/client/v3/rooms/!r1:hs.test/")
    run(ch.typing(SPACE, "!r1:hs.test"))
    assert calls(hs, "PUT", "/typing/")[-1][0].startswith("/_matrix/client/v3/rooms/!r1:hs.test/typing/")
    run(ch.react(SPACE, "$sent1", "👀"))
    assert calls(hs, "PUT", "/send/m.reaction/")[-1][0].startswith("/_matrix/client/v3/rooms/!r1:hs.test/")


def test_send_into_a_room_the_bot_left_is_thread_gone(hs):
    setup_places(hs)
    hs.answers[("PUT", "/_matrix/client/v3/rooms/")] = (403, {"errcode": "M_FORBIDDEN", "error": "not in room"})
    with pytest.raises(ChannelError) as e:
        run(chan().send(SPACE, "hi", thread="!r1:hs.test"))
    assert e.value.code == "thread_gone"


def test_message_in_a_session_room_goes_to_its_session(hs):
    setup_places(hs)
    store.set_thread("matrix", "s1", SPACE, "!r1:hs.test", "t", None, "rooms")
    core = StubCore()
    ch = chan(core)
    run(ch.handle_sync(sync({"!r1:hs.test": room(msg("$m1", "hello"), count=2)})))
    inc = core.received[0]
    assert (inc.chat, inc.thread, inc.private, inc.mentioned, inc.text) == (SPACE, "!r1:hs.test", False, True, "hello")
    run(ch.handle_sync(sync({DM: room(msg("$m2", "in the dm"), count=2)})))   # the home room: unchanged
    assert (core.received[1].chat, core.received[1].thread, core.received[1].private) == (DM, None, True)


def test_rename_room_and_gone(hs):
    setup_places(hs)
    ch = chan()
    run(ch.rename_thread(SPACE, "!r1:hs.test", "p/t · New"))
    assert calls(hs, "PUT", "/state/m.room.name/") == [("/_matrix/client/v3/rooms/!r1:hs.test/state/m.room.name/",
                                                        {"name": "p/t · New"})]
    hs.answers[("PUT", "/_matrix/client/v3/rooms/")] = (403, {"errcode": "M_FORBIDDEN", "error": "not in room"})
    with pytest.raises(ChannelError) as e:
        run(ch.rename_thread(SPACE, "!r1:hs.test", "again"))
    assert e.value.code == "thread_gone"


def test_close_room_and_its_leave_is_no_news(hs):
    setup_places(hs)
    store.set_thread("matrix", "s1", SPACE, "!r1:hs.test", "t", None, "rooms")
    core = PlaceCore()
    ch = chan(core)
    run(ch.close_thread(SPACE, "!r1:hs.test"))
    seq = [(m, unquote(p).split("/v3")[1], b) for m, p, b, _ in hs.calls if m in ("PUT", "POST")]
    assert seq == [("PUT", f"/rooms/{SPACE}/state/m.space.child/!r1:hs.test", {}),
                   ("POST", "/rooms/!r1:hs.test/kick", {"user_id": OWNER, "reason": "Session closed"}),
                   ("POST", "/rooms/!r1:hs.test/leave", {}), ("POST", "/rooms/!r1:hs.test/forget", {})]

    async def go():
        await ch.handle_sync({"next_batch": "s3", "rooms": {"leave": {"!r1:hs.test": {}}}})
        await _let_run()
    run(go())
    assert core.gone == []


def test_close_room_already_gone_is_not_an_error(hs):
    setup_places(hs)
    hs.answers[("POST", "/_matrix/client/v3/rooms/")] = (403, {"errcode": "M_FORBIDDEN", "error": "not in room"})
    hs.answers[("PUT", "/_matrix/client/v3/rooms/")] = (403, {"errcode": "M_FORBIDDEN", "error": "not in room"})
    run(chan().close_thread(SPACE, "!r1:hs.test"))


def test_bot_kicked_or_room_deleted_is_place_gone(hs):
    setup_places(hs)
    store.set_thread("matrix", "s1", SPACE, "!r1:hs.test", "t", None, "rooms")
    core = PlaceCore()
    ch = chan(core)

    async def go():
        await ch.handle_sync({"next_batch": "s3", "rooms": {"leave": {"!r1:hs.test": {}, "!other:hs.test": {}}}})
        await _let_run()
    run(go())
    assert core.gone == ["!r1:hs.test"]


def test_space_deleted_is_made_again(hs):
    setup_places(hs)
    ch = chan(PlaceCore())
    run(ch.space(DM))
    run(ch.handle_sync({"next_batch": "s3", "rooms": {"leave": {SPACE: {}}}}))
    assert "space" not in store.load("matrix")
    assert run(ch.space(DM)) == "!r1:hs.test"                   # the next room id handed out: a new space


def _left(eid, prev, who=OWNER, membership="leave"):
    return {"type": "m.room.member", "event_id": eid, "sender": who, "state_key": who,
            "content": {"membership": membership}, "unsigned": {"prev_content": {"membership": prev}}}


def test_owner_leaving_the_room_is_place_gone_declining_is_not(hs):
    setup_places(hs)
    store.set_thread("matrix", "s1", SPACE, "!r1:hs.test", "t", None, "rooms")
    hs.answers[("GET", "/_matrix/client/v3/rooms/")] = {"joined": {ME: {}}}
    core = PlaceCore()
    ch = chan(core)

    async def go(ev):
        await ch.handle_sync(sync({"!r1:hs.test": room(ev, count=1)}))
        await _let_run()
    run(go(_left("$l0", "invite")))                             # a declined invite: may join from the space
    assert core.gone == [] and not calls(hs, "POST", "/leave")
    run(go(_left("$l1", "join")))
    assert core.gone == ["!r1:hs.test"]
    assert any(p.endswith("/rooms/!r1:hs.test/leave") for p, _ in calls(hs, "POST"))


# ---- threads -------------------------------------------------------------------------------------
ROOT_HTML = '🧵 <b>p/t · Old</b> · p/t<br/><a href="https://hm/sessions/s1">Open in the web UI</a>'


def test_threads_rename_and_close_edit_the_root(hs):
    setup_places(hs, places="threads")
    hs.answers[("GET", "/_matrix/client/v3/rooms/")] = {
        "type": "m.room.message", "sender": ME, "content": {"msgtype": "m.notice", "body": "x",
                                                              "format": "org.matrix.custom.html",
                                                              "formatted_body": ROOT_HTML}}
    ch = chan()
    assert run(ch.new_thread(DM, "t", Sent("$root", DM))) == "$root"
    run(ch.rename_thread(DM, "$root", "p/t · New <name>"))
    ed = calls(hs, "PUT", "/send/m.room.message/")[-1][1]
    assert ed["m.relates_to"] == {"rel_type": "m.replace", "event_id": "$root"}
    assert ed["m.new_content"]["msgtype"] == "m.notice"
    assert ed["m.new_content"]["formatted_body"] == ('🧵 <b>p/t · New &lt;name&gt;</b><br/>'
                                                     '<a href="https://hm/sessions/s1">Open in the web UI</a>')
    run(ch.close_thread(DM, "$root"))
    ed = calls(hs, "PUT", "/send/m.room.message/")[-1][1]
    assert ed["m.new_content"]["formatted_body"].startswith("📦 <b>p/t · Old</b> · p/t <i>(archived)</i><br/>")


def test_threads_root_deleted(hs):
    setup_places(hs, places="threads")
    hs.answers[("GET", "/_matrix/client/v3/rooms/")] = {"type": "m.room.message", "content": {},
                                                        "unsigned": {"redacted_because": {}}}
    ch = chan()
    with pytest.raises(ChannelError) as e:
        run(ch.rename_thread(DM, "$root", "x"))
    assert e.value.code == "thread_gone"
    run(ch.close_thread(DM, "$root"))                           # already gone: fine


def test_threads_root_redacted_in_sync_is_place_gone(hs):
    setup_places(hs, places="threads")
    store.set_thread("matrix", "s1", DM, "$root", "t", None, "threads")
    core = PlaceCore()
    ch = chan(core)
    red = {"type": "m.room.redaction", "event_id": "$x", "sender": OWNER, "redacts": "$root", "content": {}}
    other = {"type": "m.room.redaction", "event_id": "$y", "sender": OWNER, "content": {"redacts": "$other"}}

    async def go():
        await ch.handle_sync(sync({DM: room(red, other)}))
        await _let_run()
    run(go())
    assert core.gone == ["$root"]
    assert "m.room.redaction" in json.loads(matrix._filter(50))["room"]["timeline"]["types"]


def test_threads_message_keeps_the_home_room_and_root(hs):
    setup_places(hs, places="threads")
    core = StubCore()
    ch = chan(core)
    ev = msg("$m1", "hi", **{"m.relates_to": {"rel_type": "m.thread", "event_id": "$root", "is_falling_back": True,
                                              "m.in_reply_to": {"event_id": "$root"}}})
    run(ch.handle_sync(sync({DM: room(ev)})))
    assert (core.received[0].chat, core.received[0].thread) == (DM, "$root")


def test_place_links(hs):
    ch = chan()
    assert ch.place_link(SPACE, "!r1:hs.test") == "https://matrix.to/#/!r1%3Ahs.test?via=hs.test"
    assert ch.place_link(DM, "$ev") == "https://matrix.to/#/!dm%3Ahs.test/$ev?via=hs.test"


# ---- through the sync engine ---------------------------------------------------------------------
class SyncCore(PlaceCore):
    def __init__(self, ch_factory):
        super().__init__()
        self.loop = None
        self.channels = {}
        self.sync = msync.Sync(self)

    async def say(self, ch, chat, md, *, thread=None, silent=False, bind=None, regone=True, **kw):
        s = await ch.send(chat, md, thread=thread, silent=silent)
        return [s] if s else []


def test_switching_rooms_to_threads_closes_and_reopens(hs, monkeypatch):
    setup_places(hs)
    session = {"id": "s1", "title": "Fix", "path": "p/t", "updated": 9e9, "created": 0}
    monkeypatch.setattr(msync, "open_sessions", lambda limit: [session])
    monkeypatch.setattr(msync, "label", lambda s: "p/t · Fix")
    monkeypatch.setattr(msync, "topic_label", lambda p: "p/t")
    monkeypatch.setattr(msync, "web_url", lambda sid: "")
    monkeypatch.setattr(msync, "_lang", lambda: "en")
    core = SyncCore(None)
    ch = chan(core)
    core.channels["matrix"] = ch
    res = run(core.sync.sync_app("matrix"))
    assert res["created"] == 1 and not res["error"]
    t = store.thread_of("matrix", "s1")
    assert (t["chat"], t["thread"], t["kind"]) == (SPACE, "!r1:hs.test", "rooms")
    assert calls(hs, "PUT", "/send/m.room.message/")[-1][0].startswith("/_matrix/client/v3/rooms/!r1:hs.test/")
    store.update("matrix", options={"places": "threads"})
    hs.answers[("PUT", "/_matrix/client/v3/rooms/")] = {"event_id": "$intro"}
    run(core.sync.sync_app("matrix"))                           # closed (kind changed), then a thread in the DM
    assert any(p.endswith("/rooms/!r1:hs.test/leave") for p, _ in calls(hs, "POST"))
    run(core.sync.sync_app("matrix"))
    t = store.thread_of("matrix", "s1")
    assert (t["chat"], t["thread"], t["kind"]) == (DM, "$intro", "threads")


def test_rooms_grouped_in_a_sub_space_per_project(hs):
    setup_places(hs, rooms=(SPACE, "!acme:hs.test", "!r1:hs.test", "!zeta:hs.test"))
    ch = chan()
    assert ch.groups
    space = run(ch.space(DM))
    rid = run(ch.new_thread(space, "🛒 acme/blog · Plan", None, group="🛒 acme"))
    made = calls(hs, "POST", "/createRoom")
    sub = made[1][1]
    assert sub["creation_content"] == {"type": "m.space"} and sub["name"] == "🛒 acme" and sub["invite"] == [OWNER]
    assert {"type": "m.space.parent", "state_key": SPACE, "content": {"via": ["hs.test"], "canonical": True}} \
        in sub["initial_state"]
    body = made[2][1]
    assert body["name"] == "blog · Plan"                                         # no project inside its space
    assert {"type": "m.space.parent", "state_key": "!acme:hs.test",
            "content": {"via": ["hs.test"], "canonical": True}} in body["initial_state"]
    rules = [e for e in body["initial_state"] if e["type"] == "m.room.join_rules"][0]["content"]
    assert rules["allow"] == [{"type": "m.room_membership", "room_id": SPACE}]     # members of Harness Maxxing
    child = [p for p, _ in calls(hs, "PUT", "/state/m.space.child/")]
    assert child == [f"/_matrix/client/v3/rooms/{SPACE}/state/m.space.child/!acme:hs.test",
                     f"/_matrix/client/v3/rooms/!acme:hs.test/state/m.space.child/{rid}"]
    st = store.load("matrix")["space"]
    assert st["groups"] == {"🛒 acme": "!acme:hs.test"} and st["parents"] == {rid: "!acme:hs.test"}
    # the same project again: no new sub-space; already there: not moved
    assert not run(ch.regroup(space, rid, "🛒 acme"))
    # the project renamed: the room moves to a new sub-space, the old one is left once empty
    n = len(hs.calls)
    assert run(ch.regroup(space, rid, "zeta"))
    moves = [(m, unquote(p), b) for m, p, b, _ in hs.calls[n:] if m == "PUT"]
    assert (f"/_matrix/client/v3/rooms/!zeta:hs.test/state/m.space.child/{rid}") in [p for _, p, _ in moves]
    assert (f"/_matrix/client/v3/rooms/{rid}/state/m.space.parent/!acme:hs.test", {}) in [(p, b) for _, p, b in moves]
    assert store.load("matrix")["space"]["parents"] == {rid: "!zeta:hs.test"}
    run(ch.rename_thread(space, rid, "zeta/blog · Plan B"))
    assert calls(hs, "PUT", "/m.room.name/")[-1][1] == {"name": "blog · Plan B"}
    run(ch.tidy_groups(space, {"zeta"}))
    assert any(p.endswith("/rooms/!acme:hs.test/leave") for p, _ in calls(hs, "POST", "/leave"))
    assert store.load("matrix")["space"]["groups"] == {"zeta": "!zeta:hs.test"}
    # closed: out of its sub-space, the sub-space then goes
    run(ch.close_thread(space, rid))
    assert (f"/_matrix/client/v3/rooms/!zeta:hs.test/state/m.space.child/{rid}", {}) in calls(hs, "PUT", "/m.space.child/")
    assert store.load("matrix")["space"]["parents"] == {}
    run(ch.tidy_groups(space, set()))
    assert store.load("matrix")["space"]["groups"] == {}
    # threads mode: no groups
    store.update("matrix", options={"places": "threads"})
    assert not ch.groups
