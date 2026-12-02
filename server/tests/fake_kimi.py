#!/usr/bin/env python3
"""Fake `kimi` CLI for tests: `kimi acp`, an Agent Client Protocol agent on stdin/stdout - shapes copied from real
runs of Kimi Code 2.8 (initialize, session/new, session/load, session/set_mode, session/prompt, session/cancel,
session/update notifications, session/request_permission).

Like the real one: sessions live in $KIMI_CODE_HOME/sessions, loading an unknown one is the JSON-RPC error
"Invalid params: Unknown sessionId", a load replays the history as updates BEFORE its reply, the usage comes AFTER
the prompt's reply, and outside the "yolo" mode a write asks for permission first.

Prompt words: TOOL (writes fake.txt with its Write tool), SHELL: <command> (runs it for real with bash, its output in
the answer), SLOW (works until cancelled), FAIL (the prompt fails: a provider error), NOEND (exits without replying).
A file `forget` in $FAKE_KIMI_DIR makes it forget every session. Every prompt is appended to
$FAKE_KIMI_DIR/calls.jsonl ({argv, prompt, cwd, loaded, mode, home, model, instructions, servers, asked, allowed}).
`--version` prints "2.8.1".
"""
from __future__ import annotations

import json
import os
import select
import subprocess
import sys
import uuid
from pathlib import Path

STORE = Path(os.environ.get("FAKE_KIMI_DIR") or f"/tmp/fake-kimi-{os.getuid()}")
HOME = Path(os.environ.get("KIMI_CODE_HOME") or STORE / "home")


def send(**msg) -> None:
    sys.stdout.write(json.dumps({"jsonrpc": "2.0", **msg}) + "\n")
    sys.stdout.flush()


def update(sid: str, what: str, **more) -> None:
    send(method="session/update", params={"sessionId": sid, "update": {"sessionUpdate": what, **more}})


def text(t: str) -> dict:
    return {"type": "text", "text": t}


def read(timeout: float | None = None) -> dict | None:
    """The next message of the client (None: end of input, or nothing within `timeout`)."""
    if timeout is not None and not select.select([sys.stdin], [], [], timeout)[0]:
        return None
    line = sys.stdin.readline()
    return json.loads(line) if line.strip() else None


def tool(sid: str, uid: str, name: str, kind: str, raw: dict, out: str, failed: bool = False) -> None:
    update(sid, "tool_call", toolCallId=uid, title=name, kind=kind, status="pending",
           content=[{"type": "content", "content": text("")}])
    update(sid, "tool_call_update", toolCallId=uid, title=f"Running {name}", kind=kind, status="in_progress",
           rawInput=raw, content=[{"type": "content", "content": text(json.dumps(raw))}])
    update(sid, "tool_call_update", toolCallId=uid, status="failed" if failed else "completed",
           content=[{"type": "content", "content": text(out)}], rawOutput=out)


def main() -> int:
    a = sys.argv[1:]
    if "--version" in a or "-V" in a:
        print("2.8.1")
        return 0
    if a[:1] != ["acp"]:
        sys.stderr.write("error: only `kimi acp` is faked\n")
        return 1
    STORE.mkdir(parents=True, exist_ok=True)
    sessions = HOME / "sessions"
    sessions.mkdir(parents=True, exist_ok=True)
    sid, mode, loaded, servers = "", "default", False, []
    while (m := read()) is not None:
        method, rid, p = m.get("method"), m.get("id"), m.get("params") or {}
        if method == "initialize":
            send(id=rid, result={"protocolVersion": 1, "agentCapabilities": {"loadSession": True},
                                 "agentInfo": {"name": "Kimi Code CLI", "version": "2.8.1"}})
        elif method == "session/new":
            sid, servers = "session_" + str(uuid.uuid4()), p.get("mcpServers") or []
            (sessions / f"{sid}.json").write_text("[]")
            send(id=rid, result={"sessionId": sid})
        elif method == "session/load":
            f = sessions / f"{p.get('sessionId')}.json"
            if (STORE / "forget").exists() or not f.is_file():
                send(id=rid, error={"code": -32602, "message": f"Invalid params: Unknown sessionId: "
                                                               f"{p.get('sessionId')}"})
                continue
            sid, loaded, servers = p["sessionId"], True, p.get("mcpServers") or []
            for old in json.loads(f.read_text()):          # the history, replayed before the reply
                update(sid, "user_message_chunk", content=text(old))
                update(sid, "agent_message_chunk", content=text("(earlier answer)"))
            send(id=rid, result={})
        elif method == "session/set_mode":
            mode = p.get("modeId") or mode
            update(sid, "current_mode_update", currentModeId=mode)
            send(id=rid, result={})
        elif method == "session/prompt":
            prompt = "".join(b.get("text", "") for b in p.get("prompt") or [])
            f = sessions / f"{sid}.json"
            f.write_text(json.dumps([*json.loads(f.read_text()), prompt]))
            try:
                instructions = (HOME / "AGENTS.md").read_text()
            except OSError:
                instructions = ""
            call = {"argv": a, "prompt": prompt, "cwd": os.getcwd(), "loaded": loaded, "mode": mode,
                    "home": str(HOME), "model": {k: v for k, v in os.environ.items() if k.startswith("KIMI_MODEL_")},
                    "instructions": instructions, "servers": servers, "asked": False, "allowed": None}

            def record() -> None:
                with open(STORE / "calls.jsonl", "a") as fh:
                    fh.write(json.dumps(call) + "\n")
            if "NOEND" in prompt:
                update(sid, "agent_message_chunk", content=text("half an answer"))
                record()
                return 0
            if "FAIL" in prompt:
                record()
                send(id=rid, error={"code": -32000, "message": "Authentication required: Invalid API key"})
                update(sid, "usage_update", used=72, size=262144)
                continue
            update(sid, "agent_thought_chunk", content=text("Thinking "))
            update(sid, "agent_thought_chunk", content=text("about it."))
            if "TOOL" in prompt:
                ok = True
                if mode != "yolo":                          # a write asks first, as the real one does
                    call["asked"] = True
                    send(id=0, method="session/request_permission", params={"sessionId": sid, "options": [
                        {"optionId": "approve_once", "name": "Approve once", "kind": "allow_once"},
                        {"optionId": "approve_always", "name": "Approve for this session", "kind": "allow_always"},
                        {"optionId": "reject", "name": "Reject", "kind": "reject_once"}],
                        "toolCall": {"toolCallId": "0:functions_Write_0", "title": "Write"}})
                    ans = read(30) or {}
                    ok = ((ans.get("result") or {}).get("outcome") or {}).get("optionId", "").startswith("approve")
                    call["allowed"] = ok
                if ok:
                    Path("fake.txt").write_text("hi\n")
                tool(sid, "0:functions_Write_0", "Write", "edit",
                     {"path": str(Path("fake.txt").resolve()), "content": "hi\n"},
                     "Wrote 3 bytes" if ok else "Rejected by user", failed=not ok)
            if "SHELL:" in prompt:
                cmd = prompt.split("SHELL:", 1)[1].strip()
                r = subprocess.run(["bash", "-c", cmd], capture_output=True, text=True, stdin=subprocess.DEVNULL)
                out = f"{r.stdout}{r.stderr}exit={r.returncode}"
                tool(sid, "0:functions_Bash_0", "Bash", "execute", {"command": cmd, "cwd": os.getcwd()}, out)
                update(sid, "agent_message_chunk", content=text("SHELL OUTPUT: " + out))
                record()
                send(id=rid, result={"stopReason": "end_turn"})
                update(sid, "usage_update", used=1200, size=262144)
                continue
            if "SLOW" in prompt:
                update(sid, "tool_call", toolCallId="0:functions_Bash_0", title="Bash", kind="execute",
                       status="pending", content=[])
                update(sid, "tool_call_update", toolCallId="0:functions_Bash_0", status="in_progress",
                       rawInput={"command": "sleep 60"}, content=[])
                record()
                cancelled = False
                while (c := read(30)) is not None:
                    if c.get("method") == "session/cancel":
                        cancelled = True
                        break
                if not cancelled:
                    return 0
                with open(STORE / "signals.jsonl", "a") as fh:
                    fh.write(json.dumps({"cancel": sid}) + "\n")
                update(sid, "tool_call_update", toolCallId="0:functions_Bash_0", status="failed",
                       content=[{"type": "content", "content": text("Interrupted by user")}],
                       rawOutput="Interrupted by user")
                send(id=rid, result={"stopReason": "cancelled"})
                update(sid, "usage_update", used=1300, size=262144)
                continue
            answer = "Fake Kimi answer to: " + prompt.strip()[:60]
            update(sid, "agent_message_chunk", content=text(answer[:10]))
            update(sid, "agent_message_chunk", content=text(answer[10:]))
            record()
            send(id=rid, result={"stopReason": "end_turn"})
            update(sid, "usage_update", used=12130, size=262144)
        elif rid is not None:
            send(id=rid, error={"code": -32601, "message": "Method not found"})
    return 0


if __name__ == "__main__":
    sys.exit(main())
