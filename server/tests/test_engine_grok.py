"""Grok Build (xAI), driven over ACP with its fake CLI (tests/fake_grok.py): what is its own. What every engine must
do is in tests/test_engine_conformance.py."""
from __future__ import annotations

import json
import os
from pathlib import Path

from maxxing.engines import acp, contract, grok
from test_engines_acp_more import PRICES, _kept, _run

PRICES["x-ai/grok-4.3"] = ("0.00000125", "0.0000025", "0.0000002")      # prompt, completion, cache read


def test_grok_gets_its_model_by_environment_its_own_home_and_one_instructions_file(mx):
    (mx["ws"] / "CLAUDE.md").write_text("# Folder\n\nThe codeword is MANGO.\n")
    evs, call, p = _run(mx, "grok", "hello", system="Be brief.",
                        env={"XAI_API_KEY": "sk-of-the-server", "GROK_FOLDER_TRUST": "0", "GROK_SUBAGENTS": "1"})
    assert evs[-1]["type"] == "result" and evs[-1]["ok"], (evs, p.stderr)
    assert call["argv"] == ["agent", "--always-approve", "--no-leader", "stdio"] and not call["loaded"]
    env = call["env"]
    assert (env["XAI_API_KEY"], env["GROK_XAI_API_BASE_URL"], env["GROK_MODELS_BASE_URL"],
            env["GROK_DEFAULT_MODEL"]) == ("sk-or-turn", "https://openrouter.ai/api/v1", "https://openrouter.ai/api/v1",
                                           "x-ai/grok-4.3")         # the turn's key, not the server's
    assert "GROK_FOLDER_TRUST" not in env                 # the folder stays untrusted: only the home's file is read
    assert call["home"] == str(mx["state"] / "engines" / "grok" / "homes" / "t-1") == env["GROK_HOME"]
    assert "MANGO" in call["instructions"] and "Be brief." in call["instructions"]
    assert (env["GROK_DISABLE_AUTOUPDATER"], env["GROK_TELEMETRY_ENABLED"], env["GROK_SUBAGENTS"],
            env["GROK_CLAUDE_SKILLS_ENABLED"]) == ("1", "0", "0", "0")
    assert "sk-or-turn" not in _kept(call)                                           # the key is never written
    # its turn's tokens (in the prompt's reply), priced at list prices: 12030 fresh + 100 cached in, 40 out
    res = evs[-1]
    assert res["usage"] == {"input": 12030, "output": 40, "cache_read": 100, "cache_write": 0}
    assert res["cost_kind"] == "estimated" and res["cost_usd"] == round(12030 * 1.25e-6 + 100 * 2e-7 + 40 * 2.5e-6, 6)
    assert [e["type"] for e in evs] == ["init", "assistant", "result"]
    assert evs[1]["text"] == "Fake grok answer to: hello"


def test_grok_names_its_tools_resumes_and_says_a_lost_session(mx):
    evs, call, _ = _run(mx, "grok", "TOOL please", thread="t-a")
    use = next(e for e in evs if e["type"] == "tool_use")
    assert (use["name"], use["kind"]) == ("write", "write") and use["paths"] == [str(mx["ws"] / "fake.txt")]
    assert use["input"]["file_path"].endswith("fake.txt") and not call["asked"]
    evs, call, _ = _run(mx, "grok", "again", thread="t-a", fresh=False)
    assert call["loaded"] and [e["text"] for e in evs if e["type"] == "assistant"] == ["Fake grok answer to: again"]
    (mx["tmp"] / "fake-grok" / "forget").write_text("")
    evs, _, p = _run(mx, "grok", "again", thread="t-a", fresh=False)
    assert p.returncode == 1 and "thread lost" in p.stderr and not evs


def test_a_short_internal_call_of_grok_is_refused_what_it_asks(mx):
    evs, call, _ = _run(mx, "grok", "TOOL please", ephemeral=True, only_kinds=[], instructions="Title only.")
    assert call["argv"] == ["agent", "--no-leader", "stdio"]              # no `--always-approve`
    assert call["asked"] and call["allowed"] is False and not (mx["ws"] / "fake.txt").exists()
    assert call["instructions"] == "Title only." and not Path(call["home"]).exists()


def test_a_provider_error_of_grok_reaches_the_result(mx):
    evs, _, p = _run(mx, "grok", "FAIL now", thread="t-3")
    assert not evs[-1]["ok"] and evs[-1]["stop_reason"] == "error" and p.returncode == 1 and evs[-1]["errors"]
    # what it says is in the error's data (its message is "Internal error"), and an unknown model is not swallowed
    seen: list[dict] = []
    t = grok.Turn.__new__(grok.Turn)
    t.model, t.thread, t.errors = "openrouter/x-ai/nope", "t", []
    t._fail = lambda text, close=True: seen.append({"fail": text})
    orig = acp.Turn._reply
    acp.Turn._reply = lambda self, what, msg: seen.append(msg)
    try:
        t._reply("prompt", {"id": 3, "error": {"code": -32603, "message": "Internal error", "data": {
            "message": "Unauthorized (401) from https://example.com/v1: User not found.\n\n  Model: x", "http_status": 401}}})
        t._reply("session", {"id": 2, "result": {"models": {"currentModelId": "other", "availableModels": [
            {"modelId": "other"}]}}})
    finally:
        acp.Turn._reply = orig
    assert seen[0]["error"]["message"] == "Unauthorized (401) from https://example.com/v1: User not found."
    assert seen[1] == {"fail": "Grok Build has no model x-ai/nope (check the model id in Settings -> Engines)"}


def test_grok_mcp_tools_come_through_use_tool_and_a_lost_session_is_narrow(mx):
    t = grok.Turn.__new__(grok.Turn)
    t.mcp = {"tiny": {}, "my__srv": {}}
    up = {"_meta": {"x.ai/tool": {"name": "use_tool"}}, "rawInput": {"tool_name": "my__srv__codeword", "tool_input": {"a": 1}}}
    name = t.name_of(up)
    assert name == "mcp__my__srv__codeword" and t.tool(name, "other", up["rawInput"]) == ("mcp", {"a": 1}, "my__srv")
    search = {"_meta": {"x.ai/tool": {"name": "search_tool"}}, "rawInput": {"query": "tiny"}}
    assert t.tool(t.name_of(search), "other", search["rawInput"])[0] == "other"
    assert grok.Turn.LOST.search("Path not found.") and not grok.Turn.LOST.search("Path not found: /x/y is gone")
    assert not grok.Turn.LOST.search("Unauthorized")
    assert grok.Turn._missing({"data": {"code": "FS_NOT_FOUND"}}) and not grok.Turn._missing({"data": {"code": "EACCES"}})


def test_grok_is_listed_as_beta_and_its_install_decompresses_once(mx, monkeypatch):
    from maxxing import config, engines
    assert "grok" not in engines.problems()
    caps = engines.caps("grok")
    assert caps["status"] == "beta" and caps["vendor"] == "xAI" and caps["cost"] == "estimated" and not caps["images"]
    assert set(grok.info(config.load_config(), set())["needs"]) <= {"install", "key"}
    assert {k for k, _ in grok.TOOLS.values()} <= set(contract.TOOL_KINDS)
    monkeypatch.delenv(grok.BIN_ENV, raising=False)
    assert grok.binary() is None                                  # npm's launcher is never the program run
    b = grok.home() / grok.BIN_PATH
    b.parent.mkdir(parents=True)
    b.write_text("")
    assert grok.binary() == str(b)
    assert json.dumps(grok.SWITCHES)                              # nothing leaves, nothing updates


def test_a_turn_past_its_budget_says_it_could_only_be_checked_at_its_end(mx):
    """Grok Build says its tokens in the prompt's reply only: the budget cannot cut the turn sooner, and that is
    said instead of passing for a turn stopped in time."""
    evs, _, p = _run(mx, "grok", "hello", env={"XAI_API_KEY": "x"}, budget_usd=0.001)
    res = evs[-1]
    assert res["stop_reason"] == "budget" and res["cost_usd"] > 0.001, (evs, p.stderr)
    assert any(e["type"] == "note" and "went past its budget" in e["text"] for e in evs), evs


def test_grok_version_never_changes_the_home_of_the_whole_server(mx, monkeypatch, tmp_path):
    """Two visits of the engines page at once ask its version in two threads: HOME stays the server's."""
    import subprocess
    import threading
    from maxxing.engines import helper
    b = tmp_path / "grok"
    b.write_text("")
    monkeypatch.setenv(grok.BIN_ENV, str(b))
    monkeypatch.setattr(helper, "_versions", {})
    home, gate, seen = os.environ.get("HOME"), threading.Barrier(2, timeout=5), []

    def run(argv, **kw):
        seen.append((os.environ.get("HOME"), (kw.get("env") or {}).get("HOME")))
        gate.wait()
        return subprocess.CompletedProcess(argv, 0, "grok 1.2.3\n", "")
    monkeypatch.setattr(helper.subprocess, "run", run)
    got: list = []
    threads = [threading.Thread(target=lambda: got.append(grok.version())) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert got == ["1.2.3", "1.2.3"] and os.environ.get("HOME") == home
    assert all(server == home and own and own != home for server, own in seen), seen


def test_a_grok_error_without_data_is_said_and_a_lost_session_still_resumes(mx, monkeypatch):
    """A JSON-RPC error without `data` (a lost session: "Path not found.") goes on as it came, no KeyError."""
    seen: list = []
    t = grok.Turn.__new__(grok.Turn)
    t.model, t.thread, t.errors = "openrouter/x-ai/grok-4", "t", []
    monkeypatch.setattr(acp.Turn, "_reply", lambda self, what, msg: seen.append((what, msg)))
    lost = {"id": 2, "error": {"code": -32603, "message": "Path not found."}}
    fail = {"id": 3, "error": {"code": -32603, "message": "Internal error"}}
    t._reply("session", lost)
    t._reply("prompt", fail)
    assert seen == [("session", lost), ("prompt", fail)]


def test_a_grok_decompression_past_its_time_is_a_failed_install(mx, monkeypatch):
    """A slow machine: the decompression times out -> (False, why), and no half-written program is left."""
    import subprocess
    system, arch = "linux", "x64"
    br = grok.home() / "npm" / "node_modules" / "@xai-official" / f"grok-{system}-{arch}" / "bin" / "grok.br"

    def npm_install(mod, spec, version_):
        br.parent.mkdir(parents=True)
        br.write_bytes(b"x")
        return True, ""

    def run(argv, **kw):
        Path(argv[-1]).write_bytes(b"half")
        raise subprocess.TimeoutExpired(argv, kw.get("timeout"))
    monkeypatch.setattr(grok.helper, "node", lambda: "node")
    monkeypatch.setattr(grok.helper, "node_version", lambda node: (22, 0, 0))
    monkeypatch.setattr(grok.helper, "machine", lambda: (system, arch))
    monkeypatch.setattr(grok.helper, "npm_install", npm_install)
    monkeypatch.setattr(grok.subprocess, "run", run)
    ok, msg = grok.install()
    out = grok.home() / grok.BIN_PATH
    assert not ok and "decompress" in msg, msg
    assert not out.exists() and not out.with_name(out.name + ".tmp").exists()


def test_grok_refusing_the_model_switch_fails_the_turn(mx):
    seen: list = []
    t = grok.Turn.__new__(grok.Turn)
    t.model, t.thread, t.errors = "xai/grok-4", "t", []
    t._fail = lambda text, close=True: seen.append(("fail", text))
    orig = acp.Turn._reply
    acp.Turn._reply = lambda self, what, msg: seen.append(("next", what))
    try:
        t._reply("before session/set_model", {"id": 4, "error": {"code": -32602, "message": "no"}})
    finally:
        acp.Turn._reply = orig
    assert seen == [("fail", "Grok Build refused to switch to the model grok-4: no")]


def test_a_web_search_is_a_web_search_for_grok_qwen_and_vibe():
    from maxxing.engines import qwen, vibe
    assert all(m.TOOLS["web_search"][0] == "web_search" for m in (grok, qwen, vibe))
