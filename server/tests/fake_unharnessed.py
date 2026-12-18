#!/usr/bin/env python3
"""Fake `unharnessed` CLI for tests (`unharnessed --mode acp`): tests/fake_acp.py with the shapes of real runs of
Unharnessed 0.0.10.

Its own: its one tool is a Python cell (title "Python cell", kind "execute", input `{"code": ...}`, no tool name), it
asks nothing (no permission request, no mode), its context size rides on `session_info_update` (`_meta.unharnessed.usage`:
there is no `usage_update`), and its agent folder is UNHARNESSED_CODING_AGENT_DIR.
"""
import sys

import fake_acp


def tool(up, uid, name, kind, raw, out, failed=False):
    up("tool_call", toolCallId=uid, title="Python cell", kind="execute", status="pending", rawInput=raw)
    up("tool_call_update", toolCallId=uid, status="failed" if failed else "completed",
       content=[{"type": "content", "content": fake_acp.text(out)}])


FLAVOR = {
    "name": "unharnessed", "version": "0.0.10", "acp": lambda argv: "--mode" in argv and "acp" in argv,
    "home_env": "UNHARNESSED_CODING_AGENT_DIR", "key_env": "OPENROUTER_API_KEY", "env": ("OPENROUTER_", "ANTHROPIC_", "UNHARNESSED_", "DO_NOT_TRACK"),
    "lost": lambda sid: {"code": -32602, "message": f"Session not found: {sid}"},
    "yolo": lambda st: True,
    "tool": tool,
    "write": ("python", "edit", lambda p: {"code": f"open({p!r}, 'w').write('hi\\n')"}),
    "shell": ("python", "execute", lambda c: {"code": f"import subprocess; subprocess.run({c!r}, shell=True)"}),
    "window": None,
    "end": lambda up, used: up("session_info_update", _meta={"unharnessed": {"usage": {
        "tokens": used, "window": 131072, "cost": 0.0, "billed": False}}}),
}

if __name__ == "__main__":
    sys.exit(fake_acp.main(FLAVOR))
