"""Engines (maxxing/engines): ONE active engine for the whole of Harness - Claude Code by default, OpenCode through
its adapter. No per-session engine, no hidden fallback; the engine that takes a session over reads what it missed."""
from __future__ import annotations

import json
from pathlib import Path

import shutil

import pytest

from maxxing import config, engines, providers, vault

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


def _turns(client, sid: str, n: int) -> dict:
    return wait_for(lambda: (x := client.get(f"/api/sessions/{sid}").json())["turns"] == n
                    and x["state"] in ("idle", "error") and x)


def test_claude_code_by_default_and_no_engine_per_session(client, topic, oc, mx):
    assert engines.active(config.load_config()) == "claude-code"
    s = client.post("/api/sessions", json={"path": topic, "message": "hello", "engine": "opencode"}).json()
    assert s["engine"] == "claude-code"                        # the field is gone: one engine for all
    wait_idle(client, s["id"])
    assert _calls(oc) == [] and _claude(mx)


def test_an_opencode_session_runs_through_the_adapter_and_resumes_its_thread(client, topic, oc, mx):
    _on()
    s = client.post("/api/sessions", json={"path": topic, "message": "TOOL please"}).json()
    done = wait_idle(client, s["id"])
    assert done["state"] == "idle", done
    assert done["engine"] == "opencode"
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
    assert "[Harness:" not in first["prompt"]                   # a new session: nothing to catch up on
    client.post(f"/api/sessions/{s['id']}/messages", json={"text": "again"})
    done = _turns(client, s["id"], 2)
    second = _calls(oc)[1]
    ses = second["argv"][second["argv"].index("-s") + 1]
    assert ses.startswith("ses_")                                # the same OpenCode session
    assert done["cost_usd"] == pytest.approx(0.005)              # running total of the thread, like Claude Code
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
    deny = cfg["permissions"]                                    # Claude Code's deny rules: secrets, .maxxing.json
    assert {"action": "edit", "resource": f"{mx['ws']}/**/.maxxing.json", "effect": "deny"} in deny
    assert any(r["action"] == "read" and r["resource"].startswith("/") for r in deny)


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


def test_engines_api_and_cli(client, oc, capsys):
    r = client.get("/api/engines").json()
    assert r["active"] == "claude-code"
    assert [e["id"] for e in r["engines"]] == ["claude-code", "opencode", "codex"]
    o = next(e for e in r["engines"] if e["id"] == "opencode")
    assert o["installed"] == "2.4.2" and o["needs"] == ["key"] and not o["ready"]
    assert {p["id"] for p in o["providers"]} == {"openrouter", "anthropic", "openai"}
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
    assert cli.main(["engines", "use", "claude-code"]) == 2                    # not signed in
    config.set_secret("claude_oauth_token", "tok")
    assert cli.main(["engines", "use", "claude-code"]) == 0
    assert engines.active(config.load_config()) == "claude-code"
    assert cli.main(["engines", "provider", "openrouter", "NOPE"]) == 2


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


def test_path_rules_are_written_the_way_opencode_matches_them(tmp_path):
    from maxxing.engines import opencode
    root = str(tmp_path / "ws" / "acme" / "blog")
    assert opencode.resources("/srv/state/secrets.json", root) == ["/srv/state/secrets.json"]          # outside
    assert opencode.resources(f"{root}/notes/key.txt", root) == [f"{root}/notes/key.txt", "notes/key.txt"]
    ws = f"{tmp_path}/ws/**/.maxxing.json"                                                            # around it
    assert opencode.resources(ws, root) == [ws, "**/.maxxing.json", ".maxxing.json"]


def test_nothing_calls_claude_code_behind_the_active_engine():
    """Every call of a model goes through the active engine (engines.command / engines.quick). The only files that
    may start `claude` themselves are Claude Code's own: its sign-in test, its MCP settings, the doctor, the side
    question (Claude Code only, refused on another engine) and the voice mode (its own setting)."""
    root = Path(__file__).parent.parent / "maxxing"
    allowed = {"api/claude.py", "cmd_core.py", "engines/__init__.py", "mcp.py", "sessions/aside.py",
               "sessions/spawn.py", "voicecall.py"}
    users = {str(p.relative_to(root)) for p in root.rglob("*.py") if "claude_bin()" in p.read_text()}
    assert users <= allowed, users - allowed


@needs_bwrap
def test_an_agent_runs_on_opencode_with_its_rules_and_inside_its_sandbox(client, topic, oc, mx):
    from maxxing import agents
    _on()
    assert client.put("/api/settings", json={"agents_page": True}).status_code == 200
    r = client.post("/api/agents", json={"topic_path": topic, "name": "writer", "description": "Writes.",
                                         "sandbox": False, "permission_mode": "bypass",
                                         "disallowed_tools": ["WebFetch", "Bash(rm:*)"]})
    assert r.status_code == 200, r.text
    a = topic + "/agents/writer"
    run = agents.fire(a, trigger="manual", prompt="hello agent", source="command line")
    done = wait_idle(client, run["session"]["id"])
    assert done["state"] == "idle", done
    c = _calls(oc)[-1]
    assert "Fake OpenCode answer to:" in "".join(_texts(client, run["session"]["id"]))
    rules = c["config"]["permissions"]
    assert {"action": "webfetch", "resource": "*", "effect": "deny"} in rules
    assert {"action": "shell", "resource": "rm *", "effect": "deny"} in rules
    assert _claude(mx) == []                                         # never on Claude Code
    client.patch("/api/agents/acme/blog/writer", json={"sandbox": True})
    assert _calls(oc)[-1]["box"]["proxy"] is None                    # no sandbox, no walls: the server's network
    run = agents.fire(a, trigger="manual", prompt="again", source="command line")
    done = wait_idle(client, run["session"]["id"])
    assert done["state"] == "idle", _notes(client, run["session"]["id"])
    box = _calls(oc)[-1]["box"]
    assert box["state_hidden"] and box["proxy"].startswith("http://127.0.0.1:")   # its domains only, by the proxy
    assert _claude(mx) == [] and len(_calls(oc)) == 2


FAKE_CODEX = Path(__file__).parent / "fake_codex.py"


@pytest.fixture
def cx(mx: dict, monkeypatch: pytest.MonkeyPatch) -> Path:
    FAKE_CODEX.chmod(0o755)
    monkeypatch.setenv("MAXXING_CODEX_BIN", str(FAKE_CODEX))
    monkeypatch.setenv("FAKE_CODEX_DIR", str(mx["tmp"] / "fake-codex"))
    (mx["tmp"] / "fake-codex").mkdir(exist_ok=True)
    monkeypatch.setenv("MAXXING_SANDBOX_WRITABLE", str(mx["tmp"] / "fake-codex"))
    prices = mx["tmp"] / "prices.json"                   # OpenRouter's catalogue, offline
    prices.write_text(json.dumps({"data": [{"id": "openai/gpt-6-luna", "pricing": {
        "prompt": "0.000002", "completion": "0.00001", "input_cache_read": "0.0000002"}}]}))
    monkeypatch.setenv("MAXXING_CODEX_PRICES_URL", prices.as_uri())
    return mx["tmp"] / "fake-codex"


def test_codex_runs_through_its_adapter_with_the_openai_key(client, topic, cx, mx):
    r = client.get("/api/engines").json()
    c = next(e for e in r["engines"] if e["id"] == "codex")
    assert c["installed"] == "0.172.0" and c["needs"] == ["signin"] and not c["ready"]
    vault.put("MY_OPENAI", "sk-openai-test")
    config.update_config(providers={"openai": {"key": "MY_OPENAI"}})
    assert client.put("/api/engines", json={"engine": "codex"}).status_code == 200
    (mx["ws"] / topic / "memory.md").write_text("code word PEAR\n")
    sk = mx["ws"] / topic / ".claude" / "skills" / "plum-skill"
    sk.mkdir(parents=True)
    (sk / "SKILL.md").write_text("---\nname: plum-skill\ndescription: Picks plums.\n---\nSteps.\n")
    s = client.post("/api/sessions", json={"path": topic, "message": "TOOL please", "model": "gpt-6-luna"}).json()
    done = wait_idle(client, s["id"])
    assert done["state"] == "idle", done
    evs = all_events(client, s["id"])
    assert any(e["type"] == "tool_use" and e["name"] == "Bash" for e in evs)
    assert any(e["type"] == "tool_use" and e["name"] == "Write" for e in evs)
    assert any("Fake Codex answer to:" in t for t in _texts(client, s["id"]))
    first = _calls(cx)[0]
    assert first["argv"][first["argv"].index("-m") + 1] == "gpt-6-luna" and "resume" not in first["argv"]
    assert any(x.startswith("developer_instructions=") and "PEAR" in x for x in first["argv"])   # memory given
    assert any("plum-skill: Picks plums." in x and "SKILL.md" in x for x in first["argv"])     # the topic's skills
    assert first["env"]["CODEX_API_KEY"] == "sk-openai-test" and first["env"]["CODEX_HOME"].startswith(str(mx["state"]))
    res = [e for e in evs if e["type"] == "result"]
    assert res and res[-1].get("cost_usd", res[-1].get("total_cost_usd", 0)) > 0, res   # estimated at list prices
    client.post(f"/api/sessions/{s['id']}/messages", json={"text": "again"})
    _turns(client, s["id"], 2)
    second = _calls(cx)[1]
    assert second["argv"][second["argv"].index("resume") + 1]            # the same Codex thread
    chat = client.get("/api/engines/models").json()
    assert chat["engine"] == "codex" and [m["id"] for m in chat["models"]] == ["gpt-6.2-sol", "gpt-6-luna"]
    s2 = client.post("/api/sessions", json={"path": topic, "message": "FAIL"}).json()
    assert wait_idle(client, s2["id"])["state"] == "error"
    assert _claude(mx) == []


@needs_bwrap
def test_codex_forbidden_tools_become_walls_or_are_refused(client, topic, cx, mx):
    from maxxing import agents
    vault.put("MY_OPENAI", "sk")
    config.update_config(providers={"openai": {"key": "MY_OPENAI"}}, engine="codex")
    assert client.put("/api/settings", json={"agents_page": True}).status_code == 200
    assert client.post("/api/agents", json={"topic_path": topic, "name": "writer", "description": "Writes.",
                                            "sandbox": False, "permission_mode": "bypass",
                                            "disallowed_tools": ["WebFetch"]}).status_code == 200
    run = agents.fire(topic + "/agents/writer", trigger="manual", prompt="hi", source="command line")
    wait_idle(client, run["session"]["id"])
    assert any("forbidding WebFetch" in n for n in _notes(client, run["session"]["id"]))   # WebSearch still allowed
    assert _calls(cx) == []
    client.patch("/api/agents/acme/blog/writer", json={"disallowed_tools": ["WebFetch", "WebSearch", "Write", "Edit"]})
    run = agents.fire(topic + "/agents/writer", trigger="manual", prompt="hi", source="command line")
    done = wait_idle(client, run["session"]["id"])
    assert done["state"] == "idle", _notes(client, run["session"]["id"])
    c = _calls(cx)[-1]
    assert 'web_search="disabled"' in c["argv"] and c["box"]["proxy"]          # no web: neither tool nor site


def test_settings_mcp_servers_reach_codex_with_claudes_sign_in_or_are_marked(client, topic, cx, mx):
    import time as _t
    from maxxing import mcp
    from maxxing.engines import mcp_bridge
    vault.put("MY_OPENAI", "sk")
    own = mx["tmp"] / "claude-home"                      # never the real Claude Code folder of this server
    own.mkdir()
    config.update_config(providers={"openai": {"key": "MY_OPENAI"}}, engine="codex", claude_dir=str(own))
    cfgf = mcp._cfg_path()
    assert str(cfgf).startswith(str(mx["tmp"])) and str(config.claude_dir()).startswith(str(mx["tmp"]))
    cfgf.parent.mkdir(parents=True, exist_ok=True)
    cfgf.write_text(json.dumps({"mcpServers": {
        "ads": {"type": "http", "url": "https://ads.example.com/mcp"},
        "old": {"type": "http", "url": "https://old.example.com/mcp"},
        "tool": {"command": "acme-mcp", "args": ["--fast"], "env": {"ACME_TOKEN": "${MY_OPENAI}"}}}}))
    soon = (_t.time() + 3600) * 1000
    (config.claude_dir() / ".credentials.json").write_text(json.dumps({"mcpOAuth": {
        "ads|1": {"serverName": "ads", "serverUrl": "https://ads.example.com/mcp", "accessToken": "tok-ads",
                  "expiresAt": soon},
        "old|2": {"serverName": "old", "serverUrl": "https://old.example.com/mcp", "accessToken": "x",
                  "expiresAt": 1000}}}))
    s = client.post("/api/sessions", json={"path": topic, "message": "hi"}).json()
    assert wait_idle(client, s["id"])["state"] == "idle"
    c = _calls(cx)[-1]
    argv = " ".join(c["argv"])
    assert "mcp_servers.ads.url=" in argv and "mcp_servers.tool.command=" in argv and "mcp_servers.old" not in argv
    assert "tok-ads" not in argv and "Bearer tok-ads" in c["mcp_env"].values()   # secrets in the environment only
    assert "env_vars" in argv and "sk" not in c["argv"]                        # ${MY_OPENAI}: by its name only
    assert "MCP server(s) old need to be connected again" in argv              # the session is told
    assert "codex" in mcp_bridge.marks()["old"]
    assert client.get("/api/mcp").json()["servers"][1]["engine_auth"] == ["Codex"]


def test_codex_cost_is_estimated_at_list_prices():
    from maxxing.engines import codex
    table = {"openai/gpt-6-luna": {"prompt": 2e-6, "completion": 1e-5, "cache_read": 2e-7}}
    u = {"input_tokens": 1200, "cache_read_input_tokens": 800, "output_tokens": 40}
    assert codex.cost_of("gpt-6-luna", u, table) == round(400 * 2e-6 + 800 * 2e-7 + 40 * 1e-5, 6)
    assert codex.cost_of("openrouter/openai/gpt-6-luna", u, table) > 0
    assert codex.cost_of("unknown", u, table) == 0.0
