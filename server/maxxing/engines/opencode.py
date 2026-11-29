"""OpenCode adapter: runs a Harness turn with OpenCode (any model of any provider, with an API key).

    python -m maxxing.engines.opencode -p --output-format stream-json --input-format stream-json --verbose \
        [--session-id ID | --resume ID] [--model provider/model] [--append-system-prompt TEXT] [--mcp-config F] ...

It takes the flags of `claude -p` that the runner passes (docs/dev/ENGINES.md, "The engine protocol"), reads the user
messages on stdin (one stream-json line each, `control_request interrupt` cuts the running one short), runs each
with `opencode run --standalone --format json` and prints Claude Code's stream-json events: `system/init`, one
`assistant` message per model step (text, thinking, tool_use blocks, with the step's token usage), a `user` message
with the tool results, then `result` (the thread's running cost, like Claude Code). Flags it has no use for are
ignored (the capability matrix tells the UI what OpenCode cannot do).

Threads: Harness picks the id (`--session-id`); OpenCode gives its own (`ses_...`): the map and the thread's running
cost are kept in <state>/engines/opencode/threads.json; a session OpenCode no longer has is reported lost before
`opencode run -s` would silently start an empty one (`thread_alive`). OpenCode keeps its data (sessions, snapshots)
in <state>/engines/opencode/home (XDG folders; HOME stays the real one, so `~/.claude/skills` is still found).
Memory: OpenCode reads every CLAUDE.md from the folder up (it does not follow `@memory.md` imports): the adapter adds
the imported files of the folder's own CLAUDE.md, and the text of `--append-system-prompt` (which carries the levels
above), as `instructions`.

The pinned OpenCode is installed by `maxxing engines install opencode` (npm, the platform package only). The shared
half (arguments, main loop, process, interrupt, budget) is engines/adapter.py. Stdlib only.
"""
from __future__ import annotations

import json
import os
import re
import signal
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

from maxxing.engines import adapter, mcp_bridge, skills

ID, LABEL = "opencode", "OpenCode"
TOOL_RULES = True       # matrix `tool_rules`: its permissions refuse what Claude Code's rules refuse
FORWARDED_ENV = ("MAXXING_OPENCODE_BIN", "FAKE_OPENCODE_DIR")   # what the runner unit receives (the binary, the test double)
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

# -- paths -----------------------------------------------------------------------------------------------------

# what its model providers need, reachable from a sandbox limited to a few sites (engines/sandbox.py)
API_DOMAINS = ["openrouter.ai", "api.anthropic.com", "api.openai.com", "models.dev", "opencode.ai"]

def home() -> Path:
    from maxxing import config
    return config.state_dir("engines", "opencode")


def platform_package() -> str:
    """The npm package holding the OpenCode binary for this machine (one of @opencode/cli's optional deps)."""
    system, arch = adapter.machine()
    system = "windows" if system == "win32" else system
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

def thread_alive(ses: str) -> bool:
    """Whether OpenCode still has this session (2.x: `session_v2` of its database). `opencode run -s` with an unknown
    id silently starts an empty session under that id: the adapter must ask first. Unsure (no table) = alive."""
    db = home() / "home" / "data" / "opencode" / "opencode.db"
    if not db.is_file():
        return db.parent.is_dir()                        # its data wiped: gone; only the file renamed: unsure
    try:
        with sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=5) as c:
            return c.execute("SELECT 1 FROM session_v2 WHERE id = ?", (ses,)).fetchone() is not None
    except sqlite3.Error:
        return True


# -- arguments -------------------------------------------------------------------------------------------------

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
    for r in ((adapter.load_json(settings).get("permissions") or {}).get("deny") or []):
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


def config_for(o: dict, cwd: str, tid: str) -> dict:
    """OpenCode's config for this run (OPENCODE_CONFIG_CONTENT)."""
    instructions = adapter.imported_files(cwd)
    servers = adapter.servers_of(o, cwd, ID)
    extra = "\n\n".join(x for x in (o.get("--system-prompt"), o.get("--append-system-prompt"),
                                     skills.catalogue(cwd), mcp_bridge.note(o.get("_mcp_stale") or [], "OpenCode"))
                          if x)
    if extra:
        d = home() / "prompts"
        d.mkdir(parents=True, exist_ok=True, mode=0o700)
        f = d / f"{adapter.safe_name(tid)}.md"
        f.write_text(extra)
        instructions.append(str(f))
    # its own scheduler off: an automation lives in OpenCode's database, out of Harness's crons, budgets and guards,
    # and only fires while some OpenCode runs (Harness schedules with `maxxing cron` / `maxxing agents cron`)
    cfg: dict = {"instructions": instructions, "share": "disabled", "automations": False}
    extra_dirs = [{"action": "external_directory", "resource": f"{d.rstrip('/')}/**", "effect": "allow"}
                  for d in (o.get("--add-dir") or []) if isinstance(d, str) and d.startswith("/")]
    # the last rule that applies wins: the tools, then the folders added (--add-dir), the denied paths last
    # its image and video tools off (billed by the provider apart from the turn's cost; Claude Code has none either)
    deny = ([{"action": a, "resource": "*", "effect": "deny"} for a in ("generate_image", "generate_video")]
            + tool_rules(o) + extra_dirs + deny_rules(o.get("--settings"), cwd))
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


class Turn(adapter.Turn):
    """One user message run by `opencode run`; its events translated as they come."""

    STOP_SIGNAL = signal.SIGTERM                         # OpenCode saves the session and ends on SIGTERM

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.blocks: list[dict] = []
        self.results: list[dict] = []
        self.step_usage: dict = {}

    def argv(self, binary: str) -> list[str]:
        b = [binary, "run", "--standalone", "--format", "json", "--thinking", "--auto", "-m", self.model]
        if self.thread:
            b += ["-s", self.thread]
        return b                                             # the message goes on stdin (it may start with "-")

    def done(self) -> None:
        self.flush()

    def on(self, ev: dict) -> None:
        self.thread = self.thread or ev.get("sessionID")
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
            # OpenCode 2.x reports the reasoning apart from `output` (and prices both): added, as Claude Code counts it
            self.step_usage = {"input_tokens": int(tok.get("input") or 0),
                               "output_tokens": int(tok.get("output") or 0) + int(tok.get("reasoning") or 0),
                               "cache_read_input_tokens": int(cache.get("read") or 0),
                               "cache_creation_input_tokens": int(cache.get("write") or 0)}
            for k, v in self.step_usage.items():
                self.usage[k] += v
            self.steps += 1
            self.flush()
            self.spend(self.cost + float(part.get("cost") or 0))
        elif t == "error":
            e = ev.get("error") or {}
            msg = str(e.get("message") or (e.get("data") or {}).get("message") or e.get("name") or "OpenCode error")
            kind = str(e.get("type") or e.get("name") or "")
            self.errors.append(f"{kind}: {msg}" if kind else msg)
            self.blocks.append({"type": "text", "text": f"API Error ({kind or 'opencode'}): {msg[:1500]}"})
            self.flush()

    def flush(self) -> None:
        """The blocks gathered so far as one assistant message (+ the tool results as one user message)."""
        if self.blocks:
            adapter.emit({"type": "assistant", "message": {"model": self.model, "id": f"msg_{time.time_ns()}",
                                                           "type": "message", "role": "assistant",
                                                           "content": self.blocks, "usage": dict(self.step_usage)},
                          "parent_tool_use_id": None, "session_id": self.tid})
        if self.results:
            adapter.emit({"type": "user", "message": {"role": "user", "content": self.results},
                          "parent_tool_use_id": None, "session_id": self.tid})
        self.blocks, self.results = [], []


def setup(o: dict, cwd: str, tid: str) -> tuple[dict[str, str], set[str]]:
    """Per adapter process: OpenCode's config (instructions, permissions, MCP servers) and environment."""
    cfg = config_for(o, cwd, tid)
    env = env_for(dict(os.environ))
    env["OPENCODE_CONFIG_CONTENT"] = json.dumps(cfg)
    env["PWD"] = cwd                                     # OpenCode takes its project from $PWD, not the real cwd
    return env, set((cfg.get("mcp") or {}).get("servers") or {})


def cleanup(tid: str) -> None:
    if tid.startswith("oneshot-"):                       # a short call leaves nothing behind
        (home() / "prompts" / f"{adapter.safe_name(tid)}.md").unlink(missing_ok=True)


# -- program -------------------------------------------------------------------------------------------------

def install(version: str = PIN) -> tuple[bool, str]:
    """Install the pinned OpenCode binary (npm, this platform's package only, no install scripts)."""
    return adapter.npm_install(sys.modules[__name__], f"{platform_package()}@{version}", version)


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
    return adapter.version_of(binary())


def main(argv: list[str]) -> int:
    return adapter.main(argv, sys.modules[__name__])


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
