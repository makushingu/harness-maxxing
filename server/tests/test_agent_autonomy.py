"""A run never stops at a missing access and comes back later by itself: `maxxing agents need` (a request to the
owner, never applied by the run) and `maxxing agents later` (one run of its own later, through fire())."""
from __future__ import annotations

import json
import time

import pytest

from conftest import wait_idle
from test_agents import A, _calls, _create as _create_any, _on
from maxxing import agent_guard, agents, approvals, cli

OTHER = "projects/acme/topics/blog/agents/other"


def _create(client, **extra) -> dict:
    return _create_any(client, **{"sandbox": True, **extra})


def _as_run(monkeypatch, path: str = A, outside: bool = False) -> None:
    """This process is a run of the agent (no MAXXING_AGENT_CHAT: not its conversation)."""
    monkeypatch.setenv("MAXXING_AGENT", path)
    monkeypatch.delenv("MAXXING_AGENT_CHAT", raising=False)
    if outside:
        monkeypatch.setenv("MAXXING_AGENT_OUTSIDE", "1")


def _mine() -> list[dict]:
    return [d for d in approvals._all() if d.get("agent_path") == A and d.get("status") == "pending"]


def test_a_run_asks_for_what_it_misses_and_nothing_is_applied(client, topic, mx, monkeypatch, capsys):
    _on(client)
    _create(client, keys=["OLD_KEY"], domains=["a.example.com"])
    _as_run(monkeypatch)
    argv = ["agents", "need", "writer", "keys=SHOP_KEY", "domains=b.example.com", "--why", "post the orders"]
    assert agent_guard.check_cli(argv) is None                  # sandboxed run: allowed on itself
    assert cli.main(argv) == 0
    assert "Asked the owner" in capsys.readouterr().out
    a = agents.load(A)
    assert a["keys"] == ["OLD_KEY"] and a["domains"] == ["a.example.com"]      # never applied by the run
    [d] = _mine()
    assert d["change"] == {"keys": {"add": ["SHOP_KEY"], "remove": []}, "domains": {"add": ["b.example.com"], "remove": []}}
    assert d["input"]["description"].endswith("Why: post the orders") and d["need"]
    # the same again: not a second card
    assert cli.main(argv) == 0
    assert "Already asked" in capsys.readouterr().out and len(_mine()) == 1
    # what only restricts it: nothing asked, nothing applied either
    assert cli.main(["agents", "need", "writer", "limits.usd_per_day=0.5", "--why", "x"]) == 0
    assert "Nothing to ask" in capsys.readouterr().out and agents.load(A)["limits"]["usd_per_day"] != 0.5
    # not an access, no reason: refused
    assert cli.main(["agents", "need", "writer", "model=opus", "--why", "x"]) == 2
    assert cli.main(["agents", "need", "writer", "keys=X"]) == 2
    assert len(_mine()) == 1
    # the owner allows: applied, and the next run hears it in its system note (once)
    approvals.decide(d["id"], "allow")
    assert agents.load(A)["keys"] == ["OLD_KEY", "SHOP_KEY"]
    monkeypatch.delenv("MAXXING_AGENT")
    note = agents.run_settings(A, session="s" * 8)["system_note"]
    assert agents.OWNER_NOTE in note and "Since your last run:" in note and "allowed" in note
    assert "Since your last run" not in agents.run_settings(A, session="t" * 8)["system_note"]


def test_need_on_another_agent_is_refused_and_capped(client, topic, mx, monkeypatch, capsys):
    _on(client)
    _create(client)
    _create_any(client, name="other")
    _as_run(monkeypatch)
    for argv in (["agents", "need", "other", "keys=X", "--why", "y"], ["agents", "later", "other", "1h", "go"],
                 ["agents", "need", "--why", "writer", "other", "keys=X"], ["agents", "later", OTHER, "--list"]):
        assert agent_guard.check_cli(argv), argv
    with monkeypatch.context() as m:                             # the command checks the target again
        m.setattr(agent_guard, "check_cli", lambda argv: None)
        assert cli.main(["agents", "need", "other", "keys=X", "--why", "y"]) == 2
        assert cli.main(["agents", "later", "other", "1h", "go"]) == 2
    assert not [d for d in approvals._all() if d.get("agent_path") == OTHER]
    assert not agents.later_list(OTHER)
    # 5 pending at most
    for i in range(agents.NEED_MAX_PENDING):
        assert cli.main(["agents", "need", "writer", f"keys=K{i}", "--why", "y"]) == 0
    assert cli.main(["agents", "need", "writer", "keys=K9", "--why", "y"]) == 2
    assert "already wait" in capsys.readouterr().err and len(_mine()) == agents.NEED_MAX_PENDING
    # its other commands stay the owner's in a run
    assert agent_guard.check_cli(["agents", "set", "writer", "keys=[\"X\"]"])
    # a run started by outside text: the card says so
    monkeypatch.setenv("MAXXING_AGENT_OUTSIDE", "1")
    approvals.decide(_mine()[0]["id"], "deny")
    assert cli.main(["agents", "need", "writer", "browser.enabled=true", "--why", "the shop has no API"]) == 0
    assert any("outside text" in d["input"]["description"] for d in _mine())


def test_later_schedules_one_run_that_the_loop_starts(client, topic, mx, monkeypatch, capsys):
    _on(client)
    _create(client)
    _as_run(monkeypatch)
    assert agent_guard.check_cli(["agents", "later", "writer", "20m", "check the render"]) is None
    for bad in ("1m", "8d", "soon"):
        assert cli.main(["agents", "later", "writer", bad, "x"]) == 2
    assert cli.main(["agents", "later", "writer", "20m", "NOTOOL check the render", "--json"]) == 0
    x = json.loads(capsys.readouterr().out)
    assert x["by"] == "agent" and 19 * 60 < x["at"] - time.time() <= 20 * 60
    monkeypatch.delenv("MAXXING_AGENT")
    assert [f["id"] for f in client.get("/api/agents/acme/blog/writer").json()["followups"]] == [x["id"]]
    assert agents.fire_later() == 0                              # not due yet
    n = len(_calls())
    assert agents.fire_later(now=x["at"] + 1) == 1
    run = [m for m in agents.thread(A) if m.get("kind") == "run"][-1]
    assert run["trigger"] == "later" and run["source"] == "follow-up"
    wait_idle(client, run["session"])
    assert len(_calls()) == n + 1 and "check the render" in _calls()[-1]["prompt"]
    assert agents.later_list(A) == [] and agents.fire_later(now=x["at"] + 2) == 0     # once


def test_later_cap_cancel_and_a_run_that_cannot_start(client, topic, mx, capsys):
    _on(client)
    _create(client)
    ids = [agents.later_add(A, "1h", f"task {i}")["id"] for i in range(agents.LATER_MAX)]
    with pytest.raises(agents.AgentError) as e:                  # the oldest is never dropped
        agents.later_add(A, "1h", "one more")
    assert e.value.code == "too_many_followups" and len(agents.later_list(A)) == agents.LATER_MAX
    assert cli.main(["agents", "later", "writer", "--cancel", ids[0]]) == 0              # the owner, any session
    capsys.readouterr()
    assert client.delete(f"/api/agents/acme/blog/writer/later/{ids[1]}").json() == {"ok": True}
    assert client.delete(f"/api/agents/acme/blog/writer/later/{ids[1]}").status_code == 404
    assert cli.main(["agents", "later", "writer", "--list"]) == 0
    assert ids[0] not in capsys.readouterr().out and len(agents.later_list(A)) == agents.LATER_MAX - 2
    for i in ids[2:]:
        agents.later_cancel(A, i)
    # its budget is spent: kept and tried again, then dropped after 24 h with a line in the thread
    x = agents.later_add(A, "5m", "NOTOOL check")
    agents.update(A, {"limits": {**agents.load(A)["limits"], "usd_per_day": 1}})
    import maxxing.agents as mod
    orig = mod.gate
    mod.gate = lambda path, owner=False: "budget"
    try:
        assert agents.fire_later(now=x["at"] + 60) == 0 and agents.later_list(A)
        assert agents.fire_later(now=x["at"] + agents.LATER_GRACE_S + 1) == 0
    finally:
        mod.gate = orig
    assert agents.later_list(A) == []
    assert any(m.get("status") == "later_dropped" for m in agents.thread(A))


def test_the_run_note_says_ask_once_and_go_on(client, topic, mx):
    _on(client)
    _create(client)
    note = agents.OWNER_NOTE
    assert "maxxing agents need" in note and "maxxing agents later" in note and "waiting for the owner" in note
    pol = agent_guard.policy(A, agents.load(A), approvals=True)
    assert "shell(maxxing agents need:*)" in pol.allow and "shell(maxxing:*)" not in pol.allow
