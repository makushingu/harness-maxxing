#!/usr/bin/env python3
"""Fake `opencode` CLI for tests: `run --standalone --format json [-s ses] -m model` with the message on stdin,
printing OpenCode 2.x's JSONL (step_start, text, tool_use, step_finish, error) - shapes copied from real runs.

Prompt words: SLOW (a long turn: interrupt tests), TOOL (writes fake.txt with the write tool), FAIL (a typed
provider error). Every call is appended to $FAKE_OPENCODE_DIR/calls.jsonl (argv, prompt, cwd, config).
`--version` prints "opencode v2.4.2"; `models` prints two models.
"""
from __future__ import annotations

import json
import os
import sys
import time
import uuid
from pathlib import Path

STORE = Path(os.environ.get("FAKE_OPENCODE_DIR") or f"/tmp/fake-opencode-{os.getuid()}")


def out(t: str, ses: str, **kw) -> None:
    sys.stdout.write(json.dumps({"type": t, "timestamp": int(time.time() * 1000), "sessionID": ses, **kw}) + "\n")
    sys.stdout.flush()


def box() -> dict:
    """What the engine sees of its walls (engines/sandbox.py): the server state hidden, a proxy, a read-only workspace."""
    st = os.environ.get("MAXXING_STATE") or ""
    try:
        hidden = bool(st) and "config.json" not in os.listdir(st)
    except OSError:
        hidden = True
    return {"state_hidden": hidden, "proxy": os.environ.get("HTTPS_PROXY"), "pid": os.getpid()}


def main() -> int:
    a = sys.argv[1:]
    if "--version" in a:
        print("opencode v2.4.2")
        return 0
    if a[:1] == ["models"]:
        print("openrouter/openrouter/free\nopenrouter/google/gemma-4-31b-it:free")
        return 0
    prompt = sys.stdin.read()
    ses = a[a.index("-s") + 1] if "-s" in a else "ses_" + uuid.uuid4().hex[:20]
    STORE.mkdir(parents=True, exist_ok=True)
    with open(STORE / "calls.jsonl", "a") as f:
        f.write(json.dumps({"argv": a, "prompt": prompt, "cwd": os.getcwd(),
                            "config": json.loads(os.environ.get("OPENCODE_CONFIG_CONTENT") or "{}"),
                            "xdg": os.environ.get("XDG_DATA_HOME"), "pwd": os.environ.get("PWD"), "box": box()}) + "\n")
    out("step_start", ses, part={"type": "step-start"})
    if "AUTHFAIL" in prompt:
        out("error", ses, error={"type": "provider.auth", "message": "Invalid API key", "status": 401})
        return 1
    if "FAIL" in prompt:
        out("error", ses, error={"type": "provider.quota", "message": "You exceeded your current quota", "status": 429})
        return 1
    if "TOOL" in prompt:
        Path("fake.txt").write_text("hi\n")
        out("tool_use", ses, part={"type": "tool", "tool": "write", "callID": "call_1", "state": {
            "status": "completed", "input": {"path": str(Path("fake.txt").resolve()), "content": "hi\n"},
            "output": "Wrote file successfully."}})
        out("step_finish", ses, part={"type": "step-finish", "reason": "tool-calls", "cost": 0.001,
                                      "tokens": {"input": 2000, "output": 50, "reasoning": 0, "cache": {"read": 6000, "write": 0}}})
        out("step_start", ses, part={"type": "step-start"})
    if "SLOW" in prompt:
        time.sleep(30)
    out("text", ses, part={"type": "text", "text": "Fake OpenCode answer to: " + prompt.strip()[:60]})
    out("step_finish", ses, part={"type": "step-finish", "reason": "stop", "cost": 0.002,
                                  "tokens": {"input": 2100, "output": 20, "reasoning": 5, "cache": {"read": 6100, "write": 0}}})
    return 0


if __name__ == "__main__":
    sys.exit(main())
