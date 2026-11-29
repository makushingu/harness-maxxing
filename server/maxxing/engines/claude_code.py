"""Claude Code: the default engine and the reference of the engine protocol (docs/dev/ENGINES.md).

Not an adapter: the runner starts `claude -p` itself (the protocol IS Claude Code's headless one, an adapter would
only copy its stdin to its stdout). This module gives Claude Code the same shape as every other engine module, so
the registry, the API (`/api/engines`) and Settings -> Engine treat it like the others:

    info(cfg, keys) -> {installed, pinned, needs}              its state for the API (its settings: engines.settings_of)
    SETTINGS                                                   the config keys that are its own (kept top-level
                                                               for compatibility: older configs, backups, crons)

Signing in, the model list and the CLI's own updates stay where they were (`claude_auth`, `api/claude.py`,
`claude_update`): Settings -> Engine shows them in Claude Code's panel.
"""
from __future__ import annotations

# Config keys of Claude Code (Settings -> Engine, Claude Code's panel). The settings shared by every engine
# (permission_mode, protect_secrets, auto_compact_tokens, idle_compact_tokens, smart_resume_tokens) are not here.
SETTINGS = ("default_model", "short_titles", "short_titles_model", "claude_auto_update")
PIN = None                                   # its own updates: claude_update (Settings -> Engine, automatic update)


def info(cfg: dict, keys: set[str]) -> dict:
    from maxxing import claude_auth
    from maxxing import engines, providers
    method = claude_auth.auth_method()[0]    # no network call
    signed = bool(method)
    via = engines.provider_of(engines.settings_of(cfg, "claude-code")["model"])
    if not method and via and providers.connected(cfg, via):
        method = via                         # no Claude account: its default model goes through another provider
    return {"installed": True, "pinned": PIN, "signed_in": signed, "needs": [] if method else ["signin"]}


# ==== the driver (docs/dev/ENGINES.md) ===============================================================================
# Claude Code is driven from the runner's own process: `launch` gives the `claude -p` command, `ClaudeStream`
# translates its stream-json lines into Harness events, `encode_*` write its control lines. `legacy_events` reads
# the journals written before Harness stored its own events (raw stream-json lines).
import json as _json        # noqa: E402
import math as _math        # noqa: E402
import os as _os            # noqa: E402
import re as _re            # noqa: E402

from maxxing.engines import contract as C   # noqa: E402

ID, LABEL = "claude-code", "Claude Code"

# Claude Code's tools -> what they do (contract.TOOL_KINDS). A tool not listed is "other" (`mcp__*`: "mcp").
TOOL_KIND = {
    "Bash": "shell", "BashOutput": "shell", "KillShell": "shell", "KillBash": "shell",
    "Read": "read", "NotebookRead": "read",
    "Write": "write", "Edit": "edit", "MultiEdit": "edit", "NotebookEdit": "edit",
    "Grep": "search", "Glob": "search", "LS": "search",
    "WebFetch": "fetch", "WebSearch": "web_search",
    "Task": "subagent", "Agent": "subagent",
    "TodoWrite": "todo", "Skill": "skill",
    "ExitPlanMode": "plan", "EnterPlanMode": "plan", "AskUserQuestion": "ask_user",
}
TASK_KINDS = {"local_agent": "agent", "local_bash": "shell"}
TASK_STATES = {"completed": "completed", "failed": "failed", "stopped": "stopped", "killed": "stopped"}
TASK_ENDED = ("completed", "failed", "killed", "stopped", "cancelled", "error")


THREAD_LOST = _re.compile(r"no conversation found|no rollout found|session .{0,80}not found|no such session|"
                          r"invalid session|could not resume|failed to resume", _re.I)
THREAD_EXISTS = _re.compile(r"session id .{0,80} is already in use", _re.I)


def tool_kind(name: str) -> str:
    return "mcp" if name.startswith("mcp__") else TOOL_KIND.get(name, "other")


def mcp_server(name: str) -> str:
    """`mcp__<server>__<tool>` -> `<server>` ("" for another tool)."""
    return name[5:].split("__", 1)[0] if name.startswith("mcp__") else ""


def tool_summary(name: str, inp: dict) -> str:
    """One line for a tool call of Claude Code ("Read src/app.py", "Bash: ls -la")."""
    g = inp.get
    if name in ("Read", "Write", "Edit", "MultiEdit", "NotebookEdit", "NotebookRead"):
        return f"{name} {C.short(g('file_path') or g('notebook_path') or g('path') or '')}".strip()
    if name == "Bash":
        return C.short(f"Bash: {g('command') or ''}")
    if name in ("Grep", "Glob"):
        return C.short(f"{name} '{g('pattern') or ''}'" + (f" in {g('path')}" if g("path") else ""))
    if name in ("WebFetch", "WebSearch"):
        return C.short(f"{name} {g('url') or g('query') or ''}")
    if name in ("Task", "Agent"):
        return C.short(f"{name}: {g('description') or g('subagent_type') or ''}")
    if name == "TodoWrite":
        return f"TodoWrite ({len(g('todos')) if isinstance(g('todos'), list) else 0} items)"
    if name == "Skill":
        return C.short(f"Skill {g('skill') or g('name') or ''}")
    if name.startswith("mcp__"):
        return C.short(name.split("__", 2)[-1] + " (" + name.split("__")[1] + ")")
    for k in ("description", "command", "file_path", "path", "url", "query", "prompt"):
        if g(k):
            return C.short(f"{name}: {_os.path.basename(str(g(k))) if k.endswith('path') else g(k)}")
    return name


def _tool_use(b: dict, sub: bool = False) -> dict:
    from maxxing.sessions import clip
    name = str(b.get("name") or "")
    inp = b.get("input") if isinstance(b.get("input"), dict) else {}
    kind = tool_kind(name)
    text = tool_summary(name, inp)
    target = inp.get("file_path") or inp.get("notebook_path")
    paths = [target] if kind in C.WRITE_KINDS and isinstance(target, str) and target else []
    if b.get("mx_clipped"):                              # an old journal: clipped when it was written
        lines = b.get("mx_lines")
    else:
        inp, lines = clip.clipped_input(inp)
    return C.tool_use(b.get("id") or "", name, kind, inp, server=mcp_server(name), paths=paths, summary_text=text,
                      input_lines=lines if isinstance(lines, dict) else None, sub=sub)


def _result_text(c) -> str:
    if isinstance(c, str):
        return c
    if isinstance(c, list):
        parts = []
        for b in c:
            if isinstance(b, dict):
                if b.get("type") == "text":
                    parts.append(b.get("text") or "")
                elif b.get("type") == "image":
                    parts.append("[image]")
            elif isinstance(b, str):
                parts.append(b)
        return "\n".join(parts)
    return "" if c is None else _json.dumps(c, ensure_ascii=False)


def _task(ev: dict, sub: str) -> list[dict]:
    """task_started / task_progress / task_updated / task_notification -> a partial `task` event (only the fields
    the line carries). Commands are tasks too (foreground ones included: one may be moved to the background)."""
    tid = ev.get("task_id")
    if not isinstance(tid, str) or not tid:
        return []
    out = C.ev("task", id=tid)
    if ev.get("owned_by_subagent"):                      # a sub-agent's own: followed by the runner, never shown
        out["sub"] = True
    if isinstance(ev.get("tool_use_id"), str) and ev["tool_use_id"]:
        out["tool_use_id"] = ev["tool_use_id"]
    usage = ev.get("usage") if isinstance(ev.get("usage"), dict) else {}
    for k, key in (("total_tokens", "tokens"), ("tool_uses", "tools"), ("duration_ms", "duration_ms")):
        if isinstance(usage.get(k), (int, float)):
            out[key] = int(usage[k])
    if sub == "task_started":
        out.update(state="running", kind=TASK_KINDS.get(ev.get("task_type"), "other"),
                   background=bool(ev.get("is_backgrounded")), description=C.short(ev.get("description"), 200))
        if ev.get("subagent_type"):
            out["agent_type"] = str(ev["subagent_type"])
    elif sub == "task_progress":
        out["state"] = "running"
        if ev.get("description"):
            out["activity"] = C.short(ev["description"])
        if ev.get("last_tool_name"):
            out["last_tool"] = str(ev["last_tool_name"])
    elif sub == "task_updated":
        patch = ev.get("patch") if isinstance(ev.get("patch"), dict) else {}
        status = patch.get("status")
        if status in TASK_STATES:
            out["state"] = TASK_STATES[status]
        elif status == "running":
            out["state"] = "running"
        elif isinstance(status, str) and status in TASK_ENDED:    # cancelled, error: over, shown as stopped
            out["state"] = "stopped"
        if isinstance(patch.get("is_backgrounded"), bool):
            out["background"] = patch["is_backgrounded"]
        if "state" not in out and "background" not in out:        # nothing shown changed
            return []
    elif sub == "task_notification":
        out["state"] = TASK_STATES.get(ev.get("status"), "completed")
        if ev.get("summary"):
            out["summary"] = C.clip_text(str(ev["summary"]).strip())
    else:
        return []
    return [out]


def _system(ev: dict) -> list[dict]:
    sub = ev.get("subtype")
    if sub == "init":
        out = C.ev("init", model=str(ev.get("model") or ""), cwd=str(ev.get("cwd") or ""),
                   engine=str(ev.get("engine") or ID))
        if ev.get("mx_same_proc"):                       # an old journal
            out["same"] = True
        servers = ev.get("mcp_servers")
        if isinstance(servers, list):                    # for the runner (mcp_auto): never stored
            out["_connectors"] = [s["name"] for s in servers if isinstance(s, dict) and isinstance(s.get("name"), str)
                                  and (s["name"].startswith("claude.ai ") or s.get("source") == "claudeai")]
        return [out]
    if sub == "compact_boundary":
        return [C.ev("note", text="Harness compacted its context automatically.", level="info")]
    if sub == "background_tasks_changed" and isinstance(ev.get("tasks"), list):
        return [C.ev("tasks", running=[str(x.get("task_id")) for x in ev["tasks"] if isinstance(x, dict)])]
    if isinstance(sub, str) and sub.startswith("task_"):
        return _task(ev, sub)
    if sub == "api_retry":
        return [C.ev("note", level="warn",
                     text=f"API retry {ev.get('attempt')}/{ev.get('max_retries')}: {ev.get('error') or ''}".strip())]
    return []


def _assistant(ev: dict, seen: set | None) -> list[dict]:
    out = []
    # Written by Claude Code in place of an answer when the API refused the call: `error` says why
    # (rate_limit, server_error, authentication_failed...). The page shows it as the end of the turn.
    refused = {"error": str(ev["error"])[:60]} if ev.get("error") else {}
    msg = ev.get("message") if isinstance(ev.get("message"), dict) else {}
    out.extend(_usage(msg, seen))                        # first: what follows (up to the next usage) belongs to this call
    for b in msg.get("content") or []:
        if not isinstance(b, dict):
            continue
        bt = b.get("type")
        if bt == "text" and (b.get("text") or "").strip():
            out.append(C.ev("assistant", text=b["text"], **refused))
        elif bt == "thinking" and (b.get("thinking") or "").strip():
            out.append(C.ev("thinking", text=b["thinking"]))
        elif bt == "tool_use":
            out.append(_tool_use(b))
    return out


def _usage(msg: dict, seen: set | None, sub: bool = False) -> list[dict]:
    """The `usage` event of a message of the model (a sub-agent's too: its tokens are spent all the same)."""
    u = msg.get("usage")
    model = str(msg.get("model") or "")
    out = []
    if seen is not None and isinstance(u, dict) and u and model and not model.startswith("<"):
        mid = str(msg.get("id") or "")
        if not mid or mid not in seen:                   # one message comes as several lines, each with its usage
            if mid:
                seen.add(mid)
            out.append(C.ev("usage", model=model, **C.usage(u.get("input_tokens"), u.get("output_tokens"),
                                                             u.get("cache_read_input_tokens"),
                                                             u.get("cache_creation_input_tokens")),
                            **({"id": mid} if mid else {}), **({"sub": True} if sub else {})))
    return out


def _user(ev: dict) -> list[dict]:
    if ev.get("isSynthetic"):
        return []
    content = (ev.get("message") or {}).get("content") if isinstance(ev.get("message"), dict) else None
    out = []
    for b in content if isinstance(content, list) else []:
        if isinstance(b, dict) and b.get("type") == "tool_result":
            out.append(C.ev("tool_result", tool_use_id=str(b.get("tool_use_id") or ""),
                            text=C.clip_text(_result_text(b.get("content"))), is_error=bool(b.get("is_error"))))
    return out


def _result(ev: dict) -> dict:
    u = ev.get("usage") if isinstance(ev.get("usage"), dict) else {}
    mu = {k: v for k, v in (ev.get("modelUsage") if isinstance(ev.get("modelUsage"), dict) else {}).items()
          if isinstance(v, dict)}
    model = max(mu, key=lambda k: float(mu[k].get("costUSD") or 0)) if mu else ""
    ok = not ev.get("is_error") and ev.get("subtype", "success") == "success"
    windows = {}
    for k, v in mu.items():
        try:
            if int(v.get("contextWindow") or 0) > 0:
                windows[k] = int(v["contextWindow"])
        except (TypeError, ValueError):
            pass
    out = C.result(
        ok, stop_reason="done" if ok else "budget" if ev.get("subtype") == "error_max_budget_usd" else "error",
        thread_cost_total=ev.get("total_cost_usd") if ev.get("total_cost_usd") is not None else None,
        usage=C.usage(u.get("input_tokens"), u.get("output_tokens"), u.get("cache_read_input_tokens"),
                      u.get("cache_creation_input_tokens")),
        model=model, duration_ms=ev.get("duration_ms"), context_window=windows.get(model),
        final_text=ev["result"] if isinstance(ev.get("result"), str) else "",
        errors=ev.get("errors") if isinstance(ev.get("errors"), list) else (),
        windows=windows, expires_at=ev.get("credential_expires_at"), ttft_ms=ev.get("ttft_ms"),
        num_turns=ev.get("num_turns") if isinstance(ev.get("num_turns"), int) else None,
        auto=(ev.get("origin") or {}).get("kind") == "task-notification" if isinstance(ev.get("origin"), dict) else None)
    if ev.get("mx_turn_cost") is not None:               # an old journal: the turn's own cost, written by the runner
        cost = float(ev["mx_turn_cost"])
        out["cost_usd"] = round(cost, 6) if _math.isfinite(cost) else 0.0
    return out


def translate(ev: dict, seen: set | None = None) -> list[dict]:
    """One stream-json object of Claude Code -> Harness events. `seen`: the message ids whose usage was given (one
    set per process; None = no `usage` events, for the stateless reading of an old journal)."""
    t = ev.get("type")
    if ev.get("parent_tool_use_id"):                     # inside a sub-agent: only what it calls matters
        if seen is None or t not in ("assistant", "user"):
            return []
        if t == "user":                                  # (marked `sub`: read by the trace, never stored by the runner)
            return [{**e, "sub": True} for e in _user(ev)]
        msg = ev.get("message") if isinstance(ev.get("message"), dict) else {}
        return _usage(msg, seen, sub=True) + [_tool_use(b, sub=True) for b in msg.get("content") or []
                                              if isinstance(b, dict) and b.get("type") == "tool_use"]
    if t == "system":
        return _system(ev)
    if t == "assistant":
        return _assistant(ev, seen)
    if t == "user":
        return _user(ev)
    if t == "result":
        return [_result(ev)]
    if t == "rate_limit_event":
        return [C.ev("limits", info=ev.get("rate_limit_info"))]
    if t == "control_request":
        req = ev.get("request") if isinstance(ev.get("request"), dict) else {}
        if req.get("subtype") == "can_use_tool" and isinstance(ev.get("request_id"), str):
            name = str(req.get("tool_name") or "")
            return [C.ev("ask", id=ev["request_id"], tool=name, kind=tool_kind(name),
                         input=req.get("input") if isinstance(req.get("input"), dict) else {},
                         **({"tool_use_id": req["tool_use_id"]} if req.get("tool_use_id") else {}))]
    return []


def legacy_events(ev: dict) -> list[dict]:
    """A line of a journal written before Harness stored its own events (raw stream-json, clipped, with the runner's
    `mx_*` keys) -> the events it would be today. Stateless: no `usage`, nothing transient."""
    return [e for e in translate(ev) if e["type"] in C.SERVED and not e.get("sub")]


class ClaudeStream(C.Stream):
    def __init__(self) -> None:
        self.seen: set[str] = set()

    def feed(self, line: str) -> list[dict]:
        try:
            ev = _json.loads(line)
        except (ValueError, RecursionError):
            return []
        return translate(ev, self.seen) if isinstance(ev, dict) else []

    def raw(self, line: str) -> str | None:
        from maxxing.sessions import clip
        if '"stream_event"' in line[:40] or clip.drop_line(line):       # partial text, progress-only lines
            return None
        return clip.clip_line(line)


class Driver(C.Engine):
    id, label = ID, LABEL

    def stream(self) -> C.Stream:
        return ClaudeStream()

    def encode_message(self, text: str) -> str:
        return _json.dumps({"type": "user", "message": {"role": "user",
                                                        "content": [{"type": "text", "text": text}]}}) + "\n"

    def encode_interrupt(self) -> str | None:
        import uuid
        return _json.dumps({"type": "control_request", "request_id": "mx-" + uuid.uuid4().hex[:12],
                            "request": {"subtype": "interrupt"}}) + "\n"

    def encode_answer(self, ask: dict, allow: bool, message: str = "") -> str:
        r = {"behavior": "allow", "updatedInput": ask.get("input") or {}} if allow else \
            {"behavior": "deny", "message": message}
        return _json.dumps({"type": "control_response", "response": {
            "subtype": "success", "request_id": ask.get("id"), "response": r}}) + "\n"

    def start_failure(self, rc: int, stderr: str, errors: list[str]) -> str:
        text = stderr + " " + " ".join(str(e) for e in errors or [])
        if THREAD_EXISTS.search(stderr):
            return "thread_exists"
        return "thread_lost" if THREAD_LOST.search(text) else ""

    def auth_error(self, text: str) -> str | None:
        from maxxing import claude_auth
        return claude_auth.detect(text)

    def record_auth(self, ok: bool, error: str | None, expires_at=None) -> None:
        from maxxing import claude_auth
        if ok:
            claude_auth.record(True, None, "turn", expires_at)
        else:
            claude_auth.record(False, error, "turn")

    def record_limits(self, info) -> None:
        from maxxing import claude_auth
        claude_auth.record_limits(info)

    def stopped_cost_saved(self, rc: int) -> bool:
        return rc == 143


class Imitation(Driver):
    """An engine whose helper still prints Claude Code's stream-json (until its own driver): the same lines, none
    of Claude's account."""

    def auth_error(self, text: str) -> str | None:
        return None

    def record_auth(self, ok: bool, error: str | None, expires_at=None) -> None:
        pass

    def record_limits(self, info) -> None:
        pass

    def stopped_cost_saved(self, rc: int) -> bool:
        return False
