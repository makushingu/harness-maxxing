"""OpenCode helper: runs a Harness turn with OpenCode (any model of any provider, with an API key).

    python -m maxxing.engines.opencode           (Harness's helper protocol: engines/helper.py)

It reads the start command and the user messages on stdin (`cmd_start` with the TurnSpec, then one `cmd_message` per
turn, `cmd_interrupt` cuts the running one short), runs each message with `opencode run --standalone --format json`
and prints Harness events: `init`, per model step its `usage`, then the step's `assistant` / `thinking` / `tool_use` /
`tool_result` events (a tool keeps OpenCode's own name and gets a `kind`), and one `result` with THIS turn's cost
(OpenCode reports it: cost_kind `reported`). What OpenCode has no use for in the TurnSpec is ignored (CAPS tells the
UI what OpenCode cannot do; `Driver.enforces` how it applies a Policy).

Threads: Harness picks the id (`spec.thread`); OpenCode gives its own (`ses_...`): the map is kept in
<state>/engines/opencode/threads.json; a session OpenCode no longer has is reported lost before `opencode run -s`
would silently start an empty one (`thread_alive`). OpenCode keeps its data (sessions, snapshots) in
<state>/engines/opencode/home (XDG folders; HOME stays the real one, so `~/.claude/skills` is still found).
Memory: OpenCode reads every CLAUDE.md from the folder up (it does not follow `@memory.md` imports): the helper adds
the imported files of the folder's own CLAUDE.md, and the turn's instructions (`spec.system`, which carries the levels
above), as `instructions`. Its own permissions (OPENCODE_CONFIG_CONTENT) carry the tools forbidden to the turn and the
files its Policy refuses (`permissions`), its MCP servers are those of the turn (helper.servers_of).

The pinned OpenCode is installed by `maxxing engines install opencode` (npm, the platform package only). The shared
half (start command, message loop, process, interrupt, budget, the driver) is engines/helper.py. Stdlib only.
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

from maxxing.engines import contract, helper, mcp_bridge, sandbox, skills

ID, LABEL = "opencode", "OpenCode"
PROVIDERS = ("openrouter", "anthropic", "openai")     # key providers it accepts (providers.KEY_PROVIDERS)
# What Harness supports with this engine today (the keys: engines/__init__.py; docs/dev/ENGINES.md section 3)
CAPS: dict = {
    "vendor": "open source (MIT)", "status": "preview", "auth": ["api_key"], "resume": True, "steer": True,
    "inject": False, "aside": False, "plan_mode": False, "approvals": False, "modes": ["bypass", "sandbox"],
    "sandbox": "harness", "memory": "injected", "skills": True, "mcp": True, "cost": "reported", "quotas":
    False, "effort": [], "models": "provider", "images": False, "thinking": True, "agents": True, "oneshot": True, "via": [],
    "subagents": False, "ask_user": True, "voice": True,
}
TOOL_RULES = True       # its permissions refuse what the turn's tool rules refuse (Driver.enforces: deny native)
FORWARDED_ENV = ("MAXXING_OPENCODE_BIN", "FAKE_OPENCODE_DIR")   # what the runner unit receives (the binary, the test double)
PIN = "2.4.2"                       # the OpenCode version Harness was tested with (bump: docs/dev/ENGINES.md)
NPM_SCOPE = "@opencode"
ADAPTER_VERSION = "2"
COST_KIND = "reported"              # OpenCode says the dollars of each step
DEFAULT_MODEL = "openrouter/openrouter/free"
WINDOW = 128_000                    # context window reported when OpenCode does not say (most models: more)

# OpenCode tool -> (kind, input field map to the canonical names of contract.INPUT_FIELDS). The tool keeps its own name.
TOOLS: dict[str, tuple[str, dict[str, str]]] = {
    "shell": ("shell", {"command": "command", "description": "description", "timeout": "timeout"}),
    "bash": ("shell", {"command": "command", "description": "description", "timeout": "timeout"}),
    "read": ("read", {"filePath": "file_path", "path": "file_path", "offset": "offset", "limit": "limit"}),
    "write": ("write", {"filePath": "file_path", "path": "file_path", "content": "content"}),
    "edit": ("edit", {"filePath": "file_path", "path": "file_path", "oldString": "old_string",
                      "newString": "new_string", "replaceAll": "replace_all"}),
    "glob": ("search", {"pattern": "pattern", "path": "path"}),
    "grep": ("search", {"pattern": "pattern", "path": "path", "include": "glob"}),
    "list": ("search", {"path": "path"}),
    "webfetch": ("fetch", {"url": "url", "format": "format"}),
    "websearch": ("web_search", {"query": "query"}),
    "todowrite": ("todo", {"todos": "todos"}),
    "task": ("subagent", {"description": "description", "prompt": "prompt", "subagent_type": "subagent_type"}),
    "subagent": ("subagent", {"description": "description", "prompt": "prompt", "subagent_type": "subagent_type",
                              "agent": "subagent_type"}),
    "skill": ("skill", {"name": "skill", "id": "skill"}),
    "question": ("ask_user", {}),
}

# -- paths -----------------------------------------------------------------------------------------------------

# what its model providers need, reachable from a sandbox limited to a few sites (engines/sandbox.py)
API_DOMAINS = ["openrouter.ai", "api.anthropic.com", "api.openai.com", "models.dev", "opencode.ai"]

def home() -> Path:
    from maxxing import config
    return config.state_dir("engines", "opencode")


def platform_package() -> str:
    """The npm package holding the OpenCode binary for this machine (one of @opencode/cli's optional deps)."""
    system, arch = helper.machine()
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
    id silently starts an empty session under that id: the helper must ask first. Unsure (no table) = alive."""
    db = home() / "home" / "data" / "opencode" / "opencode.db"
    if not db.is_file():
        return db.parent.is_dir()                        # its data wiped: gone; only the file renamed: unsure
    try:
        with sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=5) as c:
            return c.execute("SELECT 1 FROM session_v2 WHERE id = ?", (ses,)).fetchone() is not None
    except sqlite3.Error:
        return True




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


# -- permissions -----------------------------------------------------------------------------------------------

# the tool kinds of the rules -> OpenCode v2 permission actions
KIND_ACTIONS = {"read": ("read",), "write": ("edit",), "edit": ("edit",), "search": ("glob", "grep"),
                "shell": ("shell",), "subagent": ("subagent",), "skill": ("skill",), "ask_user": ("question",),
                "fetch": ("webfetch",), "web_search": ("websearch",)}
ACTIONS = ("read", "edit", "glob", "grep", "shell", "subagent", "skill", "question", "webfetch", "websearch",
           "generate_image", "external_directory", "execute")


def _path_rule(kind: str, pattern: str) -> bool:
    return kind in ("read", "write", "edit") and pattern.startswith("/")


def deny_rules(rules: list[str], cwd: str) -> list[dict]:
    """The path rules (`read(/abs/path)`, `edit(/ws/**/.maxxing.json)`: the server's secrets, a topic's own settings) ->
    OpenCode's permissions (`--auto` never approves an explicit deny). They cover the file tools, not a shell command."""
    out: list[dict] = []
    root = project_root(cwd)
    for kind, pattern, _name in sandbox.parsed(rules):
        if not _path_rule(kind, pattern):
            continue
        path = pattern[1:] if pattern.startswith("//") else pattern
        action = "read" if kind == "read" else "edit"
        out += [{"action": action, "resource": x, "effect": "deny"} for x in resources(path, root)]
    return out


def tool_rules(spec) -> list[dict]:
    """The tools the turn is not given (`spec.tools_off`, the policy's deny rules, and for an ephemeral turn every
    kind but `spec.only_kinds`) -> OpenCode deny rules. Tool allowances need nothing: OpenCode runs with --auto."""
    out: list[dict] = []
    if spec.only_kinds is not None:
        keep = {a for k in spec.only_kinds for a in KIND_ACTIONS.get(k, ())}
        out += [{"action": a, "resource": "*", "effect": "deny"} for a in ACTIONS if a not in keep]
    for kind, pattern, _name in sandbox.parsed([*spec.tools_off, *spec.policy.deny]):
        if _path_rule(kind, pattern):
            continue                                         # deny_rules
        if kind == "mcp":
            srv, _, tool = pattern.partition("/")
            if srv:
                out.append({"action": f"{srv}_{tool}" if tool else f"{srv}_*", "resource": "*", "effect": "deny"})
            continue
        res = pattern[:-2] + " *" if pattern.endswith(":*") else pattern
        out += [{"action": a, "resource": res or "*", "effect": "deny"} for a in KIND_ACTIONS.get(kind, ())]
    return out


def config_for(run: "helper.Run") -> dict:
    """OpenCode's config for this run (OPENCODE_CONFIG_CONTENT)."""
    spec, cwd = run.spec, run.cwd
    eph = spec.ephemeral
    instructions = [] if eph else helper.imported_files(cwd, spec.policy)
    servers = helper.servers_of(run)
    extra = "\n\n".join(x for x in (spec.instructions, spec.system, "" if eph else skills.catalogue(cwd),
                                     "" if eph else mcp_bridge.note(run.stale, LABEL)) if x)
    if extra:
        d = home() / "prompts"
        d.mkdir(parents=True, exist_ok=True, mode=0o700)
        f = d / f"{helper.safe_name(run.tid)}.md"
        f.write_text(extra)
        instructions.append(str(f))
    # its own scheduler off: an automation lives in OpenCode's database, out of Harness's crons, budgets and guards,
    # and only fires while some OpenCode runs (Harness schedules with `maxxing cron` / `maxxing agents cron`)
    cfg: dict = {"instructions": instructions, "share": "disabled", "automations": False}
    extra_dirs = [{"action": "external_directory", "resource": f"{d.rstrip('/')}/**", "effect": "allow"}
                  for d in spec.add_dirs if isinstance(d, str) and d.startswith("/")]
    # the last rule that applies wins: the tools, then the folders added (spec.add_dirs), the denied paths last
    # its image and video tools off (billed by the provider apart from the turn's cost; Claude Code has none either)
    deny = ([{"action": a, "resource": "*", "effect": "deny"} for a in ("generate_image", "generate_video")]
            + tool_rules(spec) + extra_dirs + deny_rules([*spec.tools_off, *spec.policy.deny], cwd))
    if deny:
        cfg["permissions"] = deny
    if servers:
        cfg["mcp"] = {"servers": servers}
    return cfg


def model_of(spec) -> str:
    """`provider/model` asked by Harness, else the engine's default model (Settings -> Engine). A Claude alias
    (haiku, sonnet, claude-…) is never an OpenCode model."""
    m = (spec.model or "").strip()
    if m and "/" in m:
        return m
    try:
        from maxxing import config
        return model_setting(config.load_config())
    except Exception:  # noqa: BLE001 - the helper must run even if the config cannot be read
        return DEFAULT_MODEL


# -- output ----------------------------------------------------------------------------------------------------

def tool_events(part: dict, servers: set[str]) -> list[dict]:
    """An OpenCode tool part (completed or failed) -> Harness's tool_use and tool_result events."""
    name = str(part.get("tool") or "tool")
    state = part.get("state") or {}
    raw = state.get("input") or {}
    srv = ""
    if name in TOOLS:
        kind, fields = TOOLS[name]
        inp = {fields.get(k, k): v for k, v in raw.items()}
        if kind == "todo":
            inp["todos"] = [{"content": t.get("content", ""), "status": t.get("status", "pending")}
                            for t in inp.get("todos") or [] if isinstance(t, dict)]
    else:
        srv = next((s for s in sorted(servers, key=len, reverse=True) if name.startswith(s + "_")), "")
        kind, inp = ("mcp" if srv else "other"), dict(raw)
    uid = str(part.get("callID") or part.get("id") or f"call_{time.time_ns()}")
    paths = [inp["file_path"]] if kind in contract.WRITE_KINDS and isinstance(inp.get("file_path"), str) else []
    out = state.get("output")
    if out is None:
        out = state.get("error") or ""
    if not isinstance(out, str):
        out = json.dumps(out)
    use = contract.tool_use(uid, name, kind, inp, server=srv, paths=paths,
                            summary_text=contract.short(f"{name[len(srv) + 1:]} ({srv})") if srv else "")
    return [use, contract.ev("tool_result", tool_use_id=uid, text=contract.clip_text(out),
                             is_error=state.get("status") == "error")]


class Turn(helper.Turn):
    """One user message run by `opencode run`; its events translated as they come."""

    STOP_SIGNAL = signal.SIGTERM                         # OpenCode saves the session and ends on SIGTERM

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.servers = set(helper.servers_of(self.run))
        self.step: list[dict] = []                       # the content of the model step running: after its `usage`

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
            self.step.append(contract.ev("assistant", text=part["text"]))
            self.text = part["text"]
        elif t == "reasoning" and (part.get("text") or "").strip():
            self.step.append(contract.ev("thinking", text=part["text"]))
        elif t == "tool_use":
            self.step += tool_events(part, self.servers)
        elif t == "step_finish":
            tok = part.get("tokens") or {}
            cache = tok.get("cache") or {}
            # OpenCode 2.x reports the reasoning apart from `output` (and prices both): added
            u = contract.usage(tok.get("input"), int(tok.get("output") or 0) + int(tok.get("reasoning") or 0),
                               cache.get("read"), cache.get("write"))
            for k, v in u.items():
                self.usage[k] += v
            self.flush(contract.ev("usage", model=self.model, **u))
            self.spend(self.cost + float(part.get("cost") or 0))
        elif t == "error":
            e = ev.get("error") or {}
            msg = str(e.get("message") or (e.get("data") or {}).get("message") or e.get("name") or "OpenCode error")
            kind = str(e.get("type") or e.get("name") or "")
            self.errors.append(f"{kind}: {msg}" if kind else msg)
            self.step.append(contract.ev("assistant", text=f"API Error ({kind or 'opencode'}): {msg[:1500]}",
                                         error=(kind or "opencode")[:60]))
            self.flush()

    def flush(self, usage: dict | None = None) -> None:
        """The step's events, its `usage` first (what follows it up to the next `usage` belongs to that call)."""
        if usage is not None or self.step:
            self.start()
        if usage is not None:
            helper.emit(usage)
        for e in self.step:
            helper.emit(e)
        self.step = []


def setup(run: "helper.Run") -> dict[str, str]:
    """Per helper process: OpenCode's environment, its config (instructions, permissions, MCP servers)."""
    env = env_for(dict(os.environ))
    env["OPENCODE_CONFIG_CONTENT"] = json.dumps(config_for(run))
    env["PWD"] = run.cwd                                 # OpenCode takes its project from $PWD, not the real cwd
    return env


def cleanup(run: "helper.Run") -> None:
    if run.spec.ephemeral:                               # a short call leaves nothing behind
        (home() / "prompts" / f"{helper.safe_name(run.tid)}.md").unlink(missing_ok=True)


class Driver(helper.HelperEngine):
    id, label = ID, LABEL

    def enforces(self) -> dict[str, str]:
        """Its permissions refuse the denied tools and files itself (`native`); the rest is Harness's walls."""
        return {**super().enforces(), "deny": "native"}

    def unenforceable(self, tools_off: list[str], deny: list[str]) -> list[str]:
        """Its permissions match a tool and a resource as text: a tool as a whole, a shell command, a path, a tool
        of an MCP server. One site among others (`fetch(domain:...)`) has no form it is known to match."""
        return [name + f"({arg})" for kind, arg, name in sandbox.parsed([*tools_off, *deny])
                if kind in ("fetch", "web_search") and arg]


# -- program -------------------------------------------------------------------------------------------------

def install(version: str = PIN) -> tuple[bool, str]:
    """Install the pinned OpenCode binary (npm, this platform's package only, no install scripts)."""
    return helper.npm_install(sys.modules[__name__], f"{platform_package()}@{version}", version)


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
    return helper.version_of(binary())


def main(argv: list[str]) -> int:
    return helper.main(argv, sys.modules[__name__])


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
