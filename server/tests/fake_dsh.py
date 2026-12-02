#!/usr/bin/env python3
"""Fake `dsh` for tests: `dsh headless --json [--session-id ID] [--permission-mode M] [--approval-policy P]
[--add-dir D]` with the task on stdin, printing DeepSeek Harness's run events - shapes copied from real runs of
dsh 0.2.2 (session, status turn_start / step_start / step_end with usage / turn_end, text, thinking, tool_call,
tool_result, final, error).

Like the real one: sessions live in $DSH_HOME/sessions; an unknown --session-id is `{"type":"error"}` on stdout, a
line on stderr and exit 1 before anything else; a provider error ends the turn with reason.kind "error" and exit 1;
SIGINT ends it with an error about its closed session.

Prompt words: TOOL (writes fake.txt with its write tool), SHELL: <command> (runs it for real with bash, its output in
the answer), SLOW (works until interrupted), FAIL (a provider error), NOEND (an answer, then exit 0 without `final`).
A file `forget` in $FAKE_DSH_DIR makes it forget every session. Every call is appended to $FAKE_DSH_DIR/calls.jsonl
({argv, prompt, cwd, home, patch, instructions}). `--version` prints "0.2.2-rc.5".
"""
from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import time
import uuid
from pathlib import Path

STORE = Path(os.environ.get("FAKE_DSH_DIR") or f"/tmp/fake-dsh-{os.getuid()}")
HOME = Path(os.environ.get("DSH_HOME") or STORE / "home")


def say(t: str, **kw) -> None:
    sys.stdout.write(json.dumps({"type": t, **kw}) + "\n")
    sys.stdout.flush()


def status(phase: str, **kw) -> None:
    say("status", phase=phase, turn=1, **kw)


def main() -> int:
    a = sys.argv[1:]
    if "--version" in a or "-V" in a:
        print("0.2.2-rc.5")
        return 0
    if a[:1] != ["headless"] or "--json" not in a:
        sys.stderr.write("dsh: only `dsh headless --json` is faked\n")
        return 1
    prompt = sys.stdin.read()
    STORE.mkdir(parents=True, exist_ok=True)

    def file(name: str) -> str:
        try:
            return (HOME / name).read_text()
        except OSError:
            return ""
    with open(STORE / "calls.jsonl", "a") as f:
        f.write(json.dumps({"argv": a, "prompt": prompt, "cwd": os.getcwd(), "home": str(HOME),
                            "patch": file("cordis.patch.yml"), "instructions": file("AGENTS.md")}) + "\n")
    sessions = HOME / "sessions"
    sessions.mkdir(parents=True, exist_ok=True)
    if "--session-id" in a:
        sid = a[a.index("--session-id") + 1]
        if (STORE / "forget").exists() or not (sessions / sid).exists():
            msg = f'session "{sid}" does not exist; omit --session-id to start a new Session'
            say("error", message=msg)
            sys.stderr.write(f"dsh: {msg}\n")
            return 1
    else:
        sid = "session-" + str(uuid.uuid4())
    (sessions / sid).write_text(prompt)

    def cut(_sig, _frm) -> None:
        with open(STORE / "signals.jsonl", "a") as f:
            f.write(json.dumps({"signal": "INT", "session": sid, "pid": os.getpid()}) + "\n")
        msg = f'session "{sid}": flush on a closed handle'
        say("error", message=msg)
        sys.stderr.write(f"dsh: {msg}\n")
        sys.exit(1)
    signal.signal(signal.SIGINT, cut)
    say("session", sessionId=sid, cwd=os.getcwd())
    status("turn_start")
    status("step_start", step=1)
    if "FAIL" in prompt:
        err = {"message": '401: {"message":"Missing Authentication header","code":401}', "code": "AUTH"}
        status("step_end", step=1)
        status("turn_end", reason={"kind": "error", "error": err})
        say("final", sessionId=sid, reason={"kind": "error", "error": err}, text="")
        sys.stderr.write(f"dsh: AUTH: {err['message']}\n")
        return 1
    say("thinking", text="Thinking about it.")
    step = 1
    if "TOOL" in prompt:
        Path("fake.txt").write_text("hi\n")
        say("tool_call", callId="call-1", tool="write",
            input={"file_path": str(Path("fake.txt").resolve()), "content": "hi\n"})
        say("tool_result", callId="call-1", status="completed", result="Wrote file")
        status("step_end", step=1, usage={"inputTokens": 2000, "outputTokens": 50, "totalTokens": 2050})
        step = 2
        status("step_start", step=2)
    if "SHELL:" in prompt:
        cmd = prompt.split("SHELL:", 1)[1].strip()
        r = subprocess.run(["bash", "-c", cmd], capture_output=True, text=True, stdin=subprocess.DEVNULL)
        out = f"{r.stdout}{r.stderr}exit={r.returncode}"
        say("tool_call", callId="call-sh", tool="bash", input={"command": cmd, "description": "run it"})
        say("tool_result", callId="call-sh", status="completed", result=out)
        say("text", text="SHELL OUTPUT: " + out)
        status("step_end", step=step, usage={"inputTokens": 10, "outputTokens": 5, "totalTokens": 15})
        status("turn_end", reason={"kind": "completed"})
        say("final", sessionId=sid, reason={"kind": "completed"}, text="SHELL OUTPUT: " + out)
        return 0
    if "SLOW" in prompt:
        say("tool_call", callId="call-slow", tool="bash", input={"command": "sleep 60"})
        status("step_end", step=step, usage={"inputTokens": 100000, "outputTokens": 5000, "totalTokens": 105000})
        time.sleep(30)
    answer = "Fake dsh answer to: " + prompt.strip()[:60]
    say("text", text=answer)
    if "NOEND" in prompt:
        return 0
    status("step_end", step=step, usage={"inputTokens": 262, "outputTokens": 49, "totalTokens": 6071,
                                         "cacheReadTokens": 5760})
    status("turn_end", reason={"kind": "completed"})
    say("final", sessionId=sid, reason={"kind": "completed"}, text=answer)
    return 0


if __name__ == "__main__":
    sys.exit(main())
