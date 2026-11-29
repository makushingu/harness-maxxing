"""What an agent's runs cost: its sub-agents on their own model (`subagent_model` -> CLAUDE_CODE_SUBAGENT_MODEL), a run
told before its time limit kills it (runner TIME_WARN), a budget cap that stays the same from one run to the next."""
from __future__ import annotations

from conftest import all_events, wait_idle
from test_agents import A, _calls, _create, _on
from maxxing import agents
from maxxing.sessions import service, store


def test_the_sub_agents_get_their_own_model(client, topic, mx):
    _on(client)
    assert _create(client, model="claude-opus-4-1", subagent_model="claude-sonnet-4-5")["subagent_model"] \
        == "claude-sonnet-4-5"
    assert agents.run_settings(A)["subagent_model"] == "claude-sonnet-4-5"
    assert agents.run_settings(A, manager=True)["subagent_model"] == "claude-sonnet-4-5"
    r = client.post("/api/agents/acme/blog/writer/run", json={"text": "NOTOOL hi"})
    assert r.status_code == 200, r.text
    wait_idle(client, r.json()["session"]["id"])
    call = _calls()[-1]
    assert call["env"]["CLAUDE_CODE_SUBAGENT_MODEL"] == "claude-sonnet-4-5"
    assert call["argv"][call["argv"].index("--model") + 1] == "claude-opus-4-1"     # its own model unchanged
    # empty = the server's setting (Sonnet by default)
    assert client.patch("/api/agents/acme/blog/writer", json={"subagent_model": ""}).status_code == 200
    r = client.post("/api/agents/acme/blog/writer/run", json={"text": "NOTOOL again"})
    wait_idle(client, r.json()["session"]["id"])
    assert _calls()[-1]["env"]["CLAUDE_CODE_SUBAGENT_MODEL"] == "sonnet"
    assert client.patch("/api/agents/acme/blog/writer", json={"subagent_model": "bad model;"}).status_code == 400


def test_a_session_s_sub_agents_follow_the_server_setting(client, topic, mx):
    assert client.get("/api/claude/status").json()["subagent_model"] == "sonnet"      # the default
    s = service.create_session(topic, message="NOTOOL plain")
    wait_idle(client, s["id"])
    assert _calls()[-1]["env"]["CLAUDE_CODE_SUBAGENT_MODEL"] == "sonnet"
    s = service.create_session(topic, message="NOTOOL cheap", model="claude-haiku-4-5")
    wait_idle(client, s["id"])
    assert _calls()[-1]["env"]["CLAUDE_CODE_SUBAGENT_MODEL"] is None                 # never dearer than a Haiku turn
    assert client.put("/api/claude/settings", json={"subagent_model": ""}).status_code == 200
    s = service.create_session(topic, message="NOTOOL same")
    wait_idle(client, s["id"])
    assert _calls()[-1]["env"]["CLAUDE_CODE_SUBAGENT_MODEL"] is None                 # "" = Claude Code's default
    assert client.put("/api/claude/settings", json={"subagent_model": "haiku"}).status_code == 200
    assert client.get("/api/claude/status").json()["subagent_model"] == "haiku"
    assert client.put("/api/claude/settings", json={"subagent_model": "bad model;"}).status_code == 400


def test_the_budget_cap_moves_by_steps(client, topic, mx, monkeypatch):
    _on(client)
    _create(client, limits={"usd_per_day": 10})                       # step: 0.50 (5 % of the day, at least 0.50)
    for spent, cap in ((0, "10.00"), (0.3, "9.50"), (0.5, "9.50"), (0.51, "9.00"), (9.8, "0.20"), (10, "0.01")):
        monkeypatch.setattr(agents, "day_cost", lambda path, cold=False, v=spent: v)
        rs = agents.run_settings(A)
        assert rs["args"][rs["args"].index("--max-budget-usd") + 1] == cap, spent


def test_a_run_is_told_before_its_time_limit(client, topic, mx, monkeypatch):
    monkeypatch.setenv("MAXXING_TIME_WARN_MIN_S", "0")
    monkeypatch.setenv("MAXXING_TIME_WARN_LEAD_MIN", "2")
    monkeypatch.setenv("FAKE_CLAUDE_WAITMSG_S", "8")
    s = service.create_session(topic, message="WAITMSG", source="cron", cron=True, timeout_s=4)
    done = service.wait_turn(s["id"], 20)
    assert done["state"] == "idle"
    text = " ".join(e["text"] for e in all_events(client, s["id"]) if e["type"] == "assistant")
    assert "Read mid-turn: [Harness] About 1 min left" in text and "give your answer now" in text
    assert "Turn stopped after" not in str(store.read(s["id"]))


def test_a_bad_sub_agents_model_in_the_config_is_ignored_not_a_failed_turn():
    """config.json edited by hand or restored from a backup: a value Settings -> Claude refuses is not passed on."""
    from maxxing.sessions import runner
    assert runner.subagent_model({}, {"subagent_model": "son\x00net"}, "") == ""
    assert runner.subagent_model({}, {"subagent_model": "a b"}, "") == ""
    assert runner.subagent_model({"subagent_model": "op\nus"}, {}, "") == ""
    assert runner.subagent_model({}, {"subagent_model": "claude-sonnet-4-5@20250929"}, "") == "claude-sonnet-4-5@20250929"
    assert runner.subagent_model({}, {"subagent_model": "sonnet"}, "claude-haiku-4-5") == ""
    assert runner.subagent_model({"subagent_model": "opus"}, {}, "haiku") == "opus"
