"""What an engine's turn gets around it: credentials (providers.engine_env), the small model of internal calls
(engines.quick), the switch's impact and checks (api/engines), the providers' key (one function for the API and the
CLI), the sidebar's provider label (health.engine_usage), the MCP servers' sign-in (engines/mcp_bridge)."""
from __future__ import annotations

import argparse
import json
import sys
import threading
import time

import pytest

from maxxing import config, engines, health, providers, vault


def _apply(env: dict, changes: dict) -> dict:
    """As the runner and engines.quick apply engine_env: "" removes."""
    env = dict(env)
    for k, v in changes.items():
        if v:
            env[k] = v
        else:
            env.pop(k, None)
    return env


BASE = {"CLAUDE_CODE_OAUTH_TOKEN": "oauth", "ANTHROPIC_API_KEY": "sk-ant-own", "OPENAI_API_KEY": "exposed",
        "OPENROUTER_API_KEY": "exposed-or", "XAI_API_KEY": "x", "PATH": "/usr/bin", "MY_SCRIPT_KEY": "kept"}


def _keys(mx, **sel):
    cur = {}
    for pid, (name, value) in sel.items():
        vault.put(name, value)
        cur[pid] = {"key": name}
    config.update_config(providers=cur)
    return config.load_config()


def test_codex_gets_only_the_key_of_its_models_provider(mx):
    cfg = _keys(mx, openai=("MY_OPENAI", "sk-oa"), openrouter=("MY_OR", "sk-or"))
    env = _apply(BASE, providers.engine_env(cfg, "codex", "gpt-6"))
    assert env["OPENAI_API_KEY"] == "sk-oa" and env["MY_SCRIPT_KEY"] == "kept" and env["PATH"] == "/usr/bin"
    for k in ("CLAUDE_CODE_OAUTH_TOKEN", "ANTHROPIC_API_KEY", "OPENROUTER_API_KEY", "XAI_API_KEY"):
        assert k not in env                                   # Claude Code's sign-in, other providers: never
    env = _apply(BASE, providers.engine_env(cfg, "codex", "openrouter/openai/gpt-6"))
    assert env["OPENROUTER_API_KEY"] == "sk-or" and "OPENAI_API_KEY" not in env


def test_a_plan_without_a_key_does_not_erase_the_key_of_its_api_sharing_the_variable(mx):
    cfg = _keys(mx, zai=("MY_ZAI", "zai-secret"), minimax=("MY_MM", "mm-secret"))
    env = providers.engine_env(cfg, "maxxing-code", "")       # no model (a question on the side): every key provider
    assert env["ZHIPU_API_KEY"] == "zai-secret" and env["MINIMAX_API_KEY"] == "mm-secret"
    cfg = _keys(mx, **{"zai-coding-plan": ("MY_ZAI_PLAN", "zai-plan")})
    assert providers.engine_env(cfg, "maxxing-code", "")["ZHIPU_API_KEY"] == "zai-plan"


def test_a_plan_sharing_its_apis_variable_is_billed_to_the_plan(mx):
    """Only the Z.AI / MiniMax coding plan key chosen: the shared variable holds the plan's key, the turn is the
    plan's (not counted at the API's price in Settings -> Usage)."""
    cfg = _keys(mx, **{"zai-coding-plan": ("MY_ZAI_PLAN", "zai-plan"), "minimax-coding-plan": ("MY_MM_PLAN", "mm-plan")})
    only = lambda pid: {**cfg, "providers": {pid: cfg["providers"][pid]}}   # noqa: E731
    assert providers.billing(only("zai-coding-plan"), "maxxing-code", "") == "zai-coding-plan"
    assert providers.billing(only("minimax-coding-plan"), "maxxing-code", "") == "minimax-coding-plan"


def test_a_key_not_selected_is_never_taken_even_if_exposed(mx):
    cfg = config.load_config()                                # nothing selected in Settings -> Providers
    env = _apply(BASE, providers.engine_env(cfg, "codex", "gpt-6"))
    assert "OPENAI_API_KEY" not in env and "CODEX_API_KEY" not in env
    env = _apply(BASE, providers.engine_env(cfg, "opencode", "openrouter/x/y"))
    assert "OPENROUTER_API_KEY" not in env and "ANTHROPIC_API_KEY" not in env


def test_opencode_anthropic_key_only_when_selected_and_agents_get_no_guess(mx):
    cfg = _keys(mx, anthropic=("MY_ANT", "sk-ant-sel"), openrouter=("MY_OR", "sk-or"))
    env = _apply(BASE, providers.engine_env(cfg, "opencode", "anthropic/claude-x"))
    assert env["ANTHROPIC_API_KEY"] == "sk-ant-sel" and "OPENROUTER_API_KEY" not in env
    assert "CLAUDE_CODE_OAUTH_TOKEN" not in env
    loose = providers.engine_env(cfg, "opencode", "")         # a session without a model: its selected keys
    assert loose["ANTHROPIC_API_KEY"] == "sk-ant-sel" and loose["OPENROUTER_API_KEY"] == "sk-or"
    agent = providers.engine_env(cfg, "opencode", "", agent=True)   # an agent: nothing it may not need
    assert not any(agent.values())


def test_claude_code_on_its_subscription_gets_no_openrouter_key(mx):
    cfg = _keys(mx, openrouter=("MY_OR", "sk-or"))
    out = providers.engine_env(cfg, "claude-code", "sonnet")
    assert "OPENROUTER_API_KEY" not in out and out == {}
    via = _apply(BASE, providers.engine_env(cfg, "claude-code", "openrouter/z-ai/glm-4.6"))
    assert via["ANTHROPIC_AUTH_TOKEN"] == "sk-or" and via["ANTHROPIC_BASE_URL"].startswith("https://openrouter.ai")
    assert "CLAUDE_CODE_OAUTH_TOKEN" not in via and "ANTHROPIC_API_KEY" not in via


def test_quick_calls_of_claude_code_on_openrouter_go_through_openrouter(mx, monkeypatch):
    import subprocess
    cfg = _keys(mx, openrouter=("MY_OR", "sk-or"))
    config.update_config(default_model="openrouter/z-ai/glm-4.6")
    seen: list = []

    class Popen:
        pid, returncode = 0, 0

        def __init__(self, cmd, **kw):
            seen.append((cmd, kw["env"]))

        def communicate(self, input=None, timeout=None):
            return json.dumps({"result": "ok", "total_cost_usd": 0}), ""
    monkeypatch.setattr(subprocess, "Popen", Popen)
    for model in ("", "haiku", "sonnet", "claude-haiku-5-5"):            # titles, Team, memory review...
        r = engines.quick("hi", model=model)
        assert r["ok"] and r["model"] == "openrouter/z-ai/glm-4.6", (model, r)
        cmd, env = seen[-1]
        assert cmd[cmd.index("--model") + 1] == "z-ai/glm-4.6"
        assert env["ANTHROPIC_AUTH_TOKEN"] == "sk-or" and "CLAUDE_CODE_OAUTH_TOKEN" not in env
    config.update_config(engines={"claude-code": {"small_model": "openrouter/z-ai/glm-4.5-air"}})
    assert engines.quick("hi")["model"] == "openrouter/z-ai/glm-4.5-air"     # its small model, when chosen
    assert engines.quick("hi", model="haiku")["model"] == "openrouter/z-ai/glm-4.5-air"
    assert engines.quick("hi", model="sonnet", small=False)["model"] == "openrouter/z-ai/glm-4.6"
    config.update_config(default_model="", engines={"claude-code": {"small_model": ""}})
    assert engines.quick("hi")["model"] == "haiku"                          # on its own provider: unchanged
    assert cfg is not None


def test_impact_says_what_the_turns_refuse(client, topic, mx):
    from maxxing.api import engines as api
    assert client.put("/api/settings", json={"agents_page": True}).status_code == 200
    for name, body in (("free", {"permission_mode": "bypass"}),
                       ("web", {"permission_mode": "bypass", "disallowed_tools": ["WebFetch"]}),     # not a wall
                       ("walled", {"permission_mode": "acceptEdits", "sandbox": True}),
                       ("edits", {"permission_mode": "acceptEdits"})):
        r = client.post("/api/agents", json={"topic_path": topic, "name": name, "description": "x.", **body})
        assert r.status_code == 200, r.text
    from maxxing import agents
    listed = {a["name"]: a for a in agents.list_agents(counts=False)}
    cfg = config.load_config()
    for a in listed.values():                                 # one source of truth: engines.unsupported
        assert bool(api._agent_refused("codex", a, cfg)) == (a["name"] in ("web", "edits")), a["name"]
    imp = api.impact("codex")
    assert imp["agents_boxed"] == 2 and imp["agents"] == 0
    for m, refused in (("bypass", False), ("sandbox", False), ("acceptEdits", True), ("ask", True), ("plan", True)):
        assert bool(api._mode_refused("codex", m)) == refused, m


def test_a_switch_that_fails_writes_nothing(client, mx):
    before = config.load_config()
    r = client.put("/api/engines", json={"engine": "opencode", "settings": {"opencode": {"model": "openrouter/x/y"}}})
    assert r.status_code == 409 and r.json()["error"] == "not_ready"
    after = config.load_config()
    assert after.get("engines") == before.get("engines") and after.get("engine") == before.get("engine")
    r = client.put("/api/engines", json={"settings": {"opencode": {"model": "openrouter/x/y"}}})
    assert r.status_code == 200 and config.load_config()["engines"]["opencode"]["model"] == "openrouter/x/y"


def test_one_function_selects_a_providers_key_for_the_api_and_the_cli(client, mx, capsys):
    from maxxing import cmd_engines
    from maxxing.api import providers as api
    vault.put("MY_OR", "sk-or")
    assert client.put("/api/providers/openrouter", json={"key": "NOPE"}).status_code == 400
    assert client.put("/api/providers/claude", json={"key": "MY_OR"}).status_code == 404
    calls: list = []
    real = api.bus.invalidate
    api.bus.invalidate = lambda *t: (calls.append(t), real(*t))
    try:
        rc = cmd_engines._handler(argparse.Namespace(engines_cmd="provider", provider="openrouter", key="MY_OR"))
    finally:
        api.bus.invalidate = real
    assert rc == 0 and providers.chosen_key(config.load_config(), "openrouter") == "MY_OR" and calls == [("engines",)]
    rc = cmd_engines._handler(argparse.Namespace(engines_cmd="provider", provider="nope", key=""))
    assert rc == 2 and "Unknown key provider" in capsys.readouterr().err


def test_a_providers_entry_edited_into_a_string_is_no_key_and_no_error(client, mx):
    vault.put("MY_OR", "sk-or")
    cfg = config.load_config()
    cfg["providers"] = {"openrouter": "MY_OR"}                # config.json edited by hand
    config.save_config(cfg)
    assert providers.chosen_key(cfg, "openrouter") == "" and not providers.connected(cfg, "openrouter")
    assert providers.engine_env(cfg, "codex", "openrouter/openai/gpt-6")["OPENROUTER_API_KEY"] == ""
    r = client.get("/api/providers")
    assert r.status_code == 200 and next(p for p in r.json()["providers"] if p["id"] == "openrouter")["key"] == ""
    assert client.put("/api/providers/openrouter", json={"key": "MY_OR"}).status_code == 200
    assert providers.chosen_key(config.load_config(), "openrouter") == "MY_OR"


def test_two_keys_selected_at_once_both_stay(mx, monkeypatch):
    from maxxing.api import providers as api
    vault.put("K_OR", "sk-or")
    vault.put("K_OA", "sk-oa")
    api.select_key("openrouter", "K_OR")
    barrier, seen, real, cleared = threading.Barrier(2), threading.local(), config.load_config, threading.Event()

    def load(*a, **k):                     # both read the config before either writes; the clearing one writes first
        cfg = real(*a, **k)
        if getattr(seen, "pid", "") and not getattr(seen, "done", False) \
                and sys._getframe(1).f_code.co_name in ("select_key", "update_config"):  # the read written back
            seen.done = True
            try:
                barrier.wait(timeout=1)
            except threading.BrokenBarrierError:
                pass
            if seen.pid == "openai":
                cleared.wait(timeout=5)
        return cfg

    def run(pid, name):
        seen.pid = pid
        api.select_key(pid, name)
        if pid == "openrouter":
            cleared.set()

    monkeypatch.setattr(config, "load_config", load)
    ts = [threading.Thread(target=run, args=a) for a in (("openrouter", ""), ("openai", "K_OA"))]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    cfg = real()
    assert providers.chosen_key(cfg, "openrouter") == "" and providers.chosen_key(cfg, "openai") == "K_OA"


def test_the_sidebar_names_what_pays_codex(mx):
    from maxxing.engines import codex
    config.update_config(engine="codex")
    _keys(mx, openai=("MY_OPENAI", "sk-oa"))
    auth = codex.home() / "codex-home" / "auth.json"
    auth.parent.mkdir(parents=True, exist_ok=True)
    auth.write_text(json.dumps({"OPENAI_API_KEY": "sk-oa", "tokens": None, "auth_mode": "apikey"}))
    assert health.engine_usage()["provider"] == "openai"     # signed in with a key: not "ChatGPT subscription"
    auth.unlink()
    assert health.engine_usage()["provider"] == "openai"     # the selected OpenAI key
    auth.write_text(json.dumps({"OPENAI_API_KEY": None, "tokens": {"access_token": "t"}}))
    assert health.engine_usage()["provider"] == "chatgpt"
    codex.record_rate_limits({"primary": {"used_percent": 13, "window_minutes": 300},
                              "secondary": {"used_percent": 16, "window_minutes": 10080}})
    config.update_config(engine="claude-code")
    assert "plan_usage" not in health.engine_usage()
    assert [w["pct"] for w in health.engine_usage("codex")["plan_usage"]["windows"]] == [13, 16]
    assert health.engine_usage("unknown")["id"] == health.engine_usage()["id"]
    config.update_config(engine="codex")
    auth.unlink()
    assert "plan_usage" not in health.engine_usage()
    config.update_config(providers={"openai": {"key": ""}})
    assert health.engine_usage()["provider"] == "chatgpt"    # nothing yet: the plan to sign in to


@pytest.fixture
def claude_home(mx, monkeypatch):
    own = mx["tmp"] / "claude-home"                          # never the real Claude Code folder of this server
    own.mkdir()
    config.update_config(claude_dir=str(own))
    assert str(config.claude_dir()).startswith(str(mx["tmp"]))
    return own


def _spec(mx, servers: dict, **kw):
    """A turn whose MCP servers are given by Harness (a file, as the runner writes them), nothing else."""
    from maxxing.engines import contract
    f = mx["tmp"] / f"mcp-{len(list(mx['tmp'].glob('mcp-*.json')))}.json"
    f.write_text(json.dumps({"mcpServers": servers}))
    return contract.TurnSpec(session="s", cwd="/", mcp_configs=[str(f)], mcp_strict=True, **kw)


def test_an_oauth_token_goes_only_to_the_server_of_its_url(claude_home, mx):
    from maxxing.engines import mcp_bridge
    soon = (time.time() + 3600) * 1000
    (claude_home / ".credentials.json").write_text(json.dumps({"mcpOAuth": {
        "a": {"serverName": "ads", "accessToken": "no-url", "expiresAt": soon},
        "b": {"serverName": "crm", "serverUrl": "https://other.example.com/mcp", "accessToken": "other",
              "expiresAt": soon},
        "c": {"serverName": "docs", "serverUrl": "https://docs.example.com/mcp/", "accessToken": "good",
              "expiresAt": soon}}}))
    cfg = {"mcpServers": {"ads": {"type": "http", "url": "https://ads.example.com/mcp"},
                          "crm": {"type": "http", "url": "https://crm.example.com/mcp"},
                          "docs": {"type": "http", "url": "https://docs.example.com/mcp"}}}
    out, stale = mcp_bridge.servers(_spec(mx, cfg["mcpServers"]), "/", "codex")
    assert "headers" not in out["ads"] and "headers" not in out["crm"] and stale == []
    assert out["docs"]["headers"]["Authorization"] == "Bearer good"


def test_forbidden_mcp_servers_are_never_given(claude_home, mx):
    from maxxing.engines import mcp_bridge, rules, sandbox
    servers = {"acme": {"command": "acme-mcp"}, "harness-devices": {"command": "d"}, "notes": {"command": "n"},
               "crm": {"command": "c"}}
    spec = _spec(mx, servers, tools_off=["mcp__acme__send", "mcp__harness-devices"])
    spec.policy.deny = [rules.mcp("crm")]                          # forbidden by the policy: the same
    out, _ = mcp_bridge.servers(spec, "/", "codex")
    assert set(out) == {"notes"}
    assert sandbox.walls_of(_spec(mx, servers, tools_off=["mcp__acme"])) is None   # outside the Sandbox: no walls
    walled = _spec(mx, servers, tools_off=["mcp__acme"])
    walled.policy.walled = True
    w = sandbox.walls_of(walled)                                         # in it, the server is off for the walls too
    assert w is not None and w["mcp_off"] == ["acme"] and w["domains"] is None


def test_marks_survive_turns_writing_at_once(mx):
    from maxxing.engines import mcp_bridge
    names = [f"s{i}" for i in range(24)]
    ts = [threading.Thread(target=mcp_bridge._mark, args=("codex", n, True)) for n in names]  # noqa: SLF001
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    assert set(mcp_bridge.marks()) == set(names)
    assert not [p for p in mcp_bridge._marks_file().parent.iterdir() if p.suffix == ".tmp"]   # noqa: SLF001
    mcp_bridge._mark("codex", "s0", False)                    # noqa: SLF001
    assert "s0" not in mcp_bridge.marks()


def test_a_helper_engine_gets_only_the_key_of_its_models_provider_in_its_environment(mx, monkeypatch):
    """The process of a helper (HelperEngine.launch): the server's environment and the turn's own variables, Claude
    Code's sign-in and every key of another provider removed, the one key selected for the model's provider given."""
    from maxxing.engines import contract
    for k, v in BASE.items():
        monkeypatch.setenv(k, v)
    cfg = _keys(mx, openrouter=("MY_OR", "sk-or"))
    assert cfg
    spec = contract.TurnSpec(session="s", cwd=str(mx["ws"]), thread="t", model="openrouter/acme/coder",
                             env={"MAXXING_SESSION": "s", "MY_TURN_VAR": "1", "bad name": "x"})
    for eid in ("opencode", "codex"):
        plan = engines.driver(eid).launch(spec)
        env = plan.env
        assert env["OPENROUTER_API_KEY"] == "sk-or" and env["MAXXING_SESSION"] == "s" and env["MY_TURN_VAR"] == "1"
        assert env["MY_SCRIPT_KEY"] == "kept" and "bad name" not in env
        for k in ("CLAUDE_CODE_OAUTH_TOKEN", "ANTHROPIC_API_KEY", "OPENAI_API_KEY", "XAI_API_KEY"):
            assert k not in env, (eid, k)
        assert json.loads(plan.first)["cmd"] == "start" and plan.cwd == str(mx["ws"])
        assert plan.argv[-3:] == [plan.argv[-3], "maxxing.engines", eid] or plan.argv[-1].endswith(f"{eid}.py")


def test_a_key_limited_to_some_topics_is_never_a_providers_key(mx):
    """A provider's key goes to every session using that provider: an entry of Settings -> Keys limited to some
    topics cannot be chosen, and one limited after it was chosen is no longer given."""
    from maxxing.api import providers as api
    vault.put("SCOPED", "sk-scoped", create=True, topics=["projects/acme/topics/blog"])
    with pytest.raises(ValueError) as e:
        api.select_key("openrouter", "SCOPED")
    assert e.value.args[0] == "scoped_key"
    assert providers.key_value({"providers": {"openrouter": {"key": "SCOPED"}}}, "openrouter") == ""
    vault.put("OPEN", "sk-open", create=True)
    api.select_key("openrouter", "OPEN")
    assert providers.key_value(config.load_config(), "openrouter") == "sk-open"


def test_an_opencode_zen_or_go_key_reaches_opencode_and_maxxing_code(mx):
    """OpenCode's own offers (Zen, Go): one key of the OpenCode account, under the name OpenCode reads."""
    for pid in ("opencode", "opencode-go"):
        cfg = _keys(mx, **{pid: ("MY_OPENCODE", "oc-key")})
        for eng in ("opencode", "maxxing-code"):
            env = providers.engine_env(cfg, eng, f"{pid}/kimi-k2.6")
            assert env["OPENCODE_API_KEY"] == "oc-key" and not env.get("OPENROUTER_API_KEY"), (pid, eng)
        assert not providers.engine_env(cfg, "codex", "gpt-6").get("OPENCODE_API_KEY")      # never another engine's
    only_go = _keys(mx, **{"opencode-go": ("MY_OPENCODE", "oc-key")})
    assert providers.billing(only_go, "opencode", "opencode-go/kimi-k2.6") == "opencode-go"


def test_an_approved_mcp_json_reaches_other_engines_without_a_claude_json(claude_home, mx, monkeypatch):
    """Claude Code never started on this server (no ~/.claude.json): the folder's approved servers still go."""
    from maxxing.engines import claude_mcp_auto, contract, mcp_bridge
    monkeypatch.setattr(claude_mcp_auto, "_cfg_file", lambda: mx["tmp"] / "absent" / ".claude.json")
    folder = mx["ws"] / "proj"
    (folder / ".claude").mkdir(parents=True)
    (folder / ".mcp.json").write_text(json.dumps({"mcpServers": {"projecttools": {"command": "pt-mcp"}}}))
    (folder / ".claude" / "settings.json").write_text(json.dumps({"enabledMcpjsonServers": ["projecttools"]}))
    out, _ = mcp_bridge.servers(contract.TurnSpec(session="s", cwd=str(folder)), str(folder), "grok")
    assert out.get("projecttools", {}).get("command") == "pt-mcp", out


@pytest.mark.parametrize("engine", [e for e in engines.registry() if engines.usable(e)])
def test_sidebar_follows_each_engines_session_provider(mx, monkeypatch, engine):
    credits = {"used": 3, "limit": 10, "remaining": 7}
    monkeypatch.setattr(providers, "openrouter_usage", lambda key: credits)
    default = health.engine_usage(engine)
    assert default["id"] == engine and default["quota"] is None
    assert default["provider"] == (engines.provider_of(default["model"]) or
                                   engines.module(engine).SUBSCRIPTION["id"])
    _keys(mx, openrouter=("TEST_ROUTER", "fixture"))
    for provider in providers.for_engine(engine):
        model = provider["id"] + "/sample"
        if provider["kind"] != "key" or not engines.model_fits(engine, model):
            continue
        row = health.engine_usage(engine, model)
        assert row["provider"] == provider["id"] and row["model"] == model
        assert row["quota"] == (credits if provider["id"] == "openrouter" else None)
        assert "plan_usage" not in row


def test_sidebar_api_overrides_default_provider_and_does_not_borrow_plan(client, monkeypatch):
    config.update_config(engine="codex", engines={"codex": {"model": "openrouter/vendor/sample"}})
    monkeypatch.setattr(providers, "openrouter_usage", lambda key: None)

    def read(**params):
        return client.get("/api/usage", params=params).json()["engine"]

    assert read()["provider"] == "openrouter"
    assert read(model="gpt-5")["provider"] == "chatgpt"
    assert read(engine="claude-code", model="sonnet")["provider"] == "claude"
    for prefix in ("chatgpt", "claude"):
        row = read(engine="opencode", model=prefix + "/custom")
        assert row["provider"] == "openrouter" and "plan_usage" not in row
    config.set_secrets({"anthropic_api_key": "fixture", "claude_oauth_token": ""})
    assert read(engine="claude-code")["provider"] == "anthropic"
