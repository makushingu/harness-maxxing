#!/usr/bin/env python3
"""The example CLI of the engine template: behaves like a small coding agent that streams JSON lines.

    acme-agent run --json --model M --instructions-file PATH [--resume ID]      (the message on stdin)
    {"type": "session", "id": ...}   {"type": "text", "text": ...}   {"type": "usage", "input", "output", "cost"}
    {"type": "tool", "id", "name", "input", "output", "error"}       {"type": "error", "message"}
    {"type": "done"}   (its end of turn: without it a turn that exits 0 is reported as failed)

A word of the prompt drives it (tests): TOOL (creates a file), SHELL: <command> (runs it for real), SLOW (works until
interrupted), FAIL (an error). Sessions are kept in $ACME_HOME; SIGINT ends the turn and keeps the session;
a file `forget` in $FAKE_ACME_DIR makes it forget every session ("session not found" on resume)."""
from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import time
import uuid
from pathlib import Path

STORE = Path(os.environ.get("FAKE_ACME_DIR") or f"/tmp/fake-acme-{os.getuid()}")
HOME = Path(os.environ.get("ACME_HOME") or STORE / "home")


def say(**ev) -> None:
    sys.stdout.write(json.dumps(ev) + "\n")
    sys.stdout.flush()


def main() -> int:
    a = sys.argv[1:]
    if "--version" in a:
        print("acme-agent 1.0.0")
        return 0
    prompt = sys.stdin.read()
    STORE.mkdir(parents=True, exist_ok=True)
    with open(STORE / "calls.jsonl", "a") as f:
        f.write(json.dumps({"argv": a, "prompt": prompt, "cwd": os.getcwd()}) + "\n")
    sessions = HOME / "sessions"
    sessions.mkdir(parents=True, exist_ok=True)
    if "--resume" in a:
        ses = a[a.index("--resume") + 1]
        if (STORE / "forget").exists() or not (sessions / ses).is_file():   # `forget`: the conformance suite
            sys.stderr.write(f"Error: session not found: {ses}\n")
            return 1
    else:
        ses = "acme_" + uuid.uuid4().hex[:16]
    (sessions / ses).write_text(prompt[:80])
    signal.signal(signal.SIGINT, lambda *_: sys.exit(130))
    say(type="session", id=ses)
    if "FAIL" in prompt:
        say(type="error", message="the model refused")
        return 1
    if "TOOL" in prompt:
        path = os.path.join(os.getcwd(), "acme-out.txt")
        Path(path).write_text("made by acme\n")
        say(type="tool", id="t1", name="create", input={"path": path, "text": "made by acme\n"}, output="ok", error=False)
    answer = f"Acme answer to: {prompt[:60]}"
    if "SHELL:" in prompt:
        cmd = prompt.split("SHELL:", 1)[1].strip()
        r = subprocess.run(["bash", "-c", cmd], capture_output=True, text=True)
        say(type="tool", id="t2", name="run", input={"cmd": cmd}, output=r.stdout + r.stderr, error=r.returncode != 0)
        answer = f"SHELL OUTPUT: {r.stdout}{r.stderr}exit={r.returncode}"
    if "SLOW" in prompt:
        say(type="text", text="working...")
        time.sleep(60)
    say(type="usage", input=1200, output=40, cached=300, cost=0.0015)
    say(type="text", text=answer)
    say(type="done")
    return 0


if __name__ == "__main__":
    sys.exit(main())
