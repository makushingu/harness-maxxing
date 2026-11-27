"""Engines (maxxing/engines): Claude Code by default; OpenCode through its adapter, only when the feature is on."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from maxxing import config, engines

from conftest import all_events, wait_for, wait_idle

FAKE_OPENCODE = Path(__file__).parent / "fake_opencode.py"


@pytest.fixture
def oc(mx: dict, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("MAXXING_OPENCODE_BIN", str(FAKE_OPENCODE))
    monkeypatch.setenv("FAKE_OPENCODE_DIR", str(mx["tmp"] / "fake-opencode"))
    return mx["tmp"] / "fake-opencode"


def _calls(d: Path) -> list[dict]:
    try:
        return [json.loads(x) for x in (d / "calls.jsonl").read_text().splitlines()]
    except OSError:
        return []


def _on(**extra) -> None:
    config.update_config(engines_feature=True, **extra)


def _texts(client, sid: str) -> list[str]:
    return [e["text"] for e in all_events(client, sid) if e["type"] == "assistant"]


def test_off_by_default_everything_is_claude_code(client, topic, oc):
    cfg = config.load_config()
    assert not engines.feature_on(cfg) and engines.for_session({"engine": "opencode"}, cfg) == "claude-code"
    r = client.post("/api/sessions", json={"path": topic, "message": "hello", "engine": "opencode"})
    assert r.status_code == 400 and r.json()["error"] == "engines_off"
    s = client.post("/api/sessions", json={"path": topic, "message": "hello"}).json()
    assert s["engine"] == ""
    wait_idle(client, s["id"])
    assert _calls(oc) == []


def test_an_opencode_session_runs_through_the_adapter_and_resumes_its_thread(client, topic, oc, mx):
    _on()
    s = client.post("/api/sessions", json={"path": topic, "message": "TOOL please", "engine": "opencode"}).json()
    assert s["engine"] == "opencode"
    done = wait_idle(client, s["id"])
    assert done["state"] == "idle", done
    evs = all_events(client, s["id"])
    assert any(e["type"] == "tool_use" and e["name"] == "Write" and e["input"]["file_path"].endswith("fake.txt")
               for e in evs)
    assert any(e["type"] == "tool_result" and "Wrote file" in e["text"] for e in evs)
    assert "Fake OpenCode answer to: TOOL please" in _texts(client, s["id"])
    assert done["cost_usd"] == pytest.approx(0.003)
    first = _calls(oc)[0]
    assert "-s" not in first["argv"] and first["argv"][first["argv"].index("-m") + 1] == "openrouter/openrouter/free"
    assert first["xdg"].startswith(str(mx["state"]))           # OpenCode's data under Harness' state
    assert first["pwd"] == first["cwd"]                         # OpenCode's project = $PWD: the topic, never ours
    client.post(f"/api/sessions/{s['id']}/messages", json={"text": "again"})
    done = wait_for(lambda: (x := client.get(f"/api/sessions/{s['id']}").json())["turns"] == 2
                    and x["state"] == "idle" and x)
    second = _calls(oc)[1]
    ses = second["argv"][second["argv"].index("-s") + 1]
    assert ses.startswith("ses_")                                # the same OpenCode session
    assert done["cost_usd"] == pytest.approx(0.005)              # running total of the thread, like Claude Code


def test_memory_imports_and_the_levels_above_are_given_as_instructions(client, topic, oc, mx):
    _on(engine="opencode")
    tdir = mx["ws"] / topic
    (tdir / "memory.md").write_text("code word KIWI\n")
    s = client.post("/api/sessions", json={"path": topic, "message": "hi"}).json()
    assert s["engine"] == "opencode"                             # the server default of the moment, kept
    wait_idle(client, s["id"])
    cfg = _calls(oc)[0]["config"]
    files = cfg["instructions"]
    assert str((tdir / "memory.md").resolve()) in files          # the topic's `@memory.md`
    assert any("prompts" in f for f in files)                    # --append-system-prompt (levels above, notes)
    deny = cfg["permissions"]                                    # Claude Code's deny rules: secrets, .maxxing.json
    assert {"action": "edit", "resource": f"{mx['ws']}/**/.maxxing.json", "effect": "deny"} in deny
    assert any(r["action"] == "read" and r["resource"].startswith("/") for r in deny)


def test_a_mode_it_cannot_do_runs_on_claude_code_with_a_note(client, topic, oc, mx):
    _on(engine="opencode", permission_mode="sandbox")
    s = client.post("/api/sessions", json={"path": topic, "message": "hi"}).json()
    wait_idle(client, s["id"])
    assert _calls(oc) == []
    notes = [e["text"] for e in all_events(client, s["id"]) if e["type"] == "note"]
    assert any("runs on Claude Code" in n and "OpenCode" in n for n in notes)


def test_its_model_is_not_given_to_claude_code_when_engines_are_off(client, topic, oc, mx):
    _on()
    s = client.post("/api/sessions", json={"path": topic, "message": "hi", "engine": "opencode",
                                           "model": "openrouter/acme/coder:free"}).json()
    wait_idle(client, s["id"])
    assert _calls(oc) and "openrouter/acme/coder:free" in " ".join(_calls(oc)[-1]["argv"])
    config.update_config(engines_feature=False)
    client.post(f"/api/sessions/{s['id']}/messages", json={"text": "again"})
    wait_idle(client, s["id"])
    claude = [json.loads(x) for x in (mx["fake_dir"] / "calls.jsonl").read_text().splitlines()]
    assert claude and "openrouter/acme/coder:free" not in claude[-1]["argv"]


def test_each_engine_keeps_its_own_thread_and_its_cost(client, topic, oc, mx):
    _on()
    s = client.post("/api/sessions", json={"path": topic, "message": "hi", "engine": "opencode",
                                           "model": "openrouter/acme/coder:free"}).json()
    wait_idle(client, s["id"])
    first = client.get(f"/api/sessions/{s['id']}").json()["cost_usd"]
    config.update_config(engines_feature=False)                # this turn falls back on Claude Code
    client.post(f"/api/sessions/{s['id']}/messages", json={"text": "on claude"})
    mid = wait_for(lambda: (x := client.get(f"/api/sessions/{s['id']}").json())["turns"] == 2
                   and x["state"] == "idle" and x)["cost_usd"]
    claude = [json.loads(x) for x in (mx["fake_dir"] / "calls.jsonl").read_text().splitlines()][-1]["argv"]
    assert "--session-id" in claude                            # its own fresh thread, never OpenCode's id resumed
    notes = [e["text"] for e in all_events(client, s["id"]) if e["type"] == "note"]
    assert any("starts its own thread" in n for n in notes)
    assert all("no longer available" not in n for n in notes)
    r = client.post(f"/api/sessions/{s['id']}/ask", json={"question": "what?"})
    assert r.status_code != 409 or r.json()["error"] != "engine_unsupported"   # a Claude thread: side questions OK
    config.update_config(engines_feature=True)                 # back on OpenCode: its thread goes on
    client.post(f"/api/sessions/{s['id']}/messages", json={"text": "back"})
    done = wait_for(lambda: (x := client.get(f"/api/sessions/{s['id']}").json())["turns"] == 3
                    and x["state"] == "idle" and x)
    assert "-s" in _calls(oc)[-1]["argv"]
    # its cost is told against OpenCode's own running total (0.003 -> 0.005), not counted again from zero
    assert done["cost_usd"] == pytest.approx(mid + 0.002)
    r = client.post(f"/api/sessions/{s['id']}/ask", json={"question": "what?"})
    assert r.status_code == 409 and r.json()["error"] == "engine_unsupported"
    rows = {e["engine"]: e for e in client.get("/api/stats/tokens", params={"force": 1}).json()["engines"]}
    assert set(rows) == {"opencode", "claude-code"} and rows["opencode"]["label"] == "OpenCode"   # usage by engine
    assert rows["opencode"]["cost_usd"] == pytest.approx(first + 0.002) and rows["opencode"]["total"] > 0
    assert rows["claude-code"]["cost_usd"] == pytest.approx(mid - first)


def test_a_model_belongs_to_its_engine():
    assert engines.model_fits("opencode", "openrouter/x/y:free") and not engines.model_fits("opencode", "sonnet")
    assert engines.model_fits("claude-code", "claude-opus-5-5") and not engines.model_fits("claude-code", "openai/gpt-5")
    assert engines.model_fits("claude-code", "arn:aws:bedrock:us-east-1:1:inference-profile/x")   # a Bedrock ARN
    assert engines.model_fits("opencode", "") and not engines.model_fits("codex", "gpt-5")


def test_a_provider_error_fails_the_turn_without_touching_claudes_sign_in(client, topic, oc):
    _on(engine="opencode")
    s = client.post("/api/sessions", json={"path": topic, "message": "FAIL now"}).json()
    done = wait_idle(client, s["id"])
    assert done["state"] == "error"
    assert any("provider.quota" in t for t in _texts(client, s["id"]))
    s2 = client.post("/api/sessions", json={"path": topic, "message": "AUTHFAIL now"}).json()
    wait_idle(client, s2["id"])
    from maxxing import claude_auth
    assert claude_auth.last().get("ok") is not False           # OpenCode's key, not Claude's sign-in


def test_steer_cuts_the_opencode_turn_and_the_next_message_goes_on(client, topic, oc):
    _on(engine="opencode")
    s = client.post("/api/sessions", json={"path": topic, "message": "SLOW work"}).json()
    wait_for(lambda: len(_calls(oc)) == 1)
    m = client.get(f"/api/sessions/{s['id']}").json()
    assert m["state"] == "running"
    client.post(f"/api/sessions/{s['id']}/messages", json={"text": "change of plan"})
    assert client.post(f"/api/sessions/{s['id']}/inject").json()["reason"] == "unsupported"   # no Add to plan
    assert client.post(f"/api/sessions/{s['id']}/steer").json()["steered"]
    wait_for(lambda: len(_calls(oc)) == 2, timeout=30)
    wait_idle(client, s["id"], timeout=30)
    assert "change of plan" in _calls(oc)[1]["prompt"]


def test_engines_api_and_cli(client, oc, capsys):
    r = client.get("/api/engines").json()
    assert r["feature"] is False and r["default"] == "claude-code"
    ids = [e["id"] for e in r["engines"]]
    assert ids == ["claude-code", "opencode", "codex"]
    o = next(e for e in r["engines"] if e["id"] == "opencode")
    assert o["installed"] == "2.4.2" and o["needs"] == ["key"]
    assert client.put("/api/engines", json={"engine": "codex"}).status_code == 400     # planned only
    r = client.put("/api/engines", json={"engine": "opencode", "models": {"opencode": "mistral/mistral-large"}}).json()
    assert r["default"] == "opencode"
    assert next(e for e in r["engines"] if e["id"] == "opencode")["settings"]["model"] == "mistral/mistral-large"
    assert client.put("/api/engines", json={"models": {"opencode": "no model"}}).status_code == 400
    assert client.put("/api/engines", json={"models": {"claude-code": "openai/gpt-5"}}).status_code == 400
    r = client.put("/api/engines", json={"models": {"claude-code": "sonnet"}}).json()     # every engine the same way
    assert next(e for e in r["engines"] if e["id"] == "claude-code")["settings"]["model"] == "sonnet"
    assert config.load_config()["default_model"] == "sonnet"
    assert client.put("/api/engines", json={"models": {"codex": "x"}}).status_code == 400        # no module yet
    assert client.post("/api/engines/claude-code/install").status_code == 400
    assert "openrouter/openrouter/free" in client.get("/api/engines/opencode/models").json()["models"]
    from maxxing import cli
    assert cli.main(["engines", "list"]) == 0
    assert "OpenCode" in capsys.readouterr().out
    assert cli.main(["engines", "model", "opencode", "openrouter/acme/coder:free"]) == 0
    assert config.load_config()["engines"]["opencode"]["model"] == "openrouter/acme/coder:free"
    assert cli.main(["engines", "model", "opencode", "nope"]) == 2


def test_path_rules_are_written_the_way_opencode_matches_them(tmp_path):
    from maxxing.engines import opencode
    root = str(tmp_path / "ws" / "acme" / "blog")
    assert opencode.resources("/srv/state/secrets.json", root) == ["/srv/state/secrets.json"]          # outside
    assert opencode.resources(f"{root}/notes/key.txt", root) == [f"{root}/notes/key.txt", "notes/key.txt"]
    ws = f"{tmp_path}/ws/**/.maxxing.json"                                                            # around it
    assert opencode.resources(ws, root) == [ws, "**/.maxxing.json", ".maxxing.json"]
