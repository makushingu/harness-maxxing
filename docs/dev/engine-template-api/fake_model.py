"""The fake model of the template's tests: `respond(body) -> (HTTP status, JSON)`, a pure function the loop calls
instead of the network (loop.py, $ACME_API_FAKE), so nothing leaves the process - inside Harness's walls only ports
80 and 443 of allow-listed hosts are reachable anyway.

A word of the user's message drives it: TOOL (writes a file), SHELL: <command> (runs it for real, says its output),
SLOW (waits until interrupted), FAIL (the API answers 500)."""
from __future__ import annotations

import json
import time


def tool_call(name: str, **args) -> dict:
    return {"role": "assistant", "content": None, "tool_calls": [{
        "id": "call_1", "type": "function", "function": {"name": name, "arguments": json.dumps(args)}}]}


def respond(body: dict) -> tuple[int, dict]:
    messages = body["messages"]
    last = messages[-1]
    user = [m for m in messages if m["role"] == "user"][-1]["content"]
    if last["role"] == "user" and "FAIL" in user:
        return 500, {"error": "boom"}
    if last["role"] == "user" and "SLOW" in user:
        time.sleep(60)
    if last["role"] == "tool":                    # the tool ran: the model reads its result and answers
        reply = {"role": "assistant", "content": ("SHELL OUTPUT: " if "SHELL:" in user else "Done: ") + last["content"]}
    elif "SHELL:" in user:
        reply = tool_call("run_shell", command=user.split("SHELL:", 1)[1].strip())
    elif "TOOL" in user:
        reply = tool_call("write_file", path="acme-api-out.txt", content="made by the acme loop\n")
    else:
        reply = {"role": "assistant", "content": f"Model answer to: {user[:60]}"}
    return 200, {"choices": [{"message": reply}],
                 "usage": {"prompt_tokens": 400 + 100 * len(messages), "completion_tokens": 20,
                           "prompt_tokens_details": {"cached_tokens": 50}}}
