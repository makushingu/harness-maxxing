#!/usr/bin/env python3
"""Fake `opencode` CLI for tests: `run --standalone --format json [-s ses] -m model` with the message on stdin,
printing OpenCode 2.x's JSONL (step_start, text, tool_use, step_finish, error) - shapes copied from real runs.

Like the real one: sessions are rows of `session_v2` in $XDG_DATA_HOME/opencode/opencode.db, and `-s` with an unknown
id silently starts an empty session under that id (the adapter must check first); SIGTERM ends the turn (recorded in
$FAKE_OPENCODE_DIR/signals.jsonl).

Prompt words: NOEND (an answer, then exit 0 without step_finish), SLOW (a long turn: interrupt tests, budgets), TOOL (writes fake.txt with the write tool), FAIL (a typed
provider error), STDERR (`Error: ...` on stderr, exit 1), SHELL: <command> (runs it with bash like its shell tool,
inside the same walls, its output in the answer). Every call is appended to $FAKE_OPENCODE_DIR/calls.jsonl
(argv, prompt, cwd, config).
`--version` prints "opencode v2.4.2"; `models` prints two models.
"""
from __future__ import annotations

import json
import os
import signal
import sqlite3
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
    data = Path(os.environ.get("XDG_DATA_HOME") or STORE) / "opencode"
    data.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(data / "opencode.db") as db:
        db.execute("CREATE TABLE IF NOT EXISTS session_v2 (id TEXT PRIMARY KEY, title TEXT)")
        db.execute("INSERT OR IGNORE INTO session_v2 (id, title) VALUES (?, ?)", (ses, prompt[:40]))

    def ended(_sig, _frm) -> None:
        with open(STORE / "signals.jsonl", "a") as f:
            f.write(json.dumps({"signal": "TERM", "ses": ses, "pid": os.getpid()}) + "\n")
        sys.exit(143)
    signal.signal(signal.SIGTERM, ended)
    out("step_start", ses, part={"type": "step-start"})
    if "STDERR" in prompt:
        sys.stderr.write("INFO starting\nError: Unexpected error, check the log file at ~/.local/share/opencode/log\n")
        return 1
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
    if "SHELL:" in prompt:
        import subprocess
        cmd = prompt.split("SHELL:", 1)[1].strip()
        r = subprocess.run(["bash", "-c", cmd], capture_output=True, text=True, stdin=subprocess.DEVNULL)
        output = f"{r.stdout}{r.stderr}exit={r.returncode}"
        out("tool_use", ses, part={"type": "tool", "tool": "bash", "callID": "call_sh", "state": {
            "status": "completed", "input": {"command": cmd}, "output": output}})
        out("text", ses, part={"type": "text", "text": "SHELL OUTPUT: " + output})
        out("step_finish", ses, part={"type": "step-finish", "reason": "stop", "cost": 0.001,
                                      "tokens": {"input": 10, "output": 5, "reasoning": 0, "cache": {"read": 0, "write": 0}}})
        return 0
    if "SLOW" in prompt:
        out("step_finish", ses, part={"type": "step-finish", "reason": "tool-calls", "cost": 0.5,
                                      "tokens": {"input": 100, "output": 5, "reasoning": 0,
                                                 "cache": {"read": 0, "write": 0}}})
        time.sleep(30)
    out("text", ses, part={"type": "text", "text": "Fake OpenCode answer to: " + prompt.strip()[:60]})
    if "NOEND" in prompt:                       # exits 0 without its end of step (cut output, killed quietly)
        return 0
    out("step_finish", ses, part={"type": "step-finish", "reason": "stop", "cost": 0.002,
                                  "tokens": {"input": 2100, "output": 20, "reasoning": 5, "cache": {"read": 6100, "write": 0}}})
    return 0


if __name__ == "__main__":
    sys.exit(main())
