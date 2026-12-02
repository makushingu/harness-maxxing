#!/usr/bin/env python3
"""Fake `copilot` CLI for tests (`copilot --acp`): tests/fake_acp.py with the shapes of real runs of Copilot CLI 1.0.118.

Its own: it sends no tool name (a call is told by its kind and its input: a shell call is titled with the command, a
file is "Creating <path>"), the tokens of the turn are in the prompt's reply (its input counts the cached ones), it asks
nothing once the option `allow_all` is "on" (a config option, not a mode), an unknown session is "Resource not found",
and a provider error is a text chunk "Error: ..." without a message id, then a normal end of turn without tokens.
Set FAKE_COPILOT_ERROR to make every prompt end that way.
"""
import os
import sys

import fake_acp


def tool(up, uid, name, kind, raw, out, failed=False):
    title = f"Creating {raw['path']}" if "file_text" in raw else str(raw.get("command") or name)
    up("tool_call", toolCallId=uid, title=title, kind=kind, status="pending", rawInput=raw)
    up("tool_call_update", toolCallId=uid, status="failed" if failed else "completed",
       content=[{"type": "content", "content": fake_acp.text(out)}],
       rawOutput={"content": out, "detailedContent": f"\ndiff --git a/x b/x\n{out}"})


def notice(up, used):
    """A turn that went wrong: the CLI's own notices (no message id), then an ordinary end without tokens."""
    up("agent_message_chunk", content=fake_acp.text("Info: Request failed due to a transient API error. Retrying..."))
    up("agent_message_chunk", content=fake_acp.text("Error: Authentication failed with provider (HTTP 401)."))


def reply(used):
    if os.environ.get("FAKE_COPILOT_ERROR"):
        return {}
    return {"usage": {"inputTokens": used, "outputTokens": 40, "totalTokens": used + 40, "thoughtTokens": 0,
                      "cachedReadTokens": 100, "cachedWriteTokens": 0}}


FLAVOR = {
    "name": "copilot", "version": "1.0.118", "acp": lambda argv: "--acp" in argv, "home_env": "COPILOT_HOME",
    "key_env": ("COPILOT_PROVIDER_API_KEY", "COPILOT_GITHUB_TOKEN"), "env": ("COPILOT_", "GITHUB", "GH_", "HOME"),
    "instructions": "copilot-instructions.md",
    "lost": lambda sid: {"code": -32002, "message": f"Resource not found: Session {sid} not found",
                         "data": {"uri": f"Resource not found: Session {sid} not found"}},
    "yolo": lambda st: st["config"].get("allow_all") == "on",
    "options": [{"optionId": "allow_once", "name": "Allow once", "kind": "allow_once"},
                {"optionId": "allow_always", "name": "Allow always", "kind": "allow_always"},
                {"optionId": "reject_once", "name": "Reject", "kind": "reject_once"}],
    "tool": tool,
    "write": ("create", "edit", lambda p: {"path": p, "file_text": "hi\n"}),
    "shell": ("bash", "execute", lambda c: {"command": c, "description": "Run it"}),
    "end": lambda up, used: notice(up, used) if os.environ.get("FAKE_COPILOT_ERROR") else None,
    "reply": reply, "window": 128000,
}

if __name__ == "__main__":
    sys.exit(fake_acp.main(FLAVOR))
