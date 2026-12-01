#!/usr/bin/env python3
"""Fake `grok` CLI for tests (`grok agent stdio`): tests/fake_acp.py with the shapes of real runs of Grok Build 1.0.

Its own: the name of a tool is in `_meta["x.ai/tool"].name` (a call is announced with its whole input, then its title
changes to a display text), it has no mode that asks nothing (the flag `--always-approve` before `stdio` does it), it
says the tokens of a turn in the prompt's reply (`_meta.usage`) and sends no `usage_update`, no thought, and an unknown
session (or another folder) is "Path not found.".
"""
import sys

import fake_acp


def tool(up, uid, name, kind, raw, out, failed=False):
    meta = {"x.ai/tool": {"name": name, "kind": "write" if kind == "edit" else "execute", "namespace": "grok_build",
                          "read_only": False}}
    up("tool_call", toolCallId=uid, title=name, rawInput=raw, _meta=meta)
    up("tool_call_update", toolCallId=uid, title=f"Run `{next(iter(raw.values()), '')}`"[:40], kind=kind,
       rawInput={"variant": "Bash", **raw})
    up("tool_call_update", toolCallId=uid, status="in_progress")
    up("tool_call_update", toolCallId=uid, status="failed" if failed else "completed",
       content=[{"type": "content", "content": fake_acp.text(out)}], rawOutput={"type": "Bash", "output_for_prompt": out})


FLAVOR = {
    "name": "grok", "version": "1.0.97", "acp": lambda argv: argv[:1] == ["agent"] and argv[-1:] == ["stdio"],
    "home_env": "GROK_HOME", "key_env": "XAI_API_KEY", "env": ("GROK_", "XAI_"), "thoughts": False, "window": None,
    "lost": lambda sid: {"code": -32603, "message": "Path not found.",
                         "data": {"detail": "No such file or directory (os error 2)", "code": "FS_NOT_FOUND"}},
    "yolo": lambda st: "--always-approve" in st["argv"],
    "options": [{"optionId": "allow-edits-session", "name": "Allow edits", "kind": "allow_always"},
                {"optionId": "allow-once", "name": "Allow once", "kind": "allow_once"},
                {"optionId": "reject-once", "name": "Reject", "kind": "reject_once"}],
    "tool": tool,
    "write": ("write", "edit", lambda p: {"file_path": p, "content": "hi\n"}),
    "shell": ("run_terminal_command", "execute", lambda c: {"command": c, "description": ""}),
    "reply": lambda used: {"_meta": {"modelId": "x-ai/grok-4.3", "usage": {
        "inputTokens": used, "outputTokens": 40, "totalTokens": used + 40, "cachedReadTokens": 100,
        "cacheCreationTokens": 0, "reasoningTokens": 5, "modelCalls": 1}}},
}

if __name__ == "__main__":
    sys.exit(fake_acp.main(FLAVOR))
