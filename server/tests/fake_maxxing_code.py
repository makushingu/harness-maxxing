#!/usr/bin/env python3
"""Fake `maxxing-code` CLI for tests (`maxxing-code acp`): tests/fake_acp.py with the shapes of real runs of Maxxing
Code 0.5 and 0.6 (session/fork).

Its own: its home is MAXXING_CODE_HOME (settings.json, MAXXING.md, sessions); the model and the mode come in the
`_meta["maxxing-code"]` of session/new or session/load; the name of a tool is in `_meta["maxxing-code"].toolName`; each
model call ends with a usage_update whose `_meta["maxxing-code"]` holds that call's tokens and dollars, and the prompt's
reply carries the turn's; an unknown session is "No session <id>"; a question to the user is a permission request
whose options are the answers (`answer-<n>`); a plan is a request of kind switch_mode whose options are the modes; a
prompt sent during a turn is answered at once (it is read before the
next model call).
"""
import sys

import fake_acp

META = "maxxing-code"


def tool(up, uid, name, kind, raw, out, failed=False):
    up("tool_call", toolCallId=uid, title=f"{name} {next(iter(raw.values()), '')}"[:60], kind=kind,
       status="in_progress", rawInput=raw, _meta={META: {"toolName": name}})
    up("tool_call_update", toolCallId=uid, status="failed" if failed else "completed",
       content=[{"type": "content", "content": fake_acp.text(out)}], rawOutput={"output": out, "isError": failed})


def mode(st) -> str:
    return ((st["new"].get("_meta") or {}).get(META) or {}).get("mode") or st["mode"]


def call_usage(used):
    return {"input": used - 1000, "output": 40, "cacheRead": 1000, "cacheWrite": 0, "reasoning": 0}


FLAVOR = {
    "name": "mxcode", "version": "0.6.0", "acp": lambda argv: argv == ["acp"], "home_env": "MAXXING_CODE_HOME",
    "instructions": "MAXXING.md", "key_env": ("OPENROUTER_API_KEY", "GEMINI_API_KEY"), "env": ("MAXXING_CODE_",),
    "files": ("settings.json",),
    "lost": lambda sid: {"code": -32602, "message": f"No session {sid}"},
    "yolo": lambda st: mode(st) == "bypass",
    "options": [{"optionId": "allow", "name": "Allow", "kind": "allow_once"},
                {"optionId": "always", "name": "Always allow Edit", "kind": "allow_always"},
                {"optionId": "deny", "name": "Deny", "kind": "reject_once"}],
    "ask": {"options": [{"optionId": "answer-0", "name": "Red", "kind": "allow_once"},
                        {"optionId": "answer-1", "name": "Blue", "kind": "allow_once"}],
            "toolCall": {"toolCallId": "question-1", "title": "Which one?", "kind": "other", "status": "pending"}},
    "plan": lambda plan: {
        "toolCall": {"toolCallId": "plan-1", "title": "Ready to code?", "kind": "switch_mode", "status": "pending",
                     "content": [{"type": "content", "content": fake_acp.text(plan)}]},
        "options": [{"optionId": "accept-edits", "name": "Yes, and accept edits", "kind": "allow_always"},
                    {"optionId": "default", "name": "Yes, ask before each edit", "kind": "allow_once"},
                    {"optionId": "plan", "name": "No, keep planning", "kind": "reject_once"}]},
    "fork": True,
    "tool": tool,
    "write": ("write", "edit", lambda p: {"file_path": p, "content": "hi\n"}),
    "shell": ("bash", "execute", lambda c: {"command": c}),
    "window": None,
    "end": lambda up, used: up("usage_update", used=used, size=180000, cost={"amount": 0.002, "currency": "USD"},
                               _meta={META: {"model": "openrouter/test/model", "usage": call_usage(used),
                                             "cost": 0.0015}}),
    "reply": lambda used: {"_meta": {META: {"usage": call_usage(used), "cost": 0.0015, "reason": "done"}}},
}

if __name__ == "__main__":
    sys.exit(fake_acp.main(FLAVOR))
