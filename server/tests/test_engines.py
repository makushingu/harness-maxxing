"""Engines (maxxing/engines): the engine of Harness - Claude Code by default, OpenCode and Codex through their helpers
(engines/helper.py) - is the default of every session; a session may have its own (`engine_choice`). No hidden
fallback; the engine that takes a session over reads what it missed. What every engine must do is in test_engine_conformance.py."""
from __future__ import annotations

import json
import os
from pathlib import Path

import shutil
import time

import pytest

from maxxing import config, engines, providers, vault
from maxxing.engines import contract

from conftest import all_events, wait_for, wait_idle

FAKE_OPENCODE = Path(__file__).parent / "fake_opencode.py"


@pytest.fixture
def oc(mx: dict, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("MAXXING_OPENCODE_BIN", str(FAKE_OPENCODE))
    monkeypatch.setenv("FAKE_OPENCODE_DIR", str(mx["tmp"] / "fake-opencode"))
    (mx["tmp"] / "fake-opencode").mkdir(exist_ok=True)
    monkeypatch.setenv("MAXXING_SANDBOX_WRITABLE", str(mx["tmp"] / "fake-opencode"))   # its record, in a sandbox
    return mx["tmp"] / "fake-opencode"


def _calls(d: Path) -> list[dict]:
    try:
        return [json.loads(x) for x in (d / "calls.jsonl").read_text().splitlines()]
    except OSError:
        return []


def _claude(mx: dict) -> list[dict]:
    return _calls(mx["fake_dir"])


def _key(name: str = "MY_OPENROUTER", value: str = "sk-or-test") -> None:
    """An OpenRouter key in the vault, selected for the provider (Settings -> Providers)."""
    vault.put(name, value)
    config.update_config(providers={"openrouter": {"key": name}})


def _on(**extra) -> None:
    _key()
    config.update_config(engine="opencode", **extra)


def _texts(client, sid: str) -> list[str]:
    return [e["text"] for e in all_events(client, sid) if e["type"] == "assistant"]


def _notes(client, sid: str) -> list[str]:
    return [e["text"] for e in all_events(client, sid) if e["type"] == "note"]


def _journal(sid: str) -> list[dict]:
    """The lines of the session's journal, as written (what the API serves and the UI draws)."""
    from maxxing.sessions import store
    return [json.loads(x) for x in store.log_path(sid).read_text().splitlines() if x.strip()]


def _only_harness_events(sid: str) -> list[dict]:
    """A journal holds `mx_*` lines and valid v2 events, nothing in an engine's own format."""
    lines = _journal(sid)
    for e in lines:
        assert str(e.get("type", "")).startswith("mx_") or (e.get("v") == contract.VERSION and not contract.check(e)), e
    return lines


def _turns(client, sid: str, n: int) -> dict:
    return wait_for(lambda: (x := client.get(f"/api/sessions/{sid}").json())["turns"] == n
                    and x["state"] in ("idle", "error") and x)


def test_a_session_runs_on_its_own_engine_and_the_others_stay_on_harness_s(client, topic, oc, mx):
    _key()
    assert engines.active(config.load_config()) == "claude-code"
    s = client.post("/api/sessions", json={"path": topic, "message": "hello", "engine": "opencode"}).json()
    assert s["engine_choice"] == "opencode"
    wait_idle(client, s["id"])
    assert _calls(oc) and _claude(mx) == []                    # its turn ran on OpenCode
    assert client.get(f"/api/sessions/{s['id']}").json()["engine"] == "opencode"
    other = client.post("/api/sessions", json={"path": topic, "message": "hello"}).json()
    assert other["engine_choice"] == ""
    wait_idle(client, other["id"])
    assert len(_calls(oc)) == 1 and _claude(mx)                # Harness's engine did not change
    assert engines.active(config.load_config()) == "claude-code"


def test_a_session_changes_engine_like_it_changes_model_and_comes_back(client, topic, oc, mx):
    _key()
    s = client.post("/api/sessions", json={"path": topic, "message": "the code word is MANGO",
                                           "model": "sonnet"}).json()
    wait_idle(client, s["id"])
    claude_first = _claude(mx)[-1]["argv"]
    r = client.patch(f"/api/sessions/{s['id']}", json={"engine": "opencode"})
    assert r.status_code == 200 and r.json()["engine_choice"] == "opencode"
    assert r.json()["model"] == ""                             # a Claude model is not OpenCode's: its default answers
    client.post(f"/api/sessions/{s['id']}/messages", json={"text": "on opencode"})
    _turns(client, s["id"], 2)
    p = _calls(oc)[-1]["prompt"]
    assert "OpenCode takes this conversation over" in p and "MANGO" in p and "on opencode" in p
    assert client.post(f"/api/sessions/{s['id']}/ask", json={"question": "what?"}).json()["error"] == "engine_unsupported"
    r = client.patch(f"/api/sessions/{s['id']}", json={"engine": ""})      # back to the engine of Harness
    assert r.status_code == 200 and r.json()["engine_choice"] == ""
    client.post(f"/api/sessions/{s['id']}/messages", json={"text": "back on claude"})
    _turns(client, s["id"], 3)
    back = _claude(mx)[-1]
    assert back["argv"][back["argv"].index("--resume") + 1] == claude_first[claude_first.index("--session-id") + 1]
    assert "[USER] on opencode" in back["prompt"] and "[USER] the code word is MANGO" not in back["prompt"]
    assert engines.active(config.load_config()) == "claude-code"
    # each answer keeps the engine that gave it (its cost explained as that engine's), the session lists both
    assert [e.get("engine") for e in _journal(s["id"]) if e.get("type") == "result"] == ["claude-code", "opencode",
                                                                                         "claude-code"]
    assert client.get(f"/api/sessions/{s['id']}").json()["engines_used"] == ["claude-code", "opencode"]


def test_a_switch_counts_only_the_plan_sessions_that_follow_it(client, topic, oc, mx):
    from maxxing.sessions import store
    a = client.post("/api/sessions", json={"path": topic}).json()["id"]
    b = client.post("/api/sessions", json={"path": topic}).json()["id"]
    store.update(a, plan_mode=True)
    store.update(b, plan_mode=True, engine_choice="claude-code")      # its own engine: the switch does not move it
    assert client.get("/api/engines/opencode/impact").json()["plan_sessions"] == 1


def test_a_session_only_takes_an_engine_that_is_ready(client, topic, oc, mx):
    s = client.post("/api/sessions", json={"path": topic}).json()
    r = client.patch(f"/api/sessions/{s['id']}", json={"engine": "opencode"})   # no key chosen for its provider
    assert r.status_code == 409 and r.json()["error"] == "not_ready"
    assert client.patch(f"/api/sessions/{s['id']}", json={"engine": "nope"}).status_code == 400
    assert client.post("/api/sessions", json={"path": topic, "engine": "opencode"}).status_code == 409
    assert client.get(f"/api/sessions/{s['id']}").json()["engine_choice"] == ""
    _key()
    r = client.patch(f"/api/sessions/{s['id']}", json={"engine": "opencode", "model": "openrouter/x/y:free"})
    assert r.status_code == 200 and r.json()["model"] == "openrouter/x/y:free"   # a model given with it is kept
    r = client.patch(f"/api/sessions/{s['id']}", json={"title": "renamed"})       # another change keeps the choice
    assert r.json()["engine_choice"] == "opencode"


def test_an_opencode_session_runs_through_its_helper_and_resumes_its_thread(client, topic, oc, mx):
    _on()
    s = client.post("/api/sessions", json={"path": topic, "message": "TOOL please"}).json()
    done = wait_idle(client, s["id"])
    assert done["state"] == "idle", done
    assert done["engine"] == "opencode"
    evs = all_events(client, s["id"])
    use = next(e for e in evs if e["type"] == "tool_use")
    assert use["name"] == "write" and use["kind"] == "write"                 # OpenCode's own name, what it does
    assert use["input"]["file_path"].endswith("fake.txt") and use["paths"] == [use["input"]["file_path"]]
    lines = _only_harness_events(s["id"])
    assert {e["type"] for e in lines if not e["type"].startswith("mx_")} >= {"init", "usage", "tool_use",
                                                                             "tool_result", "assistant", "result"}
    res = [e for e in lines if e["type"] == "result"][-1]
    assert res["cost_kind"] == "reported" and res["cost_usd"] == pytest.approx(0.003)   # this turn's, not a total
    assert res["usage"] == {"input": 2000 + 2100, "output": 50 + 20 + 5, "cache_read": 6000 + 6100, "cache_write": 0}
    assert res["model"]
    assert any(e["type"] == "tool_result" and "Wrote file" in e["text"] for e in evs)
    assert "Fake OpenCode answer to: TOOL please" in _texts(client, s["id"])
    assert done["cost_usd"] == pytest.approx(0.003)
    first = _calls(oc)[0]
    assert "-s" not in first["argv"] and first["argv"][first["argv"].index("-m") + 1] == "openrouter/openrouter/free"
    assert first["xdg"].startswith(str(mx["state"]))           # OpenCode's data under Harness' state
    assert first["pwd"] == first["cwd"]                         # OpenCode's project = $PWD: the topic, never ours
    assert "[Harness:" not in first["prompt"]                   # a new session: nothing to catch up on
    client.post(f"/api/sessions/{s['id']}/messages", json={"text": "again"})
    done = _turns(client, s["id"], 2)
    second = _calls(oc)[1]
    ses = second["argv"][second["argv"].index("-s") + 1]
    assert ses.startswith("ses_")                                # the same OpenCode session
    assert done["cost_usd"] == pytest.approx(0.005)              # the session's sum: each turn adds its own cost
    assert _claude(mx) == []                                     # nothing ran on Claude Code


def test_memory_imports_and_the_levels_above_are_given_as_instructions(client, topic, oc, mx):
    _on()
    tdir = mx["ws"] / topic
    (tdir / "memory.md").write_text("code word KIWI\n")
    s = client.post("/api/sessions", json={"path": topic, "message": "hi"}).json()
    wait_idle(client, s["id"])
    cfg = _calls(oc)[0]["config"]
    files = cfg["instructions"]
    assert str((tdir / "memory.md").resolve()) in files          # the topic's `@memory.md`
    assert any("prompts" in f for f in files)                    # --append-system-prompt (levels above, notes)
    # OpenCode is not configured to behave like Claude Code: no permission rule, none of its switches turned off
    assert "permissions" not in cfg and set(cfg) == {"instructions"}, cfg


needs_bwrap = pytest.mark.skipif(not shutil.which("bwrap") or not shutil.which("socat"), reason="bubblewrap/socat")


@needs_bwrap
def test_a_sandboxed_topic_runs_on_opencode_inside_harness_walls(client, topic, oc, mx):
    _on(permission_mode="sandbox")
    s = client.post("/api/sessions", json={"path": topic, "message": "hi"}).json()
    done = wait_idle(client, s["id"])
    assert done["state"] == "idle", _notes(client, s["id"])
    box = _calls(oc)[-1]["box"]
    assert box["state_hidden"] and box["proxy"] is None          # a topic's sandbox: any site, no server state
    assert _claude(mx) == []


@pytest.mark.parametrize("setting", [{"permission_mode": "ask"}, {"permission_mode": "acceptEdits"}])
def test_what_it_cannot_do_is_refused_never_run_on_claude_code(client, topic, oc, mx, setting):
    _on(**setting)
    s = client.post("/api/sessions", json={"path": topic, "message": "hi"}).json()
    done = wait_idle(client, s["id"])
    assert done["state"] == "error"
    assert _calls(oc) == [] and _claude(mx) == []
    assert any("OpenCode cannot do" in n and "Settings -> Engine" in n for n in _notes(client, s["id"]))


def test_plan_mode_is_refused_on_an_engine_without_it(client, topic, oc, mx):
    _on()
    s = client.post("/api/sessions", json={"path": topic, "message": "hi", "plan_mode": True}).json()
    wait_idle(client, s["id"])
    assert _calls(oc) == [] and _claude(mx) == []
    assert any("plan mode" in n for n in _notes(client, s["id"]))


def test_a_switch_moves_every_session_and_the_new_engine_catches_up(client, topic, oc, mx):
    _key()
    s = client.post("/api/sessions", json={"path": topic, "message": "the code word is MANGO"}).json()
    wait_idle(client, s["id"])
    claude_first = _claude(mx)[-1]["argv"]
    assert "--session-id" in claude_first
    first = client.get(f"/api/sessions/{s['id']}").json()["cost_usd"]
    assert client.put("/api/engines", json={"engine": "opencode"}).status_code == 200
    client.post(f"/api/sessions/{s['id']}/messages", json={"text": "on opencode"})
    _turns(client, s["id"], 2)
    p = _calls(oc)[-1]["prompt"]
    assert "OpenCode takes this conversation over" in p and "MANGO" in p and "on opencode" in p
    assert any("OpenCode takes this conversation over" in n for n in _notes(client, s["id"]))
    r = client.post(f"/api/sessions/{s['id']}/ask", json={"question": "what?"})
    assert r.status_code == 409 and r.json()["error"] == "engine_unsupported"
    mid = client.get(f"/api/sessions/{s['id']}").json()["cost_usd"]
    config.set_secret("claude_oauth_token", "tok")             # Claude Code is ready again (signed in)
    assert client.put("/api/engines", json={"engine": "claude-code"}).status_code == 200
    client.post(f"/api/sessions/{s['id']}/messages", json={"text": "back on claude"})
    done = _turns(client, s["id"], 3)
    back = _claude(mx)[-1]
    assert back["argv"][back["argv"].index("--resume") + 1] == claude_first[claude_first.index("--session-id") + 1]
    assert "[USER] on opencode" in back["prompt"] and "Fake OpenCode answer" in back["prompt"]   # what it missed
    assert "[USER] the code word is MANGO" not in back["prompt"]           # ...not what it took part in
    assert done["cost_usd"] > mid
    rows = {e["engine"]: e for e in client.get("/api/stats/tokens", params={"force": 1}).json()["engines"]}
    assert set(rows) == {"opencode", "claude-code"} and rows["opencode"]["cost_usd"] == pytest.approx(mid - first)


def test_a_model_belongs_to_its_engine():
    assert engines.model_fits("opencode", "openrouter/x/y:free") and not engines.model_fits("opencode", "sonnet")
    assert engines.model_fits("claude-code", "claude-opus-5-5") and not engines.model_fits("claude-code", "openai/gpt-5")
    assert engines.model_fits("claude-code", "openrouter/z-ai/glm-4.6")          # through OpenRouter
    assert engines.model_fits("claude-code", "arn:aws:bedrock:us-east-1:1:inference-profile/x")   # a Bedrock ARN
    assert engines.model_fits("codex", "gpt-5.5-codex") and not engines.model_fits("codex", "sonnet")
    assert engines.model_fits("opencode", "")
    assert engines.model_fits("antigravity", "gemini/gemini-3.8-flash-medium")          # its own providers only
    assert not engines.model_fits("antigravity", "openrouter/google/gemini-3.8-flash")
    assert engines.model_fits("grok", "xai/grok-4.3") and not engines.model_fits("grok", "mistral/devstral-2512")
    cfg = {"engines": {"opencode": {"model": "openrouter/big", "small_model": "openrouter/small"}}}
    assert engines.resolve_model("opencode", "haiku", cfg) == "openrouter/small"      # a template's small model
    assert engines.resolve_model("opencode", "sonnet", cfg) == "openrouter/big"
    assert engines.resolve_model("claude-code", "haiku", cfg) == "haiku"
    assert engines.thread_key("claude-code", "openrouter/z-ai/glm") == "claude-code@openrouter"
    assert engines.thread_key("opencode", "openrouter/z-ai/glm") == "opencode"


def test_claude_code_on_an_openrouter_model_uses_the_selected_key(client, topic, oc, mx):
    s = client.post("/api/sessions", json={"path": topic, "message": "hi", "model": "openrouter/z-ai/glm-4.6"}).json()
    done = wait_idle(client, s["id"])
    assert done["state"] == "error" and _claude(mx) == []          # no key selected: refused, said why
    assert any("Settings -> Providers" in n for n in _notes(client, s["id"]))
    _key()
    client.post(f"/api/sessions/{s['id']}/messages", json={"text": "again"})
    _turns(client, s["id"], 2)
    c = _claude(mx)[-1]
    assert c["argv"][c["argv"].index("--model") + 1] == "z-ai/glm-4.6"
    assert c["env"]["ANTHROPIC_BASE_URL"] == "https://openrouter.ai/api"
    assert c["env"]["ANTHROPIC_AUTH_TOKEN"] == "sk-or-test" and not c["env"]["CLAUDE_CODE_OAUTH_TOKEN"]
    assert providers.cli_model("opencode", "openrouter/x") == "openrouter/x"


def test_a_provider_error_fails_the_turn_without_touching_claudes_sign_in(client, topic, oc):
    _on()
    s = client.post("/api/sessions", json={"path": topic, "message": "FAIL now"}).json()
    done = wait_idle(client, s["id"])
    assert done["state"] == "error"
    assert any("provider.quota" in t for t in _texts(client, s["id"]))
    s2 = client.post("/api/sessions", json={"path": topic, "message": "AUTHFAIL now"}).json()
    wait_idle(client, s2["id"])
    from maxxing import claude_auth
    assert claude_auth.last().get("ok") is not False           # OpenCode's key, not Claude's sign-in


def test_steer_cuts_the_opencode_turn_and_the_next_message_goes_on(client, topic, oc):
    _on()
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


def test_engines_api_and_cli(client, oc, capsys, tmp_path, monkeypatch):
    r = client.get("/api/engines").json()
    assert r["active"] == "claude-code"
    assert [e["id"] for e in r["engines"]] == [
        "maxxing-code", "claude-code", "opencode", "codex", "kimi", "deepseek-harness", "qwen", "copilot", "vibe", "grok",
        "antigravity", "unharnessed"]
    o = next(e for e in r["engines"] if e["id"] == "opencode")
    assert o["installed"] == "2.4.2" and o["needs"] == ["key"] and not o["ready"]
    assert {p["id"] for p in o["providers"]} == {"openrouter", "anthropic", "openai", "mistral", "xai", "alibaba",
                                               "moonshotai", "deepseek", "kimi-code-plan-global",
                                               "alibaba-coding-plan", "groq", "cerebras", "togetherai", "fireworks-ai",
                                               "deepinfra", "nvidia", "zai", "zai-coding-plan", "minimax",
                                               "minimax-coding-plan", "opencode", "opencode-go"}
    r = client.put("/api/engines", json={"engine": "opencode"})
    assert r.status_code == 409 and r.json()["error"] == "not_ready"           # never to an engine that cannot answer
    assert client.put("/api/engines", json={"engine": "codex"}).status_code == 409   # not installed
    from maxxing import cli
    assert cli.main(["engines", "use", "codex", "--before-sign-in"]) == 2       # the installer: never without its program
    assert cli.main(["engines", "use", "opencode", "--before-sign-in"]) == 0    # ...but before its key, yes
    assert engines.active(config.load_config()) == "opencode"
    _key()
    r = client.put("/api/engines", json={"engine": "opencode",
                                         "settings": {"opencode": {"model": "openrouter/acme/coder",
                                                                   "favorites": ["openrouter/acme/fast:free"]}}}).json()
    assert r["active"] == "opencode"
    st = next(e for e in r["engines"] if e["id"] == "opencode")["settings"]
    assert st["model"] == "openrouter/acme/coder" and st["favorites"] == ["openrouter/acme/fast:free"]
    assert client.put("/api/engines", json={"settings": {"opencode": {"model": "no model"}}}).status_code == 400
    assert client.put("/api/engines", json={"settings": {"claude-code": {"model": "openai/gpt-5"}}}).status_code == 400
    r = client.put("/api/engines", json={"settings": {"claude-code": {"model": "sonnet",
                                                                      "favorites": ["openrouter/z-ai/glm-4.6"]}}}).json()
    assert config.load_config()["default_model"] == "sonnet"
    chat = client.get("/api/engines/models").json()                         # the active engine's list
    ids = [m["id"] for m in chat["models"]]
    assert chat["engine"] == "opencode" and ids == ["openrouter/acme/coder", "openrouter/acme/fast:free"]
    chat = client.get("/api/engines/models", params={"engine": "claude-code"}).json()
    assert chat["models"][-1] == {"id": "openrouter/z-ai/glm-4.6", "provider": "openrouter", "base": False,
                                  "missing": "", "free": False}
    imp = client.get("/api/engines/opencode/impact").json()
    assert imp["aside"] is False and imp["plan_sessions"] == 0
    assert client.post("/api/engines/claude-code/install").status_code == 400
    assert cli.main(["engines", "list"]) == 0
    assert "Active engine: opencode" in capsys.readouterr().out
    assert cli.main(["engines", "model", "opencode", "openrouter/acme/other"]) == 0
    assert config.load_config()["engines"]["opencode"]["model"] == "openrouter/acme/other"
    assert cli.main(["engines", "model", "opencode", "nope"]) == 2
    assert cli.main(["engines", "favorite", "opencode", "openrouter/acme/fast:free", "--remove"]) == 0
    assert engines.settings_of(config.load_config(), "opencode")["favorites"] == []
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "no-claude"))     # never the host's own sign-in
    assert cli.main(["engines", "use", "claude-code"]) == 2                    # not signed in
    config.set_secret("claude_oauth_token", "tok")
    assert cli.main(["engines", "use", "claude-code"]) == 0
    assert engines.active(config.load_config()) == "claude-code"
    assert cli.main(["engines", "provider", "openrouter", "NOPE"]) == 2


def test_claude_code_without_its_executable_is_not_ready(client, oc, mx, monkeypatch):
    from maxxing.api import engines as api_engines
    monkeypatch.setenv("MAXXING_CLAUDE_BIN", str(mx["tmp"] / "no-claude"))   # the installer went on without it
    cc = next(e for e in client.get("/api/engines").json()["engines"] if e["id"] == "claude-code")
    assert cc["installed"] is False and "install" in cc["needs"] and not cc["ready"]
    with pytest.raises(ValueError, match="maxxing deps update claude"):
        api_engines.check_switch("claude-code")


def test_providers_api_lists_the_vault_and_selects_a_key(client):
    vault.put("OPENROUTER_API_KEY", "sk-or-1")
    vault.put("OTHER", "x")
    r = client.get("/api/providers").json()
    assert {"OPENROUTER_API_KEY", "OTHER"} <= set(r["keys"])
    o = next(p for p in r["providers"] if p["id"] == "openrouter")
    assert o["key"] == "" and not o["connected"] and o["suggested"] == "OPENROUTER_API_KEY"   # shown, not taken
    assert client.put("/api/providers/openrouter", json={"key": "MISSING"}).status_code == 400
    assert client.put("/api/providers/claude", json={"key": "OTHER"}).status_code == 404    # a subscription
    r = client.put("/api/providers/openrouter", json={"key": "OTHER"}).json()
    o = next(p for p in r["providers"] if p["id"] == "openrouter")
    assert o["key"] == "OTHER" and o["connected"]
    assert providers.engine_env(config.load_config(), "opencode")["OPENROUTER_API_KEY"] == "x"


def test_opencode_is_given_no_permission_rules_but_a_short_call_gets_few_tools(tmp_path, mx):
    from maxxing.engines import helper, opencode, rules
    spec = contract.TurnSpec(
        session="s", cwd=str(tmp_path), only_kinds=["read"], add_dirs=["/data"],
        tools_off=["WebFetch", "Bash(rm:*)"], policy=contract.Policy(deny=[rules.read("/srv/state/secrets.json")]))
    rules_ = opencode.config_for(helper.Run(eng=opencode, spec=spec, cwd=str(tmp_path), tid="t",
                                            model="a/b"))["permissions"]
    deny = {(r["action"], r["resource"]) for r in rules_ if r["effect"] == "deny"}
    assert {("shell", "*"), ("edit", "*"), ("glob", "*"), ("webfetch", "*"), ("subagent", "*")} <= deny   # only_kinds
    assert ("read", "*") not in deny and len(deny) == len(rules_) - 1           # nothing from the rules of the turn
    assert {"action": "external_directory", "resource": "/data/**", "effect": "allow"} in rules_
    spec.only_kinds, spec.add_dirs = None, []                                   # a normal turn: no permissions at all
    assert "permissions" not in opencode.config_for(helper.Run(eng=opencode, spec=spec, cwd=str(tmp_path), tid="t",
                                                               model="a/b"))


def test_rules_hold_inside_the_sandbox_only_on_these_engines():
    from maxxing.engines import rules
    for eid in ("opencode", "codex"):
        assert engines.caps(eid)["rules"] == "sandbox" and engines.caps(eid)["status"] == "beta"
        # a plain session (no agent) runs outside the Sandbox whatever the global deny rules say, and enforces() agrees
        glob = [rules.read("/srv/state/secrets.json"), rules.edit("/ws/**/.maxxing.json"), rules.shell("rm:*")]
        assert engines.unsupported(eid, tools=([], glob)) == ""
        assert engines.driver(eid).enforces(walled=False)["deny"] == "none"
        assert engines.driver(eid).enforces()["deny"] == "walls"
        # an agent's own restrictions are refused outside it, with the two ways out
        for kw in ({"tools": (["WebFetch"], [])}, {"guard": True}, {"own_deny": [rules.read("/x")]},
                   {"tools": ([], [rules.read("/x")]), "own_deny": [rules.read("/x")]}):
            why = engines.unsupported(eid, agent=True, **kw)
            assert "outside the Sandbox" in why and "turn on the Sandbox for this agent" in why \
                and "use an engine that applies rules" in why, (kw, why)
        assert engines.unsupported(eid, agent=True, tools=([], [rules.read("/x")])) == ""      # (Harness's own)
        # in the Sandbox: path rules are the walls', what a wall cannot say is refused
        assert engines.unsupported(eid, agent=True, sandbox=True, mode="acceptEdits",
                                   tools=([], [rules.read("/srv/s.json"), rules.rule("write"), rules.rule("edit")])) == ""
        assert "forbidding shell" in engines.unsupported(eid, agent=True, sandbox=True,
                                                         tools=([], [rules.shell("rm:*")]))
        assert "forbidding WebFetch" in engines.unsupported(eid, agent=True, sandbox=True, tools=(["WebFetch"], []))
        assert "own rules" in engines.unsupported(eid, agent=True, sandbox=True, guard=True)   # no hook before a call
        assert "not a rule" in engines.unsupported(eid, tools=([], ["shell (rm:*)"]))          # a typo: every engine
    assert engines.caps("claude-code")["rules"] == "native"
    assert engines.unsupported("claude-code", agent=True, guard=True, tools=(["Bash(rm:*)"], [])) == ""
    assert engines.driver("claude-code").enforces(walled=False)["deny"] == "native"
    assert engines.limits("codex", rules=True) == ["Codex does not apply the deny rules or Protect the secrets "
                                                   "outside Sandbox mode."]
    assert engines.limits("claude-code", rules=True) == []


def test_a_preview_module_is_a_beta_one_and_a_module_may_say_nothing_of_its_rules(tmp_path, monkeypatch):
    assert engines._status("preview") == "beta" and engines._status("ready") == "ready"      # noqa: SLF001
    mod = type("M", (), {"ID": "xx", "LABEL": "X", "Driver": engines.driver("codex").__class__,
                         "CAPS": {**engines.caps("codex"), "status": "preview", "rules": "maybe"}})
    assert "rules" in engines._check(mod, "x")                                               # noqa: SLF001
    mod.CAPS["rules"] = "sandbox"
    assert engines._check(mod, "x") == ""                                                    # noqa: SLF001
    mod.CAPS["status"] = "nope"
    assert "status" in engines._check(mod, "x")                                              # noqa: SLF001


def test_nothing_calls_claude_code_behind_the_active_engine():
    """Every call of a model goes through the active engine's driver. Outside the engines package, only Claude
    Code's own sign-in page and its doctor checks start `claude` themselves (the checks are run by its driver)."""
    root = Path(__file__).parent.parent / "maxxing"
    allowed = {"api/claude.py", "cmd_core.py"}
    users = {str(p.relative_to(root)) for p in root.rglob("*.py")
             if "claude_bin()" in p.read_text() and not str(p.relative_to(root)).startswith("engines/")}
    assert users <= allowed, users - allowed


@needs_bwrap
def test_an_agent_with_rules_is_refused_outside_the_sandbox_and_runs_inside_it_on_opencode(client, topic, oc, mx):
    from maxxing import agents
    _on()
    assert client.put("/api/settings", json={"agents_page": True}).status_code == 200
    r = client.post("/api/agents", json={"topic_path": topic, "name": "writer", "description": "Writes.",
                                         "sandbox": False, "permission_mode": "bypass"})
    assert r.status_code == 200, r.text
    a = topic + "/agents/writer"
    run = agents.fire(a, trigger="manual", prompt="hello agent", source="command line")       # no rule of its own: runs
    done = wait_idle(client, run["session"]["id"])
    assert done["state"] == "idle", done
    assert "Fake OpenCode answer to:" in "".join(_texts(client, run["session"]["id"]))
    assert "permissions" not in _calls(oc)[-1]["config"] and _calls(oc)[-1]["box"]["proxy"] is None
    # a forbidden tool outside the Sandbox: refused with the reason and the two ways out, never half applied
    client.patch("/api/agents/acme/blog/writer", json={"disallowed_tools": ["WebFetch", "WebSearch", "Bash(rm:*)"]})
    run = agents.fire(a, trigger="manual", prompt="again", source="command line")
    done = wait_idle(client, run["session"]["id"])
    assert done["state"] == "error" and len(_calls(oc)) == 1
    assert any("outside the Sandbox" in n and "turn on the Sandbox for this agent" in n and
               "use an engine that applies rules" in n for n in _notes(client, run["session"]["id"]))
    # in its sandbox the web wall holds (a shell rule cannot be a wall: refused), the files are the walls' too
    client.patch("/api/agents/acme/blog/writer", json={"sandbox": True})
    run = agents.fire(a, trigger="manual", prompt="again", source="command line")
    wait_idle(client, run["session"]["id"])
    assert any("forbidding Bash" in n for n in _notes(client, run["session"]["id"])) and len(_calls(oc)) == 1
    client.patch("/api/agents/acme/blog/writer", json={"disallowed_tools": ["WebFetch", "WebSearch"]})
    run = agents.fire(a, trigger="manual", prompt="again", source="command line")
    done = wait_idle(client, run["session"]["id"])
    assert done["state"] == "idle", _notes(client, run["session"]["id"])
    box = _calls(oc)[-1]["box"]
    assert box["state_hidden"] and box["proxy"].startswith("http://127.0.0.1:")   # no site but its provider's
    assert _claude(mx) == [] and len(_calls(oc)) == 2


@needs_bwrap
def test_the_owner_s_conversation_with_an_agent_changes_its_schedule_from_inside_the_walls(client, topic, oc, mx):
    """A sandboxed topic on OpenCode: the agent's `maxxing agents cron <itself>` runs outside the walls through the
    relay (engines/sandbox.py, CliRelay), sees the server's state and is checked as its manager's command - inside
    the walls the state is hidden, the agent was "not found" and the guard refused it."""
    from maxxing import agents, crons
    _on(permission_mode="sandbox")
    assert client.put("/api/settings", json={"agents_page": True}).status_code == 200
    r = client.post("/api/agents", json={"topic_path": topic, "name": "writer", "description": "Writes."})
    assert r.status_code == 200, r.text
    a = topic + "/agents/writer"
    run = agents.fire(a, trigger="manual", source="manual",
                      prompt='SHELL: maxxing agents cron writer --schedule "0 8 * * *" --prompt "Solve 2+2."')
    done = wait_idle(client, run["session"]["id"])
    assert done["state"] == "idle", _notes(client, run["session"]["id"])
    said = "".join(_texts(client, run["session"]["id"]))
    assert "exit=0" in said and "not allowed" not in said, said
    assert _calls(oc)[-1]["box"]["state_hidden"]                  # the engine itself stays inside its walls
    assert "schedule added" in said, said
    jobs = lambda: [j for j in crons.list_jobs() if "0 8 * * *" in json.dumps(j) or "0 9 * * *" in json.dumps(j)]  # noqa: E731
    assert len(jobs()) == 1, crons.list_jobs()
    run = agents.fire(a, trigger="cron:x", source="cron", prompt="SHELL: maxxing agents cron writer --schedule '0 9 * * *'")
    done = wait_idle(client, run["session"]["id"])
    said = "".join(_texts(client, run["session"]["id"]))
    assert "not allowed in an agent turn" in said, said            # a run of its own (not the owner) still may not
    assert len(jobs()) == 1


FAKE_CODEX = Path(__file__).parent / "fake_codex.py"
LUNA = 400 * 2e-6 + 800 * 2e-7 + 30 * 1e-5            # one fake Codex turn of gpt-6-luna at the fixture's prices


@pytest.fixture
def cx(mx: dict, monkeypatch: pytest.MonkeyPatch) -> Path:
    FAKE_CODEX.chmod(0o755)
    monkeypatch.setenv("MAXXING_CODEX_BIN", str(FAKE_CODEX))
    monkeypatch.setenv("FAKE_CODEX_DIR", str(mx["tmp"] / "fake-codex"))
    (mx["tmp"] / "fake-codex").mkdir(exist_ok=True)
    monkeypatch.setenv("MAXXING_SANDBOX_WRITABLE", str(mx["tmp"] / "fake-codex"))
    prices = mx["tmp"] / "prices.json"                   # OpenRouter's catalogue, offline
    prices.write_text(json.dumps({"data": [
        {"id": "openai/gpt-6-luna", "pricing": {"prompt": "0.000002", "completion": "0.00001",
                                                "input_cache_read": "0.0000002"}},
        {"id": "openai/gpt-6.2-sol", "pricing": {"prompt": "0.000004", "completion": "0.00002"}}]}))
    monkeypatch.setenv("MAXXING_CODEX_PRICES_URL", prices.as_uri())
    from maxxing.engines import codex
    monkeypatch.setattr(codex, "PRICES_URL", prices.as_uri())
    monkeypatch.setattr(codex, "_models", {"at": 0.0, "list": []})
    monkeypatch.setattr(codex, "_status", {"key": None, "ok": False})
    own = mx["tmp"] / "claude-home"                      # never the real Claude Code folder of this server
    own.mkdir(exist_ok=True)
    config.update_config(claude_dir=str(own))
    return mx["tmp"] / "fake-codex"


def _openai(engine: str = "codex") -> None:
    vault.put("MY_OPENAI", "sk-openai-test")
    config.update_config(providers={"openai": {"key": "MY_OPENAI"}}, engine=engine)


def _signals(d: Path) -> list[dict]:
    try:
        return [json.loads(x) for x in (d / "signals.jsonl").read_text().splitlines()]
    except OSError:
        return []


def test_a_kept_process_never_answers_for_another_engine(client, topic, oc, cx, mx, monkeypatch):
    """A process kept between two messages (warm) is never handed a turn of the engine the session switched to,
    even when both engines run the same model with the same settings, nor on the way back."""
    from maxxing.sessions import store
    monkeypatch.setenv("MAXXING_WARM_IDLE_S", "20")
    _key()
    _openai(engine="claude-code")
    model = "openrouter/z-ai/glm-4.6"                               # a model of both engines
    s = client.post("/api/sessions", json={"path": topic, "message": "first NOTOOL", "engine": "opencode",
                                           "model": model}).json()
    wait_for(lambda: (store.read(s["id"]) or {}).get("warm_until"), 15)
    assert client.patch(f"/api/sessions/{s['id']}", json={"engine": "codex"}).status_code == 200
    client.post(f"/api/sessions/{s['id']}/messages", json={"text": "on codex NOTOOL"})
    _turns(client, s["id"], 2)
    assert client.get(f"/api/sessions/{s['id']}").json()["model"] == model
    assert len(_calls(oc)) == 1 and len(_calls(cx)) == 1             # the turn ran on Codex, not the kept OpenCode
    assert client.patch(f"/api/sessions/{s['id']}", json={"engine": "opencode"}).status_code == 200
    client.post(f"/api/sessions/{s['id']}/messages", json={"text": "back NOTOOL"})
    _turns(client, s["id"], 3)
    assert len(_calls(oc)) == 2 and len(_calls(cx)) == 1


def test_a_claude_model_is_kept_when_the_session_moves_to_claude_code(client, topic, mx):
    """Harness on OpenCode, a session whose model is Claude's own `sonnet`: choosing Claude Code for it keeps it."""
    from maxxing.sessions import service, store
    s = client.post("/api/sessions", json={"path": topic, "model": "sonnet"}).json()
    vault.put("MY_OR", "sk-or-test")
    config.update_config(providers={"openrouter": {"key": "MY_OR"}}, engine="opencode")
    assert engines.active(config.load_config()) == "opencode"
    service.update_session(s["id"], engine="claude-code")
    assert store.read(s["id"])["model"] == "sonnet"


def test_a_codex_model_does_not_follow_the_session_back_to_claude_code(client, topic, cx, mx):
    _openai(engine="claude-code")
    s = client.post("/api/sessions", json={"path": topic, "engine": "codex", "model": "gpt-5"}).json()
    assert s["model"] == "gpt-5"
    r = client.patch(f"/api/sessions/{s['id']}", json={"engine": ""}).json()
    assert r["engine_choice"] == "" and r["model"] == ""             # Claude Code's default answers, never gpt-5
    _key()
    r = client.patch(f"/api/sessions/{s['id']}", json={"engine": "codex", "model": "openrouter/z-ai/glm-4.6"}).json()
    r = client.patch(f"/api/sessions/{s['id']}", json={"engine": ""}).json()
    assert r["model"] == "openrouter/z-ai/glm-4.6"                  # a model of a provider both reach stays


def test_codex_runs_through_its_helper_with_the_openai_key(client, topic, cx, mx):
    r = client.get("/api/engines").json()
    c = next(e for e in r["engines"] if e["id"] == "codex")
    assert c["installed"] == "0.172.0" and c["needs"] == ["signin"] and not c["ready"]
    vault.put("MY_OPENAI", "sk-openai-test")
    config.update_config(providers={"openai": {"key": "MY_OPENAI"}})
    assert client.put("/api/engines", json={"engine": "codex"}).status_code == 200
    tdir = mx["ws"] / topic
    (tdir / "memory.md").write_text("code word PEAR\n" + "x" * 200_000 + "\n")   # > 128 KiB: never on argv
    sk = tdir / ".claude" / "skills" / "plum-skill"
    sk.mkdir(parents=True)
    (sk / "SKILL.md").write_text("---\nname: plum-skill\ndescription: Picks plums.\n---\nSteps.\n")
    s = client.post("/api/sessions", json={"path": topic, "message": "TOOL please", "model": "gpt-6-luna"}).json()
    done = wait_idle(client, s["id"])
    assert done["state"] == "idle", done
    evs = all_events(client, s["id"])
    uses = {e["name"]: e for e in evs if e["type"] == "tool_use"}
    assert [e["name"] for e in evs if e["type"] == "tool_use"].count("shell") == 1   # started, then its result
    assert uses["shell"]["kind"] == "shell" and uses["shell"]["input"] == {"command": "echo hi > fake.txt"}
    assert uses["apply_patch"]["kind"] == "edit" and uses["apply_patch"]["paths"][0].endswith("fake.txt")
    assert uses["update_plan"]["kind"] == "todo" and uses["update_plan"]["input"]["todos"][0]["status"] in (
        "pending", "completed")
    res = [e for e in _only_harness_events(s["id"]) if e["type"] == "result"][-1]
    assert res["cost_kind"] == "estimated" and res["cost_usd"] == pytest.approx(LUNA, abs=1e-4)
    assert any("Fake Codex answer to:" in t for t in _texts(client, s["id"]))
    first = _calls(cx)[0]
    assert first["argv"][first["argv"].index("-m") + 1] == "gpt-6-luna" and "resume" not in first["argv"]
    assert "-p" in first["argv"] and not any("developer_instructions" in x for x in first["argv"])
    dev = first["profile"]["developer_instructions"]                       # memory, skills: in its profile
    assert "PEAR" in dev and "plum-skill: Picks plums." in dev and "SKILL.md" in dev
    assert first["env"]["CODEX_API_KEY"] == "sk-openai-test" and first["env"]["CODEX_HOME"].startswith(str(mx["state"]))
    assert not list(Path(first["env"]["CODEX_HOME"]).glob("mx-*.config.toml"))   # removed with its process
    assert 'cli_auth_credentials_store = "file"' in (Path(first["env"]["CODEX_HOME"]) / "config.toml").read_text()
    assert done["cost_usd"] == pytest.approx(LUNA, abs=1e-4)              # estimated at list prices (API: 4 digits)
    assert done["context_tokens"] == 1200 and done["context_window"] == 258_400  # the last call, cached included
    client.post(f"/api/sessions/{s['id']}/messages", json={"text": "again"})
    done = _turns(client, s["id"], 2)
    second = _calls(cx)[1]
    assert second["argv"][second["argv"].index("resume") + 1]            # the same Codex thread
    assert done["cost_usd"] == pytest.approx(2 * LUNA, abs=1e-4)        # its own turn, not the thread's total again
    chat = client.get("/api/engines/models").json()
    assert chat["engine"] == "codex" and [m["id"] for m in chat["models"]] == ["gpt-6-luna", "gpt-6.2-sol"]
    assert _claude(mx) == []


@pytest.mark.parametrize("bad", ['{"payload": "token_count"}', '["token_count"]',
                                 '{"type": "event_msg", "payload": {"type": "token_count", "info": '
                                 '{"model_context_window": "big", "last_token_usage": {"input_tokens": "x"}}}}'])
def test_a_damaged_codex_rollout_line_never_breaks_the_next_turn(client, topic, cx, mx, bad):
    _openai()
    s = client.post("/api/sessions", json={"path": topic, "message": "hi", "model": "gpt-6-luna"}).json()
    assert wait_idle(client, s["id"])["state"] == "idle"
    home = Path(_calls(cx)[0]["env"]["CODEX_HOME"])
    (path,) = home.glob("sessions/*/*/*/rollout-*.jsonl")
    with open(path, "a") as f:
        f.write(bad + "\n")
    client.post(f"/api/sessions/{s['id']}/messages", json={"text": "again"})
    done = _turns(client, s["id"], 2)
    assert done["state"] == "idle", done
    assert len([e for e in _only_harness_events(s["id"]) if e["type"] == "result"]) == 2


CX_THREAD = "0199aaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
CX_DEEP = '{"type":"event_msg","payload":{"type":"token_count","x":' + "[" * 200_000 + "]" * 200_000 + "}}\n"


def _cx_tokens(total_in: int, last_in: int = 100) -> str:
    tot = {"input_tokens": total_in, "cached_input_tokens": 0, "output_tokens": 0}
    return json.dumps({"type": "event_msg", "payload": {"type": "token_count", "info": {
        "total_token_usage": tot, "last_token_usage": dict(tot, input_tokens=last_in),
        "model_context_window": 258_400}}}) + "\n"


@pytest.fixture
def cx_rollout(tmp_path, monkeypatch):
    """A Codex rollout file of the thread CX_THREAD, read without starting Codex."""
    from maxxing.engines import codex
    monkeypatch.setattr(codex, "codex_home", lambda: tmp_path)
    monkeypatch.setattr(codex, "record_rate_limits", lambda rl, at=None: None)
    monkeypatch.setattr(codex, "_rollouts", {})
    d = tmp_path / "sessions/2026/12/15"
    d.mkdir(parents=True)
    return d / f"rollout-2026-12-15T00-00-00-{CX_THREAD}.jsonl"


def test_a_deeply_nested_codex_rollout_record_does_not_escape_poll(cx_rollout):
    from maxxing.engines import codex
    cx_rollout.write_text(_cx_tokens(1_000_000) + CX_DEEP + _cx_tokens(1_000_100))
    r = codex.Rollout(CX_THREAD)
    r.poll()                                          # a RecursionError is not a ValueError
    assert r.total["input_tokens"] == 1_000_100 and r.window == 258_400


def test_an_unreadable_codex_record_then_resume_does_not_bill_the_whole_thread(cx_rollout, monkeypatch):
    import threading
    import types
    from maxxing.engines import codex
    cx_rollout.write_text(_cx_tokens(1_000_000) + CX_DEEP)  # earlier turns: 1M input tokens in the thread
    t = object.__new__(codex.Turn)
    t.thread, t.record, t.before, t.said_calls = CX_THREAD, None, codex._zero(), 0
    t.spec = types.SimpleNamespace(ephemeral=False)
    t.acct, t.reported, t.ncalls = threading.Lock(), None, 0
    t.real_model, t.window, t.ctx, t.spent = "gpt-6-luna", 0, {}, []
    t.spend = t.spent.append
    fails, read = [OSError("busy")], codex.rollout

    def rollout(thread):                              # the record cannot be read before Codex starts...
        if fails:
            raise fails.pop()
        return read(thread)
    monkeypatch.setattr(codex, "rollout", rollout)
    try:                                              # what run_cli does
        t._watch(CX_THREAD)
    except Exception:
        t.record = None
    assert t.record is None
    t.on({"type": "thread.started", "thread_id": CX_THREAD})    # ...then `codex exec resume` says it again
    with open(cx_rollout, "a") as f:
        f.write(CX_DEEP + _cx_tokens(1_000_100))      # this turn: 100 input tokens
    t.account()                                       # never raises
    assert t.usage["input"] + t.usage["cache_read"] == 100, t.usage


def test_a_resumed_codex_turn_reported_before_its_record_moved_is_not_free(cx_rollout):
    """`turn.completed` came before Codex wrote the turn in its rollout: the delta of the record was 0 and what
    Codex reported was ignored."""
    import threading
    import types
    from maxxing.engines import codex
    cx_rollout.write_text(_cx_tokens(1_000_000))      # earlier turns
    t = object.__new__(codex.Turn)
    t.thread, t.record, t.before, t.said_calls, t.start_calls = CX_THREAD, None, codex._zero(), 0, 0
    t.spec = types.SimpleNamespace(ephemeral=False)
    t.acct, t.reported, t.ncalls, t.finished = threading.Lock(), None, 0, False
    t.real_model, t.window, t.ctx, t.spent = "gpt-6-luna", 0, {}, []
    t.spend = t.spent.append
    t._watch(CX_THREAD)
    t.on({"type": "turn.completed", "usage": {"input_tokens": 300, "cached_input_tokens": 0, "output_tokens": 20}})
    assert t.usage["input"] == 300 and t.usage["output"] == 20, t.usage
    with open(cx_rollout, "a") as f:
        f.write(_cx_tokens(1_000_400))                # then the record: it is the reference again
    t.account()
    assert t.usage["input"] == 400, t.usage


def test_the_first_poll_of_a_big_codex_rollout_reads_only_its_end(cx_rollout, monkeypatch):
    from maxxing.engines import codex
    seen = []
    monkeypatch.setattr(codex, "record_rate_limits", lambda rl, at=None: seen.append(rl))

    def tokens(total_in, rl):
        ev = json.loads(_cx_tokens(total_in))
        ev["payload"]["rate_limits"] = rl
        return json.dumps(ev) + "\n"
    filler = json.dumps({"type": "response_item", "payload": {"type": "message", "content": "x" * 4000}}) + "\n"
    ctx = json.dumps({"type": "turn_context", "payload": {"model": "gpt-6-luna"}}) + "\n"
    with open(cx_rollout, "w") as f:                  # ~3 MB of earlier turns, then this one (over two blocks)
        f.write(json.dumps({"type": "turn_context", "payload": {"model": "gpt-6.2-sol"}}) + "\n")
        for i in range(700):
            f.write(filler + (tokens(i * 100, {"old": i}) if i % 7 == 0 else ""))
        f.write(ctx + filler * 80 + tokens(5_000_000, {"new": 1}) + filler + '{"type": "event_msg", "pay')
    r = codex.Rollout(CX_THREAD)
    r.poll()
    assert seen == [{"new": 1}]                       # the earlier records are never parsed
    assert r.pos == cx_rollout.stat().st_size - len('{"type": "event_msg", "pay')
    monkeypatch.setattr(codex, "TAIL_FROM", 1 << 40)  # a full read gives the same figures
    full = codex.Rollout(CX_THREAD)
    full.poll()
    assert (r.model, r.total, r.last, r.window) == (full.model, full.total, full.last, full.window)
    assert r.model == "gpt-6-luna" and r.total["input_tokens"] == 5_000_000 and r.window == 258_400
    with open(cx_rollout, "a") as f:                  # then it goes on from there
        f.write('load": {}}\n' + tokens(5_000_100, {"new": 2}))
    r.poll()
    assert r.total["input_tokens"] == 5_000_100 and seen[-1] == {"new": 2}


def test_the_first_read_of_a_codex_rollout_never_gathers_a_huge_line_in_memory(cx_rollout, monkeypatch):
    """A line far bigger than a read (a huge tool output) is not concatenated block after block while the first
    poll looks back for the last records: no quadratic time, memory bounded by READ_MAX."""
    import tracemalloc
    from maxxing.engines import codex
    monkeypatch.setattr(codex, "READ_MAX", 256 << 10)
    monkeypatch.setattr(codex, "TAIL_BLOCK", 16 << 10)
    monkeypatch.setattr(codex, "TAIL_FROM", 64 << 10)
    ctx = json.dumps({"type": "turn_context", "payload": {"model": "gpt-6-luna"}}) + "\n"
    with open(cx_rollout, "w") as f:
        f.write("{}\n" + ctx + _cx_tokens(900))
        f.write('{"type":"response_item","payload":{"x":"' + "a" * (8 << 20) + '"}}\n')
    tracemalloc.start()
    try:
        with open(cx_rollout, "rb") as f:
            start = codex.Rollout(CX_THREAD)._start(f)
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert start == 3                                  # the records before the huge line are still found
    assert peak < 2 << 20, f"peak {peak} bytes"


def test_a_resumed_codex_rollout_never_shows_its_old_quotas_as_current(tmp_path, monkeypatch):
    """Each turn reads its resumed rollout again: the quotas of earlier turns were written as seen now, over a
    reading taken since."""
    from maxxing.engines import codex
    monkeypatch.setattr(codex, "codex_home", lambda: tmp_path)
    monkeypatch.setattr(codex, "home", lambda: tmp_path)
    monkeypatch.setattr(codex, "_rollouts", {})
    d = tmp_path / "sessions/2026/12/15"
    d.mkdir(parents=True)
    ev = json.loads(_cx_tokens(1000))
    ev["timestamp"] = "2026-01-01T08:00:00.000Z"
    ev["payload"]["rate_limits"] = {"primary": {"used_percent": 90.0, "window_minutes": 300}}
    (d / f"rollout-2026-12-15T00-00-00-{CX_THREAD}.jsonl").write_text(json.dumps(ev) + "\n")
    codex.record_rate_limits({"primary": {"used_percent": 10.0, "window_minutes": 300}})     # seen by another turn now
    codex.Rollout(CX_THREAD).poll()
    assert [w["pct"] for w in codex.limits()["windows"]] == [10.0]
    codex.limits_file().unlink()
    codex.Rollout(CX_THREAD).poll()                    # nothing newer: the old reading, with its own time
    lim = codex.limits()
    assert [w["pct"] for w in lim["windows"]] == [90.0] and lim["seen_at"] < 1_800_000_000


@pytest.mark.parametrize("ts", ["9999-12-31T00:00:00Z", 1e300, "inf", "nan"])
def test_a_codex_record_dated_in_the_future_never_freezes_the_quotas(tmp_path, monkeypatch, ts):
    """sessions/ is writable by a walled turn (and clocks drift): a reading from the future, or an Infinity / NaN
    time, must not hide every later reading."""
    from maxxing.engines import codex
    monkeypatch.setattr(codex, "codex_home", lambda: tmp_path)
    monkeypatch.setattr(codex, "home", lambda: tmp_path)
    monkeypatch.setattr(codex, "_rollouts", {})
    d = tmp_path / "sessions/2026/12/15"
    d.mkdir(parents=True)
    ev = json.loads(_cx_tokens(1000))
    ev["payload"]["rate_limits"] = {"primary": {"used_percent": 99.0, "window_minutes": 300}}
    line = json.dumps(ev)[:-1] + ', "timestamp": ' + (json.dumps(ts) if isinstance(ts, str) and ts[0] == "9"
                                                     else {"inf": "Infinity", "nan": "NaN"}.get(ts, repr(ts))) + "}"
    (d / f"rollout-2026-12-15T00-00-00-{CX_THREAD}.jsonl").write_text(line + "\n")
    codex.Rollout(CX_THREAD).poll()
    assert [w["pct"] for w in codex.limits()["windows"]] == [99.0]
    codex.record_rate_limits({"primary": {"used_percent": 5.0, "window_minutes": 300}}, time.time())  # seen now
    lim = codex.limits()
    assert [w["pct"] for w in lim["windows"]] == [5.0] and lim["seen_at"] <= time.time()

def _cx_run(tmp_path, monkeypatch, servers=None, instr=""):
    """A Codex helper run whose profile is written in tmp_path, without Settings or the topic's files."""
    from maxxing.engines import codex, contract as C, helper
    monkeypatch.setattr(codex, "codex_home", lambda: tmp_path)
    monkeypatch.setattr(codex, "env_for", lambda e: {})
    monkeypatch.setattr(helper, "servers_of", lambda r: servers or {})
    monkeypatch.setattr(codex, "instructions", lambda r: instr)
    spec = C.TurnSpec(session="s", cwd=str(tmp_path), thread="t", instructions=instr)
    return helper.Run(eng=codex, spec=spec, cwd=str(tmp_path), tid="t", model="")


def test_a_folder_or_a_link_planted_at_the_codex_profile_never_blocks_the_thread(tmp_path, monkeypatch):
    from maxxing.engines import codex
    run = _cx_run(tmp_path, monkeypatch, instr="be brief")
    f = tmp_path / "mx-t.config.toml"
    victim = tmp_path / "victim"
    victim.write_text("keep")
    f.mkdir()                                         # planted by a walled turn (CODEX_HOME is writable)
    os.symlink(victim, f / "inside")
    codex.setup(run)
    assert f.is_file() and "be brief" in f.read_text() and victim.read_text() == "keep"
    f.unlink()
    os.symlink(victim, f)
    codex.setup(run)
    assert not f.is_symlink() and "be brief" in f.read_text() and victim.read_text() == "keep"


def test_a_lone_surrogate_in_the_instructions_still_writes_a_valid_codex_profile(tmp_path, monkeypatch):
    import tomllib
    from maxxing.engines import codex
    run = _cx_run(tmp_path, monkeypatch, instr="hi \ud800 there",     # a lone surrogate from a JSON request
                  servers={"a\udfff": {"type": "remote", "url": "https://x/\ud800"}})
    codex.setup(run)
    d = tomllib.loads((tmp_path / "mx-t.config.toml").read_text())
    assert d["developer_instructions"] == "hi \ufffd there"


def test_remote_mcp_headers_that_are_not_a_mapping_are_ignored_by_codex(tmp_path, monkeypatch):
    import tomllib
    from maxxing.engines import codex
    run = _cx_run(tmp_path, monkeypatch, servers={
        "x": {"type": "remote", "url": "https://a/mcp", "headers": ["Authorization: Bearer k"]}})
    text, secrets = codex.profile(run, "")
    assert tomllib.loads(text)["mcp_servers"]["x"] == {"url": "https://a/mcp"} and secrets == {}


def test_a_fifo_or_a_link_planted_in_codex_sessions_is_never_read(cx_rollout, monkeypatch):
    import threading
    from maxxing.engines import codex
    cx_rollout.write_text(_cx_tokens(1_000))
    later = cx_rollout.parent.parent.parent.parent / "9999/12/31"   # sessions/ is writable by a walled turn
    later.mkdir(parents=True)
    fifo = later / f"rollout-9999-12-31T00-00-00-{CX_THREAD}.jsonl"
    os.mkfifo(fifo)
    r = codex.Rollout(CX_THREAD)
    t = threading.Thread(target=r.poll, daemon=True)
    t.start()
    t.join(5)
    hung = t.is_alive()
    if hung:                                          # unblock it: a writer opens then closes
        os.close(os.open(fifo, os.O_WRONLY | os.O_NONBLOCK))
        t.join(5)
    assert not hung, "poll blocked on a FIFO"
    assert r.path == cx_rollout and r.total["input_tokens"] == 1_000
    fifo.unlink()
    os.symlink("/dev/zero", fifo)                     # a link to an endless file: not followed
    monkeypatch.setattr(codex, "READ_MAX", 1 << 16)
    z = codex.Rollout(CX_THREAD)
    z.poll()
    assert z.path == cx_rollout and z.total["input_tokens"] == 1_000
    z.path = fifo                                     # swapped after it was chosen: still not read
    z.poll()
    assert z.pos <= cx_rollout.stat().st_size


def test_a_codex_rollout_is_read_in_bounded_steps(cx_rollout, monkeypatch):
    from maxxing.engines import codex
    monkeypatch.setattr(codex, "READ_MAX", 4096)
    monkeypatch.setattr(codex, "TAIL_FROM", 1 << 40)
    filler = json.dumps({"type": "response_item", "payload": {"content": "x" * 1000}}) + "\n"
    cx_rollout.write_text(filler * 10 + _cx_tokens(500) + "y" * 10_000 + "\n" + _cx_tokens(700))
    r = codex.Rollout(CX_THREAD)
    for _ in range(20):
        r.poll()
        assert r.pos <= cx_rollout.stat().st_size
    assert r.pos == cx_rollout.stat().st_size and r.total["input_tokens"] == 700


def test_codex_without_a_model_is_priced_at_its_default(client, topic, cx, mx):
    _openai()
    s = client.post("/api/sessions", json={"path": topic, "message": "hi"}).json()
    done = wait_idle(client, s["id"])
    assert done["state"] == "idle", done
    assert "-m" not in _calls(cx)[0]["argv"]                            # Codex's own default runs...
    assert done["real_model"] == "gpt-6.2-sol"                          # ...named by its record, and priced
    assert done["cost_usd"] == pytest.approx(400 * 4e-6 + 800 * 4e-6 + 30 * 2e-5)


@pytest.mark.parametrize("word,said", [("FAIL", "429 Too Many Requests"), ("GIVEUP", "Reconnecting... 2/5"),
                                       ("STDERR", "401 Unauthorized")])
def test_codex_errors_say_what_codex_said(client, topic, cx, word, said):
    _openai()
    s = client.post("/api/sessions", json={"path": topic, "message": f"{word} now"}).json()
    done = wait_idle(client, s["id"])
    assert done["state"] == "error" and said in (done["error"] or ""), done
    assert "exited with code" not in done["error"] and "WARNING" not in done["error"]


def test_codex_retry_notices_do_not_fail_the_turn(client, topic, cx):
    _openai()
    s = client.post("/api/sessions", json={"path": topic, "message": "NOTICE"}).json()
    done = wait_idle(client, s["id"])
    assert done["state"] == "idle" and not done["error"], done


def test_a_lost_codex_thread_starts_again_with_the_history(client, topic, cx, mx):
    _openai()
    s = client.post("/api/sessions", json={"path": topic, "message": "the code word is FIG"}).json()
    wait_idle(client, s["id"])
    shutil.rmtree(mx["state"] / "engines" / "codex" / "codex-home" / "sessions")   # Codex lost its record
    client.post(f"/api/sessions/{s['id']}/messages", json={"text": "still there?"})
    done = _turns(client, s["id"], 2)
    assert done["state"] == "idle", _notes(client, s["id"])
    calls = _calls(cx)
    assert "resume" in calls[1]["argv"] and "resume" not in calls[2]["argv"]   # refused, then a new thread
    assert "FIG" in calls[2]["prompt"] and "still there?" in calls[2]["prompt"]
    assert any("no longer available" in n for n in _notes(client, s["id"]))
    client.post(f"/api/sessions/{s['id']}/messages", json={"text": "and now"})
    _turns(client, s["id"], 3)
    assert "resume" in _calls(cx)[3]["argv"]                            # the new thread goes on


def test_a_lost_opencode_session_starts_again_with_the_history(client, topic, oc, mx):
    import sqlite3
    _on()
    s = client.post("/api/sessions", json={"path": topic, "message": "the code word is FIG"}).json()
    wait_idle(client, s["id"])
    db = mx["state"] / "engines" / "opencode" / "home" / "data" / "opencode" / "opencode.db"
    with sqlite3.connect(db) as c:
        c.execute("DELETE FROM session_v2")                     # `opencode run -s` would start an empty one
    client.post(f"/api/sessions/{s['id']}/messages", json={"text": "still there?"})
    done = _turns(client, s["id"], 2)
    assert done["state"] == "idle", _notes(client, s["id"])
    second = _calls(oc)[1]
    assert "-s" not in second["argv"] and "FIG" in second["prompt"]


def test_opencode_errors_say_what_opencode_said(client, topic, oc):
    _on()
    s = client.post("/api/sessions", json={"path": topic, "message": "STDERR"}).json()
    done = wait_idle(client, s["id"])
    assert done["state"] == "error" and "Unexpected error" in done["error"] and "INFO" not in done["error"]


def _steer(client, topic, d: Path, n: int = 1) -> str:
    s = client.post("/api/sessions", json={"path": topic, "message": "SLOW work"}).json()
    wait_for(lambda: len(_calls(d)) == n)
    client.post(f"/api/sessions/{s['id']}/messages", json={"text": "change of plan"})
    assert client.post(f"/api/sessions/{s['id']}/steer").json()["steered"]
    wait_for(lambda: len(_calls(d)) == n + 1, timeout=30)
    wait_idle(client, s["id"], timeout=30)
    return s["id"]


def test_steer_interrupts_codex_itself_and_resumes_its_thread(client, topic, cx):
    _openai()
    _steer(client, topic, cx)
    calls, sig = _calls(cx), _signals(cx)
    assert sig and sig[0]["signal"] == "INT"                            # Codex ended its turn: not killed
    assert calls[1]["argv"][calls[1]["argv"].index("resume") + 1] == sig[0]["thread"]
    assert "change of plan" in calls[1]["prompt"]


@needs_bwrap
def test_steer_reaches_codex_inside_the_sandbox(client, topic, cx, mx):
    _openai()
    config.update_config(permission_mode="sandbox")
    _steer(client, topic, cx)
    sig = _signals(cx)
    assert sig and sig[0]["signal"] == "INT" and _calls(cx)[0]["box"]["state_hidden"]   # bubblewrap kept alive


def test_stop_lets_codex_end_its_turn(client, topic, cx):
    _openai()
    s = client.post("/api/sessions", json={"path": topic, "message": "SLOW work"}).json()
    wait_for(lambda: len(_calls(cx)) == 1)
    client.post(f"/api/sessions/{s['id']}/stop")
    wait_idle(client, s["id"], timeout=30)
    assert [x["signal"] for x in _signals(cx)] == ["INT"]


def _helper(eng: str, mx: dict, cwd: Path, *messages: str, thread: str = "t-1", fresh: bool = True, model: str = "",
            budget: float | None = None, ephemeral: bool = False, policy: "contract.Policy | None" = None,
            only_kinds: list | None = None, instructions: str = "", system: str = "",
            stream: bool = True) -> tuple[int, list[dict], str]:
    """A helper run by hand, as the runner would: the start command, then one message per turn, then end of input.
    -> (exit code, its events - every one checked by contract.check -, its stderr)."""
    import os
    import subprocess
    import sys
    spec = contract.TurnSpec(session="s", cwd=str(cwd), thread=thread, fresh=fresh, model=model, budget_usd=budget,
                             ephemeral=ephemeral, stream=stream, mcp_strict=True, policy=policy or contract.Policy(),
                             only_kinds=only_kinds, instructions=instructions, system=system)
    p = subprocess.run([sys.executable, "-m", f"maxxing.engines.{eng}"],
                       input=contract.cmd_start(spec) + "".join(contract.cmd_message(m) for m in messages),
                       cwd=cwd, capture_output=True, text=True, timeout=60,
                       env={**os.environ, "MAXXING_STATE": str(mx["state"])})
    evs = [json.loads(x) for x in p.stdout.splitlines() if x.startswith("{")]
    for e in evs:
        assert contract.check(e) == "", e
    return p.returncode, evs, p.stderr


def _results(evs: list[dict]) -> list[dict]:
    return [e for e in evs if e["type"] == "result"]


@pytest.mark.parametrize("eng,model,budget", [("codex", "gpt-6-luna", 0.001),
                                              ("opencode", "openrouter/openrouter/free", 0.1)])
def test_an_agents_budget_stops_the_turn(oc, cx, mx, eng, model, budget):
    import time as _t
    _key()
    t0 = _t.time()
    rc, evs, _ = _helper(eng, mx, mx["ws"], "SLOW", model=model, budget=budget)
    res = _results(evs)[-1]
    assert res["stop_reason"] == "budget" and not res["ok"] and rc == 1 and _t.time() - t0 < 20, res
    assert res["cost_usd"] >= budget                                    # this turn's cost, past what was left


def test_codex_result_counts_tokens_once_and_gives_this_turns_cost(cx, mx):
    rc, evs, _ = _helper("codex", mx, mx["ws"], "hi", model="gpt-6-luna")
    assert rc == 0
    assert [i for i, e in enumerate(evs) if e["type"] == "init"] == [0]     # init first, once
    res = evs[-1]
    assert res["type"] == "result" and res["ok"] and res["stop_reason"] == "done" and res["cost_kind"] == "estimated"
    assert res["usage"] == {"input": 400, "output": 30, "cache_read": 800, "cache_write": 0}   # reasoning is in output
    assert res["cost_usd"] == pytest.approx(LUNA) and res["model"] == "gpt-6-luna" and res["context_window"] == 258_400
    use = [e for e in evs if e["type"] == "usage"]
    assert len(use) == 1 and use[0]["input"] + use[0]["cache_read"] == 1200   # its context: the last model call
    assert evs.index(use[0]) < next(i for i, e in enumerate(evs) if e["type"] == "assistant")   # said before its content
    rc, evs, _ = _helper("codex", mx, mx["ws"], "again", model="gpt-6-luna", fresh=False)
    assert _results(evs)[-1]["cost_usd"] == pytest.approx(LUNA)             # its own turn: no running total any more
    assert "thread_cost_total" not in _results(evs)[-1]
    rc, evs, _ = _helper("codex", mx, mx["ws"], "hi", "again", model="gpt-6-luna", thread="t-2")   # two turns, one process
    assert [e["type"] for e in evs].count("init") == 2 and len(_results(evs)) == 2
    assert "--ephemeral" not in _calls(cx)[-1]["argv"] and "resume" in _calls(cx)[-1]["argv"]
    rc, evs, _ = _helper("codex", mx, mx["ws"], "hi", model="gpt-6-luna", ephemeral=True, stream=False, thread="")
    assert "--ephemeral" in _calls(cx)[-1]["argv"] and _results(evs)[-1]["ok"]
    rc, evs, err = _helper("codex", mx, mx["ws"], "hi", fresh=False, thread="never-seen")
    assert rc == 1 and evs == [] and "harness: thread lost" in err           # no init: the runner starts again
    rc, evs, err = _helper("codex", mx, mx["ws"], "hi", thread="t-1")        # created by an earlier turn
    assert rc == 1 and evs == [] and "harness: thread exists" in err


def test_opencode_helper_reports_the_steps_and_this_turns_cost(oc, mx):
    _key()
    rc, evs, _ = _helper("opencode", mx, mx["ws"], "TOOL", "plain", model="openrouter/openrouter/free")
    assert rc == 0
    kinds = [e["type"] for e in evs]
    assert kinds.index("usage") < kinds.index("tool_use") < kinds.index("tool_result")   # a call's usage comes first
    first, second = _results(evs)
    assert first["cost_usd"] == pytest.approx(0.003) and second["cost_usd"] == pytest.approx(0.002)
    assert first["cost_kind"] == second["cost_kind"] == "reported" and first["usage"]["input"] == 2000 + 2100
    assert _calls(oc)[1]["argv"][_calls(oc)[1]["argv"].index("-s") + 1].startswith("ses_")   # the same OpenCode thread
    rc, evs, err = _helper("opencode", mx, mx["ws"], "hi", fresh=False, thread="never-seen")
    assert rc == 1 and evs == [] and "harness: thread lost" in err
    rc, evs, err = _helper("opencode", mx, mx["ws"], "hi", thread="t-1")
    assert rc == 1 and evs == [] and "harness: thread exists" in err


def test_a_helper_wants_its_start_command_first(oc, mx):
    import os
    import subprocess
    import sys
    p = subprocess.run([sys.executable, "-m", "maxxing.engines.opencode"], input=contract.cmd_message("hi"),
                       capture_output=True, text=True, timeout=30, env={**os.environ, "MAXXING_STATE": str(mx["state"])})
    assert p.returncode == 2 and "start command" in p.stderr and p.stdout == ""
    p = subprocess.run([sys.executable, "-m", "maxxing.engines.codex", "--version"], capture_output=True, text=True,
                       timeout=30, env={**os.environ, "MAXXING_STATE": str(mx["state"])})
    assert p.returncode == 0 and "codex" in p.stdout


def test_an_ephemeral_turn_is_given_what_it_asks_for_and_nothing_else(oc, cx, mx):
    _key()
    _openai()
    rc, evs, _ = _helper("opencode", mx, mx["ws"], "hi", ephemeral=True, thread="", only_kinds=["read"],
                         instructions="Answer in one word.", model="openrouter/openrouter/free")
    c = _calls(oc)[-1]
    assert _results(evs)[-1]["ok"] and not c["config"].get("mcp")
    deny = {(r["action"], r["resource"]) for r in c["config"]["permissions"] if r["effect"] == "deny"}
    assert ("shell", "*") in deny and ("edit", "*") in deny and ("websearch", "*") in deny and ("read", "*") not in deny
    assert len(c["config"]["instructions"]) == 1 and not list((oc.parent / "state" / "engines" / "opencode" /
                                                               "prompts").glob("oneshot-*"))   # left nothing behind
    from maxxing.engines import helper, opencode
    spec = contract.TurnSpec(session="s", cwd=str(mx["ws"]), ephemeral=True, instructions="Answer in one word.",
                             system="Be brief.", only_kinds=[])
    run = helper.Run(eng=opencode, spec=spec, cwd=spec.cwd, tid="oneshot-1", model="openrouter/x/y")
    cfg = opencode.config_for(run)
    assert [Path(f).read_text() for f in cfg["instructions"]] == ["Answer in one word.\n\nBe brief."]   # no memory, no skills
    rc, evs, _ = _helper("codex", mx, mx["ws"], "hi", ephemeral=True, thread="", only_kinds=[],
                         instructions="Answer in one word.", model="gpt-6-luna")
    prof = _calls(cx)[-1]["profile"]
    assert prof["developer_instructions"] == "Answer in one word." and "web_search" not in prof


def test_codex_sign_in_by_code(cx, mx, monkeypatch):
    from maxxing.engines import codex
    assert not codex.signed_in()
    for mode, timeout in (("refuse", 30), ("wait", 0.5)):
        monkeypatch.setenv("FAKE_CODEX_LOGIN", mode)
        p = codex.login_device(timeout=timeout)
        out = p.stdout.read()
        p.wait(10)
        assert "ABCD-12345" in out
        err = codex.login_error(out, p.returncode, p.mx_timed_out)
        assert ("Device code authorization" in err) if mode == "refuse" else ("expires after 15 minutes" in err)
    monkeypatch.setenv("FAKE_CODEX_LOGIN", "ok")
    p = codex.login_device()
    out = p.stdout.read()
    assert p.wait(10) == 0 and codex.login_error(out, 0) == "" and codex.signed_in()
    (codex.codex_home() / "auth.json").write_text("{}")                   # a file without a sign-in in it
    assert not codex.signed_in()
    p = codex.login_device()
    p.stdout.read()
    p.wait(10)
    codex.mark_signed_out("401 Unauthorized: refresh token expired")      # a turn refused for the sign-in
    assert not codex.signed_in()


def _fake_bin(d: Path, body: str) -> tuple[str, Path]:
    """A shell script that logs its arguments then runs `body`: (its path, its log)."""
    log, b = d / "calls.log", d / "fakebin"
    b.write_text(f'#!/bin/sh\necho "$*" >> {log}\n' + body)
    b.chmod(0o755)
    return str(b), log


def _spawns(log: Path, word: str) -> int:
    return sum(word in ln for ln in log.read_text().splitlines()) if log.exists() else 0


@pytest.mark.parametrize("cache", ["[]", '{"pin": "P", "at": 1e18, "models": [1]}', '{"pin": "P", "at": [1]}'])
def test_a_damaged_codex_models_cache_asks_codex_again(mx, monkeypatch, tmp_path, cache):
    from maxxing.engines import codex
    b, _ = _fake_bin(tmp_path, """echo '{"models": [{"slug": "gpt-x", "visibility": "list"}]}'\n""")
    monkeypatch.setenv("MAXXING_CODEX_BIN", b)
    monkeypatch.setattr(codex, "_models", {"at": 0.0, "list": []})
    codex.home().mkdir(parents=True, exist_ok=True)
    (codex.home() / "models.json").write_text(cache.replace('"P"', json.dumps(codex.PIN)))
    assert codex.models() == ["gpt-x"] and codex.default_model() == "gpt-x"
    assert codex.context_window("gpt-x") == codex.WINDOW


@pytest.mark.parametrize("auth,err", [('{"tokens": {"refresh_token": "r"}}', "[]"),
                                      ('{"tokens": {"refresh_token": "r"}}', '{"auth_mtime": [1]}'), ("[]", None)])
def test_a_damaged_codex_sign_in_file_never_breaks_the_engines_page(mx, monkeypatch, tmp_path, auth, err):
    from maxxing.engines import codex
    b, _ = _fake_bin(tmp_path, "exit 0\n")
    monkeypatch.setenv("MAXXING_CODEX_BIN", b)
    monkeypatch.setattr(codex, "_status", {"key": None, "ok": False})
    codex.codex_home().mkdir(parents=True, exist_ok=True)
    (codex.codex_home() / "auth.json").write_text(auth)
    if err is not None:
        (codex.home() / "auth-error.json").write_text(err)
    assert codex.signed_in() is (err is not None)          # a readable sign-in is kept, a damaged one is not
    assert isinstance(codex.info({}), dict)                 # GET /api/engines


@pytest.mark.parametrize("out", ["not-json", '{"models": []}', "[]"])
def test_a_codex_model_list_that_gave_nothing_is_not_asked_again_at_every_call(mx, monkeypatch, tmp_path, out):
    from maxxing.engines import codex
    b, log = _fake_bin(tmp_path, f"echo '{out}'\n")
    monkeypatch.setenv("MAXXING_CODEX_BIN", b)
    monkeypatch.setattr(codex, "_models", {"at": 0.0, "list": []})
    (codex.home() / "models.json").unlink(missing_ok=True)
    for _ in range(5):
        assert codex.models() == [] and codex.default_model() == "" and codex.context_window("x") == codex.WINDOW
    assert _spawns(log, "debug models") == 1
    monkeypatch.setattr(codex, "MODELS_RETRY_S", 0)                 # the delay is over: asked again
    codex.models()
    assert _spawns(log, "debug models") == 2


def test_the_engines_page_asks_each_engine_for_its_version_once_until_it_changes(mx, monkeypatch, tmp_path):
    from maxxing.engines import codex, opencode
    (tmp_path / "c").mkdir(), (tmp_path / "o").mkdir()
    cb, clog = _fake_bin(tmp_path / "c", 'echo "codex-cli 0.172.0"\n')
    ob, olog = _fake_bin(tmp_path / "o", 'echo "opencode v2.4.2"\n')
    monkeypatch.setenv("MAXXING_CODEX_BIN", cb)
    monkeypatch.setenv("MAXXING_OPENCODE_BIN", ob)
    for _ in range(5):
        assert codex.info({})["installed"] == "0.172.0" and opencode.info({}, set())["installed"] == "2.4.2"
    assert (_spawns(clog, "--version"), _spawns(olog, "--version")) == (1, 1)
    Path(cb).write_text(Path(cb).read_text().replace("0.172.0", "0.173.10"))      # updated: asked again
    assert codex.info({})["installed"] == "0.173.10" and _spawns(clog, "--version") == 2


def test_an_odd_opencode_event_keeps_the_turn_and_says_what_opencode_said():
    from maxxing.engines import opencode
    t = object.__new__(opencode.Turn)
    t.thread, t.step, t.errors, t.model, t.cost, t.budget, t.over_budget = "s", [], [], "m", 0.0, None, False
    t.usage = {"input": 0, "output": 0, "cache_read": 0, "cache_write": 0}
    t.flush = lambda *a, **k: None
    t.on({"type": "error", "error": "rate limited"})                       # a string, not an object
    assert t.errors == ["rate limited"] and "rate limited" in t.step[-1]["text"]
    t.on({"type": "error", "error": {"name": "APIError", "data": "overloaded"}})
    assert t.errors[-1] == "APIError: APIError"
    for part in ("oops", ["x"], {"text": 3}, {"tokens": "x"}, {"tokens": {"output": "x", "cache": 1}, "cost": "n/a"}):
        t.on({"type": "text", "part": part})
        t.on({"type": "step_finish", "part": part})
    t.on({"type": "step_finish", "part": {"tokens": {"input": 5, "output": 2, "reasoning": 1}, "cost": 0.25}})
    assert t.usage["input"] == 5 and t.usage["output"] == 3 and t.cost == 0.25
    t.servers = set()
    for part in ({"tool": "bash", "state": "error"}, {"tool": "bash", "state": {"input": ["ls"]}},
                 {"tool": "github_x", "state": {"input": [["a", "b", "c"]]}}, {"tool": "todowrite", "state": [1]}):
        t.on({"type": "tool_use", "part": part})        # a damaged tool part: shown as an empty call
    assert [e["type"] for e in t.step[-8:]] == ["tool_use", "tool_result"] * 4


@needs_bwrap
def test_codex_forbidden_tools_become_walls_inside_the_sandbox_or_are_refused(client, topic, cx, mx):
    from maxxing import agents
    _openai()
    assert client.put("/api/settings", json={"agents_page": True}).status_code == 200
    assert client.post("/api/agents", json={"topic_path": topic, "name": "writer", "description": "Writes.",
                                            "sandbox": False, "permission_mode": "bypass",
                                            "disallowed_tools": ["WebFetch"]}).status_code == 200
    run = agents.fire(topic + "/agents/writer", trigger="manual", prompt="hi", source="command line")
    wait_idle(client, run["session"]["id"])
    assert any("outside the Sandbox" in n for n in _notes(client, run["session"]["id"]))   # no sandbox: refused
    assert _calls(cx) == []
    client.patch("/api/agents/acme/blog/writer", json={"sandbox": True})
    run = agents.fire(topic + "/agents/writer", trigger="manual", prompt="hi", source="command line")
    wait_idle(client, run["session"]["id"])
    assert any("forbidding WebFetch" in n for n in _notes(client, run["session"]["id"]))   # WebSearch still allowed
    assert _calls(cx) == []
    client.patch("/api/agents/acme/blog/writer", json={"disallowed_tools": ["WebFetch", "WebSearch", "Write", "Edit"]})
    run = agents.fire(topic + "/agents/writer", trigger="manual", prompt="hi", source="command line")
    done = wait_idle(client, run["session"]["id"])
    assert done["state"] == "idle", _notes(client, run["session"]["id"])
    c = _calls(cx)[-1]
    assert "web_search" not in c["profile"] and c["box"]["proxy"]               # the wall is the network, not a switch


def test_settings_mcp_servers_reach_codex_with_claudes_sign_in_or_are_marked(client, topic, cx, mx):
    import subprocess
    import time as _t
    from maxxing import mcp
    from maxxing.engines import mcp_bridge
    vault.put("MY_OPENAI", "sk")
    config.update_config(providers={"openai": {"key": "MY_OPENAI"}}, engine="codex",
                         protect_secrets=False)                 # no walls at all: Codex starts its servers itself
    cfgf = mcp._cfg_path()
    assert str(cfgf).startswith(str(mx["tmp"])) and str(config.claude_dir()).startswith(str(mx["tmp"]))
    cfgf.parent.mkdir(parents=True, exist_ok=True)
    cfgf.write_text(json.dumps({"mcpServers": {
        "ads": {"type": "http", "url": "https://ads.example.com/mcp"},
        "old": {"type": "http", "url": "https://old.example.com/mcp"},
        "tool": {"command": "acme-mcp", "args": ["--fast"], "env": {"API_KEY": "one"}},
        "other": {"command": "other-mcp", "env": {"API_KEY": "two"}}}}))
    soon = (_t.time() + 3600) * 1000
    (config.claude_dir() / ".credentials.json").write_text(json.dumps({"mcpOAuth": {
        "ads|1": {"serverName": "ads", "serverUrl": "https://ads.example.com/mcp", "accessToken": "tok-ads",
                  "expiresAt": soon},
        "old|2": {"serverName": "old", "serverUrl": "https://old.example.com/mcp", "accessToken": "x",
                  "expiresAt": 1000}}}))
    # without walls (a turn whose policy forbids no file: a quick call), Codex starts its local servers itself
    import tomllib
    from maxxing.engines import codex, contract as C, helper
    run = helper.Run(eng=codex, spec=C.TurnSpec(session="s", cwd=str(mx["ws"] / topic), thread="t"),
                     cwd=str(mx["ws"] / topic), tid="t", model="")
    text, mcp_env = codex.profile(run, "")
    srv = tomllib.loads(text)["mcp_servers"]
    assert run.box.walls is None
    assert srv["ads"]["url"] == "https://ads.example.com/mcp" and "old" not in srv
    assert "tok-ads" not in text and "Bearer tok-ads" in mcp_env.values()               # env only
    assert '"one"' not in text                                                          # values: by name only
    one, two = srv["tool"], srv["other"]
    assert one["env_vars"] != two["env_vars"]                                         # both API_KEY, never mixed
    assert {mcp_env[one["env_vars"][0]], mcp_env[two["env_vars"][0]]} == {"one", "two"}
    env = {one["env_vars"][0]: mcp_env[one["env_vars"][0]], "PATH": "/usr/bin:/bin"}
    shown = subprocess.run([one["command"], *one["args"][:2], "env"], env=env, capture_output=True, text=True).stdout
    assert "API_KEY=one" in shown                                                       # renamed back at its start
    assert one["args"][2:] == ["acme-mcp", "--fast"]
    if not (shutil.which("bwrap") and shutil.which("socat")):
        return                               # a real turn of Codex always has walls (a topic's settings stay unwritten)
    s = client.post("/api/sessions", json={"path": topic, "message": "hi"}).json()
    assert wait_idle(client, s["id"])["state"] == "idle"
    c = _calls(cx)[-1]
    assert "MCP server(s) old need to be connected again" in c["profile"]["developer_instructions"]
    assert "codex" in mcp_bridge.marks()["old"]
    assert client.get("/api/mcp").json()["servers"][1]["engine_auth"] == ["Codex"]
    if shutil.which("bwrap") and shutil.which("socat"):
        config.update_config(permission_mode="sandbox")             # walls: its local servers run outside
        s = client.post("/api/sessions", json={"path": topic, "message": "hi"}).json()
        assert wait_idle(client, s["id"])["state"] == "idle"
        c = _calls(cx)[-1]
        srv = c["profile"]["mcp_servers"]
        for name in ("tool", "other"):
            assert srv[name]["args"][-2:] == ["--mx-mcp", name] and "env_vars" not in srv[name]
        assert srv["ads"]["url"] == "https://ads.example.com/mcp"             # a remote one: Codex reaches it
        assert "one" not in c["mcp_env"].values() and "two" not in c["mcp_env"].values()   # never in its env


@needs_bwrap
def test_codex_hides_the_secrets_in_sandbox_mode_only_and_says_so_once(client, topic, cx, mx):
    """Codex has no rules to refuse a file with: "Protect the secrets" is applied by the walls of Sandbox mode (a `cat`
    gets nothing; its `maxxing` runs outside, the topic's short list only) and by nothing else - a plain session runs
    with the engine as it is, and the first turn says so (once)."""
    _openai()
    cat = f"SHELL: cat {mx['state']}/secrets.json; echo; maxxing keys list"
    s = client.post("/api/sessions", json={"path": topic, "message": cat}).json()      # protect_secrets on (default)
    done = wait_idle(client, s["id"])
    assert done["state"] == "idle", _notes(client, s["id"])
    assert "sk-openai-test" in "".join(_texts(client, s["id"]))                    # not applied outside the Sandbox
    note = "Codex does not apply the deny rules or Protect the secrets outside Sandbox mode."
    assert _notes(client, s["id"]).count(note) == 1
    client.post(f"/api/sessions/{s['id']}/messages", json={"text": "again"})
    _turns(client, s["id"], 2)
    assert _notes(client, s["id"]).count(note) == 1                                # said once, not at every message
    assert not [a for a in _calls(cx)[-1]["argv"] if str(a).startswith("features.")]   # its own switches: untouched
    config.update_config(permission_mode="sandbox")                                # Sandbox mode: the walls apply
    s = client.post("/api/sessions", json={"path": topic, "message": cat}).json()
    done = wait_idle(client, s["id"])
    assert done["state"] == "idle", _notes(client, s["id"])
    said = "".join(_texts(client, s["id"]))
    assert "sk-openai-test" not in said and "MY_OPENAI" not in said, said          # hidden from it
    assert "`maxxing keys list` is not allowed in a sandboxed topic" in said        # its CLI: TOPIC_CLI only
    assert note not in _notes(client, s["id"])


def test_codex_cost_is_estimated_at_list_prices():
    from maxxing.engines import codex
    table = {"openai/gpt-6-luna": {"prompt": 2e-6, "completion": 1e-5, "cache_read": 2e-7}}
    u = codex.token_usage({"input_tokens": 1200, "cached_input_tokens": 800, "output_tokens": 40})
    assert u == {"input": 400, "output": 40, "cache_read": 800, "cache_write": 0}
    assert codex.cost_of("gpt-6-luna", u, table) == round(400 * 2e-6 + 800 * 2e-7 + 40 * 1e-5, 6)
    assert codex.cost_of("openai/gpt-6-luna", u, table) > 0                  # its OpenRouter id
    assert codex.cost_of("unknown", u, table) == 0.0 and codex.cost_of("", u, table) == 0.0


# ---- what an engine says it can do holds: budgets, end of turn, the start command, interrupts ---------------------
def test_a_budget_is_refused_when_the_engine_cannot_price_the_turn(cx, mx):
    from maxxing.engines import codex
    codex._prices_mem.update(at=0, models=None)          # the catalogue another test's folder left in memory
    assert engines.unsupported("codex", agent=True, budget=True, model="gpt-6-luna") == ""      # a list price
    why = engines.unsupported("codex", agent=True, budget=True, model="gpt-9-unpriced")
    assert "a budget" in why and "cannot put a price" in why
    assert engines.unsupported("codex", agent=True, budget=True, model="openrouter/openai/gpt-6-luna") == ""
    assert engines.unsupported("opencode", agent=True, budget=True, model="openrouter/x/y") == ""   # it reports dollars
    assert engines.unsupported("claude-code", agent=True, budget=True, model="sonnet") == ""
    assert engines.unsupported("codex", agent=True, budget=False, model="gpt-9-unpriced") == ""    # no budget: fine
    (codex.codex_home()).mkdir(parents=True, exist_ok=True)                                      # a ChatGPT plan
    (codex.codex_home() / "auth.json").write_text(json.dumps({"auth_mode": "chatgpt", "tokens": {"refresh_token": "r"}}))
    assert "cannot put a price" in engines.unsupported("codex", agent=True, budget=True, model="gpt-6-luna")
    assert engines.unsupported("codex", agent=True, budget=True, model="openrouter/openai/gpt-6-luna") == ""
    # a turn the engine could not price says "cost unknown", never 0 dollars
    rc, evs, _ = _helper("codex", mx, mx["ws"], "hi", model="gpt-9-unpriced")
    res = _results(evs)[-1]
    assert res["ok"] and res["cost_kind"] == "none" and "cost_usd" not in res


@pytest.mark.parametrize("eng,model", [("opencode", "openrouter/openrouter/free"), ("codex", "gpt-6-luna")])
def test_an_exit_without_the_end_of_the_turn_is_a_failed_turn(oc, cx, mx, eng, model):
    _key()
    rc, evs, _ = _helper(eng, mx, mx["ws"], "NOEND please", model=model)
    res = _results(evs)[-1]
    assert not res["ok"] and res["stop_reason"] == "error" and rc == 1
    assert "ended without a result" in res["errors"][0]
    rc, evs, _ = _helper(eng, mx, mx["ws"], "fine", model=model, thread="t-2")   # the same engine, a whole turn
    assert _results(evs)[-1]["ok"] and rc == 0


@pytest.mark.parametrize("eng", ["opencode", "codex"])
def test_a_start_command_with_a_field_this_version_does_not_know_is_refused(oc, cx, mx, eng):
    import subprocess
    import sys
    for bad in ({"policy": {"walled": True, "deny_everything": ["x"]}}, {"future_restriction": True}):
        start = json.loads(contract.cmd_start(contract.TurnSpec(session="s", cwd=str(mx["ws"]), thread="t")))
        start["spec"].update(bad)
        p = subprocess.run([sys.executable, "-m", f"maxxing.engines.{eng}"], input=json.dumps(start) + "\n",
                           cwd=mx["ws"], capture_output=True, text=True, timeout=60,
                           env={**os.environ, "MAXXING_STATE": str(mx["state"])})
        field = "deny_everything" if "policy" in bad else "future_restriction"
        assert p.returncode == 1 and field in p.stderr and "not run" in p.stderr, (p.returncode, p.stderr)
        res = [json.loads(x) for x in p.stdout.splitlines() if x.startswith("{")][-1]
        assert res["type"] == "result" and not res["ok"] and field in res["errors"][0]
    with pytest.raises(contract.SpecError):
        contract.Policy.from_json({"walled": True, "nope": 1})
    assert contract.Policy.from_json({"walled": True}).walled


def test_an_answer_command_is_said_not_ignored_and_an_event_is_stamped_and_checked(oc, mx):
    import subprocess
    import sys
    start = contract.cmd_start(contract.TurnSpec(session="s", cwd=str(mx["ws"]), thread="t-9",
                                                 model="openrouter/openrouter/free", mcp_strict=True))
    p = subprocess.run([sys.executable, "-m", "maxxing.engines.opencode"],
                       input=start + contract.cmd_answer("a1", True) + contract.cmd_message("hi"),
                       cwd=mx["ws"], capture_output=True, text=True, timeout=60,
                       env={**os.environ, "MAXXING_STATE": str(mx["state"])})
    evs = [json.loads(x) for x in p.stdout.splitlines() if x.startswith("{")]
    assert any(e["type"] == "note" and e["level"] == "error" and "asks nothing" in e["text"] for e in evs)
    from maxxing.engines import helper
    import io
    import contextlib
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        helper.emit({"type": "note", "text": "no version"})            # stamped
        helper.emit({"v": 2, "type": "note"})                          # no text: not an event
        helper.emit({"v": 2, "type": "weird"})
    assert json.loads(out.getvalue()) == {"v": 2, "type": "note", "text": "no version"}
    assert err.getvalue().count("event dropped") == 2 and "unknown type" in err.getvalue()


def test_an_interrupt_that_arrives_before_its_turn_exists_still_stops_it(oc, mx):
    """A message and a Stop in the same breath: the turn is made already interrupted, the CLI never runs."""
    import subprocess
    import sys
    before = len(_calls(oc))
    start = contract.cmd_start(contract.TurnSpec(session="s", cwd=str(mx["ws"]), thread="t-7",
                                                 model="openrouter/openrouter/free", mcp_strict=True))
    p = subprocess.run([sys.executable, "-m", "maxxing.engines.opencode"],
                       input=start + contract.cmd_message("hello") + contract.cmd_interrupt(),
                       cwd=mx["ws"], capture_output=True, text=True, timeout=60,
                       env={**os.environ, "MAXXING_STATE": str(mx["state"])})
    res = [json.loads(x) for x in p.stdout.splitlines() if x.startswith("{")][-1]
    assert res["type"] == "result" and res["stop_reason"] == "interrupted" and not res["ok"], p.stdout
    assert len(_calls(oc)) == before and p.returncode == 0


def test_an_engine_download_installs_node_when_the_server_has_none(mx, monkeypatch, tmp_path):
    # a fresh server: the installer's engine step runs before the tools (Node.js) are there
    import shutil
    import types
    from maxxing import deps
    from maxxing.engines import helper
    fake = tmp_path / "nodejs" / "bin"
    asked = []

    def update(names, log=print, explicit=None):                   # deps.update(["node"]): our pinned Node.js
        asked.append(names)
        fake.mkdir(parents=True)
        for name in ("node", "npm"):
            (fake / name).write_text("#!/bin/sh\nexit 0\n")
            (fake / name).chmod(0o755)
        return []
    real = shutil.which
    monkeypatch.setattr(shutil, "which", lambda cmd, **kw: real(cmd, **kw) if kw.get("path") else None)
    monkeypatch.setattr(deps, "node_bin", lambda: (fake / "node") if (fake / "node").exists() else None)
    monkeypatch.setattr(deps, "update", update)
    assert helper.node(install=False) is None and not asked
    eng = types.SimpleNamespace(LABEL="Acme", home=lambda: tmp_path / "home", binary=lambda: "/bin/true")
    assert helper.npm_install(eng, "acme@1.0.0", "1.0.0") == (True, "1.0.0")
    assert asked == [["node"]] and helper.node() == str(fake / "node")


def test_an_npm_install_that_hangs_or_cannot_run_is_a_message(mx, monkeypatch, tmp_path):
    """npm stuck on the network (15 min) or impossible to run: (False, why), never an exception (a 500, a trace)."""
    import subprocess
    import types
    from maxxing.engines import helper
    bin_ = tmp_path / "bin"
    bin_.mkdir()
    for name in ("node", "npm"):
        (bin_ / name).write_text("#!/bin/sh\nexit 0\n")
        (bin_ / name).chmod(0o755)
    monkeypatch.setattr(helper, "node", lambda install=True: str(bin_ / "node"))
    eng = types.SimpleNamespace(LABEL="Acme", home=lambda: tmp_path / "home", binary=lambda: None)
    for err in (subprocess.TimeoutExpired(["npm"], 900), PermissionError(13, "Permission denied")):
        def run(*a, err=err, **k):
            raise err
        monkeypatch.setattr(subprocess, "run", run)
        ok, why = helper.npm_install(eng, "acme@1.0.0", "1.0.0")
        assert ok is False and why


def test_an_engine_that_failed_before_starting_still_gets_the_catch_up(mx):
    """The switch to another engine records its thread; that engine fails before its first answer: the next turn on it
    is still given what was said before (it got nothing the first time)."""
    from maxxing.sessions import runner, store
    meta = store.new_meta("", "switch")
    meta.update(csid_engine="claude-code", fresh=False, thread_log_at=0)
    store.create(meta)
    store.append_log(meta["id"], {"type": "mx_user", "text": "the code word is MANGO", "at": time.time()})
    r = runner.Runner(meta["id"])
    first = r._switch_thread(store.read(meta["id"]), "opencode", store.log_size(meta["id"]))
    assert "MANGO" in first
    again = r._switch_thread(store.read(meta["id"]), "opencode", store.log_size(meta["id"]))   # it never started
    assert "MANGO" in again
    with store.edit(meta["id"]) as m:                  # once it answered (saw_init), nothing is owed any more
        m.pop("catch_up_at", None)
    assert r._switch_thread(store.read(meta["id"]), "opencode", store.log_size(meta["id"])) == ""


def test_the_engines_cli_never_writes_back_an_old_state_of_the_other_engines(mx, monkeypatch):
    from maxxing import cli, cmd_engines  # noqa: F401
    config.update_config(engines={"opencode": {"model": "openrouter/acme/old"}})
    real = engines.settings_changes

    def meanwhile(cfg, eng, patch):                 # another process changes OpenCode after the CLI read the config
        config.update_config(engines={"opencode": {"model": "openrouter/acme/new"}})
        return real(cfg, eng, patch)
    monkeypatch.setattr(engines, "settings_changes", meanwhile)
    assert cli.main(["engines", "model", "codex", "gpt-5"]) == 0
    cfg = config.load_config()
    assert cfg["engines"]["opencode"]["model"] == "openrouter/acme/new" and cfg["engines"]["codex"]["model"] == "gpt-5"


def test_a_favorite_over_the_limit_is_refused_not_dropped(mx):
    from maxxing import cli, cmd_engines  # noqa: F401
    full = [f"gpt-5.{k}" for k in range(engines.FAVORITES_MAX)]
    config.update_config(engines={"codex": {"favorites": full}})
    assert cli.main(["engines", "favorite", "codex", "gpt-6"]) == 2
    assert engines.settings_of(config.load_config(), "codex")["favorites"] == full


def test_a_key_limited_to_some_topics_is_not_suggested(client):
    vault.put("OPENROUTER_API_KEY", "sk-or-1", topics=["projects/acme"])
    o = next(p for p in client.get("/api/providers").json()["providers"] if p["id"] == "openrouter")
    assert o["suggested"] == ""


def test_two_installs_of_one_engine_never_run_at_once(mx, monkeypatch):
    import threading
    started, go = threading.Event(), threading.Event()

    def slow():
        started.set()
        go.wait(5)
        return True, "1.0"
    monkeypatch.setattr(engines, "module", lambda eid: type("M", (), {"install": staticmethod(slow)}))
    first: list = []
    t = threading.Thread(target=lambda: first.append(engines.install("antigravity")))
    t.start()
    assert started.wait(5)
    ok, msg = engines.install("antigravity")
    go.set()
    t.join(5)
    assert not ok and "already being installed" in msg and first == [(True, "1.0")]
    assert engines.install("antigravity") == (True, "1.0")                     # free again
