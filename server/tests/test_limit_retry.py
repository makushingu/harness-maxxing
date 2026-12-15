"""A cron job or an agent run stopped by Claude's usage limit starts again after the reset (crons.text_reset,
crons.limit_retry_at, agents._plan_limit_retry / retry_limits)."""
import datetime as dt
import time
from zoneinfo import ZoneInfo

import pytest

from _org_helpers import org  # noqa: F401
from conftest import wait_for
from maxxing import agents, config, crons
from maxxing.engines import claude_code

UTC = ZoneInfo("UTC")
A = "projects/acme/topics/blog/agents/writer"
LIMIT = "You've hit your session limit · resets 4pm (UTC)"


def ts(d, h, mi=0, zone=UTC) -> float:
    return dt.datetime(2026, 11, d, h, mi, tzinfo=zone).timestamp()


@pytest.mark.parametrize("text, now, want", [
    (LIMIT, ts(17, 15), ts(17, 16)),                                       # later today
    ("You've hit your limit · resets 4:30pm", ts(17, 15), ts(17, 16, 30)),  # no zone: UTC
    ("You've hit your limit · resets 4am", ts(17, 15), ts(18, 4)),         # passed today: tomorrow
    ("You've hit your limit · resets 12am (UTC)", ts(17, 15), ts(18, 0)),
    ("You've hit your limit · resets 12pm (UTC)", ts(17, 11), ts(17, 12)),
    (LIMIT, ts(17, 16, 5), ts(17, 16)),          # read just after the reset: that reset, not tomorrow's
    (LIMIT, ts(17, 17), ts(18, 16)),             # long past: the next one
    ("You've hit your limit · resets 4pm (Europe/Paris)", ts(17, 13), ts(17, 15)),
    ("You've hit your limit · resets 4pm (PST)", ts(17, 15), ts(17, 16)),  # unknown zone: UTC
])
def test_text_reset_reads_the_hour_of_claude_code_message(text, now, want):
    assert claude_code.text_reset(text, now) == want


@pytest.mark.parametrize("text", [
    LIMIT,
    "You've hit your limit · resets 4pm (UTC)",
    "You've hit your 5-hour limit · resets 11pm (UTC)",    # a hyphen in the plan's window
    "You’ve hit your weekly limit · resets Mon 9am",
    "5-hour limit reached ∙ resets 4pm",
    "Claude AI usage limit reached|1763395200",
])
def test_claude_code_usage_limit_messages_are_read_as_the_limit(text):
    assert claude_code.failure_kind(text, "") == "limit"
    assert claude_code.failure_kind("", text) == "limit"


@pytest.mark.parametrize("text", ["You've hit your limit", "resets 13pm", "resets 4:75pm", "", "the cache resets daily"])
def test_text_reset_without_a_valid_hour_is_unknown(text):
    assert claude_code.text_reset(text, ts(17, 15)) is None


def test_limit_reset_keeps_its_order_epoch_then_reported_limits_then_text(org):
    from maxxing import claude_auth
    now = time.time()
    assert crons.limit_reset(f"usage limit reached|{int(now) + 600}", now) == int(now) + 600
    text_at = claude_code.text_reset(LIMIT, now)
    assert crons.limit_reset(LIMIT, now) == text_at
    claude_auth.record_limits({"unifiedWindows": {"five_hour": {"utilization": 1.0, "resetsAt": now + 3600}}})
    assert crons.limit_reset(LIMIT, now) == pytest.approx(now + 3600)


def test_cron_limit_retry_is_one_minute_after_the_reset_of_the_message(org):
    claude, now = {"kind": "claude"}, ts(17, 15)
    p = crons.retry_plan(claude, ok=False, attempt=1, timed_out=False, text=LIMIT, now=now)
    assert p == {"at": ts(17, 16) + 60, "attempt": 2, "reason": "limit"}
    config.update_config(limit_retry_delay_s=300)
    assert crons.retry_plan(claude, ok=False, attempt=1, timed_out=False, text=LIMIT, now=now)["at"] == ts(17, 16) + 300
    config.update_config(limit_retry_delay_s=0)          # the reset is now: at least a minute from now
    assert crons.retry_plan(claude, ok=False, attempt=1, timed_out=False, text=LIMIT,
                            now=ts(17, 16, 5))["at"] == ts(17, 16, 5) + 60
    # more than a day away (a weekly limit): no retry, the next scheduled run will do
    far = f"usage limit reached|{int(now + 3 * 86400)}"
    assert crons.retry_plan(claude, ok=False, attempt=1, timed_out=False, text=far, now=now) is None
    # switched off: a limit is never retried; other passing failures still are
    config.update_config(limit_retry=False)
    assert crons.retry_plan(claude, ok=False, attempt=1, timed_out=False, text=LIMIT, now=now) is None
    assert crons.retry_plan(claude, ok=False, attempt=1, timed_out=False, text="API Error: 529 overloaded",
                            now=now)["reason"] == "transient"


def test_settings_expose_the_limit_retry(client):
    s = client.get("/api/settings").json()
    assert s["limit_retry"] is True and s["limit_retry_delay_s"] == 60
    r = client.put("/api/settings", json={"limit_retry_delay_s": 4000})
    assert r.status_code == 400 and r.json()["error"] == "invalid_limit_retry_delay"
    assert client.put("/api/settings", json={"limit_retry": False, "limit_retry_delay_s": 120}).status_code == 200
    s = client.get("/api/settings").json()
    assert s["limit_retry"] is False and s["limit_retry_delay_s"] == 120 and crons.limit_retry_on() is False


# ---- agents ---------------------------------------------------------------------------------------------------
def _agent(client) -> None:
    assert client.put("/api/settings", json={"agents_page": True}).status_code == 200
    r = client.post("/api/agents", json={"topic_path": "projects/acme/topics/blog", "name": "writer"})
    assert r.status_code == 200, r.text


def _results() -> list[dict]:
    return [m for m in agents.thread(A) if m["kind"] == "result"]


def test_agent_run_stopped_by_the_limit_starts_again_in_its_session_after_the_reset(client, topic):
    _agent(client)
    sid = agents.fire(A, trigger="manual", prompt="NOTOOL HITLIMIT", source="command line")["session"]["id"]
    wait_for(lambda: agents._read_state(A).get("limit_retry"))
    e = agents._read_state(A)["limit_retry"][0]
    assert e["session"] == sid and e["attempt"] == 1 and set(e) == {"at", "session", "attempt"}
    assert e["at"] == claude_code.text_reset(LIMIT, time.time()) + 60
    note = [m for m in agents.thread(A) if m["kind"] == "note" and m.get("status") == "limit_retry"]
    assert note and note[-1]["session"] == sid
    assert agents.retry_limits() == 0                     # not due yet
    wait_for(lambda: agents.gate(A) != "busy")          # the stopped run gave the budget back
    st = agents._read_state(A)
    st["limit_retry"][0]["at"] = time.time() - 1
    agents._write_state(A, st)
    assert agents.retry_limits() == 1
    run = [m for m in agents.thread(A) if m["kind"] == "run"][-1]
    assert run["trigger"] == agents.LIMIT_RETRY_TRIGGER and run["session"] == sid
    wait_for(lambda: len(_results()) >= 2 and _results()[-1]["ok"], timeout=15)
    wait_for(lambda: "limit_retry" not in agents._read_state(A))   # the retry worked: nothing left
    assert agents.retry_limits() == 0


def test_agent_limit_retry_waits_for_a_held_budget_and_skips_otherwise(client, topic, monkeypatch):
    _agent(client)
    agents._plan_limit_retry(A, "s_x", False, LIMIT, "", {})
    st = agents._read_state(A)
    st["limit_retry"][0]["at"] = time.time() - 1
    agents._write_state(A, st)
    monkeypatch.setattr("maxxing.sessions.service.session_exists", lambda sid: True)
    monkeypatch.setattr(agents, "gate", lambda path, owner=False: "busy")
    assert agents.retry_limits() == 0 and agents._read_state(A).get("limit_retry")   # waits for the next pass
    monkeypatch.setattr(agents, "gate", lambda path, owner=False: "budget")
    assert agents.retry_limits() == 0 and "limit_retry" not in agents._read_state(A)
    assert agents.thread(A)[-1]["kind"] == "skip" and agents.thread(A)[-1]["reason"] == "budget"


def test_agent_limit_retry_is_dropped_for_a_session_moved_out_of_the_agent(client, topic, monkeypatch):
    from maxxing.sessions import store
    _agent(client)
    meta = store.new_meta("projects/acme/topics/blog", "moved")      # was the agent's, moved to its topic
    store.create(meta)
    agents._plan_limit_retry(A, meta["id"], False, LIMIT, "", {})
    st = agents._read_state(A)
    st["limit_retry"][0]["at"] = time.time() - 1
    agents._write_state(A, st)
    sent = []
    monkeypatch.setattr("maxxing.sessions.service.send_message", lambda *a, **k: sent.append(a))
    monkeypatch.setattr(agents, "gate", lambda path, owner=False: None)
    assert agents.retry_limits() == 0 and not sent and "limit_retry" not in agents._read_state(A)


def test_agent_limit_retry_is_dropped_when_the_owner_carried_on_first(client, topic):
    """A turn of the stopped session that ends without the limit (the owner went on by hand): no retry left."""
    _agent(client)
    agents._plan_limit_retry(A, "s_x", False, LIMIT, "", {})
    assert agents._read_state(A)["limit_retry"]
    agents._plan_limit_retry(A, "s_x", True, "done", "", {})
    assert "limit_retry" not in agents._read_state(A)


def test_agent_limit_retry_is_left_to_the_cron_and_follows_the_setting(client, topic):
    _agent(client)
    agents._plan_limit_retry(A, "s_x", False, LIMIT, "", {"MAXXING_CRON_ID": "c_aaaaaa"})
    assert "limit_retry" not in agents._read_state(A)     # the cron job's retry_plan starts it again
    agents._plan_limit_retry(A, "s_x", False, "API Error: 529 overloaded", "", {})
    assert "limit_retry" not in agents._read_state(A)     # only the usage limit
    config.update_config(limit_retry=False)
    agents._plan_limit_retry(A, "s_x", False, LIMIT, "", {})
    assert "limit_retry" not in agents._read_state(A)
    config.update_config(limit_retry=True)
    for attempt in range(1, crons.MAX_RETRIES + 1):       # the same session stopped again: at most MAX_RETRIES
        agents._plan_limit_retry(A, "s_x", False, LIMIT, "", {})
        e = agents._read_state(A)["limit_retry"][0]
        assert e["attempt"] == attempt
        st = agents._read_state(A)
        st["limit_retry"][0]["fired"] = True
        agents._write_state(A, st)
    agents._plan_limit_retry(A, "s_x", False, LIMIT, "", {})
    assert "limit_retry" not in agents._read_state(A)


def test_agent_limit_retry_follows_a_renamed_topic(client, topic):
    """The topic is renamed while the agent waits for the reset: its retry waits under the new path."""
    _agent(client)
    agents._plan_limit_retry(A, "s_x", False, LIMIT, "", {})
    assert A in agents._limit_waiting
    assert client.patch("/api/workspace/projects/acme/topics/blog", json={"name": "news"}).status_code == 200
    moved = A.replace("/blog/", "/news/")
    assert A not in agents._limit_waiting and moved in agents._limit_waiting
    assert agents._read_state(moved).get("limit_retry")


def test_agent_limit_retry_drops_a_damaged_entry(client, topic):
    _agent(client)
    st = agents._read_state(A)
    st["limit_retry"] = {"at": "soon", "session": "s_x", "attempt": 1}
    agents._write_state(A, st)
    agents._limit_waiting.add(A)
    assert agents.retry_limits() == 0
    assert "limit_retry" not in agents._read_state(A) and A not in agents._limit_waiting


def test_agent_limit_retry_is_sent_once_when_what_follows_the_send_fails(client, topic, monkeypatch):
    _agent(client)
    agents._plan_limit_retry(A, "s_x", False, LIMIT, "", {})
    st = agents._read_state(A)
    st["limit_retry"][0]["at"] = time.time() - 1
    agents._write_state(A, st)
    sent = []
    monkeypatch.setattr("maxxing.sessions.service.session_exists", lambda sid: True)
    monkeypatch.setattr("maxxing.sessions.service.send_message", lambda sid, text, **kw: sent.append(sid))
    monkeypatch.setattr(agents, "gate", lambda path, owner=False: None)

    def disk_full(*a, **k):
        raise OSError("No space left on device")
    monkeypatch.setattr(agents, "_hold_left", disk_full)
    agents.retry_limits()
    agents.retry_limits()                                 # the next pass of the server loop
    assert sent == ["s_x"]                                # one paid retry, not one per pass
    assert agents._read_state(A)["limit_retry"][0]["fired"] is True


def test_agent_limit_retry_keeps_every_session_stopped_while_it_waits(client, topic, monkeypatch):
    """A message sent to the agent while it waits for the reset (a run in a new session, stopped too) gets its own
    retry: the first session's is not replaced. They start one at a time, as the budget is given back."""
    _agent(client)
    agents._plan_limit_retry(A, "s_1", False, LIMIT, "", {})
    agents._plan_limit_retry(A, "s_2", False, LIMIT, "", {})
    agents._plan_limit_retry(A, "s_1", False, LIMIT, "", {})        # stopped again before the reset: still one
    st = agents._read_state(A)
    assert [e["session"] for e in st["limit_retry"]] == ["s_2", "s_1"]
    for e in st["limit_retry"]:
        e["at"] = time.time() - 1
    st["limit_retry"][0]["at"] -= 1                                  # s_2's reset came first
    agents._write_state(A, st)
    sent = []
    monkeypatch.setattr("maxxing.sessions.service.session_exists", lambda sid: True)
    monkeypatch.setattr("maxxing.sessions.service.send_message", lambda sid, text, **kw: sent.append(sid))
    monkeypatch.setattr(agents, "_hold_left", lambda *a, **k: None)
    monkeypatch.setattr(agents, "gate", lambda path, owner=False: None)
    assert agents.retry_limits() == 1 and sent == ["s_2"]            # one run at a time
    monkeypatch.setattr(agents, "gate", lambda path, owner=False: "busy")
    assert agents.retry_limits() == 0 and sent == ["s_2"]            # its run holds the budget
    agents._plan_limit_retry(A, "s_2", True, "Done.", "", {})        # it ended: its entry goes
    assert [e["session"] for e in agents._read_state(A)["limit_retry"]] == ["s_1"]
    monkeypatch.setattr(agents, "gate", lambda path, owner=False: None)
    assert agents.retry_limits() == 1 and sent == ["s_2", "s_1"]
    assert A not in agents._limit_waiting
    agents._plan_limit_retry(A, "s_1", True, "Done.", "", {})
    assert "limit_retry" not in agents._read_state(A)


def test_agent_limit_retry_reads_the_single_entry_of_an_older_state(client, topic, monkeypatch):
    _agent(client)
    st = agents._read_state(A)
    st["limit_retry"] = {"at": time.time() - 1, "session": "s_old", "attempt": 1}
    agents._write_state(A, st)
    agents._limit_waiting.add(A)
    agents._plan_limit_retry(A, "s_new", False, LIMIT, "", {})       # a new stopped session keeps the old one
    assert [e["session"] for e in agents._read_state(A)["limit_retry"]] == ["s_old", "s_new"]
    sent = []
    monkeypatch.setattr("maxxing.sessions.service.session_exists", lambda sid: True)
    monkeypatch.setattr("maxxing.sessions.service.send_message", lambda sid, text, **kw: sent.append(sid))
    monkeypatch.setattr(agents, "_hold_left", lambda *a, **k: None)
    monkeypatch.setattr(agents, "gate", lambda path, owner=False: None)
    assert agents.retry_limits() == 1 and sent == ["s_old"]


def test_agent_limit_retry_keeps_the_waiting_entries_first_past_the_cap(client, topic):
    st = {}
    started = [{"at": 1, "session": f"s_f{i}", "attempt": 1, "fired": True} for i in range(3)]
    waiting = [{"at": 1, "session": f"s_w{i}", "attempt": 1} for i in range(agents.LIMIT_RETRY_KEEP)]
    agents._put_limit_entries(st, started + waiting)
    assert st["limit_retry"] == waiting
    agents._put_limit_entries(st, [])
    assert "limit_retry" not in st
