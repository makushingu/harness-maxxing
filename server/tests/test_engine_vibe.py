"""Mistral Vibe: what is its own (its environment and home, its instructions file, its tools, its tokens in the
prompt's reply). What every engine must do is in tests/test_engine_conformance.py."""
from __future__ import annotations

import json
from pathlib import Path

from maxxing.engines import acp, contract, vibe
from test_engines_acp_more import _kept, _run

PRICES = {"mistralai/devstral-2512": ("0.0000004", "0.000002", "0.0000001")}      # prompt, completion, cache read


def _go(mx, text, **kw):
    """One message through the vibe helper, with the price list of this file."""
    from test_engines_acp_more import PRICES as ALL
    ALL.update(PRICES)
    try:
        return _run(mx, "vibe", text, **kw)
    finally:
        for k in PRICES:
            ALL.pop(k, None)


def test_vibe_gets_its_provider_and_model_by_environment_its_own_home_and_one_instructions_file(mx):
    (mx["ws"] / "CLAUDE.md").write_text("# Folder\n\nThe codeword is MANGO.\n")
    evs, call, p = _go(mx, "hello", system="Be brief.", env={"MISTRAL_API_KEY": "sk-of-the-server",
                                                             "VIBE_ACTIVE_MODEL": "elsewhere"})
    assert evs[-1]["type"] == "result" and evs[-1]["ok"], (evs, p.stderr)
    assert call["argv"] == [] and call["mode"] == "auto-approve" and not call["loaded"]
    env = call["env"]
    assert env["OPENROUTER_API_KEY"] == "sk-or-turn" and "MISTRAL_API_KEY" not in env     # the turn's key only
    provider, model = json.loads(env["VIBE_PROVIDERS"])[0], json.loads(env["VIBE_MODELS"])[0]
    assert provider["api_key_env_var"] == "OPENROUTER_API_KEY" and provider["reasoning_field_name"] == "reasoning"
    assert (model["name"], model["alias"], env["VIBE_ACTIVE_MODEL"]) == ("mistralai/devstral-2512", "run", "run")
    assert (model["input_price"], model["output_price"], model["cached_input_price"]) == (0.4, 2.0, 0.1)   # per million
    assert env["VIBE_ENABLE_TELEMETRY"] == env["VIBE_ENABLE_SUBAGENTS"] == env["VIBE_ENABLE_AUTO_UPDATE"] == "false"
    assert "VIBE_DEFAULT_APPROVAL_POLICY" not in env
    assert call["home"] == str(mx["state"] / "engines" / "vibe" / "homes" / "t-1") == env["VIBE_HOME"]
    assert "MANGO" in call["instructions"] and "Be brief." in call["instructions"]
    assert "sk-or-turn" not in _kept(call) and "sk-of-the-server" not in _kept(call)       # the key is never written
    # its prompt's reply: 12130 in with 100 cached, 40 out; priced at list prices by us, not by its running cost
    res = evs[-1]
    assert res["usage"] == {"input": 12030, "output": 40, "cache_read": 100, "cache_write": 0}
    assert res["cost_kind"] == "estimated" and res["cost_usd"] == round(12030 * 4e-7 + 100 * 1e-7 + 40 * 2e-6, 6)
    assert [e["type"] for e in evs if e["type"] == "assistant"] == ["assistant"]
    assert [e for e in evs if e["type"] == "assistant"][0]["text"] == "Fake vibe answer to: hello"


def test_vibe_names_its_tools_resumes_and_says_a_lost_session(mx):
    evs, call, _ = _go(mx, "TOOL please", thread="t-a")
    use = next(e for e in evs if e["type"] == "tool_use")
    assert (use["name"], use["kind"]) == ("write_file", "write") and use["paths"] == [str(mx["ws"] / "fake.txt")]
    assert use["input"]["file_path"].endswith("fake.txt") and not call["asked"]      # its `filePath`, said ours
    evs, call, _ = _go(mx, "SHELL: echo hi", thread="t-a", fresh=False)
    assert call["loaded"] and call["mode"] == "auto-approve"          # a resumed session is set to ask nothing again
    use = next(e for e in evs if e["type"] == "tool_use")
    assert (use["name"], use["kind"], use["input"]["command"]) == ("bash", "shell", "echo hi")
    (mx["tmp"] / "fake-vibe" / "forget").write_text("")
    evs, _, p = _go(mx, "again", thread="t-a", fresh=False)
    assert p.returncode == 1 and "thread lost" in p.stderr and not evs


def test_a_short_internal_call_of_vibe_is_refused_what_it_asks(mx):
    evs, call, _ = _go(mx, "TOOL please", ephemeral=True, only_kinds=[], instructions="Title only.")
    assert call["mode"] == "default" and call["env"]["VIBE_DEFAULT_APPROVAL_POLICY"] == "ask"
    assert call["asked"] and call["allowed"] is False and not (mx["ws"] / "fake.txt").exists()
    assert call["instructions"] == "Title only." and not Path(call["home"]).exists()


def test_vibe_provider_error_reaches_the_result(mx):
    evs, _, p = _go(mx, "FAIL now", thread="t-3")
    assert not evs[-1]["ok"] and evs[-1]["stop_reason"] == "error" and p.returncode == 1


def test_vibe_names_its_mcp_tools_and_its_tool_discovery_is_not_a_search_of_the_folder(mx):
    t = acp.Turn.__new__(vibe.Turn)
    t.mcp, t.cwd = {"tiny": {}}, "/work"
    assert t.tool("mcp_tiny.codeword", "other", {}) == ("mcp", {}, "tiny")
    assert t.tool("search_tool_functions", "search", {"query": "codeword"}) == ("other", {"query": "codeword"}, "")
    assert t.tool("bash", "execute", {"command": "ls"}) == ("shell", {"command": "ls"}, "")
    assert t.tool("write_file", "edit", {"filePath": "a.txt"})[1] == {"file_path": "/work/a.txt"}


def test_vibe_is_listed_and_installs_with_uv_or_a_python_of_its_own(mx, monkeypatch):
    from maxxing import engines
    assert "vibe" not in " ".join(engines.problems())
    caps = engines.caps("vibe")
    assert caps["status"] == "beta" and caps["cost"] == "estimated" and caps["models"] == "provider"
    assert {k for k, _ in vibe.TOOLS.values()} <= set(contract.TOOL_KINDS)
    ran: list[list[str]] = []

    def fake_run(argv, **kw):
        ran.append(argv)
        if "venv" in argv and argv[1] == "venv" or argv[1:3] == ["-m", "venv"]:
            (vibe.home() / "venv" / "bin").mkdir(parents=True)
            (vibe.home() / "venv" / "bin" / "vibe-acp").write_text("")
        return type("P", (), {"returncode": 0, "stdout": "", "stderr": ""})()
    monkeypatch.delenv("MAXXING_VIBE_BIN", raising=False)
    monkeypatch.setattr(vibe.subprocess, "run", fake_run)
    monkeypatch.setattr(vibe.shutil, "which", lambda n: "/x/uv" if n == "uv" else None)
    assert vibe.install() == (True, vibe.PIN)
    assert ran[0][:4] == ["/x/uv", "venv", "--python", "3.12"] and f"mistral-vibe=={vibe.PIN}" in ran[1]
    monkeypatch.setattr(vibe.shutil, "which", lambda n: None)
    ok, why = vibe.install()
    assert not ok and "Python 3.12" in why


def test_a_failed_reinstall_of_vibe_keeps_the_one_that_works(mx, monkeypatch):
    """No network (pip fails) or no Python: the installed Vibe is still there, and still where its scripts say."""
    monkeypatch.delenv("MAXXING_VIBE_BIN", raising=False)
    exe = vibe.home() / vibe.BIN_PATH
    exe.parent.mkdir(parents=True)
    exe.write_text("working")

    def fake_run(argv, **kw):
        if argv[1] == "venv":
            (vibe.home() / "venv" / "bin").mkdir(parents=True)
            return type("P", (), {"returncode": 0, "stdout": "", "stderr": ""})()
        return type("P", (), {"returncode": 1, "stdout": "", "stderr": "network is unreachable"})()
    monkeypatch.setattr(vibe.subprocess, "run", fake_run)
    monkeypatch.setattr(vibe.shutil, "which", lambda n: "/x/uv" if n == "uv" else None)
    assert vibe.install() == (False, "network is unreachable")
    assert exe.read_text() == "working" and vibe.binary() == str(exe)
    monkeypatch.setattr(vibe.shutil, "which", lambda n: None)
    monkeypatch.setattr(vibe, "_python", lambda: None)
    assert not vibe.install()[0] and exe.read_text() == "working"
    assert [p.name for p in vibe.home().iterdir()] == ["venv"]
