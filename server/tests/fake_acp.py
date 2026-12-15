"""Fake ACP agents for tests: one Agent Client Protocol agent on stdin/stdout, shaped by a `flavor` (a dict) so that it
speaks like a given CLI. Each fake CLI is a few lines (`tests/fake_qwen.py`...): its flavor, from real runs of the
real CLI, then `fake_acp.main(FLAVOR)`.

A flavor (every key but `name`, `version` and `home_env` / `home` is optional):
  name, version     "qwen", "0.29.1" (`--version` prints the version)
  acp(argv)         True when the command line is its ACP command (else it fails like a CLI used wrongly)
  home_env          the variable of its home ($X/sessions holds the sessions; $X/<instructions> its instructions),
                    or home(argv) when its home is given on its command line
  instructions      the instructions file in its home ("AGENTS.md")
  key_env           a variable it needs: without it session/new fails "Authentication required"
  auth              an auth method that must be selected (`authenticate`) before a session
  lost(sid)         the JSON-RPC error of session/load for a session it does not know
  yolo(st)          True when it asks nothing; `st` = {argv, mode, config: {option: value}, new: params of
                    session/new or load}
  options           the choices of its permission request
  tool(up, uid, name, kind, raw, out, failed)   prints a tool call its way (`up(what, **fields)` = one update)
  write, shell      (tool name, ACP kind, raw input of a path / of a command) of its file and shell tools
  thoughts          False: it sends no thought
  end(up, used)     what it sends at the end of a model call, before the reply (per call tokens in a chunk...)
  reply(used)       what its prompt reply carries besides stopReason (a turn's tokens)
  window            the size it says in usage_update (None: it sends no usage_update)
  fork              True: it answers session/fork (a copy of a session of its home; each one is appended to
                    $FAKE_<NAME>_DIR/forks.jsonl)
  env               prefixes of the environment variables recorded with each call

Prompt words: TOOL (writes fake.txt with its write tool), SHELL: <command> (runs it for real with bash, its output in
the answer), SLOW (works until cancelled), FAIL (the prompt fails: a provider error), NOEND (exits without replying),
ASK (it asks the user a question, when the flavor has `ask`), WAIT (works until a second prompt comes - an inject,
answered at once - or a cancel; the injected text is in its answer; one with REFUSE is refused and ends the wait; one with HANG
ends the first prompt and works on until a cancel), PLAN (gives a plan for approval, when the
flavor has `plan`: `plan(sid, text)` = the params of its request; then stops if a cancel comes). A file `forget` in $FAKE_<NAME>_DIR makes it forget
every session. Every prompt is appended to $FAKE_<NAME>_DIR/calls.jsonl ({argv, prompt, cwd, loaded, mode, config,
home, env, instructions, servers, meta (the `_meta` of session/new or load), asked, allowed,
auth, blocks (the types of the prompt's blocks), images (their mime types), injected, plan}).
"""
from __future__ import annotations

import json
import os
import select
import subprocess
import sys
import uuid
from pathlib import Path


def send(**msg) -> None:
    sys.stdout.write(json.dumps({"jsonrpc": "2.0", **msg}) + "\n")
    sys.stdout.flush()


def text(t: str) -> dict:
    return {"type": "text", "text": t}


def read(timeout: float | None = None) -> dict | None:
    """The next message of the client (None: end of input, or nothing within `timeout`)."""
    if timeout is not None and not select.select([sys.stdin], [], [], timeout)[0]:
        return None
    line = sys.stdin.readline()
    return json.loads(line) if line.strip() else None


def plain_tool(up, uid: str, name: str, kind: str, raw: dict, out: str, failed: bool = False) -> None:
    """A tool call named by its title (the most common shape)."""
    up("tool_call", toolCallId=uid, title=name, kind=kind, status="pending", rawInput={})
    up("tool_call_update", toolCallId=uid, status="in_progress", rawInput=raw)
    up("tool_call_update", toolCallId=uid, status="failed" if failed else "completed",
       content=[{"type": "content", "content": text(out)}], rawOutput=out)


OPTIONS = [{"optionId": "allow-always", "name": "Always allow", "kind": "allow_always"},
           {"optionId": "allow-once", "name": "Allow once", "kind": "allow_once"},
           {"optionId": "reject-once", "name": "Reject", "kind": "reject_once"}]


def main(fl: dict) -> int:
    a = sys.argv[1:]
    if "--version" in a or "-V" in a:
        print(fl["version"])
        return 0
    if not fl.get("acp", lambda argv: True)(a):
        sys.stderr.write(f"error: only the ACP command of {fl['name']} is faked\n")
        return 1
    name = fl["name"].upper()
    store = Path(os.environ.get(f"FAKE_{name}_DIR") or f"/tmp/fake-{fl['name']}-{os.getuid()}")
    home = Path(fl["home"](a) if fl.get("home") else os.environ.get(fl["home_env"]) or store / "home")
    store.mkdir(parents=True, exist_ok=True)
    sessions = home / "sessions"
    sessions.mkdir(parents=True, exist_ok=True)
    tool = fl.get("tool", plain_tool)
    w_name, w_kind, w_raw = fl.get("write", ("write", "edit", lambda p: {"path": p, "content": "hi\n"}))
    s_name, s_kind, s_raw = fl.get("shell", ("shell", "execute", lambda c: {"command": c}))
    window = fl.get("window", 262144)
    st = {"argv": a, "mode": "default", "config": {}, "new": {}}
    sid, loaded, authed = "", False, ""

    def up(what: str, **more) -> None:
        send(method="session/update", params={"sessionId": sid, "update": {"sessionUpdate": what, **more}})

    def finish(rid, stop: str, used: int) -> None:
        if fl.get("end"):
            fl["end"](up, used)
        send(id=rid, result={"stopReason": stop, **(fl["reply"](used) if fl.get("reply") else {})})
        if window:
            up("usage_update", used=used, size=window)

    while (m := read()) is not None:
        method, rid, p = m.get("method"), m.get("id"), m.get("params") or {}
        if method == "initialize":
            send(id=rid, result={"protocolVersion": 1, "agentCapabilities": {"loadSession": True},
                                 "agentInfo": {"name": fl["name"], "version": fl["version"]},
                                 "authMethods": [{"id": fl["auth"], "name": fl["auth"]}] if fl.get("auth") else []})
        elif method == "authenticate":
            authed = p.get("methodId") or ""
            send(id=rid, result={})
        elif method in ("session/new", "session/load"):
            keys = [fl["key_env"]] if isinstance(fl.get("key_env"), str) else list(fl.get("key_env") or ())
            if (keys and not any(os.environ.get(k) for k in keys)) or (fl.get("auth") and authed != fl["auth"]):
                send(id=rid, error={"code": -32000, "message": "Authentication required"})
                continue
            st["new"] = p
            if method == "session/new":
                sid = str(uuid.uuid4())
                (sessions / f"{sid}.json").write_text("[]")
                send(id=rid, result={"sessionId": sid})
                continue
            f = sessions / f"{p.get('sessionId')}.json"
            if (store / "forget").exists() or not f.is_file():
                send(id=rid, error=fl.get("lost", lambda s: {"code": -32002, "message": f"Session not found: {s}"})(
                    p.get("sessionId")))
                continue
            sid, loaded = p["sessionId"], True
            for old in json.loads(f.read_text()):          # the history, replayed before the reply
                up("user_message_chunk", content=text(old))
                up("agent_message_chunk", content=text("(earlier answer)"))
            send(id=rid, result={})
        elif method == "session/fork" and fl.get("fork"):     # a copy of a session of its home, under a new id
            f = sessions / f"{p.get('sessionId')}.json"
            if not f.is_file():
                send(id=rid, error=fl.get("lost", lambda s: {"code": -32002, "message": f"Session not found: {s}"})(
                    p.get("sessionId")))
                continue
            st["new"], loaded = p, True
            sid = str(uuid.uuid4())
            (sessions / f"{sid}.json").write_text(f.read_text())
            with open(store / "forks.jsonl", "a") as fh:
                fh.write(json.dumps({"from": p.get("sessionId"), "to": sid, "home": str(home)}) + "\n")
            send(id=rid, result={"sessionId": sid})
        elif method == "session/set_mode":
            st["mode"] = p.get("modeId") or st["mode"]
            send(id=rid, result={})
        elif method == "session/set_config_option":
            st["config"][str(p.get("configId"))] = p.get("value")
            send(id=rid, result={})
        elif method == "session/prompt":
            blocks = [b for b in p.get("prompt") or [] if isinstance(b, dict)]
            prompt = "".join(b.get("text", "") for b in blocks)
            f = sessions / f"{sid}.json"
            f.write_text(json.dumps([*json.loads(f.read_text()), prompt]))
            try:
                instructions = (home / fl.get("instructions", "AGENTS.md")).read_text()
            except OSError:
                instructions = ""
            yolo = bool(fl.get("yolo", lambda s: s["mode"] == "yolo")(st))
            call = {"argv": a, "prompt": prompt, "cwd": os.getcwd(), "loaded": loaded, "mode": st["mode"],
                    "config": st["config"], "yolo": yolo, "home": str(home), "instructions": instructions,
                    "env": {k: v for k, v in os.environ.items() if k.startswith(tuple(fl.get("env") or ("\0",)))},
                    "servers": st["new"].get("mcpServers") or [], "meta": st["new"].get("_meta"), "asked": False,
                    "allowed": None, "auth": authed, "blocks": [b.get("type") for b in blocks],
                    "images": [b.get("mimeType") for b in blocks if b.get("type") == "image"],
                    "files": {n: (home / n).read_text() for n in fl.get("files", ()) if (home / n).is_file()}}

            def record() -> None:
                with open(store / "calls.jsonl", "a") as fh:
                    fh.write(json.dumps(call) + "\n")
            if "NOEND" in prompt:
                up("agent_message_chunk", content=text("half an answer"))
                record()
                return 0
            if "FAIL" in prompt:
                record()
                send(id=rid, error={"code": -32603, "message": "Internal error",
                                    "data": {"details": "401 Incorrect API key provided"}})
                continue
            if fl.get("thoughts", True):
                up("agent_thought_chunk", content=text("Thinking "))
                up("agent_thought_chunk", content=text("about it."))
            if "ASK" in prompt and fl.get("ask"):
                send(id=0, method="session/request_permission", params={"sessionId": sid, **fl["ask"]})
                ans = read(30) or {}
                call["question"] = (ans.get("result") or {}).get("outcome")
            if "PLAN" in prompt and fl.get("plan"):
                up("tool_call", toolCallId="plan-call", title="exit_plan", kind="switch_mode", status="in_progress",
                   rawInput={"plan": "1. Do it"})
                send(id=0, method="session/request_permission", params={"sessionId": sid, **fl["plan"]("1. Do it")})
                ans = read(30) or {}
                call["plan"] = (ans.get("result") or {}).get("outcome")
                nxt = read(5) or {}
                if nxt.get("method") == "session/cancel":
                    up("tool_call_update", toolCallId="plan-call", status="failed",
                       content=[{"type": "content", "content": text("Interrupted by the user.")}])
                    record()
                    finish(rid, "cancelled", 1100)
                    continue
            if "WAIT" in prompt:
                record()
                while (c := read(30)) is not None:
                    if c.get("method") == "session/prompt" and "HANG" in json.dumps(c.get("params")):
                        finish(rid, "end_turn", 1250)       # the first prompt ends, the late one works on
                        call["late"] = "working"
                        record()
                        nxt = read(15)
                        call["late"] = "cancelled" if (nxt or {}).get("method") == "session/cancel" else "not cut"
                        send(id=c.get("id"), result={"stopReason": "cancelled" if call["late"] == "cancelled"
                                                     else "end_turn"})
                        record()
                        break
                    if c.get("method") == "session/prompt" and "REFUSE" in json.dumps(c.get("params")):
                        send(id=c.get("id"), error={"code": -32603, "message": "Internal error",
                                                    "data": {"details": "busy"}})
                        break
                    if c.get("method") == "session/prompt":
                        call["injected"] = "".join(b.get("text", "") for b in (c.get("params") or {}).get("prompt")
                                                   or [])
                        send(id=c.get("id"), result={"stopReason": "end_turn"})
                        break
                    if c.get("method") == "session/cancel":
                        break
                if call.get("late"):
                    continue
                up("agent_message_chunk", content=text(f"Done, with: {call.get('injected') or 'nothing more'}"))
                record()
                finish(rid, "end_turn", 1250)
                continue
            if "TOOL" in prompt:
                ok = True
                if not yolo:                                # a write asks first, as the real one does
                    call["asked"] = True
                    send(id=0, method="session/request_permission", params={
                        "sessionId": sid, "options": fl.get("options", OPTIONS),
                        "toolCall": {"toolCallId": "call-write-0", "title": w_name}})
                    ans = read(30) or {}
                    out = (ans.get("result") or {}).get("outcome") or {}
                    picked = next((o for o in fl.get("options", OPTIONS) if o["optionId"] == out.get("optionId")), {})
                    ok = out.get("outcome") == "selected" and str(picked.get("kind", "")).startswith("allow")
                    call["allowed"], call["picked"] = ok, picked.get("kind")
                if ok:
                    Path("fake.txt").write_text("hi\n")
                tool(up, "call-write-0", w_name, w_kind, w_raw(str(Path("fake.txt").resolve())),
                     "Wrote 3 bytes" if ok else "Rejected by user", not ok)
            if "SHELL:" in prompt:
                cmd = prompt.split("SHELL:", 1)[1].strip()
                r = subprocess.run(["bash", "-c", cmd], capture_output=True, text=True, stdin=subprocess.DEVNULL)
                out = f"{r.stdout}{r.stderr}exit={r.returncode}"
                tool(up, "call-shell-0", s_name, s_kind, s_raw(cmd), out, False)
                up("agent_message_chunk", content=text("SHELL OUTPUT: " + out))
                record()
                finish(rid, "end_turn", 1200)
                continue
            if "SLOW" in prompt:
                up("tool_call", toolCallId="call-shell-0", title=s_name, kind=s_kind, status="pending",
                   rawInput=s_raw("sleep 60"), **fl.get("slow_more", {}))
                record()
                cancelled = False
                while (c := read(30)) is not None:
                    if c.get("method") == "session/cancel":
                        cancelled = True
                        break
                if not cancelled:
                    return 0
                with open(store / "signals.jsonl", "a") as fh:
                    fh.write(json.dumps({"cancel": sid}) + "\n")
                up("tool_call_update", toolCallId="call-shell-0", status="failed",
                   content=[{"type": "content", "content": text("Interrupted by user")}])
                finish(rid, "cancelled", 1300)
                continue
            answer = f"Fake {fl['name']} answer to: " + prompt.strip()[:60]
            up("agent_message_chunk", content=text(answer[:10]))
            up("agent_message_chunk", content=text(answer[10:]))
            record()
            finish(rid, "end_turn", 12130)
        elif rid is not None:
            send(id=rid, error={"code": -32601, "message": "Method not found"})
    return 0
