"""Engine fallback (fallback.py): an unattended turn stopped by its engine's usage limit carries on with the next
engine of its chain - off by default, never for the owner's own conversations."""
from __future__ import annotations

import json

import pytest

from maxxing import agents, config, crons, fallback, vault
from test_engines import _calls, cx  # noqa: F401  (fixture: the fake Codex CLI)
from conftest import all_events, wait_for, wait_idle


def _openai() -> None:
    vault.put("MY_OPENAI", "sk-openai-test")
    config.update_config(providers={"openai": {"key": "MY_OPENAI"}})


def test_chains_are_cleaned_and_unknown_engines_refused():
    assert fallback.clean(None) == [] and fallback.clean("") == []
    assert fallback.clean("codex, opencode:local/qwen3:8b,codex") == ["codex", "opencode:local/qwen3:8b"]
    assert fallback.parse("opencode:local/qwen3:8b") == ("opencode", "local/qwen3:8b")
    assert fallback.clean(["bad engine!", "codex"]) == ["codex"]
    with pytest.raises(fallback.FallbackError):
        fallback.clean(["bad engine!"], strict=True)
    with pytest.raises(fallback.FallbackError):
        fallback.clean(["a", "b", "c", "d", "e"], strict=True)
    with pytest.raises(fallback.FallbackError):
        fallback.check_known(["nosuchengine"])
    fallback.check_known(["codex"])
    with pytest.raises(fallback.FallbackError):
        fallback.check_known(["kimi:sonnet"])                             # a model Kimi does not run
    fallback.check_known(["claude-code:sonnet", "opencode:openai/gpt-6-luna"])


def test_off_by_default_everywhere(client, topic):
    assert config.load_config().get("engine_fallback") == []
    assert client.get("/api/engines").json()["fallback"] == []
    j = crons.create_job({"name": "Digest", "kind": "claude", "topic_path": topic, "prompt": "x"})
    assert j["fallback"] == []
    assert agents.clean({})["fallback"] == []


def test_the_chain_is_set_in_settings_and_checked(client):
    r = client.put("/api/engines", json={"fallback": ["codex", "opencode:openai/gpt-6-luna"]})
    assert r.status_code == 200 and r.json()["fallback"] == ["codex", "opencode:openai/gpt-6-luna"]
    assert config.load_config()["engine_fallback"] == ["codex", "opencode:openai/gpt-6-luna"]
    r = client.put("/api/engines", json={"fallback": ["nosuchengine"]})
    assert r.status_code == 400 and "bad_fallback" in r.text
    assert client.put("/api/engines", json={"fallback": []}).json()["fallback"] == []


def test_a_cron_stopped_by_the_limit_carries_on_with_codex(client, topic, mx, cx, monkeypatch):  # noqa: F811
    monkeypatch.setattr(crons, "tick_alive", lambda now=None: True)
    _openai()
    j = crons.create_job({"name": "Digest", "kind": "claude", "topic_path": topic, "prompt": "Summarise HITLIMIT",
                          "fallback": ["codex"]})
    assert j["fallback"] == ["codex"]
    r = crons.run_job(j["id"], trigger="schedule")
    assert r["ok"], r
    assert crons._read_retries() == {}                      # nothing waits for the reset: Codex finished the job
    sid = r["session_id"]
    ev = all_events(client, sid)
    notes = [e["text"] for e in ev if e["type"] == "note"]
    assert any("Claude Code stopped (its usage limit was reached): Codex carries on" in n for n in notes), notes
    calls = _calls(cx)
    assert len(calls) == 1 and "Summarise HITLIMIT" in calls[0]["prompt"]   # given what was said before
    assert "carry on with the task above" in calls[0]["prompt"]
    s = client.get(f"/api/sessions/{sid}").json()
    assert s.get("error") in (None, "")
    assert config.load_config().get("engine", "claude-code") == "claude-code"     # Harness itself never switched


def test_no_chain_is_todays_behaviour(client, topic, mx, cx, monkeypatch):  # noqa: F811
    monkeypatch.setattr(crons, "tick_alive", lambda now=None: True)
    _openai()
    j = crons.create_job({"name": "Digest", "kind": "claude", "topic_path": topic, "prompt": "Summarise HITLIMIT"})
    r = crons.run_job(j["id"], trigger="schedule")
    assert not r["ok"] and crons._read_retries().get(j["id"], {}).get("reason") == "limit"
    assert _calls(cx) == []


def test_the_servers_chain_applies_to_crons_but_never_to_the_owners_sessions(client, topic, mx, cx, monkeypatch):  # noqa: F811
    monkeypatch.setattr(crons, "tick_alive", lambda now=None: True)
    _openai()
    config.update_config(engine_fallback=["codex"])
    sid = client.post("/api/sessions", json={"path": topic, "message": "Hello HITLIMIT"}).json()["id"]
    wait_idle(client, sid)
    assert _calls(cx) == []                                  # the owner's conversation: no other engine behind them
    j = crons.create_job({"name": "Digest", "kind": "claude", "topic_path": topic, "prompt": "Summarise HITLIMIT"})
    r = crons.run_job(j["id"], trigger="schedule")
    assert r["ok"] and len(_calls(cx)) == 1


def test_a_spent_chain_ends_as_a_failure_with_the_usual_retry(client, topic, mx, cx, monkeypatch):  # noqa: F811
    monkeypatch.setattr(crons, "tick_alive", lambda now=None: True)
    _openai()
    j = crons.create_job({"name": "Digest", "kind": "claude", "topic_path": topic, "prompt": "Summarise HITLIMIT GIVEUP",
                          "fallback": ["codex"]})
    r = crons.run_job(j["id"], trigger="schedule")
    assert not r["ok"]
    assert len(_calls(cx)) == 1                               # Codex tried once, never Claude again in a loop
    assert len(_calls(mx["fake_dir"])) == 1                   # and Claude once: the chain is spent, no loop
    s = client.get(f"/api/sessions/{r['session_id']}").json()
    assert s.get("error")                                     # the failure stays a failure


def test_an_agent_run_carries_on_and_posts_one_result(client, topic, mx, cx, monkeypatch):  # noqa: F811
    _openai()
    assert client.put("/api/settings", json={"agents_page": True}).status_code == 200
    r = client.post("/api/agents", json={"topic_path": topic, "name": "watcher", "fallback": ["codex"]})
    assert r.status_code == 200, r.text
    path = f"{topic}/agents/watcher"
    assert agents.load(path)["fallback"] == ["codex"]
    assert client.patch("/api/agents/acme/blog/watcher", json={"fallback": ["nosuchengine"]}).status_code == 400
    agents.fire(path, trigger="manual", prompt="Check HITLIMIT", source="command line")
    wait_for(lambda: [m for m in agents.thread(path) if m["kind"] == "result"], timeout=20)
    results = [m for m in agents.thread(path) if m["kind"] == "result"]
    sid = results[0].get("session")
    said = [e.get("text") or "" for e in all_events(client, sid) if e["type"] == "assistant"]
    assert len(results) == 1 and results[0]["ok"], results   # one result: Codex's, the stopped turn is not one
    assert said[-1].startswith("Fake Codex answer") and "Fake Codex" in json.dumps(results[0]), results
    assert "limit_retry" not in agents._read_state(path)
    assert agents.get(path)["fallback"] == ["codex"]


def test_an_engine_not_set_up_is_skipped(mx):
    """Codex not installed here (no fake CLI): never handed a run it would refuse; a ready engine after it is taken."""
    assert fallback.ready("codex") is False
    assert fallback.next_entry(["codex"], [], "claude-code", "") is None
    from maxxing import config
    config.set_secret("claude_oauth_token", "tok")      # Claude Code ready, whatever the host is signed in to
    assert fallback.next_entry(["codex", "claude-code:sonnet"], [], "claude-code", "") == ("claude-code", "sonnet")


def test_a_chain_never_loops_between_engines(monkeypatch):
    """Every engine at its limit: each entry is tried once, then the chain is spent (it used to go codex, opencode,
    codex, opencode... for ever, the tried list holding `engine:model` and the entry only `engine`)."""
    from maxxing.sessions import store
    monkeypatch.setattr(fallback, "ready", lambda eid, model="": True)
    monkeypatch.setattr(fallback, "failure_kind", lambda *a: "limit")
    monkeypatch.setattr(store, "unattended", lambda meta: True)
    models = {"claude-code": "opus", "codex": "gpt-5", "opencode": "local/qwen3:8b"}
    for chain, first, want in ((["codex", "opencode"], "claude-code", ["codex", "opencode"]),
                               (["codex", "claude-code"], "claude-code", ["codex"])):
        item: dict = {"kind": "user"}
        engine, seen = first, []
        for _ in range(10):
            nxt = fallback.plan({"fallback": chain}, {}, None, item, engine, models[engine], "", "")
            if nxt is None:
                break
            item, engine = nxt, nxt["fallback"]["engine"]
            seen.append(engine)
        assert seen == want, chain
    # an entry with its own model is still another choice for an engine that ran with a different one
    assert fallback.next_entry(["claude-code:sonnet"], ["claude-code:opus"], "codex", "gpt-5") == ("claude-code", "sonnet")


def test_a_refused_first_turn_hands_the_task_itself_to_the_next_engine(monkeypatch):
    """An engine that refuses the turn never started it: the next one is given the prompt and its files, not
    "carry on with the task above" about a task it has never seen (and so on along the chain)."""
    from maxxing.sessions import store
    monkeypatch.setattr(fallback, "ready", lambda eid, model="": True)
    monkeypatch.setattr(store, "unattended", lambda meta: True)
    item = {"kind": "user", "text": "Summarise REPORTXYZ", "attachments": ["/w/a.pdf"]}
    nxt = fallback.plan({"fallback": ["claude-code", "opencode"]}, {}, None, item, "codex", "", "", "", refused=True)
    assert nxt["text"] == "Summarise REPORTXYZ" and nxt["attachments"] == ["/w/a.pdf"]
    again = fallback.plan({"fallback": ["claude-code", "opencode"]}, {}, None, nxt, "claude-code", "", "", "",
                          refused=True)
    assert again["text"] == "Summarise REPORTXYZ" and again["attachments"] == ["/w/a.pdf"]
    monkeypatch.setattr(fallback, "failure_kind", lambda *a: "limit")    # a turn that ran: it carries on
    late = fallback.plan({"fallback": ["claude-code"]}, {}, None, item, "codex", "", "", "")
    assert late["text"].startswith("Codex stopped") and late["attachments"] == []



def test_an_entry_is_ready_with_the_key_of_its_own_model(mx, monkeypatch):
    from maxxing import engines, providers
    from maxxing.api import engines as api_engines
    monkeypatch.setattr(engines, "usable", lambda eid: True)
    monkeypatch.setattr(api_engines, "_engine", lambda eid, cfg, keys: {"needs": ["key"]})   # its default's provider
    monkeypatch.setattr(providers, "missing_for", lambda cfg, eng, model: "" if model.startswith("moonshotai/") else "no key")
    assert fallback.next_entry(["kimi:moonshotai/kimi-k2.7-code"], [], "codex", "") == ("kimi", "moonshotai/kimi-k2.7-code")
    assert fallback.next_entry(["kimi:openrouter/moonshotai/kimi-k2"], [], "codex", "") is None
    assert fallback.next_entry(["kimi"], [], "codex", "") is None
