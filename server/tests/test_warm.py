"""Warm Claude between two messages (runner._wait_warm, MAXXING_WARM_IDLE_S): after a conversation turn the runner
keeps its claude process for a while, the session idle meanwhile; the next message is written to that process (no
start, MCP servers already connected). Every case of messages waiting: queued behind a turn, sent while it waits,
at its deadline, two at once, edited, with a steer / an inject / a stop, a setting changed, the session deleted or
archived, Claude or the runner gone, the server short of memory, a failed turn, a summary, a scheduled job."""
from __future__ import annotations

import json
import os
import signal
import time

from conftest import all_events, wait_for, wait_idle

from maxxing.sessions import service, store


def calls(mx) -> list[dict]:
    f = mx["fake_dir"] / "calls.jsonl"
    return [json.loads(x) for x in f.read_text().splitlines()] if f.exists() else []


def continued(mx) -> list[bool]:
    return [bool(c.get("continued")) for c in calls(mx)]


def runner_pids(sid: str) -> list[int]:
    out = []
    for d in os.listdir("/proc"):
        if not d.isdigit():
            continue
        try:
            argv = open(f"/proc/{d}/cmdline", "rb").read().split(b"\0")
        except OSError:
            continue
        if sid.encode() in argv and any(b"runner" in a for a in argv):
            out.append(int(d))
    return out


def children(pid: int) -> list[int]:
    try:
        return [int(x) for x in open(f"/proc/{pid}/task/{pid}/children").read().split()]
    except OSError:
        return []


def warm(sid: str) -> bool:
    m = store.read(sid) or {}
    return m.get("state") == "idle" and bool(m.get("warm_until")) and bool(runner_pids(sid))


def cold(sid: str) -> bool:
    m = store.read(sid) or {}
    return not m.get("warm_until") and not runner_pids(sid)


def user_texts(client, sid: str) -> list[str]:
    return [e["text"] for e in all_events(client, sid) if e["type"] == "user"]


def answers(client, sid: str) -> list[str]:
    return [e["text"] for e in all_events(client, sid) if e["type"] == "assistant"]


def notes(client, sid: str) -> list[str]:
    return [e["text"] for e in all_events(client, sid) if e["type"] == "note"]


def start(client, topic, text: str = "first NOTOOL") -> str:
    return client.post("/api/sessions", json={"path": topic, "message": text}).json()["id"]


def send(client, sid: str, text: str) -> dict:
    return client.post(f"/api/sessions/{sid}/messages", json={"text": text}).json()


# ---- the plain cases -----------------------------------------------------------------------------------------------
def test_the_next_message_goes_to_the_kept_claude(client, topic, mx, monkeypatch):
    monkeypatch.setenv("MAXXING_WARM_IDLE_S", "20")
    sid = start(client, topic)
    wait_for(lambda: warm(sid), 15)
    s = client.get(f"/api/sessions/{sid}").json()
    assert s["state"] == "idle" and s["queue"] == 0 and s["error"] is None    # idle for the UI, stats, updates
    runner = runner_pids(sid)
    send(client, sid, "second NOTOOL")
    s = wait_idle(client, sid, 15)
    wait_for(lambda: warm(sid), 10)
    assert s["turns"] == 2 and s["error"] is None
    assert continued(mx) == [False, True]                                     # ONE claude process
    assert runner_pids(sid) == runner                                         # no runner started for it
    assert user_texts(client, sid) == ["first NOTOOL", "second NOTOOL"]
    assert not any("settings" in n or "Background" in n for n in notes(client, sid))


def test_it_ends_after_the_delay_and_the_next_message_starts_claude(client, topic, mx, monkeypatch):
    monkeypatch.setenv("MAXXING_WARM_IDLE_S", "1.5")
    sid = start(client, topic)
    wait_for(lambda: warm(sid), 15)
    wait_for(lambda: cold(sid), 10)                                           # runner and Claude gone
    send(client, sid, "later NOTOOL")
    s = wait_idle(client, sid, 15)
    assert s["turns"] == 2 and s["error"] is None and continued(mx) == [False, False]


def test_off_when_the_delay_is_zero(client, topic, mx):
    sid = start(client, topic)                                                # conftest: MAXXING_WARM_IDLE_S=0
    wait_idle(client, sid, 15)
    wait_for(lambda: cold(sid), 10)
    send(client, sid, "again NOTOOL")
    wait_idle(client, sid, 15)
    assert continued(mx) == [False, False]


def test_it_gives_the_memory_back_when_the_server_is_short(client, topic, mx, monkeypatch):
    monkeypatch.setenv("MAXXING_WARM_IDLE_S", "30")
    monkeypatch.setenv("MAXXING_WARM_MIN_FREE", "1.01")                       # never enough free memory
    sid = start(client, topic)
    wait_idle(client, sid, 15)
    wait_for(lambda: cold(sid), 5)                                            # well before the 30 s
    send(client, sid, "again NOTOOL")
    wait_idle(client, sid, 15)
    assert continued(mx) == [False, False]


# ---- messages waiting ----------------------------------------------------------------------------------------------
def test_messages_queued_behind_a_turn_run_in_order_in_the_same_claude(client, topic, mx, monkeypatch):
    monkeypatch.setenv("MAXXING_WARM_IDLE_S", "20")
    sid = start(client, topic, "PAUSE one")
    for t in ("two NOTOOL", "three NOTOOL", "four NOTOOL"):
        send(client, sid, t)
    s = wait_idle(client, sid, 30)
    assert user_texts(client, sid) == ["PAUSE one", "two NOTOOL", "three NOTOOL", "four NOTOOL"] or \
        user_texts(client, sid)[0] == "PAUSE one"                             # (queued reports may be merged)
    assert s["error"] is None and s["queue"] == 0
    wait_for(lambda: warm(sid), 10)
    send(client, sid, "five NOTOOL")
    s = wait_idle(client, sid, 15)
    assert s["error"] is None and continued(mx)[-1] is True and continued(mx)[0] is False
    assert user_texts(client, sid)[-1] == "five NOTOOL"


def test_two_messages_sent_at_once_while_it_waits(client, topic, mx, monkeypatch):
    monkeypatch.setenv("MAXXING_WARM_IDLE_S", "20")
    sid = start(client, topic)
    wait_for(lambda: warm(sid), 15)
    send(client, sid, "a NOTOOL")
    send(client, sid, "b NOTOOL")
    s = wait_idle(client, sid, 20)
    assert s["error"] is None and s["queue"] == 0
    assert user_texts(client, sid) == ["first NOTOOL", "a NOTOOL", "b NOTOOL"]
    assert continued(mx) == [False, True, True]


def test_the_message_being_sent_is_not_counted_as_waiting(client, topic, mx, monkeypatch):
    monkeypatch.setenv("MAXXING_WARM_IDLE_S", "20")
    sid = start(client, topic)
    wait_for(lambda: warm(sid), 15)
    send(client, sid, "PAUSE now")
    s = client.get(f"/api/sessions/{sid}").json()
    assert s["state"] == "running" and s["queue"] == 0                        # shown as sent, not as queued
    wait_idle(client, sid, 15)


def test_a_message_at_the_deadline_is_never_lost(client, topic, mx, monkeypatch):
    """The race: the runner ends its wait while the message is queued. Either it takes it, or the server starts a
    new runner - never both, never none."""
    monkeypatch.setenv("MAXXING_WARM_IDLE_S", "0.6")
    sid = start(client, topic)
    wait_idle(client, sid, 15)
    n = 1
    for delay in (0.3, 0.45, 0.55, 0.6, 0.65, 0.7, 0.8, 0.5, 0.62, 0.58):
        wait_for(lambda: (store.read(sid) or {}).get("state") == "idle", 15)
        time.sleep(delay)
        send(client, sid, f"m{n} NOTOOL")
        n += 1
        s = wait_idle(client, sid, 30)
        assert s["error"] is None, s
    s = wait_idle(client, sid, 30)
    assert s["turns"] == n and s["queue"] == 0
    assert user_texts(client, sid) == ["first NOTOOL"] + [f"m{i} NOTOOL" for i in range(1, n)]
    assert len([a for a in answers(client, sid)]) >= n
    wait_for(lambda: cold(sid), 10)


def test_queue_edited_then_a_new_message(client, topic, mx, monkeypatch):
    monkeypatch.setenv("MAXXING_WARM_IDLE_S", "20")
    sid = start(client, topic, "PAUSE one")
    send(client, sid, "queued 1")
    send(client, sid, "queued 2")
    taken = client.post(f"/api/sessions/{sid}/queue/take").json()
    assert [x["text"] for x in taken["messages"]] == ["queued 1", "queued 2"]
    wait_for(lambda: warm(sid), 15)
    send(client, sid, "edited NOTOOL")
    s = wait_idle(client, sid, 15)
    assert s["error"] is None and user_texts(client, sid) == ["PAUSE one", "edited NOTOOL"]
    assert continued(mx) == [False, True]


# ---- steer, inject, stop -------------------------------------------------------------------------------------------
def test_steer_a_turn_that_runs_in_the_kept_claude(client, topic, mx, monkeypatch):
    monkeypatch.setenv("MAXXING_WARM_IDLE_S", "20")
    sid = start(client, topic)
    wait_for(lambda: warm(sid), 15)
    send(client, sid, "SLOW long")
    wait_for(lambda: (store.read(sid) or {}).get("turn_id") and (store.read(sid) or {}).get("pid"), 10)
    time.sleep(0.5)
    send(client, sid, "change of plan NOTOOL")
    assert client.post(f"/api/sessions/{sid}/steer").json()["interrupted"] is True
    t0 = time.time()
    s = wait_idle(client, sid, 30)
    assert time.time() - t0 < 20 and s["error"] is None and s["turns"] == 3
    assert continued(mx) == [False, True, True]
    assert any("interrupted your previous turn" in a for a in answers(client, sid))


def test_inject_into_a_turn_that_runs_in_the_kept_claude(client, topic, mx, monkeypatch):
    monkeypatch.setenv("MAXXING_WARM_IDLE_S", "20")
    sid = start(client, topic)
    wait_for(lambda: warm(sid), 15)
    send(client, sid, "WAITMSG job NOTOOL")
    wait_for(lambda: "Waiting for a message." in store.log_path(sid).read_text(), 10)
    send(client, sid, "and also Y")
    assert client.post(f"/api/sessions/{sid}/inject").json()["injected"] is True
    s = wait_idle(client, sid, 20)
    assert s["error"] is None and s["queue"] == 0
    assert any("Read mid-turn: and also Y" in a for a in answers(client, sid))
    assert continued(mx)[:2] == [False, True]


def test_stop_a_turn_of_the_kept_claude_then_go_on(client, topic, mx, monkeypatch):
    monkeypatch.setenv("MAXXING_WARM_IDLE_S", "20")
    sid = start(client, topic)
    wait_for(lambda: warm(sid), 15)
    send(client, sid, "SLOW long")
    wait_for(lambda: (store.read(sid) or {}).get("pid"), 10)
    time.sleep(0.5)
    client.post(f"/api/sessions/{sid}/stop")
    s = wait_idle(client, sid, 20)
    assert s["state"] == "idle"
    assert "Stopped." in notes(client, sid)
    send(client, sid, "after stop NOTOOL")
    s = wait_idle(client, sid, 20)
    assert s["error"] is None and user_texts(client, sid)[-1] == "after stop NOTOOL"
    assert continued(mx)[-1] is False                                          # the stopped Claude was killed


def test_stop_while_it_waits_changes_nothing(client, topic, mx, monkeypatch):
    monkeypatch.setenv("MAXXING_WARM_IDLE_S", "20")
    sid = start(client, topic)
    wait_for(lambda: warm(sid), 15)
    client.post(f"/api/sessions/{sid}/stop")                                  # idle: nothing to stop
    send(client, sid, "next NOTOOL")
    s = wait_idle(client, sid, 15)
    assert s["error"] is None and continued(mx) == [False, True]


# ---- what ends the wait --------------------------------------------------------------------------------------------
def test_a_setting_changed_meanwhile_starts_a_new_claude_silently(client, topic, mx, monkeypatch):
    monkeypatch.setenv("MAXXING_WARM_IDLE_S", "20")
    sid = start(client, topic)
    wait_for(lambda: warm(sid), 15)
    client.patch(f"/api/sessions/{sid}", json={"model": "claude-opus-5-5"})
    send(client, sid, "with opus NOTOOL")
    s = wait_idle(client, sid, 15)
    assert s["error"] is None and continued(mx) == [False, False]
    assert "claude-opus-5-5" in calls(mx)[-1]["argv"]
    assert not any("settings of this session changed" in n for n in notes(client, sid))


def test_deleting_the_session_ends_it(client, topic, mx, monkeypatch):
    monkeypatch.setenv("MAXXING_WARM_IDLE_S", "30")
    sid = start(client, topic)
    wait_for(lambda: warm(sid), 15)
    runner = runner_pids(sid)[0]
    kept = children(runner)
    assert kept
    client.delete(f"/api/sessions/{sid}")
    wait_for(lambda: not runner_pids(sid), 10)
    wait_for(lambda: not any(os.path.exists(f"/proc/{p}/cmdline") and open(f"/proc/{p}/cmdline").read()
                             for p in kept), 15)                              # its Claude ended too


def test_archiving_the_session_ends_it(client, topic, mx, monkeypatch):
    monkeypatch.setenv("MAXXING_WARM_IDLE_S", "30")
    sid = start(client, topic)
    wait_for(lambda: warm(sid), 15)
    client.patch(f"/api/sessions/{sid}", json={"archived": True})
    wait_for(lambda: cold(sid), 10)


def test_claude_gone_meanwhile(client, topic, mx, monkeypatch):
    monkeypatch.setenv("MAXXING_WARM_IDLE_S", "30")
    sid = start(client, topic)
    wait_for(lambda: warm(sid), 15)
    for p in children(runner_pids(sid)[0]):
        os.killpg(p, signal.SIGKILL)
    wait_for(lambda: cold(sid), 10)
    send(client, sid, "next NOTOOL")
    s = wait_idle(client, sid, 15)
    assert s["error"] is None and s["turns"] == 2


def test_runner_killed_meanwhile_the_message_still_runs(client, topic, mx, monkeypatch):
    monkeypatch.setenv("MAXXING_WARM_IDLE_S", "30")
    sid = start(client, topic)
    wait_for(lambda: warm(sid), 15)
    for p in runner_pids(sid):
        os.kill(p, signal.SIGKILL)                                             # its Claude sees stdin close
    wait_for(lambda: not runner_pids(sid), 10)
    assert (store.read(sid) or {}).get("warm_until")                          # left behind: must not matter
    send(client, sid, "next NOTOOL")
    s = wait_idle(client, sid, 20)
    assert s["error"] is None and s["turns"] == 2 and continued(mx) == [False, False]


def test_claude_update_waits_for_the_kept_claude(client, topic, mx, monkeypatch):
    from maxxing import claude_update
    monkeypatch.setenv("MAXXING_WARM_IDLE_S", "2")
    sid = start(client, topic)
    wait_for(lambda: warm(sid), 15)
    assert claude_update._exclusive() is None                                 # never replaced under a live Claude
    wait_for(lambda: cold(sid), 10)
    fd = wait_for(claude_update._exclusive, 5)
    os.close(fd)


# ---- turns that never keep their Claude ----------------------------------------------------------------------------
def test_a_failed_turn_is_not_kept(client, topic, mx, monkeypatch):
    monkeypatch.setenv("MAXXING_WARM_IDLE_S", "20")
    sid = start(client, topic, "FAIL")
    wait_idle(client, sid, 15)
    wait_for(lambda: cold(sid), 10)
    send(client, sid, "retry NOTOOL")
    s = wait_idle(client, sid, 15)
    assert s["error"] is None and continued(mx)[-1] is False


def test_a_summary_starts_a_fresh_claude(client, topic, mx, monkeypatch):
    monkeypatch.setenv("MAXXING_WARM_IDLE_S", "20")
    sid = start(client, topic)
    wait_for(lambda: warm(sid), 15)
    client.post(f"/api/sessions/{sid}/compact")
    wait_idle(client, sid, 20)
    wait_for(lambda: cold(sid), 10)                                           # the summary turn is not kept
    send(client, sid, "after summary NOTOOL")
    s = wait_idle(client, sid, 15)
    assert s["error"] is None and continued(mx)[-1] is False and "--session-id" in calls(mx)[-1]["argv"]


def test_a_scheduled_job_session_is_not_kept(client, topic, mx, monkeypatch):
    monkeypatch.setenv("MAXXING_WARM_IDLE_S", "20")
    sid = client.post("/api/sessions", json={"path": topic}).json()["id"]
    store.update(sid, cron=True)
    service._enqueue(sid, service._item("job NOTOOL", [], "cron"))
    wait_idle(client, sid, 15)
    wait_for(lambda: cold(sid), 10)


def test_a_background_task_then_the_next_message_in_the_same_claude(client, topic, mx, monkeypatch):
    monkeypatch.setenv("MAXXING_WARM_IDLE_S", "20")
    monkeypatch.setenv("FAKE_CLAUDE_BG_S", "1.5")
    sid = start(client, topic, "BGTASK:job NOTOOL")
    wait_for(lambda: (mx["fake_dir"] / "bg-job.done").exists(), 15)
    wait_for(lambda: warm(sid), 15)                                           # after Claude's own follow-up
    assert any("Background task job finished" in a for a in answers(client, sid))
    send(client, sid, "next NOTOOL")
    s = wait_idle(client, sid, 15)
    assert s["error"] is None and continued(mx) == [False, True]


def test_the_kept_claude_keeps_its_browser_token(client, topic, mx, monkeypatch):
    """Its browser MCP server still sends the token of the turn it was started for: the next turn's file holds it."""
    from maxxing.browser import turns
    monkeypatch.setenv("MAXXING_WARM_IDLE_S", "20")
    client.put("/api/settings", json={"browser_feature": True})
    client.put("/api/browser/owner", json={"path": topic, "enabled": True})
    sid = start(client, topic, "PAUSE one")
    first = wait_for(lambda: (turns.read_turn(sid) or {}).get("token"), 10)
    wait_for(lambda: warm(sid), 15)
    assert turns.read_turn(sid) is None                                       # no browser between two turns
    send(client, sid, "PAUSE two")
    second = wait_for(lambda: (turns.read_turn(sid) or {}).get("token"), 10)
    wait_idle(client, sid, 15)
    assert continued(mx) == [False, True] and second == first


def test_at_most_warm_max_kept_claude_the_oldest_gives_way(client, topic, mx, monkeypatch):
    monkeypatch.setenv("MAXXING_WARM_IDLE_S", "30")
    monkeypatch.setenv("MAXXING_WARM_MAX", "2")
    a = start(client, topic, "a NOTOOL")
    wait_for(lambda: warm(a), 15)
    b = start(client, topic, "b NOTOOL")
    wait_for(lambda: warm(b), 15)
    assert warm(a)                                                            # two fit
    c = start(client, topic, "c NOTOOL")
    wait_for(lambda: warm(c), 15)
    wait_for(lambda: cold(a), 10)                                             # the oldest gave way
    assert warm(b) and warm(c)
    send(client, a, "again NOTOOL")                                           # and still answers
    s = wait_idle(client, a, 15)
    assert s["error"] is None and s["turns"] == 2
    wait_for(lambda: warm(a), 10)
    wait_for(lambda: cold(b), 10)                                             # b is the oldest now


def test_a_turn_told_its_time_is_nearly_up_does_not_keep_its_claude(client, topic, mx, monkeypatch):
    """The time warning written late in a turn is answered as a turn of its own: kept, that Claude would give this
    answer to the next message."""
    monkeypatch.setenv("MAXXING_WARM_IDLE_S", "30")
    monkeypatch.setenv("MAXXING_TIME_WARN_MIN_S", "0")
    monkeypatch.setenv("MAXXING_TIME_WARN_LEAD_MIN", "5")
    monkeypatch.setenv("FAKE_CLAUDE_DELAY", "0.8")
    sid = service.create_session(topic, message="first NOTOOL", timeout_s=8)["id"]
    wait_idle(client, sid, 30)
    assert any("min left before the time limit" in n for n in notes(client, sid))
    send(client, sid, "second NOTOOL")
    wait_idle(client, sid, 30)
    a = answers(client, sid)
    assert "Echo: second NOTOOL" in a and not any("About 1 min left" in x for x in a), a


def test_warn_not_sent_still_keeps_claude(client, topic, mx, monkeypatch):
    """The time warning falls due once the turn is over (a background task still runs): it is not written, so the
    turn's Claude is still kept for the next message."""
    monkeypatch.setenv("MAXXING_WARM_IDLE_S", "30")
    monkeypatch.setenv("MAXXING_TIME_WARN_MIN_S", "0")
    monkeypatch.setenv("MAXXING_TIME_WARN_LEAD_MIN", "6")
    monkeypatch.setenv("FAKE_CLAUDE_BG_S", "3")
    sid = service.create_session(topic, message="BGTASK:job NOTOOL", timeout_s=8)["id"]
    wait_for(lambda: (mx["fake_dir"] / "bg-job.done").exists(), 15)
    wait_for(lambda: warm(sid), 15)
    assert not any("min left before the time limit" in n for n in notes(client, sid))
    send(client, sid, "second NOTOOL")
    s = wait_idle(client, sid, 30)
    assert s["error"] is None and continued(mx) == [False, True]


def test_runner_dies_between_enqueue_and_take(client, topic, mx, monkeypatch):
    """A message queued for the runner keeping its Claude (no runner started), that dies before taking it: a new
    runner takes the message, the session does not end in error with it still queued."""
    monkeypatch.setenv("MAXXING_WARM_IDLE_S", "60")
    monkeypatch.setattr(store, "SPAWN_GRACE_S", 8.0)
    sid = start(client, topic)
    wait_for(lambda: warm(sid), 15)
    pids = runner_pids(sid)
    for p in pids:
        os.kill(p, signal.SIGSTOP)                    # frozen: it does not look at the queue
    send(client, sid, "lost? NOTOOL")
    for p in pids:
        os.kill(p, signal.SIGKILL)
        os.kill(p, signal.SIGCONT)
    wait_for(lambda: not set(pids) & set(runner_pids(sid)), 10)
    wait_for(lambda: "Echo: lost? NOTOOL" in answers(client, sid), 40)
    s = wait_idle(client, sid, 20)
    assert s["error"] is None and s["queue"] == 0
    assert user_texts(client, sid) == ["first NOTOOL", "lost? NOTOOL"]
