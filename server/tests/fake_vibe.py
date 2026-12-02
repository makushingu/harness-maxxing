#!/usr/bin/env python3
"""Fake `vibe-acp` CLI for tests: tests/fake_acp.py with the shapes of real runs of Mistral Vibe 3.2.

Its own: the name of a tool is in `_meta.tool_name` and its input fields are camelCase, a call starts already
in progress, the turn's tokens are in the prompt's reply (`usage`), the running cost of the session rides on
`usage_update`, an unknown session is "Session not found: <id>", it asks nothing in the mode "auto-approve" (set
with session/set_mode) and its settings come from `VIBE_*` variables.
"""
import sys

import fake_acp


def tool(up, uid, name, kind, raw, out, failed=False):
    meta = {"tool_name": name, "effect_kind": "file_write" if name == "write_file" else "shell"}
    first = str(next(iter(raw.values()), ""))[:40]
    up("tool_call", toolCallId=uid, title=f"{name}: {first}", kind=kind, status="in_progress", rawInput=raw, _meta=meta)
    up("tool_call_update", toolCallId=uid, kind=kind, status="failed" if failed else "completed", _meta=meta,
       content=[{"type": "content", "content": fake_acp.text(out)}], rawOutput={"output": out, "stdout": out})


def _cost(up, used):
    up("usage_update", used=used, size=202144, cost={"amount": 0.5, "currency": "USD"},
       _meta={"steps": 1, "promptTokens": used, "completionTokens": 40, "cachedTokens": 100})


FLAVOR = {
    "name": "vibe", "version": "3.2.0", "home_env": "VIBE_HOME", "key_env": "OPENROUTER_API_KEY",
    "env": ("VIBE_", "OPENROUTER_", "MISTRAL_"), "window": 202144,
    "lost": lambda sid: {"code": -32602, "message": f"Session not found: {sid}", "data": {"session_id": sid}},
    "yolo": lambda st: st["mode"] == "auto-approve",
    "options": [{"optionId": "allow_once", "kind": "allow_once"},
                {"optionId": "allow_always", "kind": "allow_always"},
                {"optionId": "allow_always_permanent", "kind": "allow_always"},
                {"optionId": "reject_once", "kind": "reject_once"}],
    "thoughts": False,
    "tool": tool,
    "write": ("write_file", "edit", lambda p: {"filePath": p, "content": "hi\n"}),
    "shell": ("bash", "execute", lambda c: {"command": c}),
    "end": lambda up, used: _cost(up, used),
    "reply": lambda used: {"usage": {"totalTokens": used + 40, "inputTokens": used, "outputTokens": 40,
                                     "cachedReadTokens": 100}},
}

if __name__ == "__main__":
    sys.exit(fake_acp.main(FLAVOR))
