#!/usr/bin/env python3
"""Fake `codex` CLI for tests: `exec --json ... [-m model] [resume THREAD] -` with the message on stdin, printing
`codex exec --json` events (thread.started, turn.started, item.completed, turn.completed / turn.failed) - shapes copied
from real runs of codex-cli 0.172.0.

Prompt words: TOOL (a command_execution + a file_change), FAIL (turn.failed). Every call is appended to
$FAKE_CODEX_DIR/calls.jsonl (argv, prompt, cwd, a few env vars). `--version` prints "codex-cli 0.172.0";
`debug models` prints a two-model catalogue.
"""
from __future__ import annotations

import json
import os
import sys
import uuid
from pathlib import Path

STORE = Path(os.environ.get("FAKE_CODEX_DIR") or f"/tmp/fake-codex-{os.getuid()}")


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


def main() -> int:
    a = sys.argv[1:]
    if "--version" in a:
        print("codex-cli 0.172.0")
        return 0
    if a[:2] == ["debug", "models"]:
        print(json.dumps({"models": [{"slug": "gpt-6.2-sol", "visibility": "list"},
                                     {"slug": "gpt-6-luna", "visibility": "list"},
                                     {"slug": "codex-auto-review", "visibility": "hide"}]}))
        return 0
    prompt = sys.stdin.read()
    thread = a[a.index("resume") + 1] if "resume" in a else str(uuid.uuid4())
    STORE.mkdir(parents=True, exist_ok=True)
    with open(STORE / "calls.jsonl", "a") as f:
        f.write(json.dumps({"argv": a, "prompt": prompt, "cwd": os.getcwd(),
                            "env": {k: os.environ.get(k) for k in ("CODEX_HOME", "CODEX_API_KEY", "OPENROUTER_API_KEY")},
                            "box": box(), "mcp_env": {k: v for k, v in os.environ.items() if k.startswith("MX_MCP_")}})
                + "\n")
    out(type="thread.started", thread_id=thread)
    out(type="turn.started")
    if "FAIL" in prompt:
        out(type="turn.failed", error={"message": "unexpected status 429 Too Many Requests: usage limit reached"})
        return 0
    if "TOOL" in prompt:
        Path("fake.txt").write_text("hi\n")
        out(type="item.completed", item={"id": "item_1", "type": "command_execution", "command": "echo hi > fake.txt",
                                         "aggregated_output": "", "exit_code": 0, "status": "completed"})
        out(type="item.completed", item={"id": "item_2", "type": "file_change", "status": "completed",
                                         "changes": [{"path": str(Path("fake.txt").resolve()), "kind": "add"}]})
    out(type="item.completed", item={"id": "item_3", "type": "agent_message",
                                     "text": "Fake Codex answer to: " + prompt.strip()[-60:]})
    out(type="turn.completed", usage={"input_tokens": 1200, "cached_input_tokens": 800, "output_tokens": 30,
                                      "reasoning_output_tokens": 10})
    return 0


if __name__ == "__main__":
    sys.exit(main())
