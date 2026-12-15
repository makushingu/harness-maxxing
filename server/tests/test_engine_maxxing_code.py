"""Maxxing Code (engines/maxxing_code.py) through its helper and its fake CLI (tests/fake_maxxing_code.py): what is its
own - its home per thread, the settings Harness writes there (deny rules, the trusted folder), the model and the mode
in `_meta`, the tokens and dollars it reports, its questions. What every engine must do: test_engine_conformance.py."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

from maxxing.engines import contract, maxxing_code as mc

TESTS = Path(__file__).parent


def _run(mx, text: str, thread: str = "t-1", key: tuple[str, str] = ("OPENROUTER_API_KEY", "sk-or-turn"),
         **spec) -> tuple[list[dict], dict, subprocess.CompletedProcess]:
    """One message through the helper (a real subprocess, the fake CLI): (events, the fake's last call, process)."""
    store = mx["tmp"] / "fake-mxcode"
    store.mkdir(exist_ok=True)
    (TESTS / "fake_maxxing_code.py").chmod(0o755)
    spec.setdefault("model", "openrouter/test/model")
    start = contract.cmd_start(contract.TurnSpec(session="s", cwd=str(mx["ws"]), thread=thread, stream=False, **spec))
    env = {k: v for k, v in os.environ.items() if k not in ("OPENROUTER_API_KEY", "GEMINI_API_KEY")}
    p = subprocess.run([sys.executable, "-m", "maxxing.engines", "maxxing-code"],
                       input=start + contract.cmd_message(text), cwd=mx["ws"], capture_output=True, text=True,
                       timeout=90, env={**env, "MAXXING_STATE": str(mx["state"]), key[0]: key[1],
                                        "MAXXING_CODE_BIN": str(TESTS / "fake_maxxing_code.py"),
                                        "FAKE_MXCODE_DIR": str(store), "MAXXING_CODE_MODEL": "server/model"})
    evs = [json.loads(x) for x in p.stdout.splitlines() if x.startswith("{")]
    assert all(not contract.check(e) for e in evs), [contract.check(e) for e in evs]
    try:
        call = json.loads((store / "calls.jsonl").read_text().splitlines()[-1])
    except OSError:
        call = {}
    return evs, call, p


def test_a_turn_gets_its_model_and_mode_by_meta_its_own_home_and_reports_its_cost(mx):
    (mx["ws"] / "CLAUDE.md").write_text("# Folder\n\nThe codeword is MANGO.\n")
    evs, call, p = _run(mx, "hello", system="Be brief.")
    res = evs[-1]
    assert res["type"] == "result" and res["ok"], (evs, p.stderr)
    assert call["argv"] == ["acp"] and call["meta"] == {"maxxing-code": {"model": "openrouter/test/model",
                                                                          "mode": "bypass"}}
    assert call["yolo"] and not call["loaded"]
    assert call["home"] == str(mx["state"] / "engines" / "maxxing-code" / "homes" / "t-1")
    assert "MAXXING_CODE_MODEL" not in call["env"]                    # never a model of the server's environment
    # the folder's CLAUDE.md is its own to read (memory: native): only the turn's instructions are written
    assert "Be brief." in call["instructions"] and "MANGO" not in call["instructions"]
    settings = json.loads(call["files"]["settings.json"])
    assert settings["trustedFolders"] == [str(mx["ws"].resolve())] and settings["permissions"]["deny"] == []
    # what it reports: the tokens of each model call and the dollars, the turn's total as the reference
    assert res["cost_kind"] == "reported" and res["cost_usd"] == 0.0015
    assert res["usage"] == {"input": 11130, "output": 40, "cache_read": 1000, "cache_write": 0}
    assert res["context_window"] == 180000 and res["model"] == "openrouter/test/model"
    assert [e["type"] for e in evs] == ["init", "thinking", "assistant", "usage", "result"]


def test_it_goes_on_in_its_session_and_a_lost_one_is_said_before_any_event(mx):
    _run(mx, "hello", thread="t-a")
    evs, call, _ = _run(mx, "again", thread="t-a", fresh=False)
    assert call["loaded"] and evs[-1]["ok"] and call["meta"]["maxxing-code"]["mode"] == "bypass"
    assert [e["text"] for e in evs if e["type"] == "assistant"] == ["Fake mxcode answer to: again"]
    (mx["tmp"] / "fake-mxcode" / "forget").write_text("")
    evs, _, p = _run(mx, "more", thread="t-a", fresh=False)
    from maxxing import engines
    assert not evs and engines.driver("maxxing-code").start_failure(p.returncode, p.stderr, []) == "thread_lost"


def test_deny_rules_are_written_in_its_words_and_a_shell_rule_keeps_the_folder_untrusted(mx):
    policy = contract.Policy(deny=["read(/srv/secret/**)", "edit(/srv/site/**)", "Bash(rm -rf:*)", "mcp(github)",
                                   "fetch(domain:example.com)", "Agent"])
    evs, call, _ = _run(mx, "hello", policy=policy, tools_off=["web_search", "mcp__notes__delete"])
    settings = json.loads(call["files"]["settings.json"])
    assert settings["permissions"]["deny"] == ["WebSearch", "mcp__notes__delete", "Read(//srv/secret/**)",
                                               "Edit(//srv/site/**)", "Bash(rm -rf:*)", "mcp__github",
                                               "WebFetch(domain:example.com)", "Task"]
    assert "trustedFolders" not in settings      # a folder's tool runs a command no shell rule would see
    assert evs[-1]["ok"]


def test_what_it_has_no_rule_for_is_refused_and_an_agents_own_rules_too():
    from maxxing import engines
    d = engines.driver("maxxing-code")
    assert d.unenforceable(["search"], ["shell(git push:*)", "TodoWrite", "read(/x/**)"]) == ["search"]
    assert engines.unsupported("maxxing-code", tools=([], ["shell(git push:*)"])) == ""     # applied outside Sandbox
    assert "own rules" in engines.unsupported("maxxing-code", agent=True, guard=True)
    assert d.enforces(walled=False)["deny"] == "native" and d.enforces(walled=False)["walled"] == "none"
    assert d.enforces()["walled"] == "walls"


def test_a_question_is_never_answered_for_the_user(mx):
    evs, call, _ = _run(mx, "ASK me")
    assert call["question"] == {"outcome": "cancelled"} and evs[-1]["ok"]


def test_a_short_internal_call_opens_in_an_empty_folder_asks_and_keeps_nothing(mx):
    evs, call, _ = _run(mx, "TOOL please", ephemeral=True, only_kinds=[], instructions="Title only.")
    assert call["meta"]["maxxing-code"]["mode"] == "default" and call["asked"] and call["allowed"] is False
    assert not (mx["ws"] / "fake.txt").exists()
    assert call["instructions"] == "Title only."
    assert "trustedFolders" not in json.loads(call["files"]["settings.json"])
    assert not Path(call["home"]).exists()


def test_a_gemini_key_model_is_named_as_it_knows_it(mx):
    _, call, _ = _run(mx, "hello", model="gemini/gemini-3.8-flash", key=("GEMINI_API_KEY", "g-turn"))
    assert call["meta"]["maxxing-code"]["model"] == "google/gemini-3.8-flash"


def test_a_provider_error_and_an_answer_cut_short_are_said(mx):
    evs, _, p = _run(mx, "FAIL now")
    assert not evs[-1]["ok"] and "Incorrect API key" in evs[-1]["errors"][0] and p.returncode == 1
    evs, _, _ = _run(mx, "NOEND", thread="t-2")
    assert not evs[-1]["ok"] and "without a result" in evs[-1]["errors"][0]


def test_install_state_and_the_tested_version(mx, monkeypatch):
    from maxxing import config, vault
    monkeypatch.setattr(mc, "version_of_binary", lambda: None)
    assert mc.info(config.load_config(), set()) == {"installed": None, "pinned": mc.PIN, "needs": ["install", "key"]}
    vault.put("MY_OPENROUTER", "sk-or-test")
    config.update_config(providers={"openrouter": {"key": "MY_OPENROUTER"}})
    monkeypatch.setattr(mc, "version_of_binary", lambda: "0.4.0")       # older than tested: Install is offered
    assert mc.info(config.load_config(), set()) == {"installed": "0.4.0", "pinned": mc.PIN, "needs": []}
    monkeypatch.setattr(mc, "version_of_binary", lambda: "0.7.2")       # updated by itself: nothing to install
    assert mc.info(config.load_config(), set())["pinned"] == "0.7.2"


def test_its_providers_are_key_providers_harness_lists():
    from maxxing import providers
    ids = {p["id"] for p in providers.KEY_PROVIDERS}
    assert set(mc.PROVIDERS) <= ids
    assert {p["id"] for p in providers.for_engine("maxxing-code")} == set(mc.PROVIDERS)


# ---- at the level of Claude Code: pictures, effort, inject, sub-agents, approvals, questions, plan mode -----------
def _approval_file(mx, timeout: int = 30) -> tuple[Path, Path]:
    """The MCP config of Harness's approval server (as runner.approval_config writes it) and its folder."""
    folder = mx["tmp"] / "approvals"
    f = mx["tmp"] / "approval.json"
    f.write_text(json.dumps({"mcpServers": {"maxxing-approval": {
        "type": "stdio", "command": sys.executable, "args": ["-I", "approval_mcp.py"],
        "env": {"MAXXING_APPROVAL_DIR": str(folder), "MAXXING_SESSION": "s", "MAXXING_AGENT_PATH": "",
                "MAXXING_APPROVAL_TIMEOUT": str(timeout)}}}}))
    return f, folder


def _answering(folder: Path, status: str, message: str = ""):
    """A thread that answers the first approval request written in `folder` like the user's Allow / Deny; the
    request it saw is kept in the returned list."""
    import threading
    import time
    seen: list = []

    def run() -> None:
        end = time.time() + 60
        while time.time() < end:
            for f in folder.glob("*.json") if folder.is_dir() else []:
                d = json.loads(f.read_text() or "{}")
                if d.get("status") == "pending":
                    seen.append(d)
                    f.write_text(json.dumps({**d, "status": status, "message": message}))
                    return
            time.sleep(0.1)
    threading.Thread(target=run, daemon=True).start()
    return seen


def test_attached_pictures_go_as_image_blocks_only_from_the_turns_folder(mx):
    (mx["ws"] / "attachments").mkdir()
    pic = mx["ws"] / "attachments" / "shot.png"
    pic.write_bytes(b"\x89PNG\r\n\x1a\nfake")
    out = mx["tmp"] / "elsewhere.jpg"
    out.write_bytes(b"\xff\xd8\xfffake")
    text = f"what is it?\n\nAttached files:\n- {pic}\n- {out}\n- {mx['ws'] / 'notes.txt'}"
    evs, call, _ = _run(mx, text)
    assert evs[-1]["ok"] and call["blocks"] == ["text", "image"] and call["images"] == ["image/png"]
    _, call, _ = _run(mx, "no pictures", thread="t-2")
    assert call["blocks"] == ["text"]


def test_the_effort_goes_with_the_session(mx):
    _, call, _ = _run(mx, "hello", effort="max")
    assert call["meta"]["maxxing-code"]["effort"] == "max"
    _, call, _ = _run(mx, "hello", thread="t-2", effort="xhigh")      # a level it does not have: the nearest
    assert call["meta"]["maxxing-code"]["effort"] == "high"
    _, call, _ = _run(mx, "hello", thread="t-3")
    assert "effort" not in call["meta"]["maxxing-code"]
    assert mc.CAPS["effort"] == ["low", "medium", "high", "max"]


def test_a_message_written_during_the_turn_is_added_to_it(mx):
    import time
    store = mx["tmp"] / "fake-mxcode"
    store.mkdir(exist_ok=True)
    start = contract.cmd_start(contract.TurnSpec(session="s", cwd=str(mx["ws"]), thread="t-i", stream=True,
                                                 model="openrouter/test/model"))
    env = {**os.environ, "MAXXING_STATE": str(mx["state"]), "OPENROUTER_API_KEY": "sk-or-turn",
           "MAXXING_CODE_BIN": str(TESTS / "fake_maxxing_code.py"), "FAKE_MXCODE_DIR": str(store)}
    p = subprocess.Popen([sys.executable, "-m", "maxxing.engines", "maxxing-code"], stdin=subprocess.PIPE,
                         stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, cwd=mx["ws"], env=env)
    p.stdin.write(start + contract.cmd_message("WAIT for more"))
    p.stdin.flush()
    end = time.time() + 30
    while not (store / "calls.jsonl").exists() and time.time() < end:
        time.sleep(0.05)
    p.stdin.write(contract.cmd_message("and paint it blue"))
    p.stdin.flush()
    out, err = p.communicate(timeout=60)
    evs = [json.loads(x) for x in out.splitlines() if x.startswith("{")]
    assert [e["type"] for e in evs].count("result") == 1 and evs[-1]["ok"], (evs, err)
    assert [e["text"] for e in evs if e["type"] == "assistant"] == ["Done, with: and paint it blue"]
    calls = [json.loads(x) for x in (store / "calls.jsonl").read_text().splitlines()]
    assert len({c["prompt"] for c in calls}) == 1                         # one turn: no second prompt of its own


def test_a_message_the_turn_refused_runs_next_and_is_said(mx):
    """The agent answered the message written during the turn with an error: it was dropped without a word."""
    import time
    store = mx["tmp"] / "fake-mxcode-r"
    store.mkdir(exist_ok=True)
    start = contract.cmd_start(contract.TurnSpec(session="s", cwd=str(mx["ws"]), thread="t-r", stream=True,
                                                 model="openrouter/test/model"))
    env = {**os.environ, "MAXXING_STATE": str(mx["state"]), "OPENROUTER_API_KEY": "sk-or-turn",
           "MAXXING_CODE_BIN": str(TESTS / "fake_maxxing_code.py"), "FAKE_MXCODE_DIR": str(store)}
    p = subprocess.Popen([sys.executable, "-m", "maxxing.engines", "maxxing-code"], stdin=subprocess.PIPE,
                         stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, cwd=mx["ws"], env=env)
    p.stdin.write(start + contract.cmd_message("WAIT for more"))
    p.stdin.flush()
    end = time.time() + 30
    while not (store / "calls.jsonl").exists() and time.time() < end:
        time.sleep(0.05)
    p.stdin.write(contract.cmd_message("REFUSE this one"))
    p.stdin.flush()
    out, err = p.communicate(timeout=60)
    evs = [json.loads(x) for x in out.splitlines() if x.startswith("{")]
    assert any(e["type"] == "note" and "did not take the message" in e["text"] for e in evs), (evs, err)
    calls = [json.loads(x) for x in (store / "calls.jsonl").read_text().splitlines()]
    assert calls[-1]["prompt"] == "REFUSE this one", calls                # run as the next message


def test_stop_cuts_a_message_that_outlived_the_first_prompt(mx):
    """The first prompt of the turn ended while the message written during it was still being worked on: Stop (or
    the budget) did nothing, the turn was already "ended"."""
    import time
    store = mx["tmp"] / "fake-mxcode-h"
    store.mkdir(exist_ok=True)
    start = contract.cmd_start(contract.TurnSpec(session="s", cwd=str(mx["ws"]), thread="t-h", stream=True,
                                                 model="openrouter/test/model"))
    env = {**os.environ, "MAXXING_STATE": str(mx["state"]), "OPENROUTER_API_KEY": "sk-or-turn",
           "MAXXING_CODE_BIN": str(TESTS / "fake_maxxing_code.py"), "FAKE_MXCODE_DIR": str(store)}
    p = subprocess.Popen([sys.executable, "-m", "maxxing.engines", "maxxing-code"], stdin=subprocess.PIPE,
                         stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, cwd=mx["ws"], env=env)
    p.stdin.write(start + contract.cmd_message("WAIT for more"))
    p.stdin.flush()
    calls = store / "calls.jsonl"

    def records() -> list[dict]:
        return [json.loads(x) for x in calls.read_text().splitlines()] if calls.exists() else []
    end = time.time() + 30
    while not records() and time.time() < end:
        time.sleep(0.05)
    p.stdin.write(contract.cmd_message("HANG on this"))
    p.stdin.flush()
    while not any(c.get("late") for c in records()) and time.time() < end:
        time.sleep(0.05)
    time.sleep(0.3)                                    # the first prompt's reply is read: the turn is "ended"
    p.stdin.write(contract.cmd_interrupt())
    p.stdin.flush()
    p.communicate(timeout=60)
    assert records()[-1]["late"] == "cancelled", records()


def test_the_topics_agents_become_its_sub_agent_types(mx):
    subs = {"reviewer": {"description": "Reviewer: reads\nthe diff", "prompt": "Review the change.",
                         "tools": ["Read", "Grep", "Bash(git diff:*)", "mcp__x__y"], "model": "openrouter/a/b"},
            "writer": {"description": "Writer", "prompt": "Write.", "model": "sonnet"}}
    _, call, _ = _run(mx, "hello", subagents=subs)
    agents = Path(call["home"]) / "agents"
    r = (agents / "reviewer.md").read_text()
    assert r.startswith("---\nname: reviewer\ndescription: Reviewer: reads the diff\n")
    assert "tools: read, grep, glob, bash\n" in r and "model: openrouter/a/b\n" in r and r.endswith("Review the change.\n")
    assert "model:" not in (agents / "writer.md").read_text() and "tools:" not in (agents / "writer.md").read_text()
    _run(mx, "again", fresh=False)                                       # turned off since: gone
    assert not agents.exists()


def test_mode_ask_asks_the_user_through_harness_approvals(mx):
    cfg, folder = _approval_file(mx)
    seen = _answering(folder, "allow")
    evs, call, p = _run(mx, "TOOL please", mode="default", approval_tool="mcp__maxxing-approval__approve",
                        mcp_configs=[str(cfg)])
    assert call["meta"]["maxxing-code"]["mode"] == "default" and call["asked"] and call["allowed"] is True, p.stderr
    assert (mx["ws"] / "fake.txt").exists() and evs[-1]["ok"]
    assert seen[0]["tool"] == "write" and seen[0]["tool_kind"] == "write" and seen[0]["session"] == "s"
    assert not any(s.get("name") == "maxxing-approval" for s in call["servers"])    # never one of its tools
    (mx["ws"] / "fake.txt").unlink()
    _answering(folder, "deny", "not now")
    _, call, _ = _run(mx, "TOOL please", thread="t-2", mode="default", approval_tool="mcp__maxxing-approval__approve",
                      mcp_configs=[str(cfg)])
    assert call["allowed"] is False and not (mx["ws"] / "fake.txt").exists()


def test_a_mode_that_asks_without_anybody_to_answer_refuses(mx, monkeypatch):
    monkeypatch.setenv("MAXXING_SANDBOX_WRITABLE", str(mx["tmp"] / "fake-mxcode"))      # its calls, from the walls
    _, call, _ = _run(mx, "TOOL please", mode="acceptEdits")
    assert call["meta"]["maxxing-code"]["mode"] == "accept-edits" and call["allowed"] is False
    evs, call, p = _run(mx, "TOOL please", thread="t-2", mode="acceptEdits",
                      policy=contract.Policy(walled=True, write=[str(mx["ws"])]))
    assert call["meta"]["maxxing-code"]["mode"] == "bypass", (evs, p.stderr)              # inside Harness's walls: asks nothing


def test_pre_allowed_tools_are_written_as_its_allow_rules_but_never_in_plan_mode(mx):
    _, call, _ = _run(mx, "hello", mode="default", tools_free=["Bash(npm test:*)", "mcp(maxxing-browser)"],
                      policy=contract.Policy(allow=["edit(src/**)"]))
    perms = json.loads(call["files"]["settings.json"])["permissions"]
    assert perms["allow"] == ["Bash(npm test:*)", "mcp__maxxing-browser", "Edit(src/**)"]
    _, call, _ = _run(mx, "hello", thread="t-2", mode="plan", tools_free=["Bash(npm test:*)"])
    assert "allow" not in json.loads(call["files"]["settings.json"])["permissions"]


def test_a_question_is_asked_and_the_answer_named_in_the_reason_is_picked(mx):
    cfg, folder = _approval_file(mx)
    seen = _answering(folder, "deny", "blue")
    evs, call, _ = _run(mx, "ASK me", mode="default", approval_tool="mcp__maxxing-approval__approve",
                        mcp_configs=[str(cfg)])
    assert call["question"] == {"outcome": "selected", "optionId": "answer-1"} and evs[-1]["ok"]
    assert seen[0]["tool_kind"] == "ask_user" and seen[0]["input"]["options"] == ["Red", "Blue"]
    assert seen[0]["input"]["question"] == "Which one?"


def test_a_plan_mode_turn_ends_with_its_plan_as_the_answer(mx):
    evs, call, _ = _run(mx, "PLAN it", mode="plan")
    assert call["meta"]["maxxing-code"]["mode"] == "plan" and call["plan"] == {"outcome": "cancelled"}
    res = evs[-1]
    assert res["ok"] and res["stop_reason"] != "interrupted"
    assert "1. Do it" in [e["text"] for e in evs if e["type"] == "assistant"]
    assert any(e["type"] == "tool_use" and e["kind"] == "plan" for e in evs)


def test_its_row_is_at_the_level_of_claude_code():
    from maxxing import engines
    mine, claude = engines.caps("maxxing-code"), engines.caps("claude-code")
    for k in ("inject", "aside", "plan_mode", "approvals", "images", "subagents", "ask_user", "steer", "resume"):
        assert mine[k] == claude[k] is True, k
    assert set(mine["modes"]) == set(claude["modes"])
    for m in ("default", "acceptEdits", "plan"):
        assert engines.unsupported("maxxing-code", mode=m) == ""
    assert engines.unsupported("maxxing-code", plan=True, approvals=True) == ""


def test_a_side_question_reads_a_copy_of_the_thread_and_writes_nothing_to_it(mx, monkeypatch):
    monkeypatch.setenv("MAXXING_CODE_BIN", str(TESTS / "fake_maxxing_code.py"))
    store = mx["tmp"] / "fake-mxcode"
    monkeypatch.setenv("FAKE_MXCODE_DIR", str(store))
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-turn")
    _run(mx, "hello", thread="t-s")
    home = mx["state"] / "engines" / "maxxing-code" / "homes" / "t-s"
    before = {f.name: f.read_text() for f in (home / "sessions").iterdir()}
    from maxxing import engines
    res = engines.driver("maxxing-code").fork_ask("t-s", "what did I say?", cwd=str(mx["ws"]),
                                                  model="openrouter/test/model", timeout=60)
    assert res["ok"] and res["text"] == "Fake mxcode answer to: what did I say?", res
    assert res["cost"] == 0.0015
    fork = json.loads((store / "forks.jsonl").read_text().splitlines()[-1])
    assert fork["from"] + ".json" in before and fork["home"] != str(home)              # forked in a home of its own
    call = json.loads((store / "calls.jsonl").read_text().splitlines()[-1])
    assert call["meta"]["maxxing-code"]["mode"] == "plan" and call["cwd"] == str(mx["ws"])
    assert {f.name: f.read_text() for f in (home / "sessions").iterdir()} == before     # the thread untouched
    assert not Path(fork["home"]).exists()                                  # nothing kept
    gone = engines.driver("maxxing-code").fork_ask("t-none", "x", cwd=str(mx["ws"]), timeout=60)
    assert not gone["ok"] and engines.driver("maxxing-code").start_failure(1, gone["error"], []) == "thread_lost"


def test_a_side_question_on_a_version_that_cannot_fork_says_to_update(mx, monkeypatch):
    from maxxing import engines
    monkeypatch.setattr(mc, "version_of_binary", lambda: "0.5.1")
    res = engines.driver("maxxing-code").fork_ask("t-1", "x", cwd=str(mx["ws"]))
    assert not res["ok"] and "0.6.0" in res["error"] and "maxxing-code update" in res["error"]
