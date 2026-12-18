from __future__ import annotations

import json

from conftest import all_events, wait_idle
from maxxing.engines import claude_costfix as costfix
from maxxing.sessions import normalize, store


def test_turn_cost_is_the_increase_of_the_thread_total():
    assert store.turn_cost(1.40, 1.36) == 0.04
    assert store.turn_cost(0.5, 3.0) == 0.5          # a new thread starts again from zero
    assert store.thread_prev_cost({"thread_cost": {"csid": "a", "total": 2.0}}, "a") == 2.0
    assert store.thread_prev_cost({"thread_cost": {"csid": "a", "total": 2.0}}, "b") == 0.0


def test_runner_counts_each_turn_once(client, topic):
    s = client.post("/api/sessions", json={"path": topic, "message": "one NOTOOL"}).json()
    s1 = wait_idle(client, s["id"])
    client.post(f"/api/sessions/{s['id']}/messages", json={"text": "two NOTOOL"})
    s2 = wait_idle(client, s["id"])
    one = s1["cost_usd"]
    # the fake Claude reports the same running total pattern as the real one: per-turn costs must not pile up
    results = [e for e in all_events(client, s["id"]) if e["type"] == "result"]
    assert round(sum(r["cost_usd"] for r in results), 4) == round(s2["cost_usd"], 4)
    assert s2["cost_usd"] >= one
    m = store.read(s["id"])
    assert m["cost_v"] == 2 and m["thread_cost"]["csid"]


def test_costfix_repairs_an_old_session(client, topic):
    s = client.post("/api/sessions", json={"path": topic, "message": "x NOTOOL"}).json()
    wait_idle(client, s["id"])
    sid = s["id"]
    path = store.log_path(sid)
    # an old-style log: three turns of one thread reporting its running total, counted as 1 + 3 + 6 = 10
    lines = [json.dumps({"type": "result", "session_id": "t1", "total_cost_usd": t, "usage": {}, "mx_at": 1.7e9})
             for t in (1.0, 3.0, 6.0)]
    path.write_text("\n".join(lines) + "\n")
    with store.edit(sid) as m:
        m["cost_usd"], m["cost_v"], m["csid"] = 10.0, 1, "t1"
        m.pop("thread_cost", None)
    assert costfix.fix_session(sid) == "fixed"
    m = store.read(sid)
    assert m["cost_usd"] == 6.0 and m["thread_cost"] == {"csid": "t1", "total": 6.0}
    evs = normalize.normalize_lines(path.read_text().splitlines())
    assert [e["cost_usd"] for e in evs] == [1.0, 2.0, 3.0]
    assert costfix.fix_session(sid) == "done"


def test_costfix_keeps_a_line_added_while_it_rewrites_the_log(client, topic, monkeypatch):
    """The repair held the runner's lock, not the log's: a line added between its read and its rewrite was lost."""
    import threading
    import time
    s = client.post("/api/sessions", json={"path": topic, "message": "x NOTOOL"}).json()
    wait_idle(client, s["id"])
    sid = s["id"]
    path = store.log_path(sid)
    path.write_text(json.dumps({"type": "result", "session_id": "t1", "total_cost_usd": 1.0, "usage": {},
                                "mx_at": 1.7e9}) + "\n")
    with store.edit(sid) as m:
        m["cost_v"] = 1
    real, ts = costfix.os.fsync, []

    def meanwhile(fd):                                 # the log read, its new copy written, not yet in place
        if not ts:
            t = threading.Thread(target=store.append_log, args=(sid, {"type": "mx_hide", "upto": 1}))
            t.start()
            ts.append(t)
            time.sleep(0.3)                            # the line is added now, or waits for the log's lock
        return real(fd)
    monkeypatch.setattr(costfix.os, "fsync", meanwhile)
    assert costfix.fix_session(sid) == "fixed"
    ts[0].join(10)
    assert '"mx_hide"' in path.read_text()


def test_costfix_moves_the_engines_log_marks_with_their_lines(client, topic):
    """The repaired result lines get longer (mx_turn_cost): the byte marks of the meta (thread_log_at,
    engine_threads[].log_at) must follow, like compact-logs does, or an engine's catch-up starts mid-line."""
    s = client.post("/api/sessions", json={"path": topic, "message": "x NOTOOL"}).json()
    wait_idle(client, s["id"])
    sid = s["id"]
    path = store.log_path(sid)
    lines = [json.dumps({"type": "result", "session_id": "t1", "total_cost_usd": t, "usage": {}, "mx_at": 1.7e9})
             for t in (1.0, 3.0)]
    after = json.dumps({"type": "mx_user", "text": "later", "at": 1.7e9})
    path.write_text("\n".join(lines) + "\n" + after + "\n")
    mark = len(("\n".join(lines) + "\n").encode())            # start of the line the engines have not seen
    with store.edit(sid) as m:
        m["cost_v"], m["csid"], m["thread_log_at"] = 1, "t1", mark
        m["engine_threads"] = {"codex": {"log_at": mark}}
    assert costfix.fix_session(sid) == "fixed"
    data, meta = path.read_bytes(), store.read(sid)
    for at in (meta["thread_log_at"], meta["engine_threads"]["codex"]["log_at"]):
        assert data[at:].startswith(after.encode()), data[at:at + 40]


def test_costfix_moves_catch_up_at_too(client, topic):
    """catch_up_at (an engine switched to that has not answered yet: what it is told when it starts) is a byte
    mark of the log too: it follows its line like thread_log_at."""
    s = client.post("/api/sessions", json={"path": topic, "message": "x NOTOOL"}).json()
    wait_idle(client, s["id"])
    sid = s["id"]
    path = store.log_path(sid)
    lines = [json.dumps({"type": "result", "session_id": "t1", "total_cost_usd": t, "usage": {}, "mx_at": 1.7e9})
             for t in (1.0, 3.0)]
    after = json.dumps({"type": "mx_user", "text": "later", "at": 1.7e9})
    path.write_text("\n".join(lines) + "\n" + after + "\n")
    mark = len(("\n".join(lines) + "\n").encode())
    with store.edit(sid) as m:
        m["cost_v"], m["csid"], m["thread_log_at"], m["catch_up_at"] = 1, "t1", mark, mark
    assert costfix.fix_session(sid) == "fixed"
    data, meta = path.read_bytes(), store.read(sid)
    for at in (meta["thread_log_at"], meta["catch_up_at"]):
        assert data[at:].startswith(after.encode()), data[at:at + 40]
