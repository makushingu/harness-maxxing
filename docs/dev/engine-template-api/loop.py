#!/usr/bin/env python3
"""A minimal agent loop: one user message in, an answer out, a model reached through an OpenAI-style chat completions
API (`POST <base>/chat/completions`), three tools (run a shell command, read a file, write a file).

    loop.py --model NAME [--thread ID] [--tools run_shell,read_file,write_file]      (the message on stdin)

It prints JSON lines, nothing else on stdout (engine.py turns them into Harness events):
    {"type": "session", "id": ...}                          the thread (given, or new)
    {"type": "text", "text": ...}                           what the model said
    {"type": "tool", "id", "name", "input", "output", "error"}
    {"type": "usage", "input", "output", "cached"}          tokens of one model call (engine.py prices them)
    {"type": "error", "message": ...}
    {"type": "done"}                                        the end of the turn (an exit without it is a failed turn)

Harness starts it as the engine's own process, INSIDE its walls: the files it may not read or write, the network
it may not reach are enforced from outside, so the tools below check nothing - a refusal arrives as an OS error and
is handed to the model as the tool's result. History: one file per thread in $ACME_API_HOME/threads.
Environment: ACME_API_HOME, ACME_API_BASE, ACME_API_KEY, ACME_API_INSTRUCTIONS (a file: the system prompt), and for
tests ACME_API_FAKE (a Python file with `respond(body) -> (status, json)`: it answers instead of the network).
Stdlib only."""
from __future__ import annotations

import importlib.util
import json
import os
import signal
import subprocess
import sys
import urllib.error
import urllib.request
import uuid
from pathlib import Path

HOME = Path(os.environ.get("ACME_API_HOME") or "/tmp/acme-api-home")
MAX_STEPS = 20                                    # model calls in one turn
SCHEMAS = {
    "run_shell": {"command": "the shell command to run"},
    "read_file": {"path": "the file to read"},
    "write_file": {"path": "the file to write", "content": "its whole new content"},
}


class Interrupted(Exception):
    pass


def say(**ev) -> None:
    sys.stdout.write(json.dumps(ev) + "\n")
    sys.stdout.flush()


def on_interrupt(_sig, _frame) -> None:
    # RAISE: a blocking read of the model's answer is retried after a handler that returns (PEP 475), so only an
    # exception cuts the wait short. Harness sends SIGINT to stop the turn and expects the thread to be kept.
    raise Interrupted()


def tools(names: list[str]) -> list[dict]:
    return [{"type": "function", "function": {"name": n, "description": n, "parameters": {
        "type": "object", "properties": {k: {"type": "string", "description": d} for k, d in SCHEMAS[n].items()}}}}
        for n in names]


def run_tool(name: str, args: dict) -> tuple[dict, str, bool]:
    """-> (the input as shown, the output for the model, is it an error)."""
    if name == "run_shell":
        cmd = str(args.get("command") or "")
        r = subprocess.run(["bash", "-c", cmd], capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=300)
        return {"command": cmd}, f"{r.stdout}{r.stderr}exit={r.returncode}"[-20000:], r.returncode != 0
    path = os.path.abspath(str(args.get("path") or ""))
    try:
        if name == "read_file":
            return {"path": path}, Path(path).read_text(errors="replace")[:20000], False
        if name == "write_file":
            content = str(args.get("content") or "")
            Path(path).write_text(content)
            return {"path": path, "content": content}, f"wrote {len(content)} characters", False
    except OSError as e:                          # the walls (or the OS) refuse: the model is told, it may try another way
        return {"path": path}, f"error: {e}", True
    return {}, f"unknown tool {name}", True


def complete(body: dict) -> dict:
    """One model call. Raises RuntimeError with a readable message."""
    fake = os.environ.get("ACME_API_FAKE")
    if fake:                                      # tests: no network inside the walls, the "model" is a function
        spec = importlib.util.spec_from_file_location("acme_api_fake_model", fake)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        code, obj = mod.respond(body)
        if code != 200:
            raise RuntimeError(f"model API: HTTP {code}")
        return obj
    req = urllib.request.Request(os.environ["ACME_API_BASE"].rstrip("/") + "/chat/completions", method="POST",
                                 data=json.dumps(body).encode(), headers={
                                     "content-type": "application/json",
                                     "authorization": "Bearer " + os.environ.get("ACME_API_KEY", "")})
    try:
        with urllib.request.urlopen(req, timeout=300) as r:
            return json.load(r)
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"model API: HTTP {e.code} {e.read()[:200].decode(errors='replace')}") from e
    except (urllib.error.URLError, OSError, ValueError) as e:
        raise RuntimeError(f"model API: {e}") from e


def main(argv: list[str]) -> int:
    if "--version" in argv:
        print("acme-loop 1.0.0")
        return 0
    opt = {k: argv[argv.index(k) + 1] for k in ("--model", "--thread", "--tools") if k in argv}
    model = opt.get("--model", "").split("/", 1)[-1]          # `openrouter/acme/small` -> `acme/small`
    names = [n for n in (opt["--tools"].split(",") if "--tools" in opt else SCHEMAS) if n in SCHEMAS]
    (HOME / "threads").mkdir(parents=True, exist_ok=True)
    thread = opt.get("--thread") or "acme_" + uuid.uuid4().hex[:16]
    path = HOME / "threads" / f"{thread}.json"
    if "--thread" in opt and not path.is_file():
        sys.stderr.write(f"acme-loop: unknown thread {thread}\n")      # engine.py's LOST pattern matches this
        return 2
    history = json.loads(path.read_text()) if path.is_file() else []
    instructions = Path(os.environ["ACME_API_INSTRUCTIONS"]).read_text() if os.environ.get("ACME_API_INSTRUCTIONS") else ""
    history.append({"role": "user", "content": sys.stdin.read()})
    signal.signal(signal.SIGINT, on_interrupt)
    say(type="session", id=thread)
    rc = 0
    try:
        for _ in range(MAX_STEPS):
            body = {"model": model, "messages": ([{"role": "system", "content": instructions}] if instructions else [])
                    + history}
            if names:
                body["tools"] = tools(names)
            reply = complete(body)
            u = reply.get("usage") or {}
            say(type="usage", input=u.get("prompt_tokens", 0), output=u.get("completion_tokens", 0),
                cached=(u.get("prompt_tokens_details") or {}).get("cached_tokens", 0))
            msg = reply["choices"][0]["message"]
            history.append(msg)
            if msg.get("content"):
                say(type="text", text=msg["content"])
            calls = msg.get("tool_calls") or []
            for c in calls:
                fn = c["function"]
                try:
                    args = json.loads(fn.get("arguments") or "{}")
                except ValueError:
                    args = {}
                if fn["name"] in names:
                    shown, out, err = run_tool(fn["name"], args)
                else:
                    shown, out, err = {}, f"unknown tool {fn['name']}", True
                say(type="tool", id=c["id"], name=fn["name"], input=shown, output=out, error=err)
                history.append({"role": "tool", "tool_call_id": c["id"], "content": out})
            if not calls:
                say(type="done")                  # the end of the turn: without it Harness reports a failed turn
                break
        else:
            say(type="error", message=f"stopped after {MAX_STEPS} steps without a final answer")
            rc = 1
    except Interrupted:
        rc = 130                                  # stopped on purpose: Harness knows, the thread below is kept
    except (RuntimeError, KeyError, IndexError) as e:
        say(type="error", message=str(e) or "the model gave an answer this loop cannot read")
        rc = 1
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(history))           # also after an interrupt or an error: the thread goes on from here
    tmp.replace(path)
    return rc


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
