"""The engine contract (engines/contract.py): the events, their check, the journal reader and Claude Code's translation."""
import json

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
