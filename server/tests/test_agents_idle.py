"""Agents that burn tokens for nothing: a turn killed before Claude reports its cost (timeout), a cron timeout
above the agent's own, the run note against waiting inside a run, a group session resumed after a long pause
(maxxing/agent_cost.py, agents.py, agent_rooms.py)."""
from __future__ import annotations

import json
import time

from conftest import wait_for, wait_idle
from maxxing import agent_cost, agent_rooms, agents
from maxxing.engines import claude_code, contract

A = "projects/acme/topics/blog/agents/writer"


def _on(client) -> None:
    assert client.put("/api/settings", json={"agents_page": True}).status_code == 200


def _create(client, **extra) -> dict:
    r = client.post("/api/agents", json={"topic_path": "projects/acme/topics/blog", "name": "writer",
                                         "display_name": "Writer", "sandbox": False, **extra})
    assert r.status_code == 200, r.text
    return r.json()


def _asst(mid: str, model: str, cr: int, cw: int = 0, out: int = 0, parent: str | None = None) -> str:
    return json.dumps({"type": "assistant", "parent_tool_use_id": parent,
                       "message": {"id": mid, "model": model, "usage": {
                           "input_tokens": 0, "output_tokens": out, "cache_read_input_tokens": cr,
                           "cache_creation_input_tokens": cw}}})


def _use(model: str, cr: int = 0, cw: int = 0, out: int = 0, mid: str = "") -> str:
    """A `usage` event of the contract (one per call to the model)."""
    return json.dumps(contract.ev("usage", model=model, input=0, output=out, cache_read=cr, cache_write=cw,
                                  **({"id": mid} if mid else {})))


def test_last_turn_prices_a_turn_of_the_contract_without_result():
    old = [json.dumps({"type": "mx_user", "text": "before"}), _use("claude-opus-5-5", 10 ** 9),
           json.dumps(contract.ev("result", ok=True)), json.dumps({"type": "mx_done", "code": 0, "at": 1})]
    turn = [json.dumps({"type": "mx_user", "text": "Run de TRAVAIL."}),
            _use("claude-opus-5-5", 1_000_000, cw=100_000, out=1000), _use("claude-sonnet-5-5", 2_000_000),
            json.dumps({"type": "mx_done", "code": 143, "stopped": False, "timed_out": True, "at": 50})]
    done, usage, usd = agent_cost.last_turn(old + turn)
    assert done["timed_out"] and usage["cache_read"] == 3_000_000 and usage["output"] == 1000 + claude_code.HIDDEN_PER_MESSAGE
    assert usd == round(0.2 + 0.5 + 0.02 + 0.2 + 0.003, 6)     # the sonnet call: no output reported, the hidden 300 x 10
    assert agent_cost.last_turn(old)[0] is None
    assert agent_cost.last_turn(old + turn[:-1])[0] is None
    stopped = turn[:-1] + [json.dumps({"type": "mx_done", "code": 143, "stopped": True})]
    assert agent_cost.last_turn(old + stopped)[0] is None
    # Add to plan: the injected message does not start a new turn; the one sent at `at` is found by its time
    inj = [turn[0], turn[1], json.dumps({"type": "mx_user", "text": "more", "injected": True}), turn[2], turn[3]]
    assert agent_cost.last_turn(inj)[1]["cache_read"] == 3_000_000
    lost = [json.dumps({"type": "mx_user", "text": "work", "at": 10.0}), _use("claude-opus-5-5", out=1_000_000), turn[3]]
    nxt = [json.dumps({"type": "mx_user", "text": "queued", "at": 60.0}), _use("claude-opus-5-5", out=5)]
    assert agent_cost.last_turn(lost + nxt)[0] is None
    assert agent_cost.last_turn(lost + nxt, 10.0)[2] == 20.0 and agent_cost.last_turn(lost + nxt, 999.0)[0] is None


def test_last_turn_prices_a_turn_without_result():
    old = [json.dumps({"type": "mx_user", "text": "before"}), _asst("m0", "claude-opus-5-5", 10 ** 9),
           json.dumps({"type": "result", "total_cost_usd": 1}), json.dumps({"type": "mx_done", "code": 0, "at": 1})]
    turn = [json.dumps({"type": "mx_user", "text": "Run de TRAVAIL."}),
            _asst("m1", "claude-opus-5-5", 1_000_000, cw=100_000, out=1000),
            _asst("m1", "claude-opus-5-5", 1_000_000, cw=100_000, out=1000),      # same message, another block
            _asst("s1", "claude-sonnet-5-5", 2_000_000, parent="toolu_x"),        # a sub-agent counts too
            json.dumps({"type": "mx_done", "code": 143, "stopped": False, "timed_out": True, "at": 50})]
    done, usage, usd = agent_cost.last_turn(old + turn)
    hidden = claude_code.HIDDEN_PER_MESSAGE
    assert done["timed_out"] and usage["cache_read"] == 3_000_000 and usage["output"] == 1000 + hidden
    assert usd == round(0.2 + 0.5 + 0.02 + 0.2 + 0.003, 6)  # opus: read 0.2, write 5, out 20 / sonnet 5.5: read 0.1, hidden output 300 x 10
    # a turn that reported its cost, one stopped by the owner, one still running: nothing to estimate
    assert agent_cost.last_turn(old)[0] is None
    stopped = turn[:-1] + [json.dumps({"type": "mx_done", "code": 143, "stopped": True, "timed_out": False})]
    assert agent_cost.last_turn(old + stopped)[0] is None
    assert agent_cost.last_turn(old + turn[:-1])[0] is None
    assert claude_code.price("claude-unknown-9") == claude_code.PRICES[-1][1]
    # list prices of platform.claude.com (2026-11): a newer Fable costs less, its cache reads 0.025x the input
    assert claude_code.price("claude-fable-5-2") == (8.0, 40.0, 0.2, 10.0)
    assert claude_code.price("claude-fable-5-1") == (10.0, 50.0, 0.25, 12.5)
    assert claude_code.price("claude-fable-5") == (10.0, 50.0, 1.0, 12.5)
    assert claude_code.price("claude-sonnet-5-5")[2] == 0.1 and claude_code.price("claude-sonnet-5")[2] == 0.2


def test_last_turn_estimates_the_output_from_what_the_messages_wrote():
    """The `output_tokens` of a streamed assistant line is a partial snapshot (412 where the result said 6 953):
    a turn without result is priced on what it wrote (~4 chars/token) + the hidden reasoning, never below the snapshot."""
    def line(mid, blocks, out):
        return json.dumps({"type": "assistant", "message": {"id": mid, "model": "claude-opus-5-5", "content": blocks,
                           "usage": {"input_tokens": 0, "output_tokens": out, "cache_read_input_tokens": 0}}})
    hidden = claude_code.HIDDEN_PER_MESSAGE
    drv = claude_code.Driver()
    assert drv.estimate_output(800, 0) == 200 + hidden and drv.estimate_output(800, 50_000) == 50_000
    turn = [json.dumps({"type": "mx_user", "text": "go"}),
            line("a", [{"type": "thinking", "thinking": ""}], 7),                       # the same message, two lines
            line("a", [{"type": "text", "text": "z" * 4000}], 12),
            line("b", [{"type": "text", "text": "hi"}], 50_000),                      # a snapshot above the estimate wins
            json.dumps({"type": "mx_done", "code": 143, "at": 5})]
    done, usage, usd = agent_cost.last_turn(turn)
    assert usage["output"] == 1000 + hidden + 50_000        # a: 4000 characters + hidden; b: its snapshot
    assert usd == round(usage["output"] * 20 / 1e6, 6)
    # the same turn written as the events of the contract: what follows a `usage` event is that call's
    events = [json.dumps({"type": "mx_user", "text": "go"}), _use("claude-opus-5-5", out=7, mid="a"),
              json.dumps(contract.ev("assistant", text="z" * 4000)), _use("claude-opus-5-5", out=50_000, mid="b"),
              json.dumps(contract.ev("assistant", text="hi")), json.dumps({"type": "mx_done", "code": 143, "at": 5})]
    assert agent_cost.last_turn(events)[1]["output"] == usage["output"]


def test_last_turn_keeps_the_tokens_before_a_message_added_to_the_turn():
    """Add to plan writes an `mx_user` marked injected in the middle of the turn: it does not start a new turn."""
    turn = [json.dumps({"type": "mx_user", "text": "go"}), _asst("m1", "claude-opus-5-5", 0, out=1_000_000),
            json.dumps({"type": "mx_user", "text": "more", "kind": "user", "injected": True}),
            _asst("m2", "claude-opus-5-5", 0, out=1_000_000),
            json.dumps({"type": "mx_done", "code": 143, "stopped": False, "timed_out": True, "at": 50})]
    assert agent_cost.last_turn(turn)[1]["output"] == 2_000_000
    fake = [json.dumps({"type": "mx_user", "text": '"injected": true'})]          # only the field counts
    assert agent_cost.last_turn(turn[:2] + fake + turn[3:])[1]["output"] == 1_000_000


def test_last_turn_is_the_one_sent_at_its_time_even_when_the_next_already_started():
    """The runner may start a queued message before on_turn_end reads the log: the lost turn is found by its time."""
    lost = [json.dumps({"type": "mx_user", "text": "work", "at": 10.0}), _asst("m1", "claude-opus-5-5", 0, out=1_000_000),
            json.dumps({"type": "mx_done", "code": 143, "stopped": False, "timed_out": True, "at": 50})]
    nxt = [json.dumps({"type": "mx_user", "text": "queued", "at": 60.0}), _asst("m2", "claude-opus-5-5", 0, out=5)]
    assert agent_cost.last_turn(lost + nxt)[0] is None                       # the last message's turn: still running
    done, usage, usd = agent_cost.last_turn(lost + nxt, 10.0)
    assert done["timed_out"] and usage["output"] == 1_000_000 and usd == 20.0
    assert agent_cost.last_turn(lost + nxt, 999.0)[0] is None                 # unknown time: as before


def test_the_next_turn_does_not_count_an_estimated_turn_again():
    """Claude keeps a SIGTERM-ed turn in the thread's total: the next --resume reports it again."""
    from maxxing.sessions import store
    assert store.turn_cost(5.0, 2.0, 1.0) == 2.0 and store.turn_cost(5.0, 2.0) == 3.0
    assert store.turn_cost(2.5, 2.0, 1.0) == 0.0                              # Claude had not saved it: never below 0
    m = {"csid": "c1", "thread_cost": {"csid": "c1", "total": 2.0, "estimated": 1.5}}
    assert store.thread_estimated(m, "c1") == 1.5 and store.thread_estimated(m, "c2") == 0.0
    assert store.thread_estimated({"thread_cost": {"csid": "c1", "estimated": "x"}}, "c1") == 0.0


def test_only_claudes_own_exit_after_a_sigterm_saved_the_turn():
    from maxxing import engines
    saved = engines.driver("claude-code").stopped_cost_saved
    assert saved(143)
    assert not any(saved(c) for c in (-9, 137, -15, 1, 0))
    assert not any(engines.driver(e).stopped_cost_saved(143) for e in ("opencode", "codex"))   # theirs: per turn
    u = {"input": 1_000_000, "output": 0, "cache_read": 0, "cache_write": 0}
    assert agent_cost.cost_of(u, "claude-sonnet-5-5") == 2.0 and agent_cost.cost_of(u, "any", "opencode") == 0.0


def test_a_turn_killed_before_its_result_counts_in_the_budget(client, topic, mx):
    _on(client)
    _create(client)
    r = agents.fire(A, trigger="manual", prompt="HALFTURN work", source="command line")
    sid = r["session"]["id"]
    wait_idle(client, sid)
    res = wait_for(lambda: [m for m in agents.thread(A) if m["kind"] == "result" and m.get("session") == sid])
    from maxxing.sessions import store
    m = store.read(sid)
    assert m["estimated_usd"] > 0 and m["cost_usd"] == m["estimated_usd"]
    assert sum(d["cost"] for d in m["days"].values()) == m["estimated_usd"]
    assert agents.day_cost(A) == round(m["estimated_usd"], 4) and res[0]["cost"] == round(m["estimated_usd"], 4)
    assert agent_cost.charge_unbilled(sid) == 0.0          # once per turn
    assert store.read(sid)["cost_usd"] == m["cost_usd"]
    # ended without Claude's own exit after a SIGTERM (code 0 here, a SIGKILL or a crash in real life): Claude saved
    # nothing in its thread, so nothing is taken off the next turn
    assert "estimated" not in (m.get("thread_cost") or {})
    # a normal turn reports its cost itself: nothing estimated
    r = agents.fire(A, trigger="manual", prompt="NOTOOL ok", source="command line")
    wait_idle(client, r["session"]["id"])
    assert "estimated_usd" not in store.read(r["session"]["id"])


def test_the_turn_after_a_killed_one_does_not_count_it_twice(client, topic, mx):
    _on(client)
    _create(client)
    r = agents.fire(A, trigger="manual", prompt="HALFTURN HALFCOST=0.25 work", source="command line")
    sid = r["session"]["id"]
    wait_idle(client, sid)
    from maxxing.sessions import store
    wait_for(lambda: store.read(sid).get("estimated_usd"))
    assert client.post(f"/api/sessions/{sid}/messages", json={"text": "NOTOOL go on"}).status_code == 200
    wait_idle(client, sid)
    m = wait_for(lambda: (x := store.read(sid)) and "estimated" not in x["thread_cost"] and x)
    # every turn ran in one Claude thread: what was counted is what Claude reported in all (0.25 for the killed turn,
    # saved on its SIGTERM, + 0.0123 a turn), never the estimate on top of it
    assert m["estimated_usd"] > 0 and m["cost_usd"] == round(m["thread_cost"]["total"], 6)

def test_a_cron_timeout_never_goes_past_the_agents_own(client, topic, mx):
    _on(client)
    _create(client, limits={"timeout_s": 600})
    a = agents.load(A)
    assert agents.run_timeout(a, 3600) == 600 and agents.run_timeout(a, 120) == 120
    assert agents.run_timeout(a, None) == 600 and agents.run_timeout(a, "x") == 600
    r = agents.fire(A, trigger="cron:c_x", prompt="NOTOOL hourly", source="cron", timeout_s=3600)
    from maxxing.sessions import store
    assert store.read(r["session"]["id"])["timeout_s"] == 600
    wait_idle(client, r["session"]["id"])


def test_runs_are_told_not_to_wait_inside_a_run(client, topic, mx):
    _on(client)
    _create(client)
    note = agents.run_settings(A)["system_note"]
    assert agents.RUN_NOTE in note and "Never wait inside a run" in note


def test_a_group_session_is_renewed_after_a_long_pause(client, topic, mx):
    from test_agent_groups import G, W, _idle, _setup
    from maxxing.sessions import store
    _setup(client)
    path = "projects/acme/groups/team"
    assert client.post(f"{G}/messages", json={"text": "@writer\nREPLY_AS writer: Draft ready"}).status_code == 200
    _idle(client, 1)
    first = agent_rooms._read_state(path)["sessions"][W]
    # a message soon after: the same session goes on
    assert client.post(f"{G}/messages", json={"text": "@writer again\nREPLY_AS writer: Second"}).status_code == 200
    _idle(client, 2)
    assert agent_rooms._read_state(path)["sessions"][W] == first
    # silent for longer than chat_idle_h: a new session, with the recent talk (its own answers too)
    with store.edit(first) as m:
        m["finished_at"] = time.time() - (agents.load(W)["limits"]["chat_idle_h"] + 1) * 3600
    store.read_cached(first)
    assert client.post(f"{G}/messages", json={"text": "@writer later\nREPLY_AS writer: Third"}).status_code == 200
    _idle(client, 3)
    new = agent_rooms._read_state(path)["sessions"][W]
    assert new != first
    from test_agent_groups import _calls
    prompt = [c for c in _calls() if c["cwd"].endswith("/writer")][-1]["prompt"]
    assert 'You are @writer in the agent group "Team"' in prompt and "Draft ready" in prompt and "Second" in prompt
