#!/usr/bin/env python3
"""Fake `qwen` CLI for tests (`qwen --acp`): tests/fake_acp.py with the shapes of real runs of Qwen Code 0.29.

Its own: the name of a tool is in `_meta.toolName` (its title is a display text), a call is announced with an empty
input, the tokens of a model call ride on a text chunk (`_meta.usage`), an unknown session is "Resource not found",
it asks nothing in the mode "yolo" and its question to the user comes as a permission request.
"""
import sys

import fake_acp


def tool(up, uid, name, kind, raw, out, failed=False):
    meta = {"toolName": name}
    up("tool_call", toolCallId=uid, title=name.replace("_", " ").title(), kind=kind, status="pending", rawInput={},
       _meta={**meta, "phase": "preparing"})
    up("tool_call_update", toolCallId=uid, _meta={**meta, "toolLifecycle": "scheduled"})
    up("tool_call_update", toolCallId=uid, title=f"{name}: {json_first(raw)}", kind=kind, status="in_progress",
       rawInput=raw, _meta=meta)
    up("tool_call_update", toolCallId=uid, status="failed" if failed else "completed", _meta=meta,
       content=[{"type": "content", "content": fake_acp.text(out)}], rawOutput={"type": "result", "text": out})


def json_first(raw: dict) -> str:
    return str(next(iter(raw.values()), ""))[:40]


FLAVOR = {
    "name": "qwen", "version": "0.29.1", "acp": lambda argv: "--acp" in argv, "home_env": "QWEN_HOME",
    "key_env": "OPENAI_API_KEY", "env": ("OPENAI_", "QWEN_"), "files": ("settings.json",),
    "lost": lambda sid: {"code": -32002, "message": f"Resource not found: session:{sid}",
                         "data": {"uri": f"session:{sid}"}},
    "yolo": lambda st: st["mode"] == "yolo",
    "options": [{"optionId": "proceed_always_project", "name": "Always Allow in project", "kind": "allow_always"},
                {"optionId": "proceed_always_user", "name": "Always Allow for user", "kind": "allow_always"},
                {"optionId": "proceed_once", "name": "Allow", "kind": "allow_once"},
                {"optionId": "cancel", "name": "Reject", "kind": "reject_once"}],
    "ask": {"options": [{"optionId": "proceed_once", "name": "Submit", "kind": "allow_once"},
                        {"optionId": "cancel", "name": "Cancel", "kind": "reject_once"}],
            "toolCall": {"toolCallId": "call-ask-0", "title": "Ask User Question", "kind": "think"},
            "_meta": {"qwenInteractionKind": "user_question", "qwenQuestions": [{"question": "Which one?"}]}},
    "tool": tool,
    "write": ("write_file", "edit", lambda p: {"file_path": p, "content": "hi\n"}),
    "shell": ("run_shell_command", "execute", lambda c: {"command": c, "description": "", "is_background": False}),
    "end": lambda up, used: up("agent_message_chunk", content=fake_acp.text(""), _meta={
        "usage": {"inputTokens": used, "outputTokens": 40, "totalTokens": used + 40, "thoughtTokens": 0,
                  "cachedReadTokens": 100}, "durationMs": 5}),
}

if __name__ == "__main__":
    sys.exit(fake_acp.main(FLAVOR))
