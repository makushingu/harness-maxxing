"""GitHub Copilot CLI over the shared fake ACP agent (tests/fake_acp.py, tests/fake_copilot.py): what is its own (its
environment without any GitHub variable, its homes and shared cache, the one instructions file it does not read by
itself, how it is told to ask nothing, where it says its tokens, how a provider error looks). What every engine must do
is in tests/test_engine_conformance.py."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

from maxxing.engines import contract

TESTS = Path(__file__).parent
PRICES = {"openai/gpt-4.1-mini": ("0.0000004", "0.0000016", "0.0000001")}      # prompt, completion, cache read


def _run(mx, text: str, thread: str = "t-1", env: dict | None = None,
         **spec) -> tuple[list[dict], dict, subprocess.CompletedProcess]:
    """One message through the engine's helper (a real subprocess, its fake CLI): (events, the fake's last call)."""
    store = mx["tmp"] / "fake-copilot"
    store.mkdir(exist_ok=True)
    (TESTS / "fake_copilot.py").chmod(0o755)
    prices = mx["tmp"] / "prices.json"
    prices.write_text(json.dumps({"data": [{"id": m, "pricing": {"prompt": p, "completion": c, "input_cache_read": r}}
                                           for m, (p, c, r) in PRICES.items()]}))
    start = contract.cmd_start(contract.TurnSpec(session="s", cwd=str(mx["ws"]), thread=thread, stream=False, **spec))
    p = subprocess.run([sys.executable, "-m", "maxxing.engines", "copilot"], input=start + contract.cmd_message(text),
                       cwd=mx["ws"], capture_output=True, text=True, timeout=90,
                       env={**os.environ, "MAXXING_STATE": str(mx["state"]),
                            "MAXXING_COPILOT_BIN": str(TESTS / "fake_copilot.py"), "FAKE_COPILOT_DIR": str(store),
                            "OPENROUTER_API_KEY": "sk-or-turn", "MAXXING_PRICES_URL": prices.as_uri(), **(env or {})})
    evs = [json.loads(x) for x in p.stdout.splitlines() if x.startswith("{")]
    assert all(not contract.check(e) for e in evs), [contract.check(e) for e in evs]
    try:
        call = json.loads((store / "calls.jsonl").read_text().splitlines()[-1])
    except OSError:
        call = {}
    return evs, call, p


def _kept(call: dict) -> str:
    return "".join(f.read_text(errors="replace") for f in Path(call["home"]).parent.rglob("*") if f.is_file())


def test_copilot_gets_its_model_by_environment_without_any_github_variable_and_its_own_homes(mx):
    from maxxing import engines
    assert "copilot" not in str(engines.problems())
    (mx["ws"] / "CLAUDE.md").write_text("# Folder\n\nThe codeword is MANGO.\n")
    github = {"GITHUB_TOKEN": "ghp_a", "GH_TOKEN": "gho_b", "GITHUB_PAT_OTHER": "ghp_c", "COPILOT_GITHUB_TOKEN": "t",
              "COPILOT_PROVIDER_BASE_URL": "https://elsewhere.example.com", "GH_HOST": "ghe.example.com"}
    evs, call, p = _run(mx, "hello", system="Be brief.", env=github)
    assert evs[-1]["type"] == "result" and evs[-1]["ok"], (evs, p.stderr)
    assert call["argv"] == ["--acp", "--no-auto-update", "--disable-client-telemetry", "--disable-builtin-mcps",
                            "--no-ask-user", "--secret-env-vars", "COPILOT_PROVIDER_API_KEY,COPILOT_GITHUB_TOKEN"]
    env, home = call["env"], mx["state"] / "engines" / "copilot"
    assert not [k for k in env if k.startswith(("GITHUB", "GH_"))]          # nothing that could sign it in
    assert (env["COPILOT_PROVIDER_API_KEY"], env["COPILOT_PROVIDER_BASE_URL"], env["COPILOT_MODEL"]) == (
        "sk-or-turn", "https://openrouter.ai/api/v1", "openai/gpt-4.1-mini")     # the turn's key, not the server's
    assert env["COPILOT_OFFLINE"] == "true" and env["COPILOT_AUTO_UPDATE"] == "false"
    assert env["COPILOT_TELEMETRY_DISABLED"] == "true"
    assert call["home"] == env["COPILOT_HOME"] == str(home / "homes" / "t-1" / "copilot")
    assert env["HOME"] == os.environ["HOME"]                                 # the turn's own: its tools need it
    assert env["COPILOT_CACHE_HOME"] == str(home / "cache")                  # one cache for every thread
    # the folder's CLAUDE.md is read by the CLI itself: its instructions file holds only the turn's own
    assert call["instructions"] == "Be brief."
    assert "sk-or-turn" not in _kept(call)                                   # the key is never written
    # the tokens of the turn (its input counts the cached ones), priced at list prices
    res = evs[-1]
    assert res["usage"] == {"input": 12030, "output": 40, "cache_read": 100, "cache_write": 0}
    assert res["cost_kind"] == "estimated" and res["cost_usd"] == round(12030 * 4e-7 + 100 * 1e-7 + 40 * 1.6e-6, 6)
    assert [e["type"] for e in evs].count("usage") == 1 and evs[-1]["context_window"] == 128000
    assert [e["text"] for e in evs if e["type"] == "assistant"] == ["Fake copilot answer to: hello"]


def test_copilot_is_told_to_ask_nothing_by_its_option_names_its_tools_resumes_and_says_a_lost_session(mx):
    evs, call, _ = _run(mx, "TOOL please", thread="t-a")
    assert call["config"] == {"allow_all": "on"} and call["mode"] == "default" and not call["asked"]   # never autopilot
    use = next(e for e in evs if e["type"] == "tool_use")
    assert (use["name"], use["kind"]) == ("create", "write") and use["paths"] == [str(mx["ws"] / "fake.txt")]
    assert use["input"]["file_path"].endswith("fake.txt") and use["input"]["content"] == "hi\n"
    done = next(e for e in evs if e["type"] == "tool_result")
    assert done["text"] == "Wrote 3 bytes"                                   # its text, not its envelope with a diff
    evs, call, _ = _run(mx, "SHELL: echo shell-ok", thread="t-a", fresh=False)
    use = next(e for e in evs if e["type"] == "tool_use")
    assert call["loaded"] and (use["name"], use["kind"], use["input"]["command"]) == ("bash", "shell", "echo shell-ok")
    (mx["tmp"] / "fake-copilot" / "forget").write_text("")
    evs, _, p = _run(mx, "again", thread="t-a", fresh=False)
    assert p.returncode == 1 and "thread lost" in p.stderr and not evs


def test_a_short_internal_call_of_copilot_is_not_told_to_ask_nothing_so_it_is_refused(mx):
    (mx["ws"] / "CLAUDE.md").write_text("# Folder\n\nThe codeword is MANGO.\n")
    evs, call, _ = _run(mx, "TOOL please", ephemeral=True, only_kinds=[], instructions="Title only.")
    assert call["config"] == {} and call["asked"] and call["allowed"] is False and not (mx["ws"] / "fake.txt").exists()
    assert call["instructions"] == "Title only." and not Path(call["home"]).parent.exists()    # nothing left behind
    assert (mx["state"] / "engines" / "copilot" / "cache").is_dir()                          # but the shared cache


def test_a_provider_error_of_copilot_is_an_error_not_an_answer(mx):
    evs, _, p = _run(mx, "hello", env={"FAKE_COPILOT_ERROR": "1"})
    res = evs[-1]
    assert not res["ok"] and res["stop_reason"] == "error" and p.returncode == 1
    assert res["errors"] == ["Authentication failed with provider (HTTP 401)."]
    assert not any("Retrying" in e.get("text", "") for e in evs)             # its "Info:" notices are not the answer
    assert any(e.get("error") == "copilot" for e in evs if e["type"] == "assistant")
    evs, _, _ = _run(mx, "hello", thread="t-ok")                              # the same words in the model's own text
    assert evs[-1]["ok"] and not evs[-1].get("errors")


def test_copilot_without_a_key_does_not_start_a_session(mx):
    evs, _, p = _run(mx, "hello", env={"OPENROUTER_API_KEY": ""})
    assert not evs[-1]["ok"] and "Authentication required" in "".join(evs[-1]["errors"])


def test_a_copilot_mcp_tool_with_a_command_is_not_a_shell():
    from maxxing.engines import copilot
    t = copilot.Turn.__new__(copilot.Turn)
    t.mcp = {"harness-devices": {}}
    up = {"title": "harness-devices-run", "kind": "other", "rawInput": {"command": "ls"}}
    assert t.name_of(up) == "harness-devices-run"
    assert t.tool("harness-devices-run", "other", up["rawInput"]) == ("mcp", {"command": "ls"}, "harness-devices")
    assert t.name_of({"title": "Run ls", "kind": "execute", "rawInput": {"command": "ls"}}) == "bash"
