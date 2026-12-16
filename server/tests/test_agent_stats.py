"""`maxxing agents stats` and GET /api/agents/.../stats (maxxing/agent_stats.py): read from the agent's thread."""
from __future__ import annotations

import json
import time

from maxxing import agent_guard, agent_stats, agents, cli
from maxxing.sessions import runner

A = "projects/acme/topics/blog/agents/writer"
B = "projects/acme/topics/blog/agents/editor"
DAY = 86400


def _agents(client) -> None:
    assert client.put("/api/settings", json={"agents_page": True}).status_code == 200
    for name in ("writer", "editor"):
        r = client.post("/api/agents", json={"topic_path": "projects/acme/topics/blog", "name": name})
        assert r.status_code == 200, r.text


def _result(path: str, ago_days: float, ok=True, cost=1.0, secs=10, text="Done", tool_errors=0) -> None:
    m = agents.post(path, "result", text, ok=ok, session="s", cost=cost, duration_ms=int(secs * 1000),
                    tools=[{"name": "Bash", "summary": "x", **({"error": True} if i < tool_errors else {})}
                           for i in range(3)])
    # the thread stamps `at` itself: move the line back in time
    f = agents._state_file(path, "jsonl")
    lines = [json.loads(x) for x in f.read_text().splitlines()]
    lines[-1]["at"] = time.time() - ago_days * DAY
    f.write_text("\n".join(json.dumps(x) for x in lines) + "\n")
    agents._invalidate_thread(path)
    assert m["id"] == lines[-1]["id"]


def test_numbers_of_a_period_and_the_trend(client, topic):
    _agents(client)
    for secs, cost in ((10, 1.0), (20, 2.0), (30, 3.0), (100, 6.0)):
        _result(A, 1, secs=secs, cost=cost)
    _result(A, 1, ok=False, cost=0.5, secs=5, text="boom", tool_errors=2)
    _result(A, 2, ok=False, cost=0.5, text=runner.BUDGET_ERROR)
    _result(A, 2, ok=False, cost=0.0, text="Claude AI usage limit reached|1900000000")
    _result(A, 10, cost=2.0, secs=50)                       # the previous 7 days
    agents.post(A, "skip", "Too many runs in the last hour", reason="rate")
    s = agent_stats.agent_stats(A, 7)
    assert (s["runs"], s["ok"], s["failed"], s["budget_stopped"], s["limit_stopped"]) == (7, 4, 1, 1, 1)
    assert s["failure_rate"] == round(3 / 7, 3) and s["skipped"] == {"rate": 1}
    assert s["duration_s"]["median"] == 10.0 and s["duration_s"]["p90"] == 100.0
    assert s["cost_usd"]["total"] == 13.0 and s["cost_usd"]["median"] == 1.0
    assert s["cost_usd"]["mean"] == round(13 / 7, 4) and s["cost_usd"]["per_ok_run"] == 3.25
    assert s["tool_errors_per_run"] == round(2 / 7, 2)
    assert s["previous"]["runs"] == 1 and s["change"]["runs"] == 6.0
    assert s["change"]["cost_mean"] == round((13 / 7 - 2) / 2, 3)
    assert agent_stats.agent_stats(A, 30)["runs"] == 8
    assert agent_stats.agent_stats(B, 7)["runs"] == 0 and agent_stats.agent_stats(B, 7)["cost_usd"]["mean"] is None


def test_the_owners_conversation_and_group_turns_are_not_runs(client, topic):
    _agents(client)
    _result(A, 1)
    agents.post(A, "run", "hello", owner=True, session="chat1")
    agents.post(A, "result", "hi", ok=True, session="chat1", cost=5.0, duration_ms=1000)
    agents.post(A, "result", "room", ok=True, session="g1", cost=5.0, duration_ms=1000, group="g")
    s = agent_stats.agent_stats(A, 7)
    assert s["runs"] == 1 and s["cost_usd"]["total"] == 1.0


def test_a_budget_stop_is_found_in_the_session_error(client, topic, monkeypatch):
    _agents(client)
    from maxxing.sessions import store
    monkeypatch.setattr(store, "read", lambda sid: {"error": runner.BUDGET_ERROR} if sid == "s-budget" else None)
    agents.post(A, "result", "I was saying", ok=False, session="s-budget", cost=1.0, duration_ms=1000)
    agents.post(A, "result", "I was saying", ok=False, session="s-other", cost=1.0, duration_ms=1000)
    s = agent_stats.agent_stats(A, 7)
    assert (s["runs"], s["budget_stopped"], s["failed"]) == (2, 1, 1)


def test_cli_text_json_and_clean_errors(client, topic, capsys):
    _agents(client)
    _result(A, 1, cost=0.25, secs=12)
    assert cli.main(["agents", "stats", "writer"]) == 0
    out = capsys.readouterr().out
    assert "last 7 d: 1 runs" in out and "median 12s" in out and "$0.25" in out
    assert cli.main(["agents", "stats", "editor"]) == 0                  # no run: a line, no traceback
    assert "0 runs" in capsys.readouterr().out
    assert cli.main(["agents", "stats", "writer", "--json", "--days", "30"]) == 0
    assert json.loads(capsys.readouterr().out)["days"] == 30
    assert cli.main(["agents", "stats", "--json"]) == 0
    assert {x["path"] for x in json.loads(capsys.readouterr().out)} == {A, B}
    assert cli.main(["agents", "stats", "nobody"]) == 2
    assert "Agent not found" in capsys.readouterr().err
    assert cli.main(["agents", "stats", "writer", "--days", "0"]) == 2
    assert "--days" in capsys.readouterr().err


def test_an_agent_turn_sees_its_own_stats_only(client, topic, capsys, monkeypatch):
    _agents(client)
    monkeypatch.setenv("MAXXING_AGENT", A)
    assert agent_guard.check_cli(["agents", "stats"]) is None          # allowed in a sandboxed turn: itself only
    assert cli.main(["agents", "stats", "editor"]) == 2
    assert "this agent only" in capsys.readouterr().err
    assert cli.main(["agents", "stats"]) == 0 and capsys.readouterr().out.startswith(A)


def test_api(client, topic):
    _agents(client)
    _result(A, 1)
    r = client.get("/api/agents/acme/blog/writer/stats?days=3")
    assert r.status_code == 200 and r.json()["runs"] == 1 and r.json()["days"] == 3
    assert client.get("/api/agents/acme/blog/nobody/stats").status_code == 404
    assert client.get("/api/agents/acme/blog/writer/stats?days=0").status_code == 422
    assert {x["path"] for x in client.get("/api/agents/stats").json()["agents"]} == {A, B}
