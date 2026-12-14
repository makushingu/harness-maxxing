"""Hand-off: a message sent to the continuation before its summary arrives runs AFTER the summary seed."""
from __future__ import annotations

import json
import os
import signal
import time
from pathlib import Path

from maxxing.sessions import service, store
from conftest import wait_for, wait_idle


def _prompts(mx) -> list[str]:
    f = mx["fake_dir"] / "calls.jsonl"
    return [json.loads(x)["prompt"] for x in f.read_text().splitlines()] if f.exists() else []


def _first(prompts: list[str], pred) -> int:
    return next(i for i, p in enumerate(prompts) if pred(p))


def test_the_summary_seed_runs_before_a_message_sent_meanwhile(client, topic, mx, monkeypatch):
    """The UI shows the new session at once: what the user types there waits for the summary, then follows it."""
    s = client.post("/api/sessions", json={"path": topic, "message": "first NOTOOL"}).json()
    wait_idle(client, s["id"])
    monkeypatch.setenv("FAKE_CLAUDE_DELAY", "0.4")       # the summary turn takes a few seconds, like a real one
    new = client.post(f"/api/sessions/{s['id']}/handoff").json()
    r = client.post(f"/api/sessions/{new['id']}/messages", json={"text": "next question NOTOOL"}).json()
    assert r["queued"] is True
    wait_for(lambda: (store.read(s["id"]) or {}).get("archived"), 40)
    n = wait_idle(client, new["id"], 40)
    assert n["turns"] == 2 and "handoff_pending" not in store.read(new["id"])
    prompts = _prompts(mx)
    seed = _first(prompts, lambda p: p.startswith("Context carried over"))
    mine = _first(prompts, lambda p: "next question" in p)
    assert seed < mine, "the user's message ran in an empty thread, before the hand-off summary"


def test_a_failed_summary_releases_the_waiting_message(client, topic, mx, monkeypatch):
    """Stopping the summary turn (or its failure) never keeps the continuation's messages waiting."""
    s = client.post("/api/sessions", json={"path": topic, "message": "first NOTOOL"}).json()
    wait_idle(client, s["id"])
    monkeypatch.setenv("FAKE_CLAUDE_DELAY", "0.5")
    new = client.post(f"/api/sessions/{s['id']}/handoff").json()
    client.post(f"/api/sessions/{new['id']}/messages", json={"text": "next question NOTOOL"})
    wait_for(lambda: (store.read(s["id"]) or {}).get("pid"), 10)
    client.post(f"/api/sessions/{s['id']}/stop")
    n = wait_idle(client, new["id"], 30)
    assert n["turns"] == 1 and "handoff_pending" not in store.read(new["id"])
    assert any("next question" in p for p in _prompts(mx))
    assert not store.read(s["id"]).get("archived")              # the old session is kept


def test_the_hold_expires_when_the_summary_never_comes(client, topic, mx):
    """A summary whose runner died never comes: after HANDOFF_HOLD_S the watcher lets the messages run."""
    meta = store.new_meta(topic, "orphan (cont.)")
    meta["handoff_pending"] = time.time()
    store.create(meta)
    sid = meta["id"]
    assert service.send_message(sid, "still there? NOTOOL")["queued"] is True
    service._scan(True)
    assert store.read(sid)["state"] == "idle" and len(store.read(sid)["queue"]) == 1    # still held
    store.update(sid, handoff_pending=time.time() - service.HANDOFF_HOLD_S - 1)
    wait_for(lambda: store.read(sid).get("turns") == 1, 20)          # the session watcher released it
    m = store.read(sid)
    assert "handoff_pending" not in m and not m.get("queue")


def test_an_expired_hold_is_ignored_by_a_new_message(client, topic, mx):
    """A message to a continuation whose hold expired starts at once."""
    meta = store.new_meta(topic, "late (cont.)")
    meta["handoff_pending"] = time.time() - service.HANDOFF_HOLD_S - 1
    store.create(meta)
    assert service.send_message(meta["id"], "hello NOTOOL")["queued"] is False
    assert wait_idle(client, meta["id"])["turns"] == 1


def _children(pid: int) -> list[int]:
    out: list[int] = []
    for t in Path(f"/proc/{pid}/task").glob("*/children"):
        out += [int(x) for x in t.read_text().split()]
    return out


def test_the_summary_survives_a_runner_dying_during_the_seed_turn(client, topic, mx):
    """The continuation's runner dies (reboot, kill) during the seed turn: its next message still gets the summary,
    and the seed turn itself carries it once."""
    s = client.post("/api/sessions", json={"path": topic, "message": "first NOTOOL"}).json()
    wait_idle(client, s["id"])
    client.patch(f"/api/sessions/{s['id']}", json={"title": "long SLOW work"})   # the seed turn quotes the title
    new = client.post(f"/api/sessions/{s['id']}/handoff").json()
    wait_for(lambda: (store.read(s["id"]) or {}).get("archived"), 40)
    pid = wait_for(lambda: (store.read(new["id"]) or {}).get("pid"), 20)
    wait_for(lambda: any(p.startswith("Context carried over") for p in _prompts(mx)), 20)
    kids = wait_for(lambda: _children(pid), 10)
    os.kill(pid, signal.SIGKILL)                          # the runner this test started
    for k in kids:                                        # and its fake Claude (own session)
        try:
            os.killpg(k, signal.SIGKILL)
        except OSError:
            pass
    wait_for(lambda: client.get(f"/api/sessions/{new['id']}").json()["state"] == "error", 20)
    seed = [p for p in _prompts(mx) if p.startswith("Context carried over")]
    assert len(seed) == 1 and seed[0].count("Context carried over") == 1   # the seed turn: summary once
    client.post(f"/api/sessions/{new['id']}/messages", json={"text": "next question NOTOOL"})
    wait_for(lambda: any("next question" in p for p in _prompts(mx)), 30)
    last = next(p for p in _prompts(mx) if "next question" in p)
    assert last.startswith("Context carried over"), "the message after the dead seed turn lost the summary"
    assert last.count("Context carried over") == 1
    client.post(f"/api/sessions/{new['id']}/stop")       # (the summary quotes the SLOW title: a long turn)
    wait_idle(client, new["id"], 30)


def test_a_message_sent_during_the_seed_turn_is_not_added_to_it(client, topic, mx):
    """The seed turn ends like a summary (no preview, no notification, no reply to the messaging app): a message
    sent meanwhile is neither injected into it nor steered into it, it runs as its own turn."""
    s = client.post("/api/sessions", json={"path": topic, "message": "first NOTOOL"}).json()
    wait_idle(client, s["id"])
    client.patch(f"/api/sessions/{s['id']}", json={"title": "a PAUSE"})   # the seed turn quotes the title: ~1.5 s
    new = client.post(f"/api/sessions/{s['id']}/handoff").json()
    sid = new["id"]
    wait_for(lambda: (lambda m: m.get("turn_kind") == "seed" and m.get("pid")
                      and "inject" in (m.get("runner_caps") or []))(store.read(sid) or {})
             and any(json.loads(x).get("type") == "init" for x in store.log_path(sid).read_text().splitlines() if x.strip()),
             30, 0.02)
    client.post(f"/api/sessions/{sid}/messages", json={"text": "next question NOTOOL"})
    assert service.inject(sid)["reason"] == "summary"
    assert service.steer(sid)["interrupted"] is False
    assert not (store.read(sid) or {}).get("steer_turn")
    assert not any(x.get("inject") for x in store.read(sid)["queue"])
    assert wait_idle(client, sid, 30)["turns"] == 2       # its own turn, after the seed turn
    assert store.read(sid).get("last_text")             # ... ended like a user turn: shown in the preview
