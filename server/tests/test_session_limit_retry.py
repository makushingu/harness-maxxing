"""A conversation's turn stopped by Claude's usage limit starts again in the same session after the reset
(sessions/limitretry.py: plan at the turn end, cancelled by a new message, sent by the server loop)."""
import time

from conftest import all_events, wait_for, wait_idle
from maxxing import crons
from maxxing.engines import claude_code
from maxxing.sessions import limitretry, store

LIMIT = "You've hit your session limit · resets 4pm (UTC)"


def _plan(sid: str):
    return (store.read(sid) or {}).get("limit_retry")


def _due_now(sid: str) -> None:
    with store.edit(sid) as m:
        m["limit_retry"]["at"] = time.time() - 1


def _notes(client, sid: str) -> list[str]:
    return [e["text"] for e in all_events(client, sid) if e.get("type") == "note"]


def _stopped(client, topic) -> str:
    assert client.put("/api/settings", json={"session_limit_retry": True}).status_code == 200
    sid = client.post("/api/sessions", json={"path": topic, "message": "NOTOOL HITLIMIT"}).json()["id"]
    wait_for(lambda: _plan(sid))
    return sid


def test_turn_stopped_by_the_limit_starts_again_in_its_session_after_the_reset(client, topic):
    sid = _stopped(client, topic)
    e = _plan(sid)
    assert e["attempt"] == 1 and e["at"] == claude_code.text_reset(LIMIT, time.time()) + 60
    assert any("starts again by itself" in t for t in _notes(client, sid))      # said in the conversation
    wait_idle(client, sid)
    before = store.meta_path(sid).stat().st_mtime_ns
    assert limitretry.due() == 0                                                 # not due yet
    assert store.meta_path(sid).stat().st_mtime_ns == before                     # and its meta is not rewritten
    _due_now(sid)
    assert limitretry.due() == 1
    assert limitretry.due() == 0                                                 # sent once
    wait_for(lambda: (store.read(sid) or {}).get("turns", 0) >= 2)
    wait_idle(client, sid)
    turn = store.read(sid)["last_turn"]
    assert turn["source"] == "limit" and turn["refs"] == ["limit-retry:1"]
    assert not _plan(sid)                                                        # the retry worked: nothing left


def test_a_message_from_the_owner_cancels_the_retry(client, topic):
    sid = _stopped(client, topic)
    wait_idle(client, sid)
    assert client.post(f"/api/sessions/{sid}/messages", json={"text": "never mind NOTOOL"}).status_code == 200
    assert not _plan(sid)
    wait_idle(client, sid)
    assert limitretry.due() == 0 and not _plan(sid)


def test_a_message_from_the_owner_while_the_retry_is_sent_cancels_it(client, topic, monkeypatch):
    """The owner writes between due() taking the retry and queuing it: only the owner's turn runs."""
    from maxxing.sessions import service
    sid = _stopped(client, topic)
    wait_idle(client, sid)
    _due_now(sid)
    real = service.send_message

    def owner_first(s, text, **kw):
        if kw.get("source") == "limit":
            real(s, "never mind NOTOOL", source="web")
        return real(s, text, **kw)
    monkeypatch.setattr(service, "send_message", owner_first)
    limitretry.due()
    wait_for(lambda: (store.read(sid) or {}).get("turns", 0) >= 2)
    wait_idle(client, sid)
    time.sleep(0.5)
    m = store.read(sid)
    assert m["turns"] == 2 and m["last_turn"]["source"] == "web" and not m.get("queue") and not _plan(sid)


def _session(sid: str, refs: list[str], **extra) -> dict:
    at = store.read(sid)["last_turn"]["at"]
    return {"id": sid, "path": "projects/acme/topics/blog", "source": "web", "state": "error", "error": LIMIT,
            "last_turn": {"kind": "user", "source": "limit" if refs else "web", "refs": refs, "at": at}, **extra}


def test_retries_stop_after_max_retries_and_skip_agents_crons_and_summaries(client, topic, monkeypatch):
    sid = _stopped(client, topic)
    wait_idle(client, sid)
    monkeypatch.setattr("maxxing.sessions.service.ended_turn_text", lambda *a, **k: LIMIT)
    assert limitretry.plan(_session(sid, [f"limit-retry:{crons.MAX_RETRIES - 1}"]), {"ok": False})
    assert _plan(sid)["attempt"] == crons.MAX_RETRIES
    assert limitretry.plan(_session(sid, [f"limit-retry:{crons.MAX_RETRIES}"]), {"ok": False}) is None
    assert not _plan(sid) and "after 3 tries" in _notes(client, sid)[-1]
    for other in ({"source": "agent"}, {"last_turn": {"kind": "compact"}},
                  {"last_turn": {"kind": "user", "source": "cron"}}):
        assert limitretry.plan({**_session(sid, []), **other}, {"ok": False}) is None
    assert limitretry.plan(_session(sid, []), {"ok": True}) is None and not _plan(sid)
    late = _session(sid, [])
    late["last_turn"]["at"] -= 10                     # an older turn's end, read after a newer turn: not planned
    assert limitretry.plan(late, {"ok": False}) is None and not _plan(sid)


def test_retry_follows_the_setting_and_drops_late_or_damaged_entries(client, topic):
    sid = _stopped(client, topic)
    wait_idle(client, sid)
    assert client.put("/api/settings", json={"limit_retry": False}).status_code == 200
    _due_now(sid)
    assert limitretry.due() == 0 and not _plan(sid)
    assert "is off (Settings -> Usage)" in _notes(client, sid)[-1]
    store.update(sid, limit_retry={"at": time.time() - crons.CATCH_UP_WINDOW_S - 60, "attempt": 1})
    limitretry._waiting.add(sid)
    assert client.put("/api/settings", json={"limit_retry": True}).status_code == 200
    assert limitretry.due() == 0 and not _plan(sid)                              # missed for a day: dropped
    store.update(sid, limit_retry={"at": "soon", "attempt": 1})
    limitretry._waiting.add(sid)
    assert limitretry.due() == 0 and not _plan(sid)
    assert store.read(sid)["turns"] == 1


def test_sessions_do_not_start_again_unless_the_owner_switches_it_on(client, topic):
    assert client.get("/api/settings").json()["session_limit_retry"] is False             # off by default
    sid = client.post("/api/sessions", json={"path": topic, "message": "NOTOOL HITLIMIT"}).json()["id"]
    wait_idle(client, sid)
    assert not _plan(sid) and not any("starts again by itself" in t for t in _notes(client, sid))
    assert limitretry.due() == 0 and store.read(sid)["turns"] == 1
    assert client.put("/api/settings", json={"session_limit_retry": True}).status_code == 200
    assert client.put("/api/settings", json={"limit_retry": False}).status_code == 200   # the main switch wins
    assert limitretry.on() is False
    assert client.put("/api/settings", json={"limit_retry": True}).status_code == 200
    assert limitretry.on() is True and client.get("/api/settings").json()["session_limit_retry"] is True
