"""OpenCode adapter: runs a Harness turn with OpenCode (any model of any provider, with an API key).

    python -m maxxing.engines.opencode -p --output-format stream-json --input-format stream-json --verbose \
        [--session-id ID | --resume ID] [--model provider/model] [--append-system-prompt TEXT] [--mcp-config F] ...

It takes the flags of `claude -p` that the runner passes (docs/dev/ENGINES.md, "The engine protocol"), reads the user
messages on stdin (one stream-json line each, `control_request interrupt` cuts the running one short), runs each
with `opencode run --standalone --format json` and prints Claude Code's stream-json events: `system/init`, one
`assistant` message per model step (text, thinking, tool_use blocks, with the step's token usage), a `user` message
with the tool results, then `result` (the thread's running cost, like Claude Code). Flags it has no use for are
ignored (the capability matrix tells the UI what OpenCode cannot do).

Threads: Harness picks the id (`--session-id`); OpenCode gives its own (`ses_...`): the map is kept in
<state>/engines/opencode/threads.json. OpenCode keeps its data (sessions, snapshots) in <state>/engines/opencode/home
(XDG folders; HOME stays the real one, so `~/.claude/skills` is still found). Memory: OpenCode reads every
CLAUDE.md from the folder up (it does not follow `@memory.md` imports): the adapter adds the imported files of the
folder's own CLAUDE.md, and the text of `--append-system-prompt` (which carries the levels above), as `instructions`.

The pinned OpenCode is installed by `maxxing engines install opencode` (npm, the platform package only).
Stdlib only.
"""
from __future__ import annotations

import ctypes
import fcntl
import json
import os
import platform
import re
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

from maxxing.engines import mcp_bridge, sandbox, skills

PIN = "2.4.2"                       # the OpenCode version Harness was tested with (bump: docs/dev/ENGINES.md)
NPM_SCOPE = "@opencode"
ADAPTER_VERSION = "1"
DEFAULT_MODEL = "openrouter/openrouter/free"
WINDOW = 128_000                    # context window reported when OpenCode does not say (most models: more)

# OpenCode tool -> (Claude Code tool name, input field map). The UI draws Claude Code's tools (cards, diffs).
TOOLS: dict[str, tuple[str, dict[str, str]]] = {
    "shell": ("Bash", {"command": "command", "description": "description", "timeout": "timeout"}),
    "bash": ("Bash", {"command": "command", "description": "description", "timeout": "timeout"}),
    "read": ("Read", {"filePath": "file_path", "path": "file_path", "offset": "offset", "limit": "limit"}),
    "write": ("Write", {"filePath": "file_path", "path": "file_path", "content": "content"}),
    "edit": ("Edit", {"filePath": "file_path", "path": "file_path", "oldString": "old_string", "newString": "new_string",
                      "replaceAll": "replace_all"}),
    "glob": ("Glob", {"pattern": "pattern", "path": "path"}),
    "grep": ("Grep", {"pattern": "pattern", "path": "path", "include": "glob"}),
    "list": ("Glob", {"path": "path"}),
    "webfetch": ("WebFetch", {"url": "url", "format": "format"}),
    "websearch": ("WebSearch", {"query": "query"}),
    "todowrite": ("TodoWrite", {"todos": "todos"}),
    "task": ("Task", {"description": "description", "prompt": "prompt", "subagent_type": "subagent_type"}),
    "subagent": ("Task", {"description": "description", "prompt": "prompt", "subagent_type": "subagent_type",
                          "agent": "subagent_type"}),
    "skill": ("Skill", {"name": "skill", "id": "skill"}),
}

# Flags of `claude -p` that take a value (the others are switches): read so their value is never taken as a prompt.
WITH_VALUE = {"--output-format", "--input-format", "--model", "--session-id", "--resume", "-r", "--permission-mode",
              "--settings", "--tools", "--system-prompt", "--append-system-prompt", "--mcp-config",
              "--permission-prompt-tool", "--max-budget-usd", "--effort", "--allowedTools", "--allowed-tools",
              "--disallowedTools", "--disallowed-tools", "--add-dir", "--agents", "--fallback-model"}
MULTI = {"--mcp-config", "--add-dir"}


# -- paths -----------------------------------------------------------------------------------------------------

# what its model providers need, reachable from a sandbox limited to a few sites (engines/sandbox.py)
API_DOMAINS = ["openrouter.ai", "api.anthropic.com", "api.openai.com", "models.dev", "opencode.ai"]

def home() -> Path:
    from maxxing import config
    return config.state_dir("engines", "opencode")


def platform_package() -> str:
    """The npm package holding the OpenCode binary for this machine (one of @opencode/cli's optional deps)."""
    system = {"Linux": "linux", "Darwin": "darwin", "Windows": "windows"}.get(platform.system(), "linux")
    arch = {"x86_64": "x64", "amd64": "x64", "aarch64": "arm64", "arm64": "arm64"}.get(platform.machine().lower(), "x64")
    name = f"cli-{system}-{arch}"
    if system == "linux" and arch == "x64":
        try:
            if "avx2" not in Path("/proc/cpuinfo").read_text():
                name += "-baseline"
        except OSError:
            pass
    if system == "linux" and not os.path.exists("/lib64/ld-linux-x86-64.so.2") and arch == "x64" \
            and not Path("/lib/x86_64-linux-gnu").is_dir():
        name += "-musl"
    return f"{NPM_SCOPE}/{name}"


def binary() -> str | None:
    """The pinned OpenCode (installed by Harness), MAXXING_OPENCODE_BIN (tests), else None."""
    explicit = os.environ.get("MAXXING_OPENCODE_BIN")
    if explicit:
        return explicit
    b = home() / "npm" / "node_modules" / platform_package() / "bin" / "opencode"
    return str(b) if b.is_file() else None


def env_for(base: dict[str, str]) -> dict[str, str]:
    """OpenCode's own folders under Harness' state (sessions, snapshots, cache), never the user's."""
    h = home() / "home"
    env = dict(base)
    for var, sub in (("XDG_CONFIG_HOME", "config"), ("XDG_DATA_HOME", "data"), ("XDG_STATE_HOME", "state"),
                     ("XDG_CACHE_HOME", "cache"), ("XDG_RUNTIME_DIR", "run")):
        d = h / sub
        d.mkdir(parents=True, exist_ok=True, mode=0o700)
        env[var] = str(d)
    env["OPENCODE_DISABLE_AUTOUPDATE"] = "1"          # the version is pinned: `maxxing engines install` moves it
    env.pop("OPENCODE_CONFIG_CONTENT", None)
    return env


# -- threads ---------------------------------------------------------------------------------------------------

class Threads:
    """Harness thread id -> {ses: OpenCode session id, cost: running total in dollars}. Locked file, atomic writes."""

    def __init__(self) -> None:
        self.path = home() / "threads.json"

    def _edit(self, fn):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with open(self.path.with_suffix(".lock"), "w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            try:
                data = json.loads(self.path.read_text())
            except (OSError, ValueError):
                data = {}
            out = fn(data)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(data))
            os.replace(tmp, self.path)
            return out

    def get(self, tid: str) -> dict | None:
        try:
            return (json.loads(self.path.read_text()) or {}).get(tid)
        except (OSError, ValueError):
            return None

    def set(self, tid: str, **fields) -> None:
        def fn(d: dict) -> None:
            d[tid] = {**(d.get(tid) or {}), **fields, "at": time.time()}
        self._edit(fn)


# -- arguments -------------------------------------------------------------------------------------------------

def parse(argv: list[str]) -> dict:
    o: dict = {"flags": set(), "prompt": None}
    it = iter(argv)
    for a in it:
        if "=" in a and a.startswith("--") and a.split("=", 1)[0] in WITH_VALUE:
            a, v = a.split("=", 1)
        elif a in WITH_VALUE:
            v = next(it, None)
        else:
            if a.startswith("-"):
                o["flags"].add(a)
            else:
                o["prompt"] = a
            continue
        if a in MULTI:
            o.setdefault(a, []).append(v)
        else:
            o[a] = v
    return o


def _load_json(v: str | None) -> dict:
    if not v:
        return {}
    try:
        return json.loads(v) if v.lstrip().startswith("{") else json.loads(Path(v).read_text())
    except (OSError, ValueError):
        return {}


def mcp_servers(configs: list[str]) -> dict:
    """Claude Code's --mcp-config files ({"mcpServers": {...}}) -> OpenCode's `mcp.servers`."""
    raw: dict = {}
    for c in configs or []:
        raw.update({n: s for n, s in (_load_json(c).get("mcpServers") or {}).items() if isinstance(s, dict)})
    return translate(raw)


def translate(raw: dict) -> dict:
    """Claude Code's server configs -> OpenCode's `mcp.servers` (also read by the Codex adapter)."""
    out: dict = {}
    for name, s in raw.items():
        if not isinstance(s, dict):
            continue
        if s.get("url"):
            out[name] = {"type": "remote", "url": s["url"], **({"headers": s["headers"]} if s.get("headers") else {})}
        elif s.get("command"):
            out[name] = {"type": "local", "command": [s["command"], *[str(x) for x in s.get("args") or []]],
                         **({"environment": {k: str(v) for k, v in s["env"].items()}} if s.get("env") else {})}
    return out


IMPORT = re.compile(r"^@(\S+)\s*$", re.M)


def imported_files(cwd: str) -> list[str]:
    """The files the folder's CLAUDE.md imports (`@memory.md` lines): Claude Code reads them, OpenCode does not."""
    out: list[str] = []
    md = Path(cwd) / "CLAUDE.md"
    try:
        text = md.read_text(errors="replace")
    except OSError:
        return out
    for rel in IMPORT.findall(text):
        p = (md.parent / os.path.expanduser(rel)).resolve()
        if p.is_file() and str(p) not in out:
            out.append(str(p))
    return out


RULE = re.compile(r"^(Read|Edit|Write)\((/?/.+)\)$")


def project_root(cwd: str) -> str:
    """OpenCode's project: the git repository holding the folder, else the folder itself."""
    d = Path(cwd).resolve()
    for p in (d, *d.parents):
        if (p / ".git").exists():
            return str(p)
    return str(d)


def resources(path: str, root: str) -> list[str]:
    """How OpenCode matches a path rule (tested on 2.4.2): a file outside the project by its absolute path, a file
    inside it by its path relative to the project (`**/x` needs a folder: the root's own file is `x`)."""
    out = [path]
    if path.startswith(root + "/"):
        out.append(path[len(root) + 1:])
    else:
        m = re.match(r"^(/.*?)/\*\*/(.+)$", path)                # /ws/**/.maxxing.json, the project inside /ws
        if m and (root + "/").startswith(m.group(1).rstrip("/") + "/"):
            out.append("**/" + m.group(2))
    for r in list(out[1:]):
        if r.startswith("**/"):
            out.append(r[3:])
    return list(dict.fromkeys(out))


def deny_rules(settings: str | None, cwd: str) -> list[dict]:
    """Claude Code's `permissions.deny` path rules of --settings (`Read(//abs/path)`, `Edit(//…/.maxxing.json)`: the
    server's secrets, a topic's own settings) -> OpenCode's permissions (`--auto` never approves an explicit deny).
    Like Claude Code, they cover the file tools, not a shell command."""
    out: list[dict] = []
    root = project_root(cwd)
    for r in ((_load_json(settings).get("permissions") or {}).get("deny") or []):
        m = RULE.match(str(r))
        if not m:
            continue
        path = m.group(2)[1:] if m.group(2).startswith("//") else m.group(2)
        action = "read" if m.group(1) == "Read" else "edit"
        out += [{"action": action, "resource": x, "effect": "deny"} for x in resources(path, root)]
    return out


# Claude Code's tool names -> OpenCode v2 permission actions (`--tools` / `--disallowedTools` of the runner)
ACTIONS = ("read", "edit", "glob", "grep", "shell", "subagent", "skill", "question", "webfetch", "websearch",
           "generate_image", "external_directory", "execute")
TOOL_ACTION = {"Read": "read", "LS": "read", "Write": "edit", "Edit": "edit", "MultiEdit": "edit",
               "NotebookEdit": "edit", "Glob": "glob", "Grep": "grep", "Bash": "shell", "Task": "subagent",
               "Agent": "subagent", "Skill": "skill", "WebFetch": "webfetch", "WebSearch": "websearch",
               "AskUserQuestion": "question"}
_TOOL = re.compile(r"^([A-Za-z_][\w-]*)(?:\((.*)\))?$")


def _tool_rule(spec: str) -> tuple[str, str] | None:
    """`Bash(git push:*)` -> ("shell", "git push *"); `mcp__srv__tool` -> ("srv_tool", "*"); unknown -> None."""
    m = _TOOL.match(spec.strip())
    if not m:
        return None
    name, pattern = m.group(1), (m.group(2) or "").strip()
    if name.startswith("mcp__"):
        parts = name.split("__")
        action = "_".join(parts[1:]) if len(parts) > 2 else (parts[1] + "_*" if len(parts) == 2 else "")
    else:
        action = TOOL_ACTION.get(name, "")
    if not action:
        return None
    if pattern.endswith(":*"):
        pattern = pattern[:-2] + " *"
    return action, pattern or "*"


def _split(v) -> list[str]:
    vals = v if isinstance(v, list) else [v]
    return [x for val in vals if isinstance(val, str) for x in re.split(r"[,\s]+(?![^()]*\))", val) if x.strip()]


def tool_rules(o: dict) -> list[dict]:
    """`--tools` (the only tools the turn has; "" = none) and `--disallowedTools` -> OpenCode deny rules.
    `--allowedTools` only pre-approves in Claude Code: OpenCode runs with --auto, nothing to add."""
    out: list[dict] = []
    if "--tools" in o:
        keep = {r[0] for r in (_tool_rule(t) for t in _split(o.get("--tools") or "")) if r}
        out += [{"action": a, "resource": "*", "effect": "deny"} for a in ACTIONS if a not in keep]
    for spec in _split(o.get("--disallowedTools") or o.get("--disallowed-tools") or ""):
        r = _tool_rule(spec)
        if r:
            out.append({"action": r[0], "resource": r[1], "effect": "deny"})
    return out


def servers_of(o: dict, cwd: str, engine: str = "opencode") -> dict:
    """The MCP servers given to the engine (engines/mcp_bridge.py: Harness's own, those of Settings -> MCP), minus
    those an agent may not use. The ones to reconnect are kept in o["_mcp_stale"]."""
    if "_mcp" not in o:
        raw, o["_mcp_stale"] = mcp_bridge.servers(o, cwd, engine)
        o["_mcp"] = translate(raw)
    out = dict(o["_mcp"])
    for name in (o.get("_walls") or {}).get("mcp_off") or []:
        out.pop(name, None)
    return out


def config_for(o: dict, cwd: str, tid: str) -> dict:
    """OpenCode's config for this run (OPENCODE_CONFIG_CONTENT)."""
    instructions = imported_files(cwd)
    servers = servers_of(o, cwd)
    extra = "\n\n".join(x for x in (o.get("--system-prompt"), o.get("--append-system-prompt"),
                                     skills.catalogue(cwd), mcp_bridge.note(o.get("_mcp_stale") or [], "OpenCode"))
                          if x)
    if extra:
        d = home() / "prompts"
        d.mkdir(parents=True, exist_ok=True, mode=0o700)
        f = d / f"{re.sub(r'[^A-Za-z0-9_-]', '_', tid)[:80]}.md"
        f.write_text(extra)
        instructions.append(str(f))
    cfg: dict = {"instructions": instructions, "share": "disabled"}
    extra_dirs = [{"action": "external_directory", "resource": f"{d.rstrip('/')}/**", "effect": "allow"}
                  for d in (o.get("--add-dir") or []) if isinstance(d, str) and d.startswith("/")]
    # the last rule that applies wins: the tools, then the folders added (--add-dir), the denied paths last
    deny = tool_rules(o) + extra_dirs + deny_rules(o.get("--settings"), cwd)
    if deny:
        cfg["permissions"] = deny
    if servers:
        cfg["mcp"] = {"servers": servers}
    return cfg


def model_of(o: dict) -> str:
    """`provider/model` asked by Harness, else the engine's default model (Settings -> Engine). A Claude alias
    (haiku, sonnet, claude-…) is never an OpenCode model."""
    m = (o.get("--model") or "").strip()
    if m and "/" in m:
        return m
    try:
        from maxxing import config
        return model_setting(config.load_config())
    except Exception:  # noqa: BLE001 - the adapter must run even if the config cannot be read
        return DEFAULT_MODEL


# -- output ----------------------------------------------------------------------------------------------------

EMIT = threading.Lock()


def emit(ev: dict) -> None:
    with EMIT:
        sys.stdout.write(json.dumps(ev) + "\n")
        sys.stdout.flush()


def tool_block(part: dict, servers: set[str]) -> tuple[dict, dict]:
    """An OpenCode tool part (completed or failed) -> Claude Code's tool_use block and its tool_result block."""
    name = str(part.get("tool") or "tool")
    state = part.get("state") or {}
    raw = state.get("input") or {}
    if name in TOOLS:
        cname, fields = TOOLS[name]
        inp = {fields.get(k, k): v for k, v in raw.items()}
        if cname == "TodoWrite":
            inp["todos"] = [{"content": t.get("content", ""), "status": t.get("status", "pending"),
                             "activeForm": t.get("content", "")} for t in inp.get("todos") or [] if isinstance(t, dict)]
    else:
        srv = next((s for s in sorted(servers, key=len, reverse=True) if name.startswith(s + "_")), None)
        cname, inp = (f"mcp__{srv}__{name[len(srv) + 1:]}" if srv else name), dict(raw)
    uid = str(part.get("callID") or part.get("id") or f"call_{time.time_ns()}")
    out = state.get("output")
    if out is None:
        out = state.get("error") or ""
    if not isinstance(out, str):
        out = json.dumps(out)
    return ({"type": "tool_use", "id": uid, "name": cname, "input": inp},
            {"type": "tool_result", "tool_use_id": uid, "content": out, "is_error": state.get("status") == "error"})


class Turn:
    """One user message run by `opencode run`; its events translated as they come."""

    def __init__(self, o: dict, tid: str, ses: str | None, model: str, prompt: str, cwd: str, servers: set[str]):
        self.o, self.tid, self.ses, self.model, self.prompt, self.cwd = o, tid, ses, model, prompt, cwd
        self.servers = servers
        self.blocks: list[dict] = []
        self.results: list[dict] = []
        self.text = ""
        self.cost = 0.0
        self.usage = {"input_tokens": 0, "output_tokens": 0, "cache_read_input_tokens": 0,
                      "cache_creation_input_tokens": 0}
        self.errors: list[str] = []
        self.proc: subprocess.Popen | None = None
        self.interrupted = False
        self.steps = 0
        self.step_usage: dict = {}
        try:                                                 # an agent's budget left (--max-budget-usd)
            self.budget = float(o.get("--max-budget-usd") or 0) or None
        except ValueError:
            self.budget = None
        self.over_budget = False

    def argv(self, binary: str) -> list[str]:
        b = [binary, "run", "--standalone", "--format", "json", "--thinking", "--auto", "-m", self.model]
        if self.ses:
            b += ["-s", self.ses]
        return b                                             # the message goes on stdin (it may start with "-")

    def run(self, binary: str, env: dict[str, str]) -> None:
        def child() -> None:                                 # its own group (an interrupt kills only it), and it
            os.setsid()                                      # dies with the adapter (SIGKILL by the runner)
            try:
                ctypes.CDLL(None, use_errno=True).prctl(1, signal.SIGKILL)   # PR_SET_PDEATHSIG
            except (OSError, AttributeError):
                pass
        self.proc = sandbox.popen(self.argv(binary), self.o, [str(home())], API_DOMAINS, cwd=self.cwd, env=env,
                                  stdin=subprocess.PIPE,
                                     stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, preexec_fn=child)
        try:
            self.proc.stdin.write(self.prompt)
            self.proc.stdin.close()
        except OSError:
            pass
        err: list[str] = []
        t = threading.Thread(target=lambda: err.extend(self.proc.stderr.readlines()), daemon=True)
        t.start()
        for line in self.proc.stdout:
            try:
                ev = json.loads(line)
            except ValueError:
                continue
            if isinstance(ev, dict):
                self.on(ev)
        self.proc.wait()
        t.join(2)
        self.flush()
        if self.proc.returncode and not self.interrupted and not self.errors:
            tail = "".join(err[-20:]).strip()
            self.errors.append(tail[-2000:] or f"opencode exited with code {self.proc.returncode}")

    def interrupt(self) -> None:
        self.interrupted = True
        if self.proc and self.proc.poll() is None:
            try:
                os.killpg(self.proc.pid, signal.SIGTERM)
            except OSError:
                pass

    def on(self, ev: dict) -> None:
        self.ses = self.ses or ev.get("sessionID")
        t, part = ev.get("type"), ev.get("part") or {}
        if t == "text" and (part.get("text") or "").strip():
            self.blocks.append({"type": "text", "text": part["text"]})
            self.text = part["text"]
        elif t == "reasoning" and (part.get("text") or "").strip():
            self.blocks.append({"type": "thinking", "thinking": part["text"]})
        elif t == "tool_use":
            use, res = tool_block(part, self.servers)
            self.blocks.append(use)
            self.results.append(res)
            self.flush()                                     # a tool's card shows as soon as it is done
        elif t == "step_finish":
            tok = part.get("tokens") or {}
            cache = tok.get("cache") or {}
            self.step_usage = {"input_tokens": int(tok.get("input") or 0),
                               "output_tokens": int(tok.get("output") or 0) + int(tok.get("reasoning") or 0),
                               "cache_read_input_tokens": int(cache.get("read") or 0),
                               "cache_creation_input_tokens": int(cache.get("write") or 0)}
            for k, v in self.step_usage.items():
                self.usage[k] += v
            self.cost += float(part.get("cost") or 0)
            self.steps += 1
            self.flush(final=True)
            if self.budget is not None and self.cost >= self.budget and not self.over_budget:
                self.over_budget = True                      # Claude Code stops the turn itself: the same here
                self.interrupt()
        elif t == "error":
            e = ev.get("error") or {}
            msg = str(e.get("message") or (e.get("data") or {}).get("message") or e.get("name") or "OpenCode error")
            kind = str(e.get("type") or e.get("name") or "")
            self.errors.append(f"{kind}: {msg}" if kind else msg)
            self.blocks.append({"type": "text", "text": f"API Error ({kind or 'opencode'}): {msg[:1500]}"})
            self.flush(final=True)

    def flush(self, final: bool = False) -> None:
        """The blocks gathered so far as one assistant message (+ the tool results as one user message)."""
        if self.blocks:
            emit({"type": "assistant", "message": {"model": self.model, "id": f"msg_{time.time_ns()}",
                                                   "type": "message", "role": "assistant", "content": self.blocks,
                                                   "usage": dict(self.step_usage or {})},
                  "parent_tool_use_id": None, "session_id": self.tid})
        if self.results:
            emit({"type": "user", "message": {"role": "user", "content": self.results},
                  "parent_tool_use_id": None, "session_id": self.tid})
        self.blocks, self.results = [], []


def init_event(tid: str, model: str, cwd: str, servers: set[str]) -> dict:
    return {"type": "system", "subtype": "init", "cwd": cwd, "session_id": tid, "model": model, "tools": [],
            "mcp_servers": [{"name": s, "status": "connected", "source": "harness"} for s in sorted(servers)],
            "permissionMode": "bypassPermissions", "apiKeySource": "env", "engine": "opencode",
            "claude_code_version": f"opencode-adapter {ADAPTER_VERSION} (OpenCode {PIN})"}


def result_event(turn: Turn, total: float, t0: float) -> dict:
    ok = not turn.errors and not turn.interrupted
    sub = "success" if ok else "error_max_budget_usd" if turn.over_budget else "error_during_execution"
    r = {"type": "result", "subtype": sub, "is_error": not ok,
         "duration_ms": int((time.time() - t0) * 1000), "num_turns": turn.steps, "result": turn.text,
         "stop_reason": "end_turn" if ok else None, "session_id": turn.tid, "total_cost_usd": round(total, 6),
         "usage": dict(turn.usage),
         "modelUsage": {turn.model: {"inputTokens": turn.usage["input_tokens"],
                                     "outputTokens": turn.usage["output_tokens"],
                                     "cacheReadInputTokens": turn.usage["cache_read_input_tokens"],
                                     "cacheCreationInputTokens": turn.usage["cache_creation_input_tokens"],
                                     "costUSD": round(total, 6), "contextWindow": WINDOW}},
         "permission_denials": [], "engine": "opencode"}
    if turn.errors:
        r["errors"] = turn.errors
    return r


# -- main ------------------------------------------------------------------------------------------------------

def _user_text(line: str) -> str | None:
    try:
        ev = json.loads(line)
    except ValueError:
        return None
    if not isinstance(ev, dict) or ev.get("type") != "user":
        return None
    content = (ev.get("message") or {}).get("content")
    if isinstance(content, str):
        return content
    return "".join(b.get("text", "") for b in content or [] if isinstance(b, dict) and b.get("type") == "text")


def install(version: str = PIN) -> tuple[bool, str]:
    """Install the pinned OpenCode binary (npm, this platform's package only, no install scripts)."""
    import shutil
    npm = shutil.which("npm")
    if not npm:
        return False, "npm not found (Node.js is needed to download OpenCode)"
    d = home() / "npm"
    d.mkdir(parents=True, exist_ok=True)
    pkg = f"{platform_package()}@{version}"
    p = subprocess.run([npm, "install", "--prefix", str(d), "--no-save", "--ignore-scripts", "--no-audit",
                        "--no-fund", pkg], capture_output=True, text=True, timeout=900)
    if p.returncode or not binary():
        return False, (p.stderr or p.stdout or "npm install failed").strip()[-800:]
    return True, version


# The key each provider reads (the vault entry of that name, exposed to sessions, is what OpenCode gets).
PROVIDER_KEYS = {"openrouter": ["OPENROUTER_API_KEY"], "anthropic": ["ANTHROPIC_API_KEY"],
                 "openai": ["OPENAI_API_KEY"], "google": ["GEMINI_API_KEY", "GOOGLE_GENERATIVE_AI_API_KEY"],
                 "mistral": ["MISTRAL_API_KEY"], "deepseek": ["DEEPSEEK_API_KEY"], "groq": ["GROQ_API_KEY"],
                 "xai": ["XAI_API_KEY"], "togetherai": ["TOGETHER_AI_API_KEY"], "fireworks-ai": ["FIREWORKS_API_KEY"]}
_models: dict = {"at": 0.0, "list": []}


def models(max_age_s: float = 3600) -> list[str]:
    """Every `provider/model` OpenCode knows (models.dev catalogue, cached an hour)."""
    if _models["list"] and time.time() - _models["at"] < max_age_s:
        return list(_models["list"])
    b = binary()
    if not b:
        return []
    env = env_for(dict(os.environ))
    for names in PROVIDER_KEYS.values():                     # a provider is listed only when it has a key:
        for n in names:                                      # list them all (nothing is called with it)
            env.setdefault(n, "list-only")
    try:
        out = subprocess.run([b, "models", "--standalone"], capture_output=True, text=True, timeout=120, env=env,
                             cwd=str(home())).stdout
    except (OSError, subprocess.SubprocessError):
        return []
    got = sorted({ln.strip() for ln in out.splitlines() if re.fullmatch(r"[\w.-]+/\S+", ln.strip())})
    if got:
        _models.update(at=time.time(), list=got)
    return got


SETTINGS = ("engines.opencode",)            # its config keys: {model, small_model, favorites} (engines.settings_of)


def model_setting(cfg: dict) -> str:
    return str(((cfg.get("engines") or {}).get("opencode") or {}).get("model") or DEFAULT_MODEL)


def info(cfg: dict, keys: set[str]) -> dict:
    """Its state for the API (`/api/engines`): installed / pinned version, whether the provider of its model has its
    key (Settings -> Providers: the key selected for it; a provider not listed there: its usual variable exposed to
    sessions), what is missing."""
    from maxxing import providers
    model = model_setting(cfg)
    provider = model.split("/", 1)[0]
    if providers.get(provider):
        wanted = [providers.get(provider)["env"]]
        ok = providers.connected(cfg, provider)
    else:
        wanted = PROVIDER_KEYS.get(provider) or []
        ok = not wanted or any(k in keys for k in wanted)
    installed = version()
    key = {"provider": provider, "names": wanted, "ok": ok}
    return {"installed": installed, "pinned": PIN, "key": key,
            "needs": [n for n, missing in (("install", not installed), ("key", not ok)) if missing]}


def version() -> str | None:
    b = binary()
    if not b:
        return None
    try:
        out = subprocess.run([b, "--version"], capture_output=True, text=True, timeout=30).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return None
    m = re.search(r"(\d+\.\d+\.\d+\S*)", out)
    return m.group(1) if m else (out or None)


def main(argv: list[str]) -> int:
    o = parse(argv)
    if "--version" in o["flags"] or "-v" in o["flags"]:
        print(f"opencode-adapter {ADAPTER_VERSION} (OpenCode {version() or 'not installed'})")
        return 0
    b = binary()
    stream_in = o.get("--input-format") == "stream-json"
    stream_out = o.get("--output-format") == "stream-json"
    if not b:
        err = "OpenCode is not installed: Settings -> Engine -> Install (or `maxxing engines install opencode`)."
        sys.stderr.write(err + "\n")
        if stream_out:
            emit({"type": "result", "subtype": "error_during_execution", "is_error": True, "result": err,
                  "errors": [err], "session_id": o.get("--session-id") or o.get("--resume") or ""})
        return 1
    threads = Threads()
    cwd = os.getcwd()
    tid = o.get("--resume") or o.get("-r") or o.get("--session-id") or f"oneshot-{time.time_ns()}"
    known = threads.get(tid)
    if (o.get("--resume") or o.get("-r")) and not (known or {}).get("ses"):
        err = f"No conversation found with session ID: {tid}"
        sys.stderr.write(err + "\n")
        if stream_out:
            emit({"type": "result", "subtype": "error_during_execution", "is_error": True, "result": "",
                  "errors": [err], "session_id": tid})
        return 1
    if o.get("--session-id") and (known or {}).get("ses"):
        sys.stderr.write(f"Error: Session ID {tid} is already in use.\n")
        return 1
    model = model_of(o)
    err = sandbox.prepare(o)
    if err:
        sys.stderr.write(err + "\n")
        if stream_out:
            emit({"type": "result", "subtype": "error_during_execution", "is_error": True, "result": err,
                  "errors": [err], "session_id": tid})
        return 1
    cfg = config_for(o, cwd, tid)
    servers = set((cfg.get("mcp") or {}).get("servers") or {})
    env = env_for(dict(os.environ))
    env["OPENCODE_CONFIG_CONTENT"] = json.dumps(cfg)
    env["PWD"] = cwd                                     # OpenCode takes its project from $PWD, not the real cwd
    total = float((known or {}).get("cost") or 0.0)
    ses = (known or {}).get("ses")

    messages: list = []
    cond = threading.Condition()
    current: list[Turn] = []
    eof = threading.Event()

    def reader() -> None:
        for line in sys.stdin:
            try:
                ev = json.loads(line)
            except ValueError:
                continue
            if isinstance(ev, dict) and ev.get("type") == "control_request":
                if (ev.get("request") or {}).get("subtype") == "interrupt" and current:
                    current[-1].interrupt()
                emit({"type": "control_response",
                      "response": {"subtype": "success", "request_id": ev.get("request_id")}})
                continue
            text = _user_text(line)
            if text is not None:
                with cond:
                    messages.append(text)
                    cond.notify()
        eof.set()
        with cond:
            cond.notify()

    def stop(_sig, _frm) -> None:                        # Stop: the running OpenCode ends with us
        for t in current:
            t.interrupt()
        sys.exit(143)
    signal.signal(signal.SIGTERM, stop)

    if stream_in and o["prompt"] is None:
        threading.Thread(target=reader, daemon=True).start()
    else:
        messages.append(o["prompt"] if o["prompt"] is not None else
                        (sys.stdin.read() if not sys.stdin.isatty() else ""))
        eof.set()

    rc = 0
    while True:
        with cond:
            while not messages and not eof.is_set():
                cond.wait()
            if not messages:
                return rc
            prompt = messages.pop(0)
        t0 = time.time()
        turn = Turn(o, tid, ses, model, prompt, cwd, servers)
        current[:] = [turn]
        if stream_out:
            emit(init_event(tid, model, cwd, servers))
        turn.run(b, env)
        ses = turn.ses or ses
        total += turn.cost
        if ses and not tid.startswith("oneshot-"):
            threads.set(tid, ses=ses, cost=round(total, 6), cwd=cwd, model=model)
        r = result_event(turn, total, t0)
        if stream_out:
            emit(r)
        elif o.get("--output-format") == "json":
            print(json.dumps(r))
        else:
            print(turn.text)
        rc = 0 if not r["is_error"] or (turn.interrupted and not turn.over_budget) else 1
        if tid.startswith("oneshot-"):                   # a short call leaves nothing behind
            (home() / "prompts" / f"{re.sub(r'[^A-Za-z0-9_-]', '_', tid)[:80]}.md").unlink(missing_ok=True)
        if not stream_in:
            return rc


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
