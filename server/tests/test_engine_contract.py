"""The engine contract (engines/contract.py): the events, their check, the journal reader and Claude Code's translation."""
import json
import os
import time
from pathlib import Path

import pytest

from maxxing.engines import claude_code, contract as C
from maxxing.sessions import journal, normalize


def _line(**ev):
    return json.dumps(ev)


ASSISTANT = {"type": "assistant", "message": {"id": "msg_1", "model": "claude-sonnet-5", "content": [
    {"type": "thinking", "thinking": "let me look", "signature": "x"},
    {"type": "text", "text": "Reading."},
    {"type": "tool_use", "id": "tu1", "name": "Edit", "input": {"file_path": "/w/a.py", "old_string": "a", "new_string": "b"}},
    {"type": "tool_use", "id": "tu2", "name": "mcp__maxxing-browser__click", "input": {"uid": "3"}}],
    "usage": {"input_tokens": 10, "output_tokens": 5, "cache_read_input_tokens": 100, "cache_creation_input_tokens": 20}}}
RESULT = {"type": "result", "subtype": "success", "is_error": False, "duration_ms": 1200, "result": "Done.",
          "total_cost_usd": 0.5, "usage": {"input_tokens": 10, "output_tokens": 5, "cache_read_input_tokens": 100,
                                           "cache_creation_input_tokens": 20},
          "modelUsage": {"claude-sonnet-5": {"costUSD": 0.4, "contextWindow": 200000},
                         "claude-haiku-5": {"costUSD": 0.1, "contextWindow": 200000}}}


def test_every_event_of_claude_code_is_a_valid_event():
    s = claude_code.ClaudeStream()
    lines = [
        {"type": "system", "subtype": "init", "model": "claude-sonnet-5", "cwd": "/w", "mcp_servers": [
            {"name": "claude.ai Gmail", "status": "connected"}, {"name": "maxxing-browser"}]},
        ASSISTANT,
        {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "tu1", "content": "ok"}]}},
        {"type": "system", "subtype": "task_started", "task_id": "t1", "task_type": "local_bash", "is_backgrounded": True,
         "description": "npm run dev"},
        {"type": "system", "subtype": "background_tasks_changed", "tasks": [{"task_id": "t1"}]},
        {"type": "system", "subtype": "task_notification", "task_id": "t1", "status": "completed", "summary": "ok"},
        {"type": "system", "subtype": "api_retry", "attempt": 1, "max_retries": 3, "error": "overloaded"},
        {"type": "rate_limit_event", "rate_limit_info": {"unifiedWindows": {}}},
        {"type": "control_request", "request_id": "r1", "request": {"subtype": "can_use_tool", "tool_name": "Bash",
                                                                      "input": {"command": "ls"}}},
        RESULT,
    ]
    out = [e for ln in lines for e in s.feed(json.dumps(ln))]
    assert [C.check(e) for e in out] == [""] * len(out)
    types = [e["type"] for e in out]
    assert types == ["init", "usage", "thinking", "assistant", "tool_use", "tool_use", "tool_result", "task", "tasks",
                     "task", "note", "limits", "ask", "result"]
    init, edit, click, use, res = out[0], out[4], out[5], out[1], out[-1]
    assert init["engine"] == "claude-code" and init["_connectors"] == ["claude.ai Gmail"]
    assert (edit["kind"], edit["paths"], edit["summary"]) == ("edit", ["/w/a.py"], "Edit /w/a.py")
    assert (click["kind"], click["server"]) == ("mcp", "maxxing-browser")
    assert (use["model"], C.context_of(use)) == ("claude-sonnet-5", 130)
    assert res["ok"] and res["stop_reason"] == "done" and res["thread_cost_total"] == 0.5 and "cost_usd" not in res
    assert res["model"] == "claude-sonnet-5" and res["context_window"] == 200000 and res["final_text"] == "Done."
    assert res["usage"] == {"input": 10, "output": 5, "cache_read": 100, "cache_write": 20}


def test_the_usage_of_a_message_is_given_once_and_sub_agents_only_give_their_tools():
    s = claude_code.ClaudeStream()
    a = s.feed(json.dumps(ASSISTANT)) + s.feed(json.dumps(ASSISTANT))
    assert [e["type"] for e in a].count("usage") == 1
    sub = s.feed(json.dumps({**ASSISTANT, "parent_tool_use_id": "tu9"}))
    assert [(e["type"], e.get("sub")) for e in sub] == [("tool_use", True), ("tool_use", True)]


def test_a_failed_turn_and_a_turn_claude_started_itself():
    r = claude_code.translate({"type": "result", "subtype": "error_max_budget_usd", "is_error": True, "errors": ["over"]})[0]
    assert (r["ok"], r["stop_reason"], r["errors"]) == (False, "budget", ["over"])
    auto = claude_code.translate({**RESULT, "origin": {"kind": "task-notification"}})[0]
    assert auto["auto"] is True and "auto" not in claude_code.translate(RESULT)[0]


def test_check_refuses_what_is_not_an_event():
    assert C.check({"type": "assistant", "text": "x"}) == "v must be 2"
    assert C.check(C.ev("tool_use", id="1", name="X", kind="nope", input={}, summary="")) == "tool_use.kind 'nope'"
    assert C.check(C.ev("nope")) == "unknown type 'nope'"
    assert C.loads("not json") is None and C.loads(json.dumps(C.ev("assistant", text="hi")))["text"] == "hi"
    assert C.check(C.result(True, cost_usd=0.1)) == "" and C.check(C.result(False, cost_kind="none", errors=["x"])) == ""
    assert C.tool_use("1", "weird", "nope")["kind"] == "other"


def test_the_journal_reads_both_formats_the_same_way():
    old = [_line(type="mx_user", text="hi", at=1.0), json.dumps({**ASSISTANT, "mx_at": 2.0}),
           json.dumps({**RESULT, "mx_turn_cost": 0.2, "mx_at": 3.0}),
           _line(type="mx_done", code=0, at=3.1)]
    s = claude_code.ClaudeStream()
    new = [old[0]] + [json.dumps({**e, "at": 2.0}) for e in s.feed(json.dumps(ASSISTANT))] + \
          [json.dumps({**s.feed(json.dumps(RESULT))[0], "cost_usd": 0.2, "at": 3.0}), old[-1]]

    def strip(evs):
        return [{k: v for k, v in e.items() if k != "at"} for e in evs]
    assert strip(journal.events(old)) == strip(journal.events(new))
    assert [e["type"] for e in journal.events(old, ("result", "usage"))] == ["usage", "result"]
    assert [e["type"] for e in journal.events(new, ("mx_done",))] == ["mx_done"]
    # what the API serves: the same events for both, `usage` and the stored-only keys of a result left out
    a, b = normalize.normalize_lines(old), normalize.normalize_lines(new)
    assert [e["type"] for e in a] == ["user", "thinking", "assistant", "tool_use", "tool_use", "result"]
    assert a == b
    assert a[-1]["cost_usd"] == 0.2 and "final_text" not in a[-1] and "v" not in a[-1]


def test_the_drivers_commands_of_claude_code():
    d = claude_code.Driver()
    assert json.loads(d.encode_message("hi"))["message"]["content"][0]["text"] == "hi"
    assert json.loads(d.encode_interrupt())["request"] == {"subtype": "interrupt"}
    ask = {"id": "r1", "input": {"command": "ls"}}
    assert json.loads(d.encode_answer(ask, True))["response"]["response"] == {"behavior": "allow",
                                                                             "updatedInput": {"command": "ls"}}
    assert json.loads(d.encode_answer(ask, False, "no"))["response"]["response"] == {"behavior": "deny", "message": "no"}
    assert d.start_failure(1, "No conversation found with session ID: x", []) == "thread_lost"
    assert d.start_failure(1, "Error: Session ID abc is already in use.", []) == "thread_exists"
    assert d.start_failure(1, "boom", []) == ""


# ---- tool rules ------------------------------------------------------------------------------------------------
def test_rules_parse_neutral_and_native_rules():
    from maxxing.engines import rules
    assert rules.parse("shell(git push:*)") == ("shell", "git push:*", False)
    assert rules.parse("web_search") == ("web_search", "", False)
    assert rules.parse("mcp(github)") == ("mcp", "github", False)
    assert rules.parse("Bash(npm test:*)") == ("shell", "npm test:*", True)             # native: its kind is known
    assert rules.parse("Grep") == ("search", "", True)
    assert rules.parse("mcp__github__create_issue") == ("mcp", "github/create_issue", True)
    assert rules.parse("mcp__github") == ("mcp", "github", True)
    assert rules.parse("Unheard(x)") == ("other", "x", True)
    assert rules.parse("not a rule!") == ("", "", False) and rules.parse("") == ("", "", False)
    assert rules.mcp_servers(["mcp(a)", "mcp__b", "mcp(c/tool)", "shell"]) == {"a", "b"}
    assert rules.kinds(["shell", "read(/x/**)", "edit"]) == {"shell", "edit"}


def test_claude_code_writes_every_kind_of_rule_in_its_own_words():
    n = claude_code.native_rules
    assert n("shell(git push:*)") == ["Bash(git push:*)"] and n("shell") == ["Bash"]
    assert n("read(/etc/passwd)") == ["Read(//etc/passwd)"]                        # an absolute path gets a second slash
    assert n("edit(/srv/site/**)") == ["Edit(//srv/site/**)"] and n("write(/a/b)") == ["Write(//a/b)"]
    assert n("edit(relative/**)") == ["Edit(relative/**)"]                         # not absolute: as it is
    assert n("search") == ["Grep", "Glob"] and n("search(src/**)") == ["Grep(src/**)", "Glob(src/**)"]
    assert n("fetch(domain:example.com)") == ["WebFetch(domain:example.com)"] and n("web_search") == ["WebSearch"]
    assert n("subagent") == ["Agent"] and n("todo") == ["TodoWrite"] and n("ask_user") == ["AskUserQuestion"]
    assert n("mcp(github)") == ["mcp__github"] and n("mcp(github/create_issue)") == ["mcp__github__create_issue"]
    assert n("mcp()") == []
    for native in ("Bash(rm -rf /*)", "Read(//etc/**)", "mcp__srv__tool", "Agent", "WebFetch(domain:a.b)"):
        assert n(native) == [native]                                              # a rule in its own words: untouched
    assert n("") == []
    assert claude_code._native_all(["shell", "search", "shell", "Grep"]) == ["Bash", "Grep", "Glob"]


def test_a_policy_merges_rules_and_the_walls_of_the_one_on_top():
    base = C.Policy(deny=["edit(/a/**)", "read(/s)"], allow=["shell(ls:*)"], guard="a/b")
    walls = C.Policy(deny=["read(/s)", "shell(rm:*)"], walled=True, write=["/w"], hidden=["/home"], read=["/home/bin"],
                     network=["example.com"], retry_outside=True, auto_shell=False, outside=["maxxing"])
    out = base.merged(walls)
    assert out.deny == ["edit(/a/**)", "read(/s)", "shell(rm:*)"] and out.allow == ["shell(ls:*)"] and out.guard == "a/b"
    assert out.walled and out.write == ["/w"] and out.hidden == ["/home"] and out.network == ["example.com"]
    assert out.retry_outside and not out.auto_shell and out.outside == ["maxxing"]
    assert base.deny == ["edit(/a/**)", "read(/s)"] and not base.walled          # nobody is changed in place
    plain = C.Policy(deny=["web_search"]).merged(base)
    assert not plain.walled and plain.deny == ["web_search", "edit(/a/**)", "read(/s)"]   # no walls on top: none
    assert base.merged(None) is base
    assert C.Policy.from_json(walls.to_json()) == walls and C.Policy.from_json(None) == C.Policy()


def test_policy_settings_of_a_walled_policy_is_claude_codes_settings_object(monkeypatch):
    from maxxing import agent_guard
    monkeypatch.setattr(agent_guard, "hook_command", lambda agent: f"hook {agent}")
    p = C.Policy(deny=["edit(/ws/infra.json)", "read(/srv/secrets.json)", "Bash(rm:*)"], allow=["mcp(maxxing-browser)"],
                 guard="projects/a/agents/b", walled=True, write=["/w", "/w2"], read_only=["/w/.git"],
                 hidden=["/home/me"], read=["/home/me/.local/bin"], network=["example.com", "*.example.org"],
                 retry_outside=True, auto_shell=False, outside=["maxxing", "git push"])
    assert claude_code.policy_settings(p) == {
        "sandbox": {"enabled": True, "allowUnsandboxedCommands": True, "failIfUnavailable": True,
                    "autoAllowBashIfSandboxed": False, "excludedCommands": ["maxxing:*", "git push:*"],
                    "filesystem": {"denyRead": ["/home/me"], "allowRead": ["/home/me/.local/bin"],
                                   "allowWrite": ["/w", "/w2"], "denyWrite": ["/w/.git"]},
                    "network": {"allowedDomains": ["example.com", "*.example.org"]}},
        "permissions": {"deny": ["Edit(//ws/infra.json)", "Read(//srv/secrets.json)", "Bash(rm:*)"],
                        "allow": ["mcp__maxxing-browser"]},
        "hooks": {"PreToolUse": [{"matcher": "*", "hooks": [{"type": "command",
                                                             "command": "hook projects/a/agents/b"}]}]}}
    bare = claude_code.policy_settings(C.Policy())
    assert bare == {"permissions": {"deny": []}}                                  # no walls, no hook, no allow list
    open_net = claude_code.policy_settings(C.Policy(walled=True))
    assert "network" not in open_net["sandbox"] and open_net["sandbox"]["allowUnsandboxedCommands"] is False


# ---- the command line of a turn --------------------------------------------------------------------------------------
def _flag(argv, name):
    return [argv[i + 1] for i, a in enumerate(argv) if a == name]


def test_a_fresh_turn_of_claude_code_is_one_stream_json_command(mx, monkeypatch):
    from maxxing import config
    monkeypatch.setattr(config, "load_config", lambda: {**config.DEFAULT_CONFIG, "background_agents": False})
    spec = C.TurnSpec(session="s1", cwd="/w", path="projects/a/topics/b", thread="11111111-1111-1111-1111-111111111111",
                      model="sonnet", effort="high", mode="acceptEdits", system="NOTE", env={"MAXXING_SESSION": "s1",
                                                                                              "OTHER": "no"},
                      policy=C.Policy(deny=["read(/s)"]))
    plan = claude_code.Driver().launch(spec)
    a = plan.argv
    assert a[1:5] == ["-p", "--output-format", "stream-json", "--verbose"] and plan.cwd == "/w"
    assert _flag(a, "--permission-mode") == ["acceptEdits"] and "--dangerously-skip-permissions" not in a
    assert json.loads(_flag(a, "--settings")[0]) == {"permissions": {"deny": ["Read(//s)"]},
                                                    "skillListingBudgetFraction": claude_code.SKILL_LISTING_FRACTION}
    (note,) = _flag(a, "--append-system-prompt")
    assert note.startswith(claude_code.FOREGROUND_AGENTS) and note.endswith("NOTE")
    assert _flag(a, "--model") == ["sonnet"] and _flag(a, "--effort") == ["high"]
    assert _flag(a, "--input-format") == ["stream-json"]
    assert _flag(a, "--session-id") == ["11111111-1111-1111-1111-111111111111"] and "--resume" not in a
    for absent in ("--allowedTools", "--disallowedTools", "--max-budget-usd", "--add-dir", "--strict-mcp-config",
                   "--mcp-config", "--permission-prompt-tool", "--agents"):
        assert absent not in a
    assert plan.env["MAXXING_SESSION"] == "s1" and plan.env["OTHER"] == "no"      # the spec's env is added
    assert plan.env["BASH_MAX_OUTPUT_LENGTH"] == str(claude_code.BASH_OUTPUT_MAX)


def test_a_resumed_turn_with_everything_asked_for(mx, monkeypatch):
    from maxxing import config
    monkeypatch.setattr(config, "load_config", lambda: {**config.DEFAULT_CONFIG, "background_agents": True})
    spec = C.TurnSpec(session="s1", cwd="/w", thread="t-1", fresh=False, mode="bypass", system="NOTE", stream=False,
                      subagents={"helper": {"description": "d", "prompt": "p"}},
                      mcp_configs=["/f/one.json", "/f/two.json"], mcp_strict=True, approval_tool="mcp__srv__ask",
                      tools_free=["mcp(maxxing-browser)", "Read"], tools_off=["shell", "mcp(github/delete)"],
                      budget_usd=1.5, add_dirs=["/extra", "/extra2"], compact_window=300000)
    plan = claude_code.Driver().launch(spec)
    a = plan.argv
    assert _flag(a, "--resume") == ["t-1"] and "--session-id" not in a
    assert "--dangerously-skip-permissions" in a and "--permission-mode" not in a
    assert "--input-format" not in a                                            # nothing more comes through stdin
    assert _flag(a, "--append-system-prompt") == ["NOTE"]                       # background_agents: no foreground rule
    assert json.loads(_flag(a, "--agents")[0]) == {"helper": {"description": "d", "prompt": "p"}}
    assert _flag(a, "--allowedTools") == ["mcp__maxxing-browser,Read"]          # one flag only
    assert _flag(a, "--disallowedTools") == ["Bash,mcp__github__delete"]
    assert _flag(a, "--max-budget-usd") == ["1.50"] and _flag(a, "--add-dir") == ["/extra", "/extra2"]
    assert "--strict-mcp-config" in a and _flag(a, "--mcp-config") == ["/f/one.json", "/f/two.json"]
    assert a.index("--strict-mcp-config") < a.index("--mcp-config")
    assert _flag(a, "--permission-prompt-tool") == ["mcp__srv__ask"]
    assert plan.env["CLAUDE_CODE_AUTO_COMPACT_WINDOW"] == str(300000 + claude_code.COMPACT_WINDOW_MARGIN)


def test_no_window_no_compaction_variable(mx, monkeypatch):
    monkeypatch.delenv("CLAUDE_CODE_AUTO_COMPACT_WINDOW", raising=False)
    plan = claude_code.Driver().launch(C.TurnSpec(session="s", cwd="/w", thread="t"))
    assert "CLAUDE_CODE_AUTO_COMPACT_WINDOW" not in plan.env
    assert claude_code.compact_window_env(None) is None and claude_code.compact_window_env(-5) is None


# ---- what a helper reads and survives ---------------------------------------------------------------------------
def test_a_helper_follows_an_import_only_where_the_turn_could_read(mx, tmp_path):
    """A helper reads CLAUDE.md's imports outside the engine's walls and gives them to the model: never a file out of
    the workspace, Harness's state (the vault), a hidden path or one a deny rule forbids - even through a link."""
    from maxxing import config
    from maxxing.engines import helper
    ws = Path(config.workspace())
    topic = ws / "projects" / "acme" / "topics" / "blog"
    topic.mkdir(parents=True)
    (topic / "memory.md").write_text("facts")
    (ws / "shared.md").write_text("shared")
    (topic / "private").mkdir()
    (topic / "private" / "notes.md").write_text("private")
    (topic / "denied.md").write_text("denied")
    outside = tmp_path / "outside.md"
    outside.write_text("outside")
    secrets = Path(config.STATE) / "secrets.json"
    secrets.write_text("{}")
    (topic / "link.md").symlink_to(secrets)
    (topic / "CLAUDE.md").write_text("\n".join(["# Blog", "@memory.md", f"@{ws}/shared.md", f"@{outside}",
                                                 f"@{secrets}", "@link.md", "@private/notes.md", "@denied.md",
                                                 "@/etc/hostname", "@missing.md"]) + "\n")
    policy = C.Policy(hidden=[str(topic / "private")], deny=[f"read({topic}/denied.md)"])
    got = helper.imported_files(str(topic), policy)
    assert got == [str(topic / "memory.md"), str(ws / "shared.md")]
    assert helper.imported_files(str(topic)) == got + [str(topic / "private" / "notes.md"), str(topic / "denied.md")]


def test_a_helper_reads_the_folders_claude_md_only_as_a_file_the_turn_could_read(mx, tmp_path):
    """The folder's CLAUDE.md is the turn's to write: a link to a file outside the workspace, a FIFO or a huge file
    put there never reach the model's instructions nor block the helper."""
    import os
    from maxxing import config
    from maxxing.engines import helper
    topic = Path(config.workspace()) / "projects" / "acme" / "topics" / "blog"
    topic.mkdir(parents=True)
    md = topic / "CLAUDE.md"
    md.write_text("# Blog")
    assert helper.own_text(str(md), str(topic)) == "# Blog"
    md.unlink()
    outside = tmp_path / "outside.txt"
    outside.write_text("host secret")
    md.symlink_to(outside)
    assert helper.own_text(str(md), str(topic)) is None
    md.unlink()
    os.mkfifo(md)
    assert helper.own_text(str(md), str(topic)) is None              # returns at once (never waits for a writer)
    md.unlink()
    md.write_text("x" * (helper.IMPORT_MAX + 10))
    assert len(helper.own_text(str(md), str(topic))) == helper.IMPORT_MAX


def test_a_helper_reads_the_folders_claude_md_only_as_a_regular_file_of_the_workspace(mx, tmp_path):
    """The folder's CLAUDE.md made a link to a file out of the workspace, or to a device or a pipe: nothing is read
    (a helper reads it outside the engine's walls); a link inside the workspace is still followed."""
    import os
    from maxxing import config
    from maxxing.engines import helper
    ws = Path(config.workspace())
    topic = ws / "projects" / "acme" / "topics" / "blog"
    topic.mkdir(parents=True)
    outside = tmp_path / "outside.md"
    outside.write_text("outside")
    md = topic / "CLAUDE.md"
    for target in (outside, Path("/dev/zero")):
        md.symlink_to(target)
        assert helper.own_text(str(topic / 'CLAUDE.md'), str(topic)) is None and helper.imported_files(str(topic)) == []
        md.unlink()
    os.mkfifo(tmp_path / "fifo")
    (ws / "fifo").symlink_to(tmp_path / "fifo")
    md.symlink_to(ws / "fifo")
    assert helper.own_text(str(topic / 'CLAUDE.md'), str(topic)) is None
    md.unlink()
    (ws / "AGENTS.md").write_text("# Shared rules")
    md.symlink_to(ws / "AGENTS.md")
    assert helper.own_text(str(topic / 'CLAUDE.md'), str(topic)) == "# Shared rules"


def test_a_helper_never_reads_an_import_swapped_for_a_link_after_the_check(mx, tmp_path, monkeypatch):
    """An import is checked, then read: a file swapped for a link to a file out of the workspace in between is not
    read through the link (Codex gets nothing of it), and a name that breaks the check is skipped, not raised."""
    from maxxing import config
    from maxxing.engines import codex, helper
    ws = Path(config.workspace())
    topic = ws / "projects" / "acme" / "topics" / "blog"
    topic.mkdir(parents=True)
    (topic / "memory.md").write_text("facts")
    (topic / "CLAUDE.md").write_text("# Blog\n@memory.md\n")
    secret = tmp_path / "secret.md"
    secret.write_text("TOP-SECRET")
    real = helper.imported_files

    def check_then_swap(cwd, policy=None):
        got = real(cwd, policy)
        assert got == [str(topic / "memory.md")]
        (topic / "memory.md").unlink()
        (topic / "memory.md").symlink_to(secret)
        return got
    monkeypatch.setattr(helper, "imported_files", check_then_swap)
    monkeypatch.setattr(helper, "servers_of", lambda run: {})
    monkeypatch.setattr(codex.skills, "catalogue", lambda cwd: "")
    run = helper.Run(eng=codex, spec=C.TurnSpec(session="s", cwd=str(topic), thread="t"), cwd=str(topic), tid="t",
                     model="")
    text = codex.instructions(run)
    assert "# Blog" in text and "TOP-SECRET" not in text
    assert helper.read_import(str(topic / "memory.md")) is None
    monkeypatch.setattr(helper, "imported_files", real)
    (topic / "loop.md").symlink_to(topic / "loop.md")
    (topic / "CLAUDE.md").write_text("# Blog\n@loop.md\n@bad\x00name.md\n")
    assert helper.imported_files(str(topic)) == []


def test_a_helper_never_reads_the_folders_claude_md_through_a_folder_swapped_for_a_link(mx, tmp_path, monkeypatch):
    """The folder's CLAUDE.md is checked with its links resolved, then opened: a folder above the file swapped for a
    link to a folder out of the workspace in between is not followed (O_NOFOLLOW guards only the last name)."""
    import shutil
    from maxxing import config
    from maxxing.engines import helper, sandbox
    ws = Path(config.workspace())
    topic = ws / "projects" / "acme" / "topics" / "blog"
    (topic / "sub").mkdir(parents=True)
    (topic / "sub" / "rules.md").write_text("# Rules")
    (topic / "CLAUDE.md").symlink_to(topic / "sub" / "rules.md")
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "rules.md").write_text("TOPSECRET")
    assert helper.own_text(str(topic / "CLAUDE.md"), str(topic)) == "# Rules"
    real = sandbox.unreadable

    def check_then_swap(path, policy=None):
        got = real(path, policy)
        shutil.rmtree(topic / "sub")
        (topic / "sub").symlink_to(outside)
        return got
    monkeypatch.setattr(sandbox, "unreadable", check_then_swap)
    assert helper.own_text(str(topic / "CLAUDE.md"), str(topic)) is None


def test_a_helper_turn_ends_with_a_result_when_the_engine_says_what_it_cannot_read(tmp_path):
    """A translator that raises on an event, or a CLI that prints broken characters, never ends the helper without
    a `result`: the engine is killed and the turn is an error that says why."""
    import sys
    from maxxing.engines import helper

    class Eng:
        ID, LABEL, API_DOMAINS, WINDOW, COST_KIND = "acme", "Acme", [], 0, "none"

        @staticmethod
        def home():
            return tmp_path

    class Turn(helper.Turn):
        def argv(self, binary):
            return [binary, "-c", "import sys,time; sys.stdout.buffer.write(b'{\"n\": 1}\\n\\xff\\xfe\\n{\"n\": 2}\\n');"
                                  " sys.stdout.flush(); time.sleep(30)"]

        def on(self, ev):
            if ev["n"] == 2:
                raise KeyError("shape")

    run = helper.Run(eng=Eng, spec=C.TurnSpec(session="s", cwd=str(tmp_path)), cwd=str(tmp_path), tid="t", model="m")
    turn = Turn(run, None, "hi")
    t0 = time.time()
    turn.run_cli(sys.executable, dict(os.environ))
    assert time.time() - t0 < 10 and turn.proc.poll() is not None          # killed, not left running
    res = turn.result(t0)
    assert not res["ok"] and res["stop_reason"] == "error" and "could not read its output" in res["errors"][0]
    assert C.check(res) == ""


def test_codex_prices_are_not_asked_again_at_each_event_when_the_catalogue_is_down(mx, monkeypatch):
    import urllib.request
    from maxxing.engines import codex
    calls = []

    def down(*a, **k):
        calls.append(1)
        raise OSError("no network")
    monkeypatch.setattr(urllib.request, "urlopen", down)
    monkeypatch.setattr(codex, "_prices_failed", {"at": 0.0})
    monkeypatch.setattr(codex, "_prices_mem", {"at": 0.0, "models": None})
    for _ in range(5):
        assert codex.cost_of("gpt-6.2-sol", {"input": 10, "output": 10}) == 0.0
    assert len(calls) == 1



@pytest.mark.parametrize("text", ["[]", "3", json.dumps({"at": 9e18, "models": []}), json.dumps({"at": [1]}),
                                  json.dumps({"at": 9e18, "models": "x"})])
def test_a_damaged_codex_prices_cache_never_breaks_the_cost(tmp_path, monkeypatch, text):
    """prices.json truncated or rewritten (a list, a number, odd fields): no estimate, never a crash of the turn's
    accounting."""
    import urllib.request
    from maxxing.engines import codex
    monkeypatch.setattr(codex, "home", lambda: tmp_path)
    monkeypatch.setattr(urllib.request, "urlopen", lambda *a, **k: (_ for _ in ()).throw(OSError("no network")))
    monkeypatch.setattr(codex, "_prices_failed", {"at": 0.0})
    monkeypatch.setattr(codex, "_prices_mem", {"at": 0.0, "models": None})
    (tmp_path / "prices.json").write_text(text)
    assert codex.cost_of("gpt-6.2-sol", {"input": 10, "output": 10}) == 0.0
    monkeypatch.setattr(codex, "_prices_mem", {"at": 0.0, "models": None})     # then within the retry delay
    assert codex.cost_of("gpt-6.2-sol", {"input": 10, "output": 10}) == 0.0

def test_non_finite_number_at_any_depth_drops_only_its_item():
    good = [json.dumps({"type": "mx_user", "text": "hi", "at": 1.0}),
            json.dumps({"v": 2, "type": "assistant", "text": "hello", "at": 2.0}),
            json.dumps({"type": "assistant", "message": {"content": [{"type": "text", "text": "old"}]}, "mx_at": 3.0})]
    bad = ['{"v":2,"type":"tool_use","id":"t","name":"X","kind":"other","input":{"a":{"b":1e999}}}',
           '{"v":2,"type":"tool_use","id":"t","name":"X","kind":"other","input":{"a":[NaN]}}',
           '{"type":"mx_hide","ref":1e999}',
           '{"type":"mx_changes","n":NaN,"repos":[{"root":"/r","add":1}]}',
           '{"type":"assistant","message":{"content":[{"type":"tool_use","id":"t","name":"Bash",'
           '"input":{"command":"ls","timeout":NaN}}]}}']
    for line in bad:
        evs = normalize.normalize_lines([good[0], line, good[1], good[2]])
        json.dumps({"events": evs}, allow_nan=False)        # what the API's JSONResponse does
        assert {"hi", "hello", "old"} <= {e.get("text") for e in evs}, line


def test_deeply_nested_item_is_still_served_and_a_deep_nan_still_dropped():
    """The finiteness check used to recurse: an item nested ~500 levels deep hit a RecursionError and vanished."""
    deep = '{"a":' * 600 + '1' + '}' * 600
    nan = '{"a":' * 600 + 'NaN' + '}' * 600
    head = json.dumps({"type": "mx_user", "text": "hi", "at": 1.0})
    ok = normalize.normalize_lines([head, '{"v":2,"type":"tool_use","id":"t","name":"X","kind":"other","input":' + deep + '}'])
    assert [e["type"] for e in ok][-1] == "tool_use"
    bad = normalize.normalize_lines([head, '{"v":2,"type":"tool_use","id":"t","name":"X","kind":"other","input":' + nan + '}'])
    assert "tool_use" not in [e["type"] for e in bad]


def test_claude_code_says_when_a_compaction_starts_and_ends():
    """A compaction in the middle of a turn may take a minute: its start is a note the page shows as the activity."""
    start = claude_code.translate({"type": "system", "subtype": "status", "status": "compacting"})
    assert len(start) == 1 and start[0]["type"] == "note" and start[0]["compacting"] is True
    assert C.check(start[0]) == ""
    assert claude_code.translate({"type": "system", "subtype": "status", "status": None}) == []
    failed = claude_code.translate({"type": "system", "subtype": "status", "status": None, "compact_result": "failed",
                                    "compact_error": "too long"})
    assert failed[0]["level"] == "warn" and "too long" in failed[0]["text"]
    done = claude_code.translate({"type": "system", "subtype": "compact_boundary"})
    assert done[0]["type"] == "note" and not done[0].get("compacting")


def test_a_helper_turn_whose_binary_is_gone_ends_with_an_error(tmp_path):
    """The engine's binary was removed (or is not executable): the turn says so, the helper does not crash."""
    from maxxing.engines import helper

    class Eng:
        ID, LABEL, API_DOMAINS, WINDOW, COST_KIND = "acme", "Acme", [], 0, "none"

        @staticmethod
        def home():
            return tmp_path

    class Turn(helper.Turn):
        def argv(self, binary):
            return [binary]

    noexec = tmp_path / "noexec"
    noexec.write_text("#!/bin/sh\n")
    for binary in (tmp_path / "nope", noexec):
        run = helper.Run(eng=Eng, spec=C.TurnSpec(session="s", cwd=str(tmp_path)), cwd=str(tmp_path), tid="t",
                         model="m")
        turn = Turn(run, None, "hi")
        turn.run_cli(str(binary), dict(os.environ))
        res = turn.result(time.time())
        assert not res["ok"] and "Acme could not start" in res["errors"][0] and C.check(res) == ""


def test_engine_version_is_asked_again_when_the_binary_is_rewritten_with_the_same_size_and_date(tmp_path):
    """npm extracts with a fixed date and a launcher often keeps its size: the rewrite changes only ctime."""
    from maxxing.engines import helper
    p = tmp_path / "kimi"
    p.write_text('#!/bin/sh\necho "tool 1.0.0"\n')
    p.chmod(0o755)
    npm_date = 499162500 * 10**9                                         # 1985-10-26, as npm writes it
    os.utime(p, ns=(npm_date, npm_date))
    assert helper.version_of(str(p)) == "1.0.0"
    st0 = os.stat(p)
    time.sleep(0.01)
    with open(p, "r+") as f:                                             # same inode, same size, same date
        data = f.read().replace("1.0.0", "1.0.1")
        f.seek(0)
        f.write(data)
    os.utime(p, ns=(npm_date, npm_date))
    st1 = os.stat(p)
    assert (st0.st_ino, st0.st_size, st0.st_mtime_ns) == (st1.st_ino, st1.st_size, st1.st_mtime_ns)
    assert helper.version_of(str(p)) == "1.0.1"


def test_a_huge_version_output_is_cut_before_it_is_kept_and_shown(tmp_path):
    from maxxing.engines import helper
    p = tmp_path / "loud"
    p.write_text("#!/bin/sh\nhead -c 3000000 /dev/zero | tr '\\0' a\n")
    p.chmod(0o755)
    v = helper.version_of(str(p))
    assert v == "a" * 200
    assert all(len(x) <= 200 for x in helper._versions.values())

def test_a_tool_use_of_any_driver_is_clipped_in_the_journal():
    """contract.tool_use put `input` in the journal as it arrived: only claude_code clipped its inputs, so
    an OpenCode (or acp, codex...) session writing a big file kept the whole file per call in the log -
    and nothing shrank it later (clip_event only knew Claude's raw shape)."""
    big = "x" * 100_000
    e = C.tool_use("t1", "Write", "write", {"content": big, "file_path": "/a/b"})
    assert len(e["input"]["content"]) <= 20_100                    # INPUT_MAX plus the "clipped" marker
    assert e["input"]["content"].startswith("x" * 1000) and "clipped by Harness Maxxing" in e["input"]["content"]
    assert e["input_lines"]["content"] == big.count("\n") + 1       # the real line count is kept
    assert e["input"]["file_path"] == "/a/b"                        # the small fields are untouched
    assert C.tool_use("t2", "Grep", "grep", {"pattern": "hi"})["input"] == {"pattern": "hi"}   # nothing to clip
