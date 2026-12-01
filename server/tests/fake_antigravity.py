#!/usr/bin/env python3
"""Fake `agy` CLI for tests (`agy acp`): tests/fake_acp.py with the shapes of real runs of the Antigravity CLI 1.5.

Its own: the model is chosen by `session/set_model` after the session is opened, it needs `authenticate` (method "gemini-api-key") even with GEMINI_API_KEY in its environment, it asks nothing
only with the flag `--dangerously-skip-permissions` (its modes have no such one), its data and its personal
instructions (AGENTS.md) are in the folder of `--gemini-dir`, a tool call carries its real name in `name` (with `args` and `rawInput`
of the same object, fields in CamelCase), its permission request offers allow_once / reject_once only, an unknown
session is -32002 "Session not found", `session/set_model` picks the model, and the tokens of the turn ride on the
prompt's reply (the cached ones apart from the input).
"""
import json
import os
import sys
from pathlib import Path

import fake_acp

STORE = Path(os.environ.get("FAKE_ANTIGRAVITY_DIR") or f"/tmp/fake-antigravity-{os.getuid()}")
MODELS = ("gemini-3.8-flash-low", "gemini-3.8-flash-medium", "gemini-3.7-flash-low", "gemini-3.1-pro-low")
_read = fake_acp.read


def read(timeout=None):
    """`session/set_model` (the shared fake does not know it): recorded in models.jsonl, refused for a model it does not
    offer, like the real one. The fake never applies it: the model does not change what it answers."""
    while (m := _read(timeout)) is not None and m.get("method") == "session/set_model":
        model = (m.get("params") or {}).get("modelId")
        STORE.mkdir(parents=True, exist_ok=True)
        with open(STORE / "models.jsonl", "a") as f:
            f.write(json.dumps(model) + "\n")
        if model in MODELS:
            fake_acp.send(id=m["id"], result={})
        else:
            fake_acp.send(id=m["id"], error={"code": -32602, "message": f"Invalid params: unknown model {model}"})
    return m


fake_acp.read = read


def tool(up, uid, name, kind, raw, out, failed=False):
    title = str(next(iter(raw.values()), ""))[:40]
    up("tool_call", toolCallId=uid, name=name, args=raw, rawInput=raw, title=title, kind=kind, status="in_progress")
    up("tool_call_update", toolCallId=uid, status="pending")
    up("tool_call_update", toolCallId=uid, status="in_progress")
    done = {"content": [{"type": "diff", "path": raw.get("Path"), "newText": raw.get("Content")}], "rawOutput": {}} \
        if kind == "edit" else {"rawOutput": {"output": out, "exit_code": 1 if failed else 0}}
    up("tool_call_update", toolCallId=uid, status="failed" if failed else "completed", **done)


def end(up, used):
    """A wrong key or a quota is no JSON-RPC error: the turn ends normally, with this line as its answer (a file
    `providererror` in the fake's folder makes it do so)."""
    if (STORE / "providererror").exists():
        up("agent_message_chunk", content=fake_acp.text("\u26a0 agent executor error: generating and executing: "
                                                        "Error 400, Message: API key not valid."))


FLAVOR = {
    "name": "antigravity", "version": "1.5.21", "acp": lambda argv: argv[:1] == ["acp"], "home": lambda argv: argv[argv.index("--gemini-dir") + 1],
    "key_env": "GEMINI_API_KEY", "auth": "gemini-api-key",
    "env": ("GEMINI_", "GOOGLE_", "AGY_"), "window": 1_048_576,
    "yolo": lambda st: "--dangerously-skip-permissions" in st["argv"],
    "options": [{"optionId": "allow", "name": "Allow", "kind": "allow_once"},
                {"optionId": "deny", "name": "Deny", "kind": "reject_once"}],
    "tool": tool, "end": end,
    "write": ("write_file", "edit", lambda p: {"Path": p, "Content": "hi\n"}),
    "shell": ("run_command", "execute", lambda c: {"CommandLine": c, "WaitMsBeforeAsync": 500, "toolSummary": "run"}),
    "reply": lambda used: {"usage": {"inputTokens": used, "outputTokens": 40, "cachedReadTokens": 100,
                                     "cachedWriteTokens": 0, "thoughtTokens": 30, "totalTokens": used + 140}},
}

if __name__ == "__main__":
    sys.exit(fake_acp.main(FLAVOR))
