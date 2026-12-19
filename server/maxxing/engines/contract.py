"""The engine contract: everything Harness and an engine driver say to each other (docs/dev/ENGINES.md).

Outside `maxxing/engines/`, no file knows the format of an engine. The runner gives a driver a `TurnSpec` (what the
turn is) holding a `Policy` (what the turn may do), gets a `LaunchPlan` (the process to start), writes commands to
that process (`Engine.encode_*`) and reads Harness events from it (`Stream.feed`). The events are what the journal
of a session stores (`<state>/sessions/<id>.log`, lines with `"v": 2`), what the API serves and what the UI draws.

    events      EVENT_TYPES, TOOL_KINDS, `ev()`, `check()`           what an engine says
    TurnSpec    one turn, without a single flag of any CLI             what Harness asks
    Policy      folders, network, tools, MCP servers, approvals        what the turn may do
    commands    message / interrupt / answer                           what Harness says while the turn runs
    Engine      the driver interface (launch, stream, threads, account)

Optional functions of an engine MODULE (read by other parts of Harness when present; docs/dev/ENGINES.md):
    account_capture() -> dict | None    several subscription accounts (engines/accounts.py): the live credential,
    account_apply(cred) -> None         make one the live credential, whether two credentials are the same person
    account_same(a, b) -> bool          (optional), sign out when the last account is removed (optional)
    account_clear() -> None

Stdlib only: imported by the turn runner and by the helper programs of the engines.
"""
from __future__ import annotations

import json
import re
import math
import time
from dataclasses import asdict, dataclass, field
from typing import Any, Iterable, Iterator

VERSION = 2                    # of the event vocabulary; a journal line written with it carries "v": 2

# ---- events ------------------------------------------------------------------------------------------------------
# Stored in the journal and served by the API (docs/dev/API.md, Event):
#   init         {model, cwd, engine, same?}                 a turn starts (same: in a process that already ran one)
#   assistant    {text, error?}                              markdown; error = the API refused the call (short code)
#   thinking     {text}
#   tool_use     {id, name, kind, input, summary, input_lines?, server?, paths?}
#                                                            name = the engine's own; kind = one of TOOL_KINDS;
#                                                            server = the MCP server (kind mcp); paths = files written
#   tool_result  {tool_use_id, text, is_error}
#   task         {id, state?, kind?, background?, description?, ...}   background work, merged on id
#   note         {text, level}                               something Harness or the engine tells the reader
#   result       {ok, stop_reason, cost_usd, cost_kind, usage, model, duration_ms, context_tokens?, context_window?,
#                 thread_cost_total?, final_text?, errors?, auto?, expires_at?, windows?}        the turn ends
# Stored, not served (figures). A call's `usage` comes BEFORE the content of that call (assistant / thinking / tool_use
# up to the next `usage`: how journal readers - the trace - tell the content of one call from the next):
#   usage        {model, input, output, cache_read, cache_write, id?}    one call to the model
# Transient (read by the runner, never stored):
#   limits       {info}                                      the plan's quotas, as the engine's account module reads them
#   tasks        {running: [id]}                             the whole set of background tasks still running
#   ask          {id, tool, kind, input, tool_use_id?}       the engine asks before a tool (answered: encode_answer)
#   any event with `sub: true`                               said inside a sub-agent (only its tool_use is given)
STORED = ("init", "assistant", "thinking", "tool_use", "tool_result", "task", "note", "result", "usage")
SERVED = tuple(t for t in STORED if t != "usage")
TRANSIENT = ("limits", "tasks", "ask")
EVENT_TYPES = STORED + TRANSIENT

# What a tool does, whatever its engine calls it: the UI draws by kind and shows the engine's name as the label;
# rules (Policy.deny_tools, "Always allow", an agent's tool lists) are written by kind.
TOOL_KINDS = ("shell", "read", "write", "edit", "search", "fetch", "web_search", "mcp", "subagent", "todo", "skill",
              "plan", "ask_user", "other")
# The `input` of a tool_use: for these kinds the driver gives the fields below, whatever its engine calls them (the
# UI, the approvals and the summaries read them by these names); other fields, and other kinds, pass as they are.
INPUT_FIELDS = {
    "shell": ("command", "description", "run_in_background"),
    "read": ("file_path", "offset", "limit"),
    "write": ("file_path", "content"),
    "edit": ("file_path", "old_string", "new_string", "edits"),     # edits: [{old_string, new_string}] for several
    "search": ("pattern", "path"),
    "fetch": ("url", "prompt"),
    "web_search": ("query",),
    "subagent": ("description", "prompt", "subagent_type"),
    "todo": ("todos",),                                               # [{content, status: pending|in_progress|completed}]
    "skill": ("skill",),
}
WRITE_KINDS = ("write", "edit")                     # they change files: `paths` feeds the Changes view

# How a driver applies a Policy (Engine.enforces): the keys it answers for and the values it may give.
ENFORCE_KEYS = ("walled", "hidden", "read_only", "network", "deny", "allow", "guard", "budget")
ENFORCE_VALUES = ("native", "walls", "helper", "none")

STOP_REASONS = ("done", "error", "interrupted", "budget", "auth", "rate_limit", "resume_lost")
COST_KINDS = ("reported", "estimated", "none")     # dollars said by the engine / computed from tokens / unknown
TASK_STATES = ("running", "completed", "failed", "stopped")
TASK_KINDS = ("agent", "shell", "other")
USAGE_KEYS = ("input", "output", "cache_read", "cache_write")

TOOL_RESULT_MAX = 20_000                            # characters of a tool result kept in the journal
SUMMARY_MAX = 120


def ev(type: str, **fields: Any) -> dict:
    """One event (`at` is added by whoever stores it)."""
    return {"v": VERSION, "type": type, **fields}


def usage(input: Any = 0, output: Any = 0, cache_read: Any = 0, cache_write: Any = 0) -> dict:
    return {"input": _int(input), "output": _int(output), "cache_read": _int(cache_read),
            "cache_write": _int(cache_write)}


def context_of(u: dict) -> int:
    """Tokens a call sent to the model (what the next call re-sends at least): the size of the context."""
    return sum(_int(u.get(k)) for k in ("input", "cache_read", "cache_write"))


def result(ok: bool, *, stop_reason: str = "", cost_usd: float | None = None, thread_cost_total: float | None = None,
           cost_kind: str = "reported", usage: dict | None = None, model: str = "", duration_ms: Any = 0,
           context_window: int | None = None, final_text: str = "", errors: Iterable[str] = (), **more: Any) -> dict:
    """The end of a turn. Give `cost_usd` (this turn's) or `thread_cost_total` (the thread's running total, when that
    is what the engine reports: Harness takes the difference), or neither with cost_kind "none"."""
    out = ev("result", ok=bool(ok), stop_reason=stop_reason or ("done" if ok else "error"), cost_kind=cost_kind,
             usage=usage or globals()["usage"](), model=str(model or ""), duration_ms=_int(duration_ms))
    if cost_usd is not None:
        out["cost_usd"] = _money(cost_usd)
    if thread_cost_total is not None:
        out["thread_cost_total"] = _money(thread_cost_total)
    if context_window:
        out["context_window"] = int(context_window)
    if final_text:
        out["final_text"] = final_text
    errs = [str(e) for e in errors if e]
    if errs:
        out["errors"] = errs
    out.update({k: v for k, v in more.items() if v not in (None, "", [], {})})
    return out


def _int(v: Any) -> int:
    try:
        return int(v or 0)
    except (TypeError, ValueError, OverflowError):
        return 0


def _money(v: Any) -> float:
    try:
        f = float(v or 0)
    except (TypeError, ValueError):
        return 0.0
    return round(f, 6) if math.isfinite(f) else 0.0


def short(s: Any, n: int = SUMMARY_MAX) -> str:
    s = " ".join(str(s or "").split())
    return s if len(s) <= n else s[: n - 1] + "…"


def clip_text(v: Any, n: int = TOOL_RESULT_MAX) -> str:
    s = str(v or "")
    return s if len(s) <= n else s[:n] + f"\n… (truncated, {len(s)} characters)"


def summary(name: str, kind: str, inp: dict, server: str = "") -> str:
    """One line saying what a tool call does ("Read src/app.py", "Bash: ls -la"): the engine's own tool name, then
    the argument that matters for its kind. A driver may give a better one; this is the default."""
    g = inp.get if isinstance(inp, dict) else (lambda _k: None)
    path = g("file_path") or g("notebook_path") or g("path") or g("filePath") or ""
    if kind in ("read", "write", "edit"):
        return f"{name} {short(path)}".strip()
    if kind == "shell":
        cmd = g("command") or g("cmd") or ""
        return short(f"{name}: {' '.join(map(str, cmd)) if isinstance(cmd, list) else cmd}")
    if kind == "search":
        pat = g("pattern") or g("query") or ""
        return short(f"{name} '{pat}'" + (f" in {g('path')}" if g("path") else ""))
    if kind in ("fetch", "web_search"):
        return short(f"{name} {g('url') or g('query') or ''}")
    if kind == "subagent":
        return short(f"{name}: {g('description') or g('subagent_type') or ''}")
    if kind == "todo":
        todos = g("todos") if isinstance(g("todos"), list) else []
        return f"{name} ({len(todos)} items)"
    if kind == "skill":
        return short(f"{name} {g('skill') or g('name') or ''}")
    if kind == "mcp" and server:
        tool = name.split("__", 2)[-1] if name.startswith("mcp__") else name
        return short(f"{tool} ({server})")
    for k in ("description", "command", "file_path", "path", "url", "query", "prompt"):
        if g(k):
            v = str(g(k))
            return short(f"{name}: {v.rsplit('/', 1)[-1] if k.endswith('path') else v}")
    return name


def tool_use(id: str, name: str, kind: str, inp: dict | None = None, *, server: str = "", paths: Iterable[str] = (),
             summary_text: str = "", input_lines: dict | None = None, sub: bool = False) -> dict:
    """A tool call. `kind` outside TOOL_KINDS becomes "other"."""
    from maxxing.sessions import clip           # lazy: the helper programs of the engines import this module
    inp = inp if isinstance(inp, dict) else {}
    kind = kind if kind in TOOL_KINDS else "other"
    clipped_here = False
    if input_lines is None:                     # this driver did not clip (only claude_code does): the journal
        new, clipped = clip.clipped_input(inp)  # never carries a whole file - clipping again an input already
        clipped_here = new is not inp           # clipped would only shorten its marker and lose the real counts
        inp = new
        if clipped:
            input_lines = clipped
    out = ev("tool_use", id=str(id or ""), name=str(name or ""), kind=kind, input=inp,
             summary=summary_text or summary(str(name or ""), kind, inp, server))
    if clipped_here:                            # even when only an edit of `edits` was cut (no input_lines): the
        out["mx_clipped"] = True                # log compaction (clip.clip_event) does not clip it again
    if server:
        out["server"] = server
    files = [str(p) for p in paths if isinstance(p, str) and p]
    if files:
        out["paths"] = files
    if input_lines:
        out["input_lines"] = {str(k): int(v) for k, v in input_lines.items() if isinstance(v, int)}
    if sub:
        out["sub"] = True
    return out


def check(e: Any) -> str:
    """Why `e` is not a valid event ("" = valid): used by the contract tests of every driver and by the runner on
    what a helper program prints (a wrong line is dropped, never stored)."""
    if not isinstance(e, dict):
        return "not an object"
    t = e.get("type")
    if t not in EVENT_TYPES:
        return f"unknown type {t!r}"
    if e.get("v") != VERSION:
        return f"v must be {VERSION}"

    def need(**kinds: type | tuple) -> str:
        for k, typ in kinds.items():
            if not isinstance(e.get(k), typ) or (typ is not bool and isinstance(e.get(k), bool) and typ in (int, float)):
                return f"{t}.{k} missing or not {getattr(typ, '__name__', 'the right type')}"
        return ""
    if t == "init":
        return need(model=str, cwd=str, engine=str)
    if t in ("assistant", "thinking"):
        return need(text=str)
    if t == "note":
        return need(text=str) or ("" if e.get("level", "info") in ("info", "warn", "error") else "note.level")
    if t == "tool_use":
        return need(id=str, name=str, kind=str, input=dict, summary=str) or \
            ("" if e["kind"] in TOOL_KINDS else f"tool_use.kind {e['kind']!r}")
    if t == "tool_result":
        return need(tool_use_id=str, text=str, is_error=bool)
    if t == "task":
        if e.get("state") not in (None, *TASK_STATES) or e.get("kind") not in (None, *TASK_KINDS):
            return "task.state / task.kind"
        return need(id=str)
    if t == "usage":
        return need(model=str) or next((f"usage.{k}" for k in USAGE_KEYS if not isinstance(e.get(k), int)), "")
    if t == "result":
        why = need(ok=bool, stop_reason=str, cost_kind=str, usage=dict, model=str, duration_ms=int)
        if why:
            return why
        if e["stop_reason"] not in STOP_REASONS or e["cost_kind"] not in COST_KINDS:
            return "result.stop_reason / result.cost_kind"
        return next((f"result.usage.{k}" for k in USAGE_KEYS if not isinstance(e["usage"].get(k), int)), "")
    if t == "tasks":
        return need(running=list)
    if t == "ask":
        return need(id=str, tool=str, kind=str, input=dict)
    return ""


def loads(line: str) -> dict | None:
    """A line printed by a helper program -> its event, None when it is not one (dropped)."""
    try:
        e = json.loads(line)
    except (ValueError, RecursionError):
        return None
    return e if not check(e) else None


def newer(ev: Any) -> bool:
    """A journal line written by a later version of Harness (its `v` is above ours): never read as something else."""
    v = ev.get("v") if isinstance(ev, dict) else None
    return isinstance(v, int) and not isinstance(v, bool) and v > VERSION


# ---- policy ------------------------------------------------------------------------------------------------------
class SpecError(ValueError):
    """A start command a helper cannot honour as written (an unknown field)."""


def _known(cls, d: dict, what: str) -> None:
    """A field this version does not know is a restriction (or a setting) that would be dropped: refused, never
    ignored - a helper is always the same version as the Harness that starts it (the protocol is checked first)."""
    unknown = sorted(k for k in d if k not in cls.__dataclass_fields__)
    if unknown:
        raise SpecError(f"the start command has {what} field{'s' if len(unknown) > 1 else ''} this helper does not "
                        f"know ({', '.join(unknown)}): not run, a dropped field would be a dropped restriction")


@dataclass
class Policy:
    """What a turn may do, in Harness's words. Made by Harness (agent_guard.py: the topic's sandbox, an agent's
    settings, "Protect the secrets"); each driver says how it enforces every field (`Engine.enforces`): by the
    engine's own means ("native") or inside Harness's walls ("walls", engines/sandbox.py).

    Paths are absolute; a path ending in `/**` covers a folder, `*` matches inside a name. Tool rules: engines/rules.py."""
    deny: list[str] = field(default_factory=list)        # tool rules never allowed, whatever the permission mode
    allow: list[str] = field(default_factory=list)       # tool rules that pass without asking
    guard: str = ""                      # the agent whose own rules (agent.json `rules`) are checked before each call
    walled: bool = False                 # the turn's commands run inside walls; the fields below are their shape
    write: list[str] = field(default_factory=list)       # folders written to
    read_only: list[str] = field(default_factory=list)   # inside `write`, never written
    hidden: list[str] = field(default_factory=list)      # never read (secrets, the home folder, other topics)
    read: list[str] = field(default_factory=list)        # inside `hidden`, read all the same (tools, runtimes)
    network: list[str] | None = None     # None = any site; a list = only these hosts (`*.example.com` allowed)
    retry_outside: bool = False          # what cannot work inside is tried again outside, after asking the owner
    auto_shell: bool = True              # a command that runs inside the walls is not asked
    outside: list[str] = field(default_factory=list)     # commands that always run outside the walls (`maxxing`)

    def merged(self, other: "Policy | None") -> "Policy":
        """This policy with `other` on top: tool rules add up, `other`'s walls (when it has some) and guard win."""
        if other is None:
            return self
        out = Policy(**asdict(self))
        out.deny = self.deny + [r for r in other.deny if r not in self.deny]
        out.allow = self.allow + [r for r in other.allow if r not in self.allow]
        out.guard = other.guard or self.guard
        if other.walled:
            for k in ("walled", "write", "read_only", "hidden", "read", "network", "retry_outside", "auto_shell",
                      "outside"):
                setattr(out, k, getattr(other, k))
        return out

    def to_json(self) -> dict:
        return asdict(self)

    @classmethod
    def from_json(cls, d: dict | None) -> "Policy":
        d = d if isinstance(d, dict) else {}
        _known(cls, d, "policy")
        return cls(**d)


# ---- turn spec ---------------------------------------------------------------------------------------------------
@dataclass
class TurnSpec:
    """One turn, as Harness asks for it. No field holds a flag of any CLI: the driver translates (`Engine.launch`)."""
    session: str                         # Harness's session id
    cwd: str
    path: str = ""                       # the session's folder in the workspace (projects/<p>/topics/<t>[/agents/<a>])
    thread: str = ""                     # the engine's thread in this session
    fresh: bool = True                   # start that thread (False: go on in it)
    model: str = ""                      # "" = the engine's default; `provider/model` when through a provider
    effort: str = ""                     # one of the engine's CAPS["effort"], "" = its default
    mode: str = "bypass"                 # bypass | acceptEdits | default | plan
    system: str = ""                     # instructions added to the engine's own (Harness notes, upper memory)
    subagents: dict = field(default_factory=dict)        # {name: {description, prompt, tools?, model?}}
    mcp_configs: list[str] = field(default_factory=list)  # files (0600) of the turn's MCP servers, each
    #                                      {"mcpServers": {name: {command, args?, env?} | {type, url, headers?}}}:
    #                                      read them with `mcp_servers(spec)`
    mcp_strict: bool = False             # only those servers (False: the ones the user configured for the engine too)
    approval_tool: str = ""              # the MCP tool (`mcp__server__tool`) the engine calls before a tool that is
    #                                      not pre-allowed ("" = the turn does not ask)
    tools_free: list[str] = field(default_factory=list)  # tool rules that never ask in this turn (an agent's list,
    #                                      Harness's own MCP servers); the policy's `allow` rules come on top
    tools_off: list[str] = field(default_factory=list)   # tool rules the model is not given at all (an agent's list)
    budget_usd: float | None = None      # the turn stops past it (stop_reason "budget")
    add_dirs: list[str] = field(default_factory=list)    # folders besides cwd the file tools may work in
    compact_window: int | None = None    # tokens after which the engine may compact inside the turn
    subagent_model: str = ""             # the model of the turn's sub-agents ("" = the engine's default)
    stream: bool = True                  # the process stays open for more commands (steer, inject)
    ephemeral: bool = False              # a short internal call (Engine.quick): no saved thread, nothing remembered
    instructions: str = ""               # ephemeral: replaces the engine's own instructions (`system` adds to them)
    only_kinds: list[str] | None = None  # ephemeral: the only kinds of tools the model is given ([] = none)
    fork: str = ""                       # ephemeral: Harness's thread whose copy the call reads (Engine.fork_ask,
    #                                      CAPS aside); the thread itself is never written
    policy: Policy = field(default_factory=Policy)
    env: dict = field(default_factory=dict)              # what Harness adds to the turn's environment (MAXXING_*,
    #                                      the session's own variables); the driver adds the engine's and the keys
    keys: list[str] | None = None        # the only vault keys the turn sees (an agent's); None = the topic's
    agent: bool = False                  # an agent's turn (its model may only use a key chosen for its provider)

    def to_json(self) -> dict:
        return asdict(self)

    @classmethod
    def from_json(cls, d: dict) -> "TurnSpec":
        d = dict(d)
        d["policy"] = Policy.from_json(d.get("policy"))
        _known(cls, d, "spec")
        return cls(**d)


def mcp_servers(spec: TurnSpec) -> dict:
    """{name: server} of every MCP server Harness gives the turn (`spec.mcp_configs`), a later file winning."""
    out: dict = {}
    for f in spec.mcp_configs:
        try:
            with open(f, encoding="utf-8") as fh:
                d = json.load(fh)
        except (OSError, ValueError):
            continue
        servers = d.get("mcpServers") if isinstance(d, dict) else None
        if isinstance(servers, dict):
            out.update({str(k): v for k, v in servers.items() if isinstance(v, dict)})
    return out


@dataclass
class LaunchPlan:
    """The process of a turn. `first` is written to its stdin before the first message (a helper's `start` command)."""
    argv: list[str]
    env: dict[str, str]
    cwd: str
    first: str = ""


# ---- commands (Harness -> the engine's process, one JSON line each) ---------------------------------------------
# The native form, read by the helper programs (engines/helper.py). A driver that translates in the runner's process
# (Claude Code) writes its CLI's own lines instead: both go through Engine.encode_*.
def cmd_start(spec: TurnSpec) -> str:
    return json.dumps({"cmd": "start", "protocol": VERSION, "spec": spec.to_json()}) + "\n"


def cmd_message(text: str) -> str:
    return json.dumps({"cmd": "message", "text": text}) + "\n"


def cmd_interrupt() -> str:
    return json.dumps({"cmd": "interrupt"}) + "\n"


def cmd_answer(ask_id: str, allow: bool, message: str = "", input: dict | None = None) -> str:
    return json.dumps({"cmd": "answer", "id": ask_id, "allow": bool(allow), "message": message,
                       **({"input": input} if input is not None else {})}) + "\n"


# ---- a conversation ---------------------------------------------------------------------------------------------
class ConversationError(Exception):
    """A conversation that cannot go on. kind: "stopped" (its process ended), "failed" (the engine said an error),
    "timeout" (no answer in time)."""

    def __init__(self, kind: str, message: str):
        super().__init__(message)
        self.kind, self.message = kind, message


class Conversation:
    """A process of an engine kept to answer short messages in a row, without tools and without a saved thread
    (the voice mode: Engine.converse). The default one drives any engine through its own driver (launch, the
    driver's commands, its stream of Harness events): a reply is yielded when its text is known - whole for an
    engine that does not stream its words; a driver whose CLI does gives its own subclass."""

    TURN_TIMEOUT_S = 60

    def __init__(self, engine: "Engine", system: str, model: str = "", cwd: str = ""):
        import queue
        import subprocess
        import threading
        self.engine = engine
        spec = TurnSpec(session="conversation", cwd=cwd, model=model, mode="default", instructions=system,
                        ephemeral=True, stream=True, only_kinds=[], mcp_strict=True)
        plan = engine.launch(spec)
        self.proc = subprocess.Popen(plan.argv, cwd=plan.cwd, env=plan.env, stdin=subprocess.PIPE,
                                     stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, bufsize=1,
                                     encoding="utf-8", errors="replace", start_new_session=True)
        self.events: "queue.Queue[dict | None]" = queue.Queue()
        self.open_turn = False
        self._stream = engine.stream()
        if plan.first:
            self._write(plan.first)
        threading.Thread(target=self._read, daemon=True, name="conversation").start()

    def _write(self, line: str) -> None:
        try:
            self.proc.stdin.write(line)
            self.proc.stdin.flush()
        except (OSError, ValueError):
            raise ConversationError("stopped", f"{self.engine.label} stopped") from None

    def _read(self) -> None:
        try:
            for line in self.proc.stdout:
                for e in self._stream.feed(line.strip()) if line.strip() else ():
                    self.events.put(e)
        finally:
            self.events.put(None)

    def _next(self, end: float) -> "dict | None":
        import queue
        while time.time() < end:
            try:
                return self.events.get(timeout=max(0.1, end - time.time())) or {"type": "_end"}
            except queue.Empty:
                break
        return None

    def _finish_turn(self) -> None:
        """Skip what is left of a reply nobody listens to any more (up to its end)."""
        end = time.time() + self.TURN_TIMEOUT_S
        while (e := self._next(end)) is not None and e["type"] not in ("result", "_end"):
            pass
        self.open_turn = False

    def alive(self) -> bool:
        return self.proc.poll() is None

    def close(self) -> None:
        import subprocess
        try:
            self.proc.stdin.close()
        except OSError:
            pass
        try:
            self.proc.wait(timeout=3)
        except subprocess.TimeoutExpired:
            self.proc.kill()

    def ask(self, text: str) -> Iterator[str]:
        """Send one message; yields the reply as text pieces until the end of its turn (ConversationError else)."""
        if self.open_turn:                                 # the previous reply was cut (the user spoke over it)
            self._finish_turn()
            text = "[They went on before your reply ended: answer what they said as a whole]\n" + text
        self._write(self.engine.encode_message(text))
        self.open_turn = True
        end, said = time.time() + self.TURN_TIMEOUT_S, False
        while (e := self._next(end)) is not None:
            t = e["type"]
            if t == "_end":
                raise ConversationError("stopped", f"{self.engine.label} stopped")
            if t == "assistant" and not e.get("sub") and e.get("text"):
                said = True
                yield e["text"]
            elif t == "result":
                self.open_turn = False
                if not e.get("ok") and not said:
                    raise ConversationError("failed", ("; ".join(e.get("errors") or [])
                                                       or f"{self.engine.label} failed")[:300])
                return
        raise ConversationError("timeout", f"{self.engine.label} did not answer")


# ---- the driver --------------------------------------------------------------------------------------------------
class Stream:
    """What one engine process says, as Harness events. One per process; `feed` gets each line of its stdout.

    The default reads the native form (a helper program already prints Harness events); a translating driver
    overrides `feed`."""

    def feed(self, line: str) -> list[dict]:
        e = loads(line)
        return [e] if e is not None else []

    def raw(self, line: str) -> str | None:
        """The line as the raw log keeps it (`<id>.raw.log`, purged after a few days), None = not kept. The native
        form is already what the journal stores: nothing to keep twice."""
        return None


class Engine:
    """A driver: one subclass per engine, found by `engines.registry()` in its module (`Driver`). Everything Harness needs from an engine
    goes through here; the defaults suit a helper-based engine (engines/helper.py)."""

    id = ""
    label = ""
    plain_prompt = False     # the CLI can read the prompt as plain text when the process does not stay open (no steer)

    # -- a turn --
    def launch(self, spec: TurnSpec) -> LaunchPlan:
        """The process that runs the turn (and, with spec.stream, the next messages of the session)."""
        raise NotImplementedError

    def stream(self) -> Stream:
        return Stream()

    def encode_message(self, text: str) -> str:
        return cmd_message(text)

    def encode_interrupt(self) -> str | None:
        """The line that stops the running step and keeps the process (None: Harness kills the turn instead)."""
        return cmd_interrupt()

    def encode_answer(self, ask: dict, allow: bool, message: str = "") -> str:
        """The answer to an `ask` event."""
        return cmd_answer(str(ask.get("id") or ""), allow, message, ask.get("input") if allow else None)

    def quick(self, prompt: str, *, system: str = "", model: str = "", tools: Iterable[str] | None = (),
              add_dirs: Iterable[str] = (), append_system: str = "", policy: "Policy | None" = None,
              timeout: float = 90, cwd: str = "", env_extra: dict | None = None) -> dict:
        """A short internal call (engines.quick): prompt in, text out, nothing saved.
        -> {ok, text, cost, duration_ms, error} (+ `timeout` / `spawn_failed`: True).
        The default runs an ephemeral turn through `launch` and reads its events: an engine gets it for free."""
        spec = TurnSpec(session="quick", cwd=cwd, model=model, mode="bypass" if tools is None else "default",
                        system=append_system, instructions=system, ephemeral=True, stream=False,
                        only_kinds=None if tools is None else list(tools), add_dirs=[str(d) for d in add_dirs],
                        mcp_strict=True, policy=policy or Policy(), env=dict(env_extra or {}))
        return self.run_once(spec, prompt, timeout)

    def run_once(self, spec: "TurnSpec", prompt: str, timeout: float) -> dict:
        """One ephemeral turn through `launch`, its events read: `quick`'s result (and `fork_ask`'s, for a helper
        engine whose helper reads `spec.fork`)."""
        import subprocess
        out = {"ok": False, "text": "", "cost": 0.0, "duration_ms": 0, "error": ""}
        plan = self.launch(spec)
        try:
            r = subprocess.run(plan.argv, input=plan.first + self.encode_message(prompt), capture_output=True,
                               text=True, timeout=timeout, cwd=plan.cwd, env=plan.env, start_new_session=True)
        except subprocess.TimeoutExpired:
            out.update(error=f"No answer from {self.label} after {int(timeout)} s", timeout=True)
            return out
        except (OSError, ValueError) as e:
            out.update(error=f"{self.label} could not start: {e}"[:300], spawn_failed=True)
            return out
        stream, res, said = self.stream(), None, ""
        for line in r.stdout.splitlines():
            for e in stream.feed(line):
                if e["type"] == "assistant" and not e.get("sub"):
                    said = e["text"]
                elif e["type"] == "result":
                    res = e
        res = res or {}
        out.update(text=str(res.get("final_text") or said), cost=float(res.get("cost_usd") or 0),
                   duration_ms=int(res.get("duration_ms") or 0), rc=r.returncode)
        if r.returncode != 0 or not res.get("ok"):
            out["error"] = ("; ".join(res.get("errors") or []) or (r.stderr or "").strip()[-300:]
                            or f"{self.label} exited with code {r.returncode}")[:300]
            return out
        out["ok"] = True
        return out

    def converse(self, system: str, model: str = "", cwd: str = "") -> Conversation:
        """A kept process that answers short messages in a row with `system` as its only instructions, no tools, no
        saved thread (the voice mode; CAPS `voice`). The default drives the engine through this very driver."""
        return Conversation(self, system, model, cwd)

    def fork_ask(self, thread: str, question: str, *, cwd: str, model: str = "", policy: "Policy | None" = None,
                 env_extra: dict | None = None, keys: list[str] | None = None, path: str = "",
                 timeout: float = 120, tools_off: list[str] | None = None, budget_usd: float | None = None) -> dict:
        """A question asked on a copy of the thread, read-only, nothing saved (CAPS `aside`): same result as `quick`,
        `cost` being the copy's running total. `tools_off`, `budget_usd`: an agent's forbidden tools and spending cap
        (as in TurnSpec), kept for its side questions. Only for an engine whose CAPS say `aside`."""
        raise NotImplementedError

    def enforces(self, walled: bool = True) -> dict[str, str]:
        """How each rule of a Policy is applied: {key of ENFORCE_KEYS: value of ENFORCE_VALUES} (docs/dev/ENGINES.md,
        Policy): the engine's own means (`native`), Harness's walls (`walls`, engines/sandbox.py), the helper program
        (`helper`) or nobody (`none`). Checked by the contract tests: a rule nobody enforces must be refused by
        `engines.unsupported` (`guard`) or be one that grants nothing (`allow` of an engine that never asks).
        `walled`: the turn runs in Harness's Sandbox mode; False = outside it, where an engine whose CAPS `rules` is
        `sandbox` applies no rule at all (its `deny` is `none`)."""
        return {}

    def can_price(self, model: str) -> bool:
        """Can the cost of a turn on `model` be known (a budget needs it)? The default: the engine reports or
        estimates a cost (CAPS `cost`). An engine that estimates it from a price list says no for a model it has
        no price for, or a sign-in paid by the month. An estimated cost needs a list price for `model` (a model
        without one would count 0 dollars, so a budget would never stop it)."""
        from maxxing import engines
        kind = engines.caps(self.id)["cost"]
        if kind == "estimated":                 # a million tokens each way: a cheap model never rounds to 0
            return self.estimate_cost(model, {"input": 1_000_000, "output": 1_000_000}) > 0
        return kind == "reported"

    def mcp_tools(self, server: str) -> str:
        """How the model of this engine sees the tools of an MCP server, for the notes Harness adds to a turn's
        instructions ("the tools of the MCP server `x`"; Claude Code: `mcp__x__*`)."""
        return f"the tools of the MCP server `{server}`"

    def unenforceable(self, tools_off: list[str], deny: list[str]) -> list[str]:
        """The rules of a turn (an agent's forbidden tools, the policy's deny rules) this engine cannot apply, as
        written: the turn is refused with them named (`engines.unsupported`), never run with a rule left out.
        [] = all of them are applied (by the engine's own rules or by the walls: `enforces`)."""
        return []

    # -- threads --
    def new_thread(self, session: str) -> str:
        """The id of a new thread of `session`."""
        import uuid
        return str(uuid.uuid4())

    def start_failure(self, rc: int, stderr: str, errors: list[str]) -> str:
        """Why a process ended before its first event: "thread_lost" (the thread to go on with is gone: Harness
        starts a new one and gives it the history), "thread_exists" (the new thread is already there: Harness goes
        on in it), "" (anything else)."""
        return ""

    def release_thread(self, thread: str, env: dict) -> None:
        """Before going on in a thread: free what a killed process left on it."""

    def hold(self, note=None) -> int | None:
        """Called before a process of the engine starts: a file descriptor Harness keeps until the process ends
        (a shared lock against an update of the CLI running meanwhile), None when there is nothing to hold.
        `note(text, level)` tells the session why it waits."""
        return None

    def loads_upper_memory(self, cwd: str) -> bool:
        """Does the engine read the memory.md imported by the CLAUDE.md files above `cwd` by itself? False: Harness
        puts their text in the turn's instructions (spawn.upper_memory)."""
        return False

    def move_thread(self, thread: str, old_cwd: str, new_cwd: str) -> None:
        """The session moved to another folder."""

    def copy_thread(self, thread: str, src_cwd: str, dst_cwd: str) -> bool:
        """An agent's run continued as a session of the topic: False when the thread cannot follow (a fresh one
        starts, seeded by Harness's history)."""
        return False

    # -- account --
    def auth_error(self, text: str) -> str | None:
        """A sign-in failure said in `text` (stderr, errors, a short answer), None when there is none."""
        return None

    def record_auth(self, ok: bool, error: str | None, expires_at: Any = None) -> None:
        """A turn just told whether the sign-in works."""

    def record_limits(self, info: Any) -> None:
        """A `limits` event of this engine."""

    def account(self) -> dict:
        """Can this engine reach its models now? {ok: bool, method: how it is signed in or paid ("" = nothing set up),
        error: why not, detail, ends: when a sign-in ends ("" = it does not), fix: what the owner does about it}.
        Read by the health of the server (an alert), `maxxing status` and `maxxing doctor`."""
        return {"ok": True, "method": "", "error": "", "detail": "", "ends": "", "fix": ""}

    def doctor(self, live: bool = False, fetch: bool = True) -> list[dict]:
        """The checks of `maxxing doctor` when this engine is the active one: [{id, level: ok | info | warn | fail,
        title, detail, fix}]. `live`: one real call to the model may be made; `fetch`: the network may be asked."""
        a = self.account()
        if a["ok"]:
            return [{"id": "engine_account", "level": "ok", "title": f"{self.label}: {a['method'] or 'ready'}",
                     "detail": a["detail"], "fix": ""}]
        return [{"id": "engine_account", "level": "fail", "title": f"{self.label} cannot answer: {a['error']}",
                 "detail": a["detail"], "fix": a["fix"]}]

    def failure_kind(self, text: str, error: str = "") -> str | None:
        """Why a turn of this engine failed, when it is worth trying again (scheduled jobs, agents): "limit" (its
        plan's usage limit: retried after `limit_reset`), "transient" (an API or network error: retried soon), None
        (anything else). `error` is the turn's own error, `text` its answer: read `text` only for what is shaped like
        the engine's own messages (a real answer may quote another service's "rate limit")."""
        return "transient" if TRANSIENT_ERROR.search(error or "") else None

    def limit_reset(self, text: str, now: float) -> float | None:
        """When the usage limit that stopped a turn resets (epoch seconds), None when the engine does not say."""
        return None

    def estimate_cost(self, model: str, usage: dict) -> float:
        """The price in dollars of tokens (`contract.usage`) at the engine's list prices, for a turn that ended
        without a reported cost (killed, crashed): 0.0 when the engine has no price list (tokens only are counted)."""
        return 0.0

    def estimate_output(self, chars: int, reported: int) -> int:
        """The output tokens of one call to the model of a turn that ended without a result, given the `reported`
        ones of its usage event (a snapshot taken while the engine was still writing) and the `chars` it wrote (text,
        reasoning and tool calls that the journal kept). The default trusts what was reported."""
        return reported

    def stopped_cost_saved(self, rc: int) -> bool:
        """True when a turn stopped with this exit code has its cost in the thread's next reported total."""
        return False


# A turn's own error (the session's, not free text) that tells API or network trouble: worth one more try
TRANSIENT_ERROR = re.compile(
    r"overloaded|api error|internal server error|bad gateway|service unavailable|gateway time-?out|rate_limit_error"
    r"|too many requests|connection (?:error|refused|reset|closed)|econnreset|econnrefused|etimedout|enotfound"
    r"|eai_again|socket hang up|network (?:error|is unreachable)|fetch failed|request timed out"
    r"|temporarily unavailable|spawn failed", re.I)


def now() -> float:
    return time.time()
