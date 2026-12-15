#!/usr/bin/env python3
"""Fake `codex` CLI for tests: `exec --json ... [-p profile] [-m model] [resume THREAD] -` with the message on stdin,
printing `codex exec --json` events and keeping a rollout file like codex-cli 0.172.0 (shapes copied from real runs).

Like the real one: a thread exists while its rollout ($CODEX_HOME/sessions/Y/M/D/rollout-...-<id>.jsonl) does, and
`resume` of another id prints `Error: thread/resume: ... no rollout found for thread id <id>` on stderr, nothing on
stdout, exit 1; the profile `-p NAME` is read from $CODEX_HOME/NAME.config.toml (invalid TOML: exit 1); the rollout
gets `turn_context` (the model) and `token_count` (thread totals, last call, context window); `turn.completed`
reports the thread's totals; SIGINT aborts the turn (recorded) and exits 1.

Prompt words: NOEND (an answer, then exit 0 without turn.completed), TOOL (item.started + item.completed of a command, a file change, a todo list), FAIL (turn.failed, exit
1), NOTICE (top-level `error` retry notices, then a normal answer), GIVEUP (retry notices, then exit 1 with nothing
else), STDERR (`Error: ...` on stderr, exit 1), SLOW (30 s after its first model call: interrupts, budgets),
SHELL: <command> (runs it with bash like its shell tool, its output in the answer).
Every call is appended to $FAKE_CODEX_DIR/calls.jsonl (argv, prompt, cwd, profile, env), signals to signals.jsonl.
`--version`, `debug models`, `login status`, `login --device-auth` ($FAKE_CODEX_LOGIN: ok | refuse | wait).
"""
from __future__ import annotations

import json
import os
import signal
import sys
import time
import tomllib
import uuid
from pathlib import Path

STORE = Path(os.environ.get("FAKE_CODEX_DIR") or f"/tmp/fake-codex-{os.getuid()}")
HOME = Path(os.environ.get("CODEX_HOME") or STORE / "codex-home")
TURN = {"input_tokens": 1200, "cached_input_tokens": 800, "output_tokens": 30, "reasoning_output_tokens": 10}
WINDOW = 258_400


def out(**kw) -> None:
    sys.stdout.write(json.dumps(kw) + "\n")
    sys.stdout.flush()


def box() -> dict:
    """What the engine sees of its walls (engines/sandbox.py): the server state hidden, a proxy, a read-only workspace."""
    st = os.environ.get("MAXXING_STATE") or ""
    try:
        hidden = bool(st) and "config.json" not in os.listdir(st)
    except OSError:
        hidden = True
    return {"state_hidden": hidden, "proxy": os.environ.get("HTTPS_PROXY"), "pid": os.getpid()}


def rollout(thread: str) -> Path | None:
    if (STORE / "forget").exists():                       # the conformance suite: the CLI lost its threads
        return None
    hits = sorted(HOME.glob(f"sessions/*/*/*/rollout-*-{thread}.jsonl"))
    return hits[-1] if hits else None


def record(path: Path | None, kind: str, payload: dict) -> None:
    if path is not None:
        with open(path, "a") as f:
            f.write(json.dumps({"timestamp": time.time(), "type": kind, "payload": payload}) + "\n")


def totals(path: Path | None) -> dict:
    tot = {k: 0 for k in TURN}
    for line in (path.read_text().splitlines() if path and path.is_file() else []):
        ev = json.loads(line)                              # a damaged record: skipped, like the real one
        p = (ev.get("payload") or {}) if isinstance(ev, dict) else {}
        if isinstance(p, dict) and p.get("type") == "token_count" and "total_token_usage" in (p.get("info") or {}):
            tot = dict(p["info"]["total_token_usage"])
    return tot


def login(a: list[str]) -> int:
    if "status" in a:
        if (HOME / "auth.json").is_file():
            print("Logged in using ChatGPT")
            return 0
        print("Not logged in")
        return 1
    print("Follow these steps to sign in with ChatGPT using device code authorization:\n\n"
          "1. Open this link in your browser and sign in to your account\n   https://auth.openai.com/codex/device\n\n"
          "2. Enter this one-time code (expires in 15 minutes)\n   ABCD-12345\n", flush=True)
    mode = os.environ.get("FAKE_CODEX_LOGIN") or "ok"
    if mode == "refuse":
        print("Error logging in with device code: device code request failed with status 403 Forbidden")
        return 1
    if mode == "wait":
        time.sleep(60)
        return 1
    (HOME / "auth.json").write_text(json.dumps({"tokens": {"refresh_token": "r", "access_token": "a"}}))
    return 0


def main() -> int:
    a = sys.argv[1:]
    if "--version" in a:
        print("codex-cli 0.172.0")
        return 0
    if a[:2] == ["debug", "models"]:
        print(json.dumps({"models": [{"slug": "gpt-6-luna", "visibility": "list", "priority": 7,
                                      "context_window": 272000},
                                     {"slug": "gpt-6.2-sol", "visibility": "list", "priority": 1,
                                      "context_window": 500000},
                                     {"slug": "codex-auto-review", "visibility": "hide", "priority": 0}]}))
        return 0
    if a[:1] == ["login"]:
        return login(a)
    prompt = sys.stdin.read()
    profile: dict = {}
    if "-p" in a:
        try:
            profile = tomllib.loads((HOME / f"{a[a.index('-p') + 1]}.config.toml").read_text())
        except (OSError, tomllib.TOMLDecodeError) as e:
            sys.stderr.write(f"Error: failed to load profile: {e}\n")
            return 1
    STORE.mkdir(parents=True, exist_ok=True)
    with open(STORE / "calls.jsonl", "a") as f:
        f.write(json.dumps({"argv": a, "prompt": prompt, "cwd": os.getcwd(), "profile": profile,
                            "env": {k: os.environ.get(k) for k in ("CODEX_HOME", "CODEX_API_KEY",
                                                                   "OPENROUTER_API_KEY")},
                            "box": box(), "mcp_env": {k: v for k, v in os.environ.items() if k.startswith("MX_MCP_")}})
                + "\n")
    model = a[a.index("-m") + 1] if "-m" in a else "gpt-6.2-sol"
    if "resume" in a:
        thread = a[a.index("resume") + 1]
        path = rollout(thread)
        if path is None:
            sys.stderr.write(f"Error: thread/resume: thread/resume failed: no rollout found for thread id {thread} "
                             "(code -32600)\n")
            return 1
    else:
        thread = str(uuid.uuid4())
        path = None
        if "--ephemeral" not in a:
            day = HOME / "sessions" / time.strftime("%Y/%m/%d")
            day.mkdir(parents=True, exist_ok=True)
            path = day / f"rollout-{time.strftime('%Y-%m-%dT%H-%M-%S')}-{thread}.jsonl"
            record(path, "session_meta", {"id": thread, "cwd": os.getcwd()})

    def aborted(_sig, _frm) -> None:
        with open(STORE / "signals.jsonl", "a") as f:
            f.write(json.dumps({"signal": "INT", "thread": thread, "pid": os.getpid()}) + "\n")
        record(path, "event_msg", {"type": "turn_aborted"})
        sys.exit(1)
    signal.signal(signal.SIGINT, aborted)

    out(type="thread.started", thread_id=thread)
    record(path, "turn_context", {"cwd": os.getcwd(), "model": model})
    out(type="turn.started")
    tot = {k: v + TURN[k] for k, v in totals(path).items()}

    def tokens() -> None:
        record(path, "event_msg", {"type": "token_count", "info": {"total_token_usage": tot, "last_token_usage": TURN,
                                                                    "model_context_window": WINDOW}})
    if "NOTICE" in prompt or "GIVEUP" in prompt:
        for i in (1, 2):
            out(type="error", message=f"Reconnecting... {i}/5 (stream disconnected before completion)")
        if "GIVEUP" in prompt:
            return 1
    if "STDERR" in prompt:
        sys.stderr.write("WARNING: proceeding, even though we could not create PATH aliases\n")
        sys.stderr.write("Error: unexpected status 401 Unauthorized: Your refresh token has expired, please log in "
                         "again\n")
        return 1
    if "FAIL" in prompt:
        out(type="turn.failed", error={"message": "unexpected status 429 Too Many Requests: usage limit reached"})
        return 1
    if "TOOL" in prompt:
        out(type="item.started", item={"id": "item_0", "type": "todo_list",
                                       "items": [{"text": "write the file", "completed": False}]})
        out(type="item.started", item={"id": "item_1", "type": "command_execution", "command": "echo hi > fake.txt",
                                       "aggregated_output": "", "exit_code": None, "status": "in_progress"})
        Path("fake.txt").write_text("hi\n")
        out(type="item.completed", item={"id": "item_1", "type": "command_execution", "command": "echo hi > fake.txt",
                                         "aggregated_output": "", "exit_code": 0, "status": "completed"})
        out(type="item.completed", item={"id": "item_2", "type": "file_change", "status": "completed",
                                         "changes": [{"path": str(Path("fake.txt").resolve()), "kind": "add"}]})
        out(type="item.completed", item={"id": "item_0", "type": "todo_list",
                                         "items": [{"text": "write the file", "completed": True}]})
    if "SLOW" in prompt:
        tokens()
        time.sleep(30)
    answer = "Fake Codex answer to: " + prompt.strip()[-60:]
    if "SHELL:" in prompt:
        import subprocess
        cmd = prompt.split("SHELL:", 1)[1].strip()
        r = subprocess.run(["bash", "-c", cmd], capture_output=True, text=True, stdin=subprocess.DEVNULL)
        answer = f"SHELL OUTPUT: {r.stdout}{r.stderr}exit={r.returncode}"
    out(type="item.completed", item={"id": "item_3", "type": "agent_message", "text": answer})
    if "NOEND" in prompt:                       # exits 0 without turn.completed
        return 0
    if "SLOW" not in prompt:
        tokens()
    out(type="turn.completed", usage={k: tot[k] for k in ("input_tokens", "cached_input_tokens", "output_tokens")})
    return 0


if __name__ == "__main__":
    sys.exit(main())
