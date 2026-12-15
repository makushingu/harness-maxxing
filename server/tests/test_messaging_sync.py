"""The shared session-places engine (messaging/sync.py + its use in core.py), compared with Telegram's threads: the
real core and sync, a fake app whose caps (threads / rooms / max_threads) and place kind are set per test, a fake
sessions service. Places opened for the web UI's sessions (after the short title), renamed (spaced), closed on archive
/ delete (a note first), opened again on unarchive, the THREAD_DAYS / max_threads window, back to simple mode, a change
of place kind, routing (home -> place, place without mention, a channel made by hand, /close, /new, /open), a place
deleted on the platform (thread_gone, place_gone), the mirror, the bell, the report places, two-step sign-in, an app
off or unlinked, the per-app lock, errors shown in Settings, and the bugs found by this hunt."""
from __future__ import annotations

import asyncio
import time

import pytest

from maxxing.messaging import core as mcore
from maxxing.messaging import store
from maxxing.messaging import sync as msync
from maxxing.messaging.base import Caps, Channel, ChannelError, Incoming, Sent

from test_messaging_core import FakeService

CID, CID2 = "slack", "matrix"
PATH = "projects/acme/topics/blog"


class Svc(FakeService):
    """Sessions with what the sync reads (updated, created, archived, source) and what the commands write."""

    def __init__(self):
        super().__init__()
        self.k = 0
        self.lists = 0
        self.user: dict | None = None
        self.answer = "**Answer**"

    def create_session(self, path=PATH, source="web", title=None, auto_title=False, **kw):
        self.k += 1
        sid = f"s{self.k}"
        self.sessions[sid] = {"id": sid, "path": path, "title": title or "New", "state": "idle", "source": source,
                              "created": 0, "updated": time.time() + self.k / 1000}
        return self.sessions[sid]

    def list_sessions(self, path=None, archived=None):
        self.lists += 1
        return [dict(s) for s in self.sessions.values() if not (archived is False and s.get("archived"))]

    def get_session(self, sid):
        s = self.sessions.get(sid)
        return dict(s) if s else None

    def update_session(self, sid, **kw):
        self.sessions[sid].update(kw)
        return self.sessions[sid]

    def session_exists(self, sid):
        return sid in self.sessions

    def last_user_message(self, sid):
        return self.user

    def last_assistant_text(self, sid, turn_only=False):
        return self.answer

    def ended_turn_text(self, sid, at=None, died=False):
        return self.answer


class Places(Channel):
    """A fake app with places: rooms (its own key "SPACE") or threads of the home conversation."""
    name = "Fake"

    def __init__(self, core, cid=CID, rooms=True, max_threads=50, threads=True, kind=""):
        super().__init__(core)
        self.id = cid
        self.caps = Caps(threads=threads, rooms=rooms, max_threads=max_threads, max_chars=4000, markdown="markdown")
        self.place_kind = kind
        self.sent: list[dict] = []
        self.places: dict[str, dict] = {}
        self.closed: list[str] = []
        self.renamed: list[tuple[str, str]] = []
        self.gone: set[str] = set()
        self.dies: dict[str, int] = {}          # place -> sends it takes before it is gone
        self.n = 0
        self.space_error: ChannelError | None = None
        self.refuse: ChannelError | None = None
        self.new_none = False
        self.new_calls = 0
        self.delay = 0.0
        self.reports_own_close = False          # a platform that tells about the deletions the bot made itself

    async def send(self, chat, text, *, thread=None, reply_to=None, buttons=None, silent=False, incoming=None):
        if thread in self.dies:
            self.dies[thread] -= 1
            if self.dies[thread] < 0:
                self.gone.add(thread)
        if thread and thread in self.gone:
            raise ChannelError("gone", "thread_gone")
        self.n += 1
        self.sent.append({"chat": chat, "text": text, "thread": thread, "silent": silent, "reply_to": reply_to})
        return Sent(f"m{self.n}", chat, thread)

    async def space(self, home):
        if self.space_error:
            raise self.space_error
        return "SPACE" if self.caps.rooms else home

    async def new_thread(self, chat, title, first=None, *, about=""):
        self.new_calls += 1
        if self.delay:
            await asyncio.sleep(self.delay)
        if self.refuse:
            raise self.refuse
        if self.new_none:
            return None
        self.n += 1
        tid = f"P{self.n}"
        self.places[tid] = {"chat": chat, "title": title, "first": first, "kind": self.place_kind}
        return tid

    async def rename_thread(self, chat, thread, title):
        if thread in self.gone:
            raise ChannelError("gone", "thread_gone")
        self.places.setdefault(thread, {"chat": chat})["title"] = title       # (a channel the user made too)
        self.renamed.append((thread, title))

    async def close_thread(self, chat, thread):
        self.closed.append(thread)
        self.places.pop(thread, None)
        if self.reports_own_close:
            self.spawn(self.core.sync.place_gone(self.id, thread))
            await asyncio.sleep(0.05)           # the platform's answer: the event is handled meanwhile

    def place_link(self, chat, thread):
        return f"<#{thread}>"

    def texts(self, thread=None, chat=None):
        return [m["text"] for m in self.sent if m["thread"] == thread and (chat is None or m["chat"] == chat)]


@pytest.fixture
def env(mx, monkeypatch):
    svc = Svc()
    monkeypatch.setattr(mcore, "_service", lambda: svc)
    monkeypatch.setattr(msync, "_service", lambda: svc)
    monkeypatch.setattr(msync, "web_url", lambda sid: "")
    from maxxing.sessions import titles
    monkeypatch.setattr(titles, "pending", lambda sid: False)
    c = mcore.Core()
    ch = Places(c)
    c.channels[CID] = ch
    store.update(CID, owners=["u1"], home="dm1", enabled=True, mode="threads")
    return c, ch, svc


def run(c, fn):
    async def go():
        c.loop = asyncio.get_running_loop()
        try:
            await fn()
        finally:
            for t in list(c._tasks):
                t.cancel()
    asyncio.run(go())


async def settle(c):
    """The background tasks of the core (answers, copies, place_gone) run to their end."""
    for _ in range(50):
        live = [t for t in c._tasks if not t.done() and not t.get_name().startswith("msg-watch")]
        if not live:
            return
        await asyncio.wait(live, timeout=0.2)


def place(sid):
    t = store.thread_of(CID, sid)
    return t["thread"] if t else None


def turn(session: dict, source="web", refs=None, kind="user") -> dict:
    return {**session, "last_turn": {"source": source, "kind": kind, "refs": list(refs or [])}}


# ---- places of the web UI's sessions ----------------------------------------------------------
def test_a_web_session_gets_a_place_once_its_short_title_is_known(env, monkeypatch):
    c, ch, svc = env
    from maxxing.sessions import titles
    s = svc.create_session(title="Plan")
    svc.sessions[s["id"]]["created"] = time.time()
    pending = {s["id"]}
    monkeypatch.setattr(titles, "pending", lambda sid: sid in pending)

    async def go():
        r = await c.sync.sync_app(CID)
        assert r["created"] == 0 and CID in c.sync._due           # a pass comes back when the title is due
        pending.clear()
        r = await c.sync.sync_app(CID)
        assert r["created"] == 1
        t = store.thread_of(CID, s["id"])
        assert t["chat"] == "SPACE" and t["own"] and ch.places[t["thread"]]["title"] == msync.label(s)
        assert "Plan" in ch.texts(t["thread"])[0]                   # the intro, in the place
        assert (await c.sync.sync_app(CID))["created"] == 0         # nothing more
    run(c, go)


def test_renames_follow_the_session_spaced_out(env):
    c, ch, svc = env
    s = svc.create_session(title="One")

    async def go():
        await c.sync.sync_app(CID)
        tid = place(s["id"])
        svc.sessions[s["id"]]["title"] = "Two"
        assert (await c.sync.sync_app(CID))["renamed"] == 1
        assert ch.places[tid]["title"].endswith("Two")
        svc.sessions[s["id"]]["title"] = "Three"
        assert (await c.sync.sync_app(CID))["renamed"] == 0          # RENAME_EVERY not over: later
        assert CID in c.sync._due
        store.set_thread(CID, s["id"], "SPACE", tid, store.thread_of(CID, s["id"])["title"],
                         time.time() - msync.RENAME_EVERY - 1)
        assert (await c.sync.sync_app(CID))["renamed"] == 1
        assert ch.places[tid]["title"].endswith("Three") and place(s["id"]) == tid
    run(c, go)


def test_archive_closes_with_a_note_unarchive_reopens_delete_closes(env):
    c, ch, svc = env
    a, b = svc.create_session(title="A"), svc.create_session(title="B")

    async def go():
        await c.sync.sync_app(CID)
        ta, tb = place(a["id"]), place(b["id"])
        svc.sessions[a["id"]]["archived"] = True
        r = await c.sync.sync_app(CID)
        assert r["closed"] == 1 and ch.closed == [ta] and place(a["id"]) is None
        assert "archived" in ch.texts(ta)[-1].lower()                # said in the place before it closes
        svc.sessions[a["id"]]["archived"] = False
        assert (await c.sync.sync_app(CID))["created"] == 1
        assert place(a["id"]) not in (None, ta)
        svc.sessions.pop(b["id"])                                    # deleted: closed, no note
        n = len(ch.texts(tb))
        assert (await c.sync.sync_app(CID))["closed"] == 1 and len(ch.texts(tb)) == n and tb in ch.closed
    run(c, go)


def test_a_session_file_unreadable_for_a_moment_keeps_its_place(env, monkeypatch):
    c, ch, svc = env
    s = svc.create_session()

    async def go():
        await c.sync.sync_app(CID)
        monkeypatch.setattr(svc, "get_session", lambda sid: None)
        monkeypatch.setattr(svc, "list_sessions", lambda path=None, archived=None: [])
        assert (await c.sync.sync_app(CID))["closed"] == 0 and place(s["id"])
    run(c, go)


def test_the_window_max_threads_and_thread_days(env):
    c, ch, svc = env
    ch.caps.max_threads = 2
    old = svc.create_session(title="Old")
    svc.sessions[old["id"]]["updated"] = time.time() - (msync.THREAD_DAYS + 1) * 86400
    a, b, d = svc.create_session(), svc.create_session(), svc.create_session()

    async def go():
        await c.sync.sync_app(CID)
        assert [bool(place(x["id"])) for x in (old, a, b, d)] == [False, False, True, True]
        svc.sessions[old["id"]]["state"] = "running"                 # running: in, whatever its age
        ch.caps.max_threads = 5
        await c.sync.sync_app(CID)
        assert place(old["id"]) and place(a["id"])
        svc.sessions[old["id"]]["state"] = "idle"
        await c.sync.sync_app(CID)
        assert place(old["id"]) is None
    run(c, go)


def test_jobs_sessions_get_no_place(env):
    c, ch, svc = env
    svc.create_session(source="cron")
    s = svc.create_session()
    svc.sessions[s["id"]]["cron"] = "c_1"

    async def go():
        assert (await c.sync.sync_app(CID))["created"] == 0
    run(c, go)


def test_back_to_simple_closes_every_place_it_opened_but_not_the_users_threads(env):
    c, ch, svc = env
    s = svc.create_session()

    async def go():
        await c.sync.sync_app(CID)
        await c.sync.ensure_special(CID, "crons")
        store.set_thread(CID, "user-sess", "SPACE", "U1")           # a channel the user made, adopted
        svc.sessions["user-sess"] = {**s, "id": "user-sess"}
        store.update(CID, mode="simple")
        r = await c.sync.sync_app(CID)
        assert r["closed"] == 1 and store.threads(CID) == {"user-sess": store.threads(CID)["user-sess"]}
        assert store.special(CID, "crons") is None and len(ch.closed) == 2 and "U1" not in ch.closed
    run(c, go)


def test_simple_mode_a_thread_is_a_session_and_the_sync_leaves_it(env):
    """Simple mode as before: a message in a thread of the conversation adopts it for its session; the sync must not
    close it (it closed every mapping: the user's thread was deleted)."""
    c, ch, svc = env
    store.update(CID, mode="simple")

    async def go():
        await c.receive(ch, Incoming(chat="dm1", user="u1", text="hi", msg_id="1", thread="T7"))
        sid = svc.messages[-1][0]
        assert place(sid) == "T7"
        await c.sync.sync_app(CID)
        assert ch.closed == [] and place(sid) == "T7"
        await c.receive(ch, Incoming(chat="dm1", user="u1", text="again", msg_id="2", thread="T7"))
        assert svc.messages[-1][0] == sid
    run(c, go)


def test_another_place_kind_closes_and_reopens(env):
    c, ch, svc = env
    ch.place_kind = "channels"
    s = svc.create_session()

    async def go():
        await c.sync.sync_app(CID)
        await c.sync.ensure_special(CID, "alerts")
        old, sp = place(s["id"]), store.special(CID, "alerts")["thread"]
        ch.place_kind = "forum"
        await c.sync.sync_app(CID)
        assert old in ch.closed and sp in ch.closed and store.special(CID, "alerts") is None
        t = store.thread_of(CID, s["id"])
        assert t["thread"] != old and t["kind"] == "forum" and ch.places[t["thread"]]["kind"] == "forum"
    run(c, go)


# ---- routing ------------------------------------------------------------------------------------
def test_a_message_in_the_home_goes_on_in_the_place(env):
    c, ch, svc = env

    async def go():
        await c.receive(ch, Incoming(chat="dm1", user="u1", text="build it", msg_id="h1"))
        sid = svc.messages[-1][0]
        tid = place(sid)
        assert tid and any("build it" in x for x in ch.texts(tid, "SPACE"))       # the copy, in the place
        assert any(f"<#{tid}>" in x for x in ch.texts(None, "dm1"))              # the pointer, at home
        assert store.bound(CID, "dm1", "h1") == sid
        p = c._pending[sid]
        await c.on_turn_end(turn(svc.sessions[sid], CID, p.refs), {"ok": True})
        assert ch.sent[-1]["thread"] == tid and "Answer" in ch.sent[-1]["text"]
        n = len(ch.texts(None, "dm1"))
        await c.receive(ch, Incoming(chat="dm1", user="u1", text="more", msg_id="h2"))   # the last session, again
        assert svc.messages[-1][0] == sid and len([1 for x in ch.texts(tid) if "more" in x]) == 1
        assert len(ch.texts(None, "dm1")) == n + 1
    run(c, go)


def test_a_message_in_a_place_reaches_its_session_without_mention(env):
    c, ch, svc = env
    s = svc.create_session()

    async def go():
        await c.sync.sync_app(CID)
        tid = place(s["id"])
        n = len(ch.sent)
        await c.receive(ch, Incoming(chat="SPACE", user="u1", text="here", msg_id="x", thread=tid, private=False,
                                     mentioned=False))
        assert svc.messages[-1][:2] == (s["id"], "here") and len(ch.sent) == n          # no copy, no pointer
        await c.receive(ch, Incoming(chat="SPACE", user="u1", text="no", msg_id="y", thread="OTHER", private=False,
                                     mentioned=False))
        assert len(svc.messages) == 1                                   # not a place, no mention: ignored
    run(c, go)


def test_a_channel_made_by_hand_starts_a_new_session_not_the_last_one(env):
    c, ch, svc = env

    async def go():
        await c.receive(ch, Incoming(chat="dm1", user="u1", text="first", msg_id="1"))
        first = svc.messages[-1][0]
        await c.receive(ch, Incoming(chat="SPACE", user="u1", text="new topic", msg_id="2", thread="HAND",
                                     private=False))
        sid = svc.messages[-1][0]
        assert sid != first and place(sid) == "HAND" and len(ch.places) == 1       # adopted, nothing opened
        await c.sync.sync_app(CID)
        assert place(sid) == "HAND" and "HAND" not in ch.closed
    run(c, go)


def test_close_in_the_place_and_outside_and_while_running(env):
    c, ch, svc = env
    a, b = svc.create_session(title="A"), svc.create_session(title="B")

    async def go():
        await c.sync.sync_app(CID)
        ta = place(a["id"])
        svc.sessions[a["id"]]["state"] = "running"
        await c.receive(ch, Incoming(chat="SPACE", user="u1", text="/close", thread=ta, private=False))
        assert not svc.sessions[a["id"]].get("archived") and "/stop" in ch.texts(ta)[-1]   # Telegram: stop first
        svc.sessions[a["id"]]["state"] = "idle"
        n = len(ch.texts(ta))
        await c.receive(ch, Incoming(chat="SPACE", user="u1", text="/close", thread=ta, private=False))
        assert svc.sessions[a["id"]]["archived"] and len(ch.texts(ta)) == n             # the sync says it
        await c.sync.sync_app(CID)
        assert ta in ch.closed and "archived" in ch.texts(ta)[-1].lower()
        store.set_last(CID, "dm1", b["id"])
        await c.receive(ch, Incoming(chat="dm1", user="u1", text="/close"))
        assert svc.sessions[b["id"]]["archived"] and "Archived" in ch.texts(None, "dm1")[-1]
        await c.sync.sync_app(CID)
        assert place(b["id"]) is None
    run(c, go)


def test_new_in_a_place_opens_a_sibling_in_a_place_of_its_own(env):
    """Telegram: /new in a session thread = a sibling session in the same topic; the thread stays its session's (it
    was taken over: the old session got a new place and the new one the old session's history)."""
    c, ch, svc = env
    s = svc.create_session(path="projects/x/topics/y")

    async def go():
        await c.sync.sync_app(CID)
        tid = place(s["id"])
        await c.receive(ch, Incoming(chat="SPACE", user="u1", text="/new Side", thread=tid, private=False))
        new = svc.sessions[f"s{svc.k}"]
        assert new["id"] != s["id"] and new["path"] == "projects/x/topics/y"
        assert place(s["id"]) == tid and place(new["id"]) not in (None, tid)
        assert f"<#{place(new['id'])}>" in ch.texts(tid)[-1]
        await c.receive(ch, Incoming(chat="SPACE", user="u1", text="/new do this", thread=tid, private=False))
        third = f"s{svc.k}"
        assert svc.messages[-1][:2] == (third, "do this") and place(third) not in (None, tid)
        assert any("do this" in x for x in ch.texts(place(third)))
    run(c, go)


def test_open_with_places_points_at_the_place(env):
    c, ch, svc = env
    s = svc.create_session(title="Pick")

    async def go():
        await c.receive(ch, Incoming(chat="dm1", user="u1", text="/sessions"))
        await c.receive(ch, Incoming(chat="dm1", user="u1", text="/open 1"))
        assert place(s["id"]) and f"<#{place(s['id'])}>" in ch.texts(None, "dm1")[-1]
    run(c, go)


# ---- places deleted on the platform ------------------------------------------------------------
def test_a_send_refused_thread_gone_reopens_and_sends_once(env):
    c, ch, svc = env
    s = svc.create_session()

    async def go():
        await c.sync.sync_app(CID)
        tid = place(s["id"])
        ch.gone.add(tid)
        out = await c.say(ch, "SPACE", "hello", thread=tid, bind=s["id"])
        new = place(s["id"])
        assert new != tid and [o.thread for o in out] == [new] and ch.texts(new).count("hello") == 1
        assert store.bound(CID, "SPACE", out[0].msg_id) == s["id"]
        ch.gone.add(new)
        ch.new_none = True                                       # the platform refuses a new place: no loop
        calls = ch.new_calls
        assert await c.say(ch, "SPACE", "again", thread=new) == [] and ch.new_calls == calls + 1
    run(c, go)


def test_a_place_gone_in_the_middle_of_a_long_message_gets_all_of_it(env):
    c, ch, svc = env
    ch.caps.max_chars = 50
    s = svc.create_session()

    async def go():
        await c.sync.sync_app(CID)
        tid = place(s["id"])
        ch.dies[tid] = 1                                         # deleted after the first part
        md = "\n\n".join(f"part {k} " + "x" * 30 for k in range(3))
        out = await c.say(ch, "SPACE", md, thread=tid)
        new = place(s["id"])
        assert len(out) == 3 and all(o.thread == new for o in out)
        assert sum("part 0" in x for x in ch.texts(new)) == 1   # the part lost with the old place, sent again
    run(c, go)


def test_place_gone_reopens_sessions_and_reports_not_archived_ones(env):
    c, ch, svc = env
    s = svc.create_session()

    async def go():
        await c.sync.sync_app(CID)
        tid = place(s["id"])
        got = await c.sync.place_gone(CID, tid)
        assert got and got[1] == place(s["id"]) != tid
        await c.sync.ensure_special(CID, "crons")
        sp = store.special(CID, "crons")["thread"]
        got = await c.sync.place_gone(CID, sp)
        assert got and store.special(CID, "crons")["thread"] == got[1] != sp
        svc.sessions[s["id"]]["archived"] = True
        assert await c.sync.place_gone(CID, place(s["id"])) is None and place(s["id"]) is None
        assert await c.sync.place_gone(CID, "not-a-place") is None
    run(c, go)


def test_the_deletion_of_a_place_the_sync_closed_reopens_nothing(env):
    """A platform that reports the bot's own deletions: a place closed because its session left the window was
    opened again by place_gone, then closed by the next pass, forever."""
    c, ch, svc = env
    ch.reports_own_close = True
    s = svc.create_session()

    async def go():
        await c.sync.sync_app(CID)
        tid = place(s["id"])
        svc.sessions[s["id"]]["updated"] = time.time() - (msync.THREAD_DAYS + 1) * 86400
        await c.sync.sync_app(CID)
        await settle(c)
        assert tid in ch.closed and place(s["id"]) is None and ch.places == {}
    run(c, go)


# ---- mirror and bell ----------------------------------------------------------------------------
def test_mirror_copies_a_web_turn_silently_unless_notify(env):
    c, ch, svc = env
    store.update(CID, mode="mirror")
    s = svc.create_session(title="Web")
    svc.user = {"text": "from the web", "source": "web"}

    async def go():
        await c.sync.after_turn(turn(svc.sessions[s["id"]]), {"ok": True}, None)
        tid = place(s["id"])
        got = [m for m in ch.sent if m["thread"] == tid]
        assert "🖥" in got[-2]["text"] and "from the web" in got[-2]["text"] and "Answer" in got[-1]["text"]
        assert got[-2]["silent"] and got[-1]["silent"]
        svc.sessions[s["id"]]["notify"] = True
        await c.sync.after_turn(turn(svc.sessions[s["id"]]), {"ok": True}, None)
        assert ch.sent[-1]["silent"] is False                    # Notify on: the answer rings
        assert not any("✅" in m["text"] for m in ch.sent)       # no bell on top of the copy
    run(c, go)


def test_mirror_another_app_s_turn_but_not_into_the_app_that_answered(env):
    c, ch, svc = env
    ch2 = Places(c, CID2)
    c.channels[CID2] = ch2
    for cid in (CID, CID2):
        store.update(cid, owners=["u1"], home="dm1", enabled=True, mode="mirror")
    s = svc.create_session()
    svc.user = {"text": "from slack", "source": CID}

    async def go():
        await c.sync.after_turn(turn(svc.sessions[s["id"]], CID), {"ok": True}, CID)
        assert ch.sent == [] and any("Slack" in m["text"] and "from slack" in m["text"] for m in ch2.sent)
        # a web turn ending while a message of the app waits in the queue: copied there too
        c._pending[s["id"]] = mcore.Pending(CID, "SPACE", "P0", None, refs=["mine"])
        svc.user = {"text": "web words", "source": "web"}
        c._on_turn_end(turn(svc.sessions[s["id"]], "web", ["other"]))
        await settle(c)
        assert any("web words" in m["text"] for m in ch.sent)
    run(c, go)


def test_mirror_without_places_goes_home_with_the_title(env):
    c, ch, svc = env
    ch.caps = Caps(threads=False, max_chars=4000, markdown="markdown")
    store.update(CID, mode="mirror")
    s = svc.create_session(title="Topic X")
    svc.user = {"text": "hi", "source": "web"}

    async def go():
        await c.sync.after_turn(turn(svc.sessions[s["id"]]), {"ok": True}, None)
        assert all(m["chat"] == "dm1" and m["thread"] is None for m in ch.sent)
        assert ch.sent[0]["text"].startswith("**Topic X**") and len(ch.sent) == 2
        assert store.bound(CID, "dm1", "m2") == s["id"]          # a reply to the copy continues the session
    run(c, go)


def test_the_bell(env):
    c, ch, svc = env
    s = svc.create_session(title="Ring")
    svc.sessions[s["id"]]["notify"] = True
    svc.sessions[s["id"]]["last_text"] = "all done"

    async def go():
        await c.sync.after_turn(turn(svc.sessions[s["id"]]), {"ok": True}, None)
        assert ch.sent[-1]["chat"] == "dm1" and "Ring" in ch.sent[-1]["text"]        # no place yet: home
        await c.sync.sync_app(CID)
        n = len(ch.sent)
        await c.sync.after_turn(turn(svc.sessions[s["id"]]), {"ok": True}, None)
        assert ch.sent[-1]["thread"] == place(s["id"]) and "✅" in ch.sent[-1]["text"] and not ch.sent[-1]["silent"]
        for src in (CID, "cron", "system"):
            await c.sync.after_turn(turn(svc.sessions[s["id"]], src), {"ok": True}, None)
        await c.sync.after_turn(turn(svc.sessions[s["id"]], kind="compact"), {"ok": True}, None)
        svc.sessions[s["id"]]["notify"] = False
        await c.sync.after_turn(turn(svc.sessions[s["id"]]), {"ok": True}, None)
        assert len(ch.sent) == n + 1
    run(c, go)


# ---- reports, two-step sign-in ------------------------------------------------------------------
def test_reports_get_places_of_their_own_opened_once(env):
    c, ch, svc = env
    store.update(CID, notify={"alerts": True, "crons": True, "system": True, "agents": True})

    async def go():
        for kind in ("crons", "crons", "alerts", "system", "agents"):
            assert await c.report(kind, f"r-{kind}") == 1
        await c.alert({"id": 1, "title": "Feed thing", "level": "info"})
        sp = {k: store.special(CID, k)["thread"] for k in ("crons", "alerts", "notifications")}
        assert store.special(CID, "jarvis") is None                 # opened only for Jarvis
        assert ch.new_calls == 3
        assert ch.texts(sp["crons"])[-2:] == ["r-crons", "r-crons"]
        assert ch.texts(sp["alerts"])[-2:] == ["r-alerts", "r-system"]
        assert "r-agents" in ch.texts(sp["notifications"]) and "Feed thing" in ch.texts(sp["notifications"])[-1]
        store.update(CID, mode="simple")
        await c.sync.sync_app(CID)
        await c.report("crons", "plain")
        assert ch.sent[-1]["chat"] == "dm1" and ch.sent[-1]["thread"] is None
    run(c, go)


def test_two_step_sign_in_stays_in_the_home_conversation(env, monkeypatch):
    c, ch, svc = env
    from maxxing import twofactor
    store.update(CID, two_factor=True)
    monkeypatch.setattr(mcore, "_core", c)

    async def go():
        ch_ = twofactor.Challenge(id="c9", code="123456", purpose="login", ip="1.2.3.4", ua="x",
                                  expires=time.time() + 60, created=time.time())
        assert await asyncio.to_thread(twofactor._send_apps, ch_)
        assert ch.sent[-1]["chat"] == "dm1" and ch.sent[-1]["thread"] is None and "123456" in ch.sent[-1]["text"]
        assert ch.new_calls == 0
    run(c, go)


# ---- off, unlinked, lock, errors, perf -----------------------------------------------------------
@pytest.mark.parametrize("change", [{"enabled": False}, {"owners": []}, {"home": ""}])
def test_an_app_off_or_not_linked_does_nothing(env, change):
    c, ch, svc = env
    store.update(CID, **change)
    store.update(CID, notify={"crons": True})
    s = svc.create_session()
    svc.sessions[s["id"]]["notify"] = True
    svc.user = {"text": "x", "source": "web"}

    async def go():
        await c.sync.sync_app(CID)
        assert await c.sync.ensure_place(CID, s["id"]) is None
        store.update(CID, mode="mirror")
        await c.sync.after_turn(turn(svc.sessions[s["id"]]), {"ok": True}, None)
        await c.sync.report_place(ch, "crons", "dm1")
        assert ch.new_calls == 0 and ch.sent == []
    run(c, go)


def test_concurrent_passes_open_one_place(env):
    c, ch, svc = env
    ch.delay = 0.05
    s = svc.create_session()

    async def go():
        await asyncio.gather(c.sync.sync_app(CID), c.sync.sync_app(CID), c.sync.ensure_place(CID, s["id"]),
                             c.sync.ensure_special(CID, "crons"), c.sync.ensure_special(CID, "crons"))
        assert ch.new_calls == 2 and len(ch.places) == 2
    run(c, go)


def test_a_place_given_meanwhile_is_not_opened_twice(env, monkeypatch):
    """A pass reads the places, then a channel the user made is adopted by a new session before the pass reaches it:
    the pass opened a second place for that session."""
    c, ch, svc = env
    a = svc.create_session()
    b = svc.create_session()
    real = ch.new_thread

    async def slow_new(chat, title, first=None, *, about=""):
        if ch.new_calls == 0:
            store.set_thread(CID, b["id"], "SPACE", "HAND")         # meanwhile, during the first creation
        return await real(chat, title, first, about=about)
    monkeypatch.setattr(ch, "new_thread", slow_new)

    async def go():
        await c.sync.sync_app(CID)
        assert place(a["id"]) and place(b["id"]) == "HAND" and ch.new_calls == 1
    run(c, go)


def test_space_error_is_shown_then_cleared(env):
    c, ch, svc = env
    svc.create_session()
    ch.space_error = ChannelError("Missing Manage Channels", "forbidden")

    async def go():
        r = await c.sync.sync_app(CID)
        assert r["error"] and c.sync.errors[CID] == "Missing Manage Channels" and ch.new_calls == 0
        ch.space_error = None
        await c.sync.sync_app(CID)
        assert CID not in c.sync.errors and ch.new_calls == 1
    run(c, go)


def test_a_refused_place_is_not_asked_again_every_pass(env):
    """Threads of the home conversation: the intro is posted before the thread is made - a platform that gives no
    thread got one more intro at every pass (every few seconds while sessions change)."""
    c, ch, svc = env
    ch.caps.rooms = False
    ch.new_none = True
    s = svc.create_session()

    async def go():
        for _ in range(3):
            await c.sync.sync_app(CID)
        assert ch.new_calls == 1 and len(ch.sent) == 1
        ch.new_none = False
        assert await c.sync.ensure_place(CID, s["id"])          # on demand it is asked again
        c.sync._refused.clear()
    run(c, go)


def test_a_missing_permission_stops_the_pass(env):
    c, ch, svc = env
    for _ in range(4):
        svc.create_session()
    ch.refuse = ChannelError("no right", "forbidden")

    async def go():
        r = await c.sync.sync_app(CID)
        assert r["error"] == "no right" and ch.new_calls == 1 and c.sync.errors[CID] == "no right"
    run(c, go)


def test_threads_of_the_home_conversation_hang_from_an_intro(env):
    c, ch, svc = env
    ch.caps.rooms = False
    s = svc.create_session(title="Home thread")

    async def go():
        await c.sync.sync_app(CID)
        t = store.thread_of(CID, s["id"])
        assert t["chat"] == "dm1" and ch.places[t["thread"]]["first"].msg_id == "m1"
        assert ch.sent[0]["chat"] == "dm1" and ch.sent[0]["thread"] is None and "Home thread" in ch.sent[0]["text"]
        assert store.bound(CID, "dm1", "m1") == s["id"]
    run(c, go)


def test_apps_of_one_batch_read_the_sessions_once(env):
    c, ch, svc = env
    ch2 = Places(c, CID2)
    c.channels[CID2] = ch2
    store.update(CID2, owners=["u1"], home="dm1", enabled=True, mode="threads")
    svc.create_session()

    async def go():
        c.sync._batch = None
        await c.sync.sync_app(CID, batch=True)
        await c.sync.sync_app(CID2, batch=True)
        assert svc.lists == 1 and place(svc.create_session()["id"]) is None
        assert len(ch.places) == len(ch2.places) == 1
    run(c, go)


def test_the_run_loop_passes_after_a_session_change(env, monkeypatch):
    c, ch, svc = env
    monkeypatch.setattr(msync, "SYNC_DEBOUNCE", 0.05)
    from maxxing import bus

    async def go():
        monkeypatch.setattr(bus, "_loop", asyncio.get_running_loop())
        task = c.spawn(c.sync.run(), "msg-sync")
        await asyncio.sleep(0.05)
        s = svc.create_session()
        bus.invalidate("sessions")
        for _ in range(60):
            if place(s["id"]):
                break
            await asyncio.sleep(0.05)
        assert place(s["id"])
        task.cancel()
    run(c, go)


def test_a_pass_writing_into_a_place_already_gone_never_waits_on_itself(env):
    """The note of an archived session into a place the user deleted: say -> thread_gone must not go to place_gone ->
    ensure_place, which waits on the lock the pass holds."""
    c, ch, svc = env
    s = svc.create_session()

    async def go():
        await c.sync.sync_app(CID)
        tid = place(s["id"])
        ch.gone.add(tid)
        svc.sessions[s["id"]]["archived"] = True
        r = await asyncio.wait_for(c.sync.sync_app(CID), 2)
        assert r["closed"] == 1 and place(s["id"]) is None and ch.new_calls == 1
    run(c, go)


def test_a_close_the_platform_did_not_answer_is_tried_again_soon(env, monkeypatch):
    c, ch, svc = env
    s = svc.create_session()

    async def go():
        await c.sync.sync_app(CID)

        async def slow(chat, thread):
            raise ChannelError("429", "rate_limited")
        monkeypatch.setattr(ch, "close_thread", slow)
        store.update(CID, mode="simple")
        c.sync._due.clear()
        assert (await c.sync.sync_app(CID))["closed"] == 0 and place(s["id"])
        assert c.sync._due[CID] - time.monotonic() <= msync.RETRY_SLOW + 1
    run(c, go)


# ---- Jarvis: one place of its own ------------------------------------------------------------
def _jarvis_on(monkeypatch, svc, mode="important", current=None):
    from maxxing import jarvis
    monkeypatch.setattr(jarvis, "feature_on", lambda: True)
    monkeypatch.setattr(jarvis, "settings", lambda: {"telegram": mode})
    monkeypatch.setattr(jarvis, "last_answer", lambda s: "Brief of the day: all good.")
    monkeypatch.setattr(jarvis, "current_session", lambda: current)
    monkeypatch.setattr(jarvis, "current_for", lambda sid: current or sid)
    return jarvis


def test_jarvis_conversations_share_one_place_and_ring_by_its_own_rule(env, monkeypatch):
    c, ch, svc = env
    jarvis = _jarvis_on(monkeypatch, svc)
    j = svc.create_session(path=jarvis.PATH, title="Jarvis · 2026-12-06 08:00")
    other = svc.create_session(title="Work")

    async def go():
        await c.sync.sync_app(CID)
        assert place(j["id"]) is None and place(other["id"])               # no place per Jarvis conversation
        await c.sync.after_turn(turn(svc.sessions[j["id"]], "cron"), {"ok": True}, None)   # the morning brief
        sp = store.special(CID, "jarvis")
        assert sp and ch.places[sp["thread"]]["title"] == "🤖 Jarvis"
        assert "Brief of the day" in ch.texts(sp["thread"])[-1]
        n = len(ch.sent)
        await c.sync.after_turn(turn(svc.sessions[j["id"]], "web"), {"ok": True}, None)    # important: not a plain answer
        await c.sync.after_turn(turn(svc.sessions[j["id"]], CID), {"ok": True}, None)      # sent from here
        assert len(ch.sent) == n
        assert await c.sync.ensure_place(CID, j["id"]) == (sp["chat"], sp["thread"])
    run(c, go)


def test_a_message_in_the_jarvis_place_goes_to_its_conversation_of_today(env, monkeypatch):
    c, ch, svc = env
    from maxxing.messaging.base import Incoming
    jarvis = _jarvis_on(monkeypatch, svc, mode="all")
    today = svc.create_session(path=jarvis.PATH, title="Jarvis today")
    _jarvis_on(monkeypatch, svc, mode="all", current=today["id"])

    async def go():
        sp = await c.sync.ensure_special(CID, "jarvis")
        await c.receive(ch, Incoming(chat=sp[0], user="u1", text="what's next?", thread=sp[1], msg_id="m1",
                                     private=False, mentioned=True))
        await settle(c)
        assert svc.messages[-1][0] == today["id"] and svc.messages[-1][1] == "what's next?"
        assert store.thread_of(CID, today["id"]) is None                  # the place stays Jarvis's, not bound
    run(c, go)


# ---- the live status, as on Telegram ---------------------------------------------------------
def test_live_status_is_telegrams_in_markdown():
    from maxxing.messaging.core import render_status
    steps = [{"state": "ok", "text": "Read core.py"}, {"state": "error", "text": "Run `pytest`"},
             {"state": "run", "text": "Edit sync.py"}]
    todos = [{"status": "completed", "content": "a"}, {"status": "in_progress", "content": "b", "activeForm": "Doing b"}]
    md = render_status(steps, todos, 83, None, "fr")
    assert md.splitlines()[0] == "⏳ **Harness travaille…** · 1:23"
    assert md.splitlines()[1:] == ["> ◐ 1/2 Doing b", "> ✓ Read core.py", "> ✗ Run 'pytest'", "> ⋯ Edit sync.py"]
    fin = render_status([{"state": "ok", "text": f"s{k}"} for k in range(15)], todos, 3700, "ok", "en")
    assert fin.startswith("✅ **Done** · 1:01:40 · 15 steps") and "> … +3" in fin and "◐" not in fin
    assert render_status([], [], 5, "error", "en") == "⚠️ **Stopped with an error** · 0:05"


def test_alert_links_only_where_worth_it(env, monkeypatch):
    c, ch, svc = env
    monkeypatch.setattr(mcore, "public_url", lambda path="": f"https://hm.example{path}")
    md = c._alert_md
    assert "https://hm.example/sessions/s1" in md({"id": 1, "title": "Allow?", "ref": "approval:9", "url": "/sessions/s1"})
    assert "https://hm.example/crons" in md({"id": 2, "title": "Cron failed", "level": "error", "url": "/crons"})
    assert "http" not in md({"id": 3, "title": "Deployed", "level": "success", "url": "/infra"})       # plain news
    assert "http" not in md({"id": 4, "title": "Disk", "level": "error", "url": "/x", "resolved": True})
    assert "http" not in md({"id": 5, "title": "Odd", "level": "error", "url": "javascript:alert(1)"})
