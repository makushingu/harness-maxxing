"""Codex (OpenAI) engine: a helper that speaks Harness's protocol (engines/helper.py) and drives `codex exec`.

    python -m maxxing.engines.codex           (the start command and the messages come on stdin)

Each user message on stdin runs one `codex exec --json` (`codex exec resume <thread>` from the second one), its JSONL
events translated into Harness events (`init`, `usage`, `assistant`, `thinking`, `tool_use` / `tool_result` with
Codex's own tool names, one `result` with THIS turn's cost, estimated at list prices: cost_kind `estimated`). Harness's
thread id is kept next to Codex's own thread id (<state>/engines/codex/threads.json), so a resumed session goes on in
the same Codex thread. The shared half (start command, message loop, process, interrupt) is engines/helper.py.

What it gives Codex, in a profile written for the process (`-p mx-<thread>`: `$CODEX_HOME/mx-<thread>.config.toml`,
never on the command line):
- memory: the folder's CLAUDE.md, the files it imports (`@memory.md`), the turn's instructions (`spec.system`: the
  levels above, Harness's notes) and the skills catalogue as `developer_instructions` - Codex reads AGENTS.md only;
- MCP servers (engines/mcp_bridge.py) as `mcp_servers.<name>`, their secrets in Codex's environment only;
- a model: its own (a bare id: the ChatGPT plan it is signed in to, or OPENAI_API_KEY) or `openrouter/...` (the
  OpenRouter key selected in Settings -> Providers, through its Responses API);
- full access (`--dangerously-bypass-approvals-and-sandbox`) inside Harness's sandbox when the turn has walls.
Its own data lives under <state>/engines/codex (CODEX_HOME), never ~/.codex. Tokens, the model that answered and its
context window are read from Codex's own record of the thread (its rollout file), the cost estimated at list prices.
Codex has no permission rules of its own and none is written for it: Harness's walls apply what the turn's Policy refuses in
Sandbox mode only (`Driver.enforces`, CAPS `rules: "sandbox"`); its other switches (apps, plugins, memories...) are left as they are.

Stdlib only.
"""
from __future__ import annotations

import json
import math
import os
import re
import shutil
import signal
import stat
import subprocess
import sys
import threading
import time
from pathlib import Path
from maxxing.engines import contract, helper, mcp_bridge, skills

ID, LABEL = "codex", "Codex"
SUBSCRIPTION = {"id": "chatgpt", "label": "ChatGPT subscription", "quota": "chatgpt", "url": "https://chatgpt.com"}
PROVIDERS = ("openrouter", "openai")                  # key providers it accepts (providers.KEY_PROVIDERS)
CREDENTIAL_ENV = ("CODEX_API_KEY",)                   # its own sign-in variable: no other engine gets it
# What Harness supports with this engine today (the keys: engines/__init__.py; docs/dev/ENGINES.md section 3)
CAPS: dict = {
    "vendor": "OpenAI", "status": "beta", "rules": "sandbox", "auth": ["subscription", "api_key"], "resume": True, "steer": True,
    "inject": False, "aside": False, "plan_mode": False, "approvals": False, "modes": ["bypass", "sandbox"],
    "sandbox": "harness", "memory": "injected", "skills": True, "mcp": True, "cost": "estimated", "quotas":
    False, "effort": ["low", "medium", "high", "xhigh"], "models": "default", "images": False, "thinking": True,
    "agents": True, "oneshot": True, "via": ["openrouter"],
    "subagents": False, "ask_user": False, "voice": True,
}
FORWARDED_ENV = ("MAXXING_CODEX_BIN", "FAKE_CODEX_DIR")   # what the runner unit receives (the binary, the test double)
PIN = "0.172.0"                      # the Codex version Harness was tested with (bump: docs/dev/ENGINES.md)
ADAPTER_VERSION = "3"
COST_KIND = "estimated"              # Codex says tokens, not dollars: priced at list prices (none when unpriced)
DEFAULT_MODEL = ""                   # "" = Codex's own default for the account (its catalogue's first model)
WINDOW = 272_000                     # when neither Codex nor its catalogue says

# what it needs to reach from a sandbox limited to a few sites (engines/sandbox.py): its API, the ChatGPT sign-in
API_DOMAINS = ["api.openai.com", "chatgpt.com", "auth.openai.com", "ab.chatgpt.com", "openrouter.ai"]

# Harness's own CODEX_HOME settings: sign-in in auth.json (never the system keyring: a server has none, and the
# sandbox sees only this folder), no self-update (the version is pinned: `maxxing engines install` moves it)
BASE_CONFIG = 'cli_auth_credentials_store = "file"\ncheck_for_update_on_startup = false\n'
BASE_ARGS = ["-c", 'cli_auth_credentials_store="file"', "-c", "check_for_update_on_startup=false"]


def home() -> Path:
    from maxxing import config
    return config.state_dir("engines", "codex")


def codex_home() -> Path:
    return home() / "codex-home"


def limits_file() -> Path:
    return home() / "limits.json"


def record_rate_limits(rl: object, at: float | None = None) -> None:
    """The plan's windows printed by Codex in a `token_count` record (`rate_limits.primary` / `.secondary`:
    used_percent 0-100, window_minutes, resets_at Unix seconds) -> limits.json. Nothing written without one.
    `at`: when the record was written (an earlier turn's, read again from a resumed rollout): kept as its time, and
    never over a reading seen later."""
    if not isinstance(rl, dict):
        return
    wins = []
    for key in ("primary", "secondary"):
        w = rl.get(key)
        if not isinstance(w, dict):
            continue
        pct, mins, reset = w.get("used_percent"), w.get("window_minutes"), w.get("resets_at")
        if not isinstance(pct, (int, float)) or isinstance(pct, bool) or not 0 <= pct <= 1000:
            continue
        wins.append({"pct": float(pct), "minutes": int(mins) if isinstance(mins, (int, float)) and 0 < mins < 1e7 else None,
                     "resets_at": float(reset) if isinstance(reset, (int, float)) and 0 < reset < 1e11 else None})
    if not wins:
        return
    path = limits_file()
    if at is not None:
        at = min(at, time.time())                          # a record dated in the future would hide every later one
        try:
            if float(json.loads(path.read_text()).get("at") or 0) >= at:
                return
        except (OSError, ValueError, TypeError, AttributeError):
            pass
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps({"at": time.time() if at is None else at, "windows": wins, "plan": str(rl.get("plan_type") or "")[:40]}))
        os.replace(tmp, path)
    except OSError:
        pass


def _finite(v: object) -> float | None:
    """A JSON number as a finite float, else None (a bool, NaN, inf, an integer past the float range)."""
    if not isinstance(v, (int, float)) or isinstance(v, bool):
        return None
    try:
        f = float(v)
    except OverflowError:
        return None
    return f if math.isfinite(f) else None


def limits(now: float | None = None) -> dict | None:
    """The last windows seen in a turn: {windows: [{minutes, pct, resets_at}], plan, seen_at}; a window whose reset
    time has passed is back to 0. None = never seen."""
    try:
        d = json.loads(limits_file().read_text())
    except (OSError, ValueError):
        return None
    if not isinstance(d, dict) or not isinstance(d.get("windows"), list):
        return None
    now = time.time() if now is None else now
    out = []
    for w in d["windows"]:
        if not isinstance(w, dict):
            continue
        pct, reset = _finite(w.get("pct")), _finite(w.get("resets_at"))
        if pct is None:                                  # a damaged file: NaN, inf or a number too big for a float
            continue
        gone = reset is not None and reset <= now
        mins = w.get("minutes")
        mins = mins if isinstance(mins, int) and not isinstance(mins, bool) and mins > 0 else None   # a damaged file
        out.append({"minutes": mins, "pct": 0.0 if gone else min(max(round(pct, 1), 0.0), 100.0),
                    "resets_at": None if gone else reset})
    plan = d.get("plan") if isinstance(d.get("plan"), str) else ""
    return {"windows": out, "plan": plan, "seen_at": _finite(d.get("at"))} if out else None


RUST = {("linux", "x64"): "x86_64-unknown-linux-musl", ("linux", "arm64"): "aarch64-unknown-linux-musl",
        ("darwin", "x64"): "x86_64-apple-darwin", ("darwin", "arm64"): "aarch64-apple-darwin",
        ("win32", "x64"): "x86_64-pc-windows-msvc", ("win32", "arm64"): "aarch64-pc-windows-msvc"}


def binary() -> str | None:
    """The pinned Codex (installed by Harness), MAXXING_CODEX_BIN (tests), else None."""
    explicit = os.environ.get("MAXXING_CODEX_BIN")
    if explicit:
        return explicit
    system, arch = helper.machine()
    rust = RUST.get((system, arch), "x86_64-unknown-linux-musl")
    b = home() / "npm" / "node_modules" / "@openai" / f"codex-{system}-{arch}" / "vendor" / rust / "bin" / "codex"
    return str(b) if b.is_file() else None


def env_for(base: dict[str, str]) -> dict[str, str]:
    """Codex's own folders under Harness' state (auth, sessions, logs), never the user's ~/.codex."""
    env = dict(base)
    h = codex_home()
    h.mkdir(parents=True, exist_ok=True, mode=0o700)       # CODEX_HOME must exist before Codex starts
    cfg = h / "config.toml"
    try:
        text = cfg.read_text()
    except OSError:
        text = ""
    if "cli_auth_credentials_store" not in text:          # ours, or one written before this setting
        cfg.write_text(BASE_CONFIG if not text.strip() else 'cli_auth_credentials_store = "file"\n' + text)
    env["CODEX_HOME"] = str(h)
    if env.get("OPENAI_API_KEY") and not (h / "auth.json").is_file():
        env["CODEX_API_KEY"] = env["OPENAI_API_KEY"]        # the OpenAI key selected in Settings -> Providers
    return env


# -- the profile of a process ----------------------------------------------------------------------------------

def instructions(run: "helper.Run") -> str:
    """What Claude Code would load and Codex does not: the folder's CLAUDE.md, its imports, the turn's instructions
    (an ephemeral turn: only those, no memory, no skills)."""
    spec, cwd = run.spec, run.cwd
    parts: list[str] = []
    if not spec.ephemeral:
        own = helper.own_text(str(Path(cwd) / "CLAUDE.md"), cwd, spec.policy)   # (not a file the turn may not read)
        if own is not None:
            parts.append(own)
        for f in helper.imported_files(cwd, spec.policy):
            text = helper.read_import(f)                        # never through a link put there since the check
            if text is not None:
                parts.append(f"<!-- {f} -->\n" + text)
    parts += [x for x in (spec.instructions, spec.system) if x]
    if not spec.ephemeral:
        parts.append(skills.catalogue(cwd))                    # Harness's skills, read when a task matches
        helper.servers_of(run)
        parts.append(mcp_bridge.note(run.stale, LABEL))
    return "\n\n".join(p.strip() for p in parts if p and p.strip())


def _toml(v) -> str:
    """A TOML value: a JSON string / list of strings is valid TOML once DEL is escaped too (and a lone surrogate,
    which no UTF-8 file can hold, replaced)."""
    return _SURROGATE.sub("\ufffd", json.dumps(v, ensure_ascii=False)).replace("\x7f", "\\u007f")


_SURROGATE = re.compile("[\ud800-\udfff]")


def _key(*parts: str) -> str:
    return ".".join(p if re.fullmatch(r"[A-Za-z0-9_-]+", p) else _toml(p) for p in parts)


_VAR = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


def profile(run: "helper.Run", model: str) -> tuple[str, dict[str, str]]:
    """The TOML of this process's profile, and the secrets it names (put in Codex's environment, never in a file)."""
    spec = run.spec
    lines = []
    text = instructions(run)
    if text:
        lines.append(f"developer_instructions = {_toml(text)}")
    if spec.effort in ("low", "medium", "high", "xhigh"):
        lines.append(f"model_reasoning_effort = {_toml(spec.effort)}")
    if model.startswith("openrouter/"):                     # through OpenRouter's Responses API, its key selected
        lines += ['model_provider = "openrouter"', 'model_providers.openrouter.name = "OpenRouter"',
                  'model_providers.openrouter.base_url = "https://openrouter.ai/api/v1"',
                  'model_providers.openrouter.env_key = "OPENROUTER_API_KEY"',
                  'model_providers.openrouter.wire_api = "responses"']
    secrets: dict[str, str] = {}
    taken: set[str] = set()
    for n, (name, s) in enumerate(helper.servers_of(run).items()):
        k = re.sub(r"[^A-Za-z0-9_-]", "_", name)
        while k in taken:                                   # `a.b` and `a_b`: two keys, not a profile that won't load
            k += "_"
        taken.add(k)
        if s.get("type") == "remote":
            lines.append(f"{_key('mcp_servers', k, 'url')} = {_toml(s['url'])}")
            names = {}
            headers = s.get("headers")
            for i, (h, v) in enumerate((headers if isinstance(headers, dict) else {}).items()):  # a list: ignored
                var = f"MX_MCP_{n}_H{i}"
                secrets[var], names[h] = str(v), var
            if names:
                lines.append(f"{_key('mcp_servers', k, 'env_http_headers')} = "
                             "{" + ", ".join(f"{_toml(h)} = {_toml(v)}" for h, v in names.items()) + "}")
            continue
        cmd = s.get("command") or []
        env = {v: str(x) for v, x in (s.get("environment") or {}).items() if _VAR.fullmatch(v)}
        if env:                                             # each server's own names (two may both want API_KEY):
            own = {v: f"MX_MCP_{n}_{v}" for v in env}       # passed under a prefix, renamed by a shell at its start
            secrets.update({own[v]: x for v, x in env.items()})
            sets = " ".join(f'{v}="${own[v]}"' for v in sorted(env))
            cmd = ["/bin/sh", "-c", f'{sets} exec "$0" "$@"', *cmd]
            lines.append(f"{_key('mcp_servers', k, 'env_vars')} = {_toml(sorted(own.values()))}")
        lines += [f"{_key('mcp_servers', k, 'command')} = {_toml(cmd[0])}",
                  f"{_key('mcp_servers', k, 'args')} = {_toml(cmd[1:])}"]
    return "\n".join(lines) + "\n", secrets


def profile_name(tid: str) -> str:
    return "mx-" + helper.safe_name(tid)


def setup(run: "helper.Run") -> dict[str, str]:
    """Per helper process: Codex's environment and the profile of this thread (removed when the process ends)."""
    env = env_for(dict(os.environ))
    text, secrets = profile(run, model_of(run.spec))
    h = codex_home()
    now = time.time()
    for old in h.glob("mx-*.config.toml"):                 # left by a process that was killed
        try:
            if now - old.stat().st_mtime > 2 * 86400:
                old.unlink()
        except OSError:
            pass
    f = h / f"{profile_name(run.tid)}.config.toml"
    if f.is_dir() and not f.is_symlink():                  # a folder left there by a walled turn: its links are removed, never followed
        shutil.rmtree(f)
    else:
        f.unlink(missing_ok=True)   # a link left there by a walled turn (CODEX_HOME is writable in it) is not followed
    fd = os.open(f, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "w") as fh:
        fh.write(text)
    return {**env, **secrets}


def cleanup(run: "helper.Run") -> None:
    (codex_home() / f"{profile_name(run.tid)}.config.toml").unlink(missing_ok=True)


def model_of(spec) -> str:
    m = (spec.model or "").strip()
    if m:
        return m
    try:
        from maxxing import config, engines
        return engines.settings_of(config.load_config(), ID)["model"]
    except Exception:  # noqa: BLE001 - the helper must run even if the config cannot be read
        return DEFAULT_MODEL


# -- Codex's record of a thread (its rollout file) ------------------------------------------------------------------

def _zero() -> dict:
    return {"input_tokens": 0, "cached_input_tokens": 0, "output_tokens": 0}


def _tokens(u) -> dict:
    u = u if isinstance(u, dict) else {}
    out = {}
    for k in _zero():
        try:
            out[k] = int(u.get(k) or 0)
        except (TypeError, ValueError, OverflowError):    # a damaged figure in the rollout: counted as 0
            out[k] = 0
    return out


def token_usage(u: dict) -> dict:
    """Codex's TokenUsage -> contract.usage. Codex's `input_tokens` holds the cached ones (not added again) and
    its `output_tokens` the reasoning ones (`reasoning_output_tokens` is a part of it)."""
    cached = min(u["cached_input_tokens"], u["input_tokens"])
    return contract.usage(u["input_tokens"] - cached, u["output_tokens"], cached, 0)


TAIL_FROM = 1 << 20                                         # a rollout bigger than this is first read from its end
TAIL_BLOCK = 256 << 10
READ_MAX = 16 << 20                                         # bytes read by one poll


def _regular(p: Path) -> bool:
    try:
        return stat.S_ISREG(p.lstat().st_mode)
    except OSError:
        return False


def _when(ev: dict) -> float | None:
    """The time of a rollout record (`timestamp`: ISO 8601 or epoch seconds), None when it has none."""
    ts = ev.get("timestamp")
    try:
        if isinstance(ts, (int, float)) and not isinstance(ts, bool):
            return float(ts) if math.isfinite(ts) else None   # Infinity / NaN: no time
        if isinstance(ts, str) and ts:
            import datetime
            return datetime.datetime.fromisoformat(ts.replace("Z", "+00:00")).timestamp()
    except (ValueError, OverflowError):
        pass
    return None


class Rollout:
    """Tail of `$CODEX_HOME/sessions/YYYY/MM/DD/rollout-*-<thread>.jsonl`: the model of the turn (`turn_context`),
    the thread's token totals, the last model call's tokens (its context) and the context window (`token_count`)."""

    def __init__(self, thread: str) -> None:
        self.thread, self.path, self.pos = thread, None, 0
        self.model, self.window = "", 0
        self.total: dict | None = None
        self.last: dict | None = None
        self.calls = 0                                     # `token_count` records seen: one per model call
        self.lock = threading.Lock()

    def poll(self) -> None:
        with self.lock:
            if self.path is None:
                hits = [p for p in sorted(codex_home().glob(f"sessions/*/*/*/rollout-*-{self.thread}.jsonl"))
                        if _regular(p)]                    # sessions/ is writable by a walled turn: no FIFO, no link
                if not hits:
                    return
                self.path = hits[-1]
            try:
                fd = os.open(self.path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
                with open(fd, "rb") as f:
                    if not stat.S_ISREG(os.fstat(fd).st_mode):  # swapped since: never a device or a pipe
                        return
                    if self.pos == 0:                      # each turn is a new process: not the whole thread again
                        self.pos = self._start(f)
                    f.seek(self.pos)
                    data = f.read(READ_MAX)                # the rest at the next poll
            except OSError:
                return
            if len(data) == READ_MAX and b"\n" not in data:  # one line bigger than a read: skipped, not stuck on
                self.pos += len(data)
                return
            end = data.rfind(b"\n") + 1                    # only whole lines
            self.pos += end
            for line in data[:end].splitlines():
                if b'"token_count"' not in line and b'"turn_context"' not in line:
                    continue
                try:
                    self._read(line)
                except Exception:  # noqa: BLE001 - a damaged record (too deeply nested...): skipped, never the turn
                    continue

    def _start(self, f) -> int:
        """Where a first read starts. Codex's totals are cumulative: a big record is read from its last whole
        `token_count` and `turn_context` lines (the same figures as a full read; `calls` counts from there)."""
        size = f.seek(0, os.SEEK_END)
        if size <= TAIL_FROM:
            return 0
        pos, pending, tail, seen = size, b"", True, {}
        while pos > 0:
            step = min(TAIL_BLOCK, pos)
            pos -= step
            f.seek(pos)
            pending = f.read(step) + pending
            if tail:                                       # the last bytes, after the last newline: not a line yet
                nl = pending.rfind(b"\n")
                if nl < 0:
                    pending = b""
                    continue
                pending, tail = pending[:nl + 1], False
            head, sep, body = pending.partition(b"\n") if pos > 0 else (b"", b"", pending)
            end = pos + len(head) + len(sep) + len(body)
            for line in reversed(body.splitlines(keepends=True)):
                end -= len(line)
                if b'"token_count"' in line or b'"turn_context"' in line:
                    for kind in self._kind(line) - seen.keys():
                        seen[kind] = end                   # the last line of each kind
            if len(seen) == 2:
                return min(seen.values())
            pending = head + sep                           # a line that starts before `pos`
            if len(pending) > READ_MAX:                    # bigger than a read: never a record poll() parses,
                pending = b""                              # not gathered in memory again at each block
        return 0

    @staticmethod
    def _kind(line: bytes) -> set[str]:
        try:
            ev = json.loads(line)
            p = ev.get("payload") or {}
            if ev.get("type") == "turn_context" and p.get("model"):
                return {"turn_context"}
            info = p.get("info")
            if p.get("type") == "token_count" and isinstance(info, dict) and isinstance(
                    info.get("total_token_usage") or info.get("thread_token_usage"), dict):
                return {"token_count"}
        except Exception:  # noqa: BLE001 - a damaged record: not a starting point
            pass
        return set()

    def _read(self, line: bytes) -> None:
        ev = json.loads(line)
        if not isinstance(ev, dict) or not isinstance(p := ev.get("payload") or {}, dict):
            return                                         # a damaged or unknown record: skipped
        if p.get("type") == "token_count" and p.get("rate_limits"):
            record_rate_limits(p["rate_limits"], _when(ev))   # the plan's windows (Settings -> Usage, dashboard)
        if ev.get("type") == "turn_context" and p.get("model"):
            self.model = str(p["model"])
        elif p.get("type") == "token_count" and isinstance(p.get("info"), dict):
            info = p["info"]
            tot = info.get("total_token_usage") or info.get("thread_token_usage")
            if isinstance(tot, dict):
                self.total = _tokens(tot)
            if isinstance(info.get("last_token_usage"), dict):
                self.last = _tokens(info["last_token_usage"])
                self.calls += 1
            if info.get("model_context_window"):
                try:
                    self.window = int(info["model_context_window"])
                except (TypeError, ValueError, OverflowError):
                    pass


_rollouts: dict[str, Rollout] = {}


def rollout(thread: str) -> Rollout:
    if thread not in _rollouts:
        _rollouts[thread] = Rollout(thread)
    r = _rollouts[thread]
    r.poll()
    return r


# -- events ----------------------------------------------------------------------------------------------------

def _error_text(e) -> str:
    if isinstance(e, dict):
        return str(e.get("message") or e.get("error") or json.dumps(e))
    return str(e or "")


def _todos(item: dict) -> list[dict]:
    return [{"content": str(x.get("text") or ""), "status": "completed" if x.get("completed") else "pending"}
            for x in item.get("items") or [] if isinstance(x, dict)]


def tool_use(item: dict) -> dict | None:
    """A Codex item -> Harness's tool_use event (None: not a tool). The tool keeps Codex's own name."""
    t, uid = item.get("type"), str(item.get("id") or f"item_{time.time_ns()}")
    if t == "command_execution":
        return contract.tool_use(uid, "shell", "shell", {"command": str(item.get("command") or "")})
    if t == "mcp_tool_call":
        srv, tool = str(item.get("server") or ""), str(item.get("tool") or "")
        return contract.tool_use(uid, f"mcp__{srv}__{tool}", "mcp",
                                 item.get("arguments") if isinstance(item.get("arguments"), dict) else {}, server=srv)
    if t == "web_search":
        return contract.tool_use(uid, "web_search", "web_search", {"query": str(item.get("query") or "")})
    if t == "todo_list":
        return contract.tool_use(uid, "update_plan", "todo", {"todos": _todos(item)})
    if t == "file_change":                      # Codex's patch tool: it says which files, not what changed
        changes = [c for c in item.get("changes") or [] if isinstance(c, dict)]
        paths = [str(c.get("path") or "") for c in changes if c.get("path")]
        inp = {"changes": [{"path": str(c.get("path") or ""), "kind": str(c.get("kind") or "update")} for c in changes]}
        if paths:
            inp["file_path"] = paths[0]
        more = f" (+{len(paths) - 1} files)" if len(paths) > 1 else ""
        return contract.tool_use(uid, "apply_patch", "edit", inp, paths=paths,
                                 summary_text=contract.short(f"apply_patch {paths[0] if paths else ''}{more}").strip())
    return None


def tool_events(item: dict) -> list[dict]:
    """A completed Codex item -> its tool_result event, with the tool_use before it when `opened` did not say it."""
    use = tool_use(item)
    if use is None:
        return []
    t = item.get("type")
    failed = item.get("status") in ("failed", "declined")
    if t == "command_execution":
        text = str(item.get("aggregated_output") or "")
        bad = failed or item.get("exit_code") not in (0, None)
    elif t == "mcp_tool_call":
        res = item.get("result") or {}
        c = res.get("content") if isinstance(res, dict) else res
        text = _error_text(item["error"]) if item.get("error") else (c if isinstance(c, str) else json.dumps(c))
        bad = bool(item.get("error")) or failed
    elif t == "web_search":
        text, bad = f"Searched: {item.get('query') or ''}", failed
    elif t == "file_change":
        verbs = {"add": "Created", "delete": "Deleted"}
        text = "\n".join(f"{verbs.get(c.get('kind'), 'Updated')} {c.get('path') or 'file'}"
                         for c in item.get("changes") or [] if isinstance(c, dict)) or "Updated file"
        bad = failed
    else:
        text, bad = "Todos updated", False
    return [use, contract.ev("tool_result", tool_use_id=use["id"], text=contract.clip_text(text), is_error=bool(bad))]


LIVE = ("command_execution", "mcp_tool_call", "web_search")   # shown as running from item.started
AUTH_ERROR = re.compile(r"refresh[_ ]token|invalid_grant|already used|revoked|token (is )?expired|log ?in again|"
                        r"not logged in|401 Unauthorized", re.I)


class Turn(helper.Turn):
    """One user message run by `codex exec --json`; its events translated as they come."""

    STOP_SIGNAL = signal.SIGINT                            # Codex records the turn as aborted, the thread stays
    LOST = re.compile(r"no rollout found|thread not found|no conversation found", re.I)

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.real_model = self.model[len("openrouter/"):] if self.model.startswith("openrouter/") else self.model
        self.real_model = self.real_model or default_model()
        self.window = context_window(self.real_model)
        self.held: list[dict] = []                         # the last answer, said with the usage that comes after it
        self.opened: set[str] = set()                      # tools shown as running (item.started)
        self.todos = ""
        self.notice = ""                                   # Codex's last top-level `error` (a retry notice...)
        self.reported: dict | None = None                  # turn.completed usage (when there is no rollout)
        self.ctx: dict = contract.usage()                  # the last model call's tokens: the context
        self.ncalls = 0                                    # model calls known / whose `usage` event was said
        self.said_calls = 0
        self.start_calls = 0                               # the record's model calls when this turn started
        self.record: Rollout | None = None
        self.before = _zero()
        self.acct = threading.Lock()

    def argv(self, binary: str) -> list[str]:
        b = [binary, "exec", "-C", self.cwd, "--json", "--skip-git-repo-check",
             "--dangerously-bypass-approvals-and-sandbox", *BASE_ARGS, "-p", profile_name(self.run.tid)]
        name = self.model[len("openrouter/"):] if self.model.startswith("openrouter/") else self.model
        b += ["-m", name] if name else []
        if self.spec.ephemeral and not self.spec.stream:    # a short call (title, summary): no rollout kept
            b.append("--ephemeral")                         # (a conversation - several messages - resumes its own)
        if self.thread:
            return b + ["resume", self.thread, "-"]
        return b + ["-"]                                    # the message goes on stdin (it may start with "-")

    def run_cli(self, binary: str, env: dict[str, str]) -> None:
        if self.thread:
            try:
                self._watch(self.thread)
            except Exception:                               # its record unreadable: the figures lost, never the turn
                self.record = None
        stop = threading.Event()

        def tick() -> None:                                 # the budget is checked while Codex works
            while not stop.wait(1.0):
                self.account()
        threading.Thread(target=tick, daemon=True).start()
        try:
            super().run_cli(binary, env)
        finally:
            stop.set()

    def _watch(self, thread: str) -> None:
        self.record = rollout(thread)
        self.before = dict(self.record.total or _zero())
        self.said_calls = self.start_calls = self.record.calls

    def account(self) -> None:
        """This turn's tokens, cost, model and context so far, from Codex's record (else what it reported)."""
        with self.acct:
            r = self.record
            if r is not None:
                try:
                    r.poll()
                except Exception:  # noqa: BLE001 - the record unreadable: the figures so far, never the turn
                    pass
                self.real_model = r.model or self.real_model
                self.window = r.window or self.window
            # (a record that has not gone past this turn's start yet when Codex reports: its report counts)
            if r is not None and r.total is not None and not (self.reported is not None and r.calls == self.start_calls):
                tot, b = r.total, self.before
                turn = ({k: tot[k] - b[k] for k in tot} if all(tot[k] >= b[k] for k in tot) else dict(tot))
                if r.last:
                    self.ctx = token_usage(r.last)
                self.ncalls = r.calls
            elif self.reported is not None:
                turn = self.reported
                self.ctx = token_usage(turn)
                self.ncalls = max(self.ncalls, self.said_calls + 1)
            else:
                return
            self.usage = token_usage(turn)
            self.spend(cost_of(self.real_model, self.usage))

    def on(self, ev: dict) -> None:
        t = ev.get("type")
        if t == "thread.started":
            new = not self.thread
            self.thread = self.thread or ev.get("thread_id")
            if self.thread and self.record is None and not self.spec.ephemeral:
                self._watch(self.thread)                    # a resumed thread (said again): its totals so far
                if new:                                     # a new thread: nothing before this turn
                    self.before = _zero()
                    self.said_calls = 0
        elif t in ("item.started", "item.updated"):
            item = ev.get("item") or {}
            if item.get("type") in LIVE and item.get("id") and str(item["id"]) not in self.opened:
                self.opened.add(str(item["id"]))
                self._put([tool_use(item)])
            elif item.get("type") == "todo_list":
                self._todo(item)
        elif t == "item.completed":
            item = ev.get("item") or {}
            it = item.get("type")
            if it == "agent_message" and str(item.get("text") or "").strip():
                self.text = item["text"]
                self._put([contract.ev("assistant", text=item["text"])], hold=True)
            elif it == "reasoning" and str(item.get("text") or "").strip():
                self._put([contract.ev("thinking", text=item["text"])])
            elif it == "error":
                self.notice = str(item.get("message") or self.notice)   # a notice (ignored settings, fallbacks)
            elif it == "todo_list":
                self._todo(item)
            else:
                evs = tool_events(item)
                if evs and evs[0]["id"] in self.opened:
                    evs = evs[1:]                           # its tool_use was said when it started
                self._put(evs)
        elif t == "turn.completed":
            self.finished = True
            u = ev.get("usage") or {}
            self.reported = _tokens(u)
            self.account()
        elif t == "turn.failed":
            self.finished = True
            self._fail(_error_text(ev.get("error")) or self.notice or "Codex error")
        elif t == "error":                                  # "Reconnecting... 2/5": said if the turn fails
            self.notice = _error_text(ev.get("message") or ev.get("error")) or self.notice

    def _todo(self, item: dict) -> None:
        use = tool_use(item)
        key = json.dumps(use["input"])
        if key != self.todos:
            self.todos = key
            use["id"] = f"{use['id']}_{time.time_ns()}"
            self._put([use, contract.ev("tool_result", tool_use_id=use["id"], text="Todos updated", is_error=False)])

    def _fail(self, msg: str) -> None:
        self.errors.append(msg)
        self._put([contract.ev("assistant", text=f"API Error (codex): {msg[:1500]}", error="codex")])
        if AUTH_ERROR.search(msg) and not self.model.startswith("openrouter/"):
            mark_signed_out(msg)

    def done(self) -> None:
        self.account()
        rc = self.proc.returncode if self.proc is not None else 0
        if not self.errors and not self.interrupted:
            said = helper.stderr_error(self.stderr)
            if rc and not (not self.started and self.thread and self.LOST.search(said)):   # (lost: see main)
                # its own error line (`Error: ...`) first, else the last notice it printed (gave up retrying)
                msg = said if helper.ERROR_LINE.search(said) else (self.notice or said)
                if msg:
                    self._fail(msg)
            elif not rc and not self.finished and self.notice:
                self._fail(self.notice)
        self._put([])                                       # the answer held back, with the turn's last usage

    def _put(self, events: list[dict], hold: bool = False) -> None:
        """Say events. The answer is held until the next ones, so its `usage` (Codex records the model call after the
        item) comes first: a call's `usage` is said before its content."""
        if events:
            self.start()                                    # the init event comes first, always
        if self.held:
            held, self.held = self.held, []
            self._say(held)
        if hold:
            self.held = events
        else:
            self._say(events)

    def _say(self, events: list[dict]) -> None:
        if not events:
            return
        self.account()
        if self.ncalls > self.said_calls:                   # a model call Codex has recorded since the last one
            self.said_calls = self.ncalls
            helper.emit(contract.ev("usage", model=self.real_model or self.model, **self.ctx))
        for e in events:
            helper.emit(e)


# -- prices ----------------------------------------------------------------------------------------------------

PRICES_URL = os.environ.get("MAXXING_CODEX_PRICES_URL") or "https://openrouter.ai/api/v1/models"   # tests: file://
PRICES_MAX_AGE = 86400
PRICES_RETRY_S = 600                    # after a failed fetch (a turn asks for the prices at each event)
_prices_failed = {"at": 0.0}
_prices_mem: dict = {"at": 0.0, "models": None}


def prices() -> dict[str, dict]:
    """{model id: {prompt, completion, cache_read} dollars per token} from OpenRouter's public catalogue (list prices,
    OpenAI's models under `openai/`), kept a day in Codex's folder; {} when offline and never fetched."""
    if _prices_mem["models"] is not None and time.time() - _prices_mem["at"] < PRICES_RETRY_S:
        return _prices_mem["models"]              # (asked at each event of a turn: the file is not parsed each time)
    got = _prices()
    _prices_mem.update(at=time.time(), models=got)
    return got


def _prices() -> dict[str, dict]:
    f = home() / "prices.json"
    try:
        hit = json.loads(f.read_text())
        if not isinstance(hit, dict) or not isinstance(hit.get("models") or {}, dict):
            raise ValueError("damaged prices cache")
        if time.time() - float(hit.get("at") or 0) < PRICES_MAX_AGE:
            return hit.get("models") or {}
    except (OSError, ValueError, TypeError):       # missing, truncated, rewritten as a list...: fetched again
        hit = {}
    if time.time() - _prices_failed["at"] < PRICES_RETRY_S:    # the catalogue did not answer: never once per event
        return hit.get("models") or {}
    try:
        import urllib.request
        with urllib.request.urlopen(urllib.request.Request(PRICES_URL, headers={"User-Agent": "harness"}),
                                    timeout=10) as r:
            data = (json.loads(r.read()) or {}).get("data") or []
        if not isinstance(data, list):
            raise ValueError("catalogue data is not a list")
    except Exception:  # noqa: BLE001 - offline: the last list, else no estimate; asked again in PRICES_RETRY_S
        _prices_failed["at"] = time.time()
        return hit.get("models") or {}
    got: dict[str, dict] = {}
    for m in data:
        p = m.get("pricing") if isinstance(m, dict) else None
        if not isinstance(p, dict):       # missing, null or odd ("free"): no list price
            continue
        try:
            row = {"prompt": float(p.get("prompt") or 0), "completion": float(p.get("completion") or 0),
                   "cache_read": float(p.get("input_cache_read") or p.get("prompt") or 0)}
            if min(row.values()) < 0:      # "-1" = no fixed price (a router: openrouter/auto)
                continue
            got[str(m["id"])] = row
        except (KeyError, TypeError, ValueError):
            continue
    if not got:                            # an empty answer: the last list stays, asked again in PRICES_RETRY_S
        _prices_failed["at"] = time.time()
        return hit.get("models") or {}
    try:
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(json.dumps({"at": time.time(), "models": got}))
    except OSError:
        pass
    return got


def cost_of(model: str, usage: dict, table: dict | None = None) -> float:
    """Tokens (contract.usage: fresh input, cached input, output) at list prices - an estimate on a ChatGPT plan,
    which is paid by the month; 0 = unknown model."""
    if not model:
        return 0.0
    table = prices() if table is None else table
    name = model[len("openrouter/"):] if model.startswith("openrouter/") else model
    p = table.get(name) or table.get(f"openai/{name}")
    if not p:
        return 0.0
    return round(int(usage.get("input") or 0) * p["prompt"]
                 + int(usage.get("cache_read") or 0) * p["cache_read"]
                 + int(usage.get("output") or 0) * p["completion"], 6)


def subscription_signed_in() -> bool:
    """Codex signed in to a ChatGPT plan (its auth.json holds ChatGPT tokens, not only an API key)."""
    try:
        d = json.loads((home() / "codex-home" / "auth.json").read_text())
    except (OSError, ValueError):
        return False
    if not isinstance(d, dict):
        return False
    return d.get("auth_mode") == "chatgpt" or (d.get("auth_mode") is None and bool(d.get("tokens")))


# -- program ---------------------------------------------------------------------------------------------------

def install(version: str = PIN) -> tuple[bool, str]:
    """Install the pinned Codex binary (npm, this platform's package only, no install scripts)."""
    system, arch = helper.machine()
    plat = f"{system}-{arch}"
    return helper.npm_install(sys.modules[__name__], f"@openai/codex-{plat}@npm:@openai/codex@{version}-{plat}",
                               version)


def version() -> str | None:
    return helper.version_of(binary())


_models: dict = {"at": 0.0, "list": [], "failed": None, "failed_at": 0.0}
MODELS_RETRY_S = 300                    # after `codex debug models` gave nothing (it takes up to 60 s)


def catalogue(max_age_s: float = 86400) -> list[dict]:
    """Codex's built-in model catalogue (`codex debug models`, works offline): [{slug, visibility, priority,
    context_window}], kept a day in its folder (the helper starts once per session)."""
    if _models["list"] and time.time() - _models["at"] < min(max_age_s, 3600):
        return list(_models["list"])
    f = home() / "models.json"
    try:
        hit = json.loads(f.read_text())
        kept = hit.get("models") if isinstance(hit, dict) else None
        if (isinstance(kept, list) and kept and all(isinstance(m, dict) and m.get("slug") for m in kept)
                and hit.get("pin") == PIN and time.time() - float(hit.get("at") or 0) < max_age_s):
            _models.update(at=time.time(), list=kept)
            return list(kept)
    except (OSError, ValueError, TypeError):     # a damaged file: Codex is asked again
        pass
    b = binary()
    if not b:
        return []
    if _models.get("failed") == (b, PIN) and time.time() - _models.get("failed_at", 0.0) < MODELS_RETRY_S:
        return []                                   # it gave nothing a moment ago: not asked at every call
    try:
        out = subprocess.run([b, "debug", "models"], capture_output=True, text=True, timeout=60,
                             env=env_for(dict(os.environ))).stdout
        data = json.loads(out or "{}")
    except (OSError, subprocess.SubprocessError, ValueError):
        data = {}
    listed = data.get("models") if isinstance(data, dict) else None
    got = [{"slug": str(m["slug"]), "visibility": m.get("visibility"), "priority": m.get("priority"),
            "context_window": m.get("context_window")}
           for m in (listed if isinstance(listed, list) else []) if isinstance(m, dict) and m.get("slug")]
    _models.update(failed=None if got else (b, PIN), failed_at=time.time())
    if got:
        _models.update(at=time.time(), list=got)
        try:
            f.write_text(json.dumps({"at": time.time(), "pin": PIN, "models": got}))
        except OSError:
            pass
    return got


def models(max_age_s: float = 3600) -> list[str]:
    """Codex's own models, the listed ones, in its order."""
    return [m["slug"] for m in catalogue() if m.get("visibility") == "list"]


def default_model() -> str:
    """The model Codex runs when none is given: the first of its catalogue (lowest `priority`)."""
    listed = [m for m in catalogue() if m.get("visibility") == "list"]
    try:
        return min(listed, key=lambda m: float(m.get("priority") or 1e9))["slug"] if listed else ""
    except (TypeError, ValueError):
        return listed[0]["slug"]


def context_window(model: str) -> int:
    for m in catalogue():
        if m["slug"] == model:
            try:
                return int(m.get("context_window") or 0) or WINDOW
            except (TypeError, ValueError):
                break
    return WINDOW


# -- sign-in ---------------------------------------------------------------------------------------------------

def _auth_file() -> Path:
    return codex_home() / "auth.json"


def mark_signed_out(why: str) -> None:
    """A turn was refused for the sign-in: Settings -> Engine says so until auth.json changes (a new sign-in)."""
    try:
        m = _auth_file().stat().st_mtime
        (home() / "auth-error.json").write_text(json.dumps({"auth_mtime": m, "error": why[-400:], "at": time.time()}))
    except OSError:
        pass


_status: dict = {"key": None, "ok": False}


def signed_in() -> bool:
    """Signed in to a ChatGPT plan or with an API key: an auth.json holding a refresh token or a key, that `codex login
    status` accepts, and no turn refused for the sign-in since it was written (checked again when it changes)."""
    f = _auth_file()
    try:
        st = f.stat()
        data = json.loads(f.read_text())
    except (OSError, ValueError):
        return False
    if not isinstance(data, dict):                  # a damaged auth.json: no sign-in in it
        return False
    try:
        bad = json.loads((home() / "auth-error.json").read_text())
        if isinstance(bad, dict) and float(bad.get("auth_mtime") or 0) == st.st_mtime:
            return False
    except (OSError, ValueError, TypeError):        # a damaged note of a refused sign-in: ignored
        pass
    tokens = data.get("tokens") if isinstance(data.get("tokens"), dict) else {}
    if not (data.get("OPENAI_API_KEY") or tokens.get("refresh_token") or tokens.get("access_token")):
        return False
    key = (st.st_mtime, st.st_size)
    if _status["key"] != key:
        b = binary()
        try:
            ok = bool(b) and subprocess.run([b, "login", "status", *BASE_ARGS], capture_output=True, text=True,
                                            timeout=20, env=env_for(dict(os.environ))).returncode == 0
        except (OSError, subprocess.SubprocessError):
            ok = False
        _status.update(key=key, ok=ok)
    return bool(_status["ok"])


def info(cfg: dict, _keys: set[str] | None = None) -> dict:
    """Its state for the API: installed / pinned version, signed in (ChatGPT plan, OpenAI key) or its model going
    through a provider whose key is selected (OpenRouter), what is missing."""
    from maxxing import engines, providers
    installed = version()
    model = engines.settings_of(cfg, ID)["model"]
    via = engines.provider_of(model)
    signed = signed_in()
    ok = providers.connected(cfg, via) if via else (signed or providers.connected(cfg, "openai"))
    return {"installed": installed, "pinned": PIN, "signed_in": signed,
            "needs": [n for n, missing in (("install", not installed), ("signin" if not via else "key", not ok))
                      if missing]}


# -- accounts (engines/accounts.py, docs/dev/ENGINES.md "Accounts") -----------------------------------------------
# The credential of an account is the content of auth.json when it is a ChatGPT sign-in. Codex refreshes its tokens
# IN PLACE in that file, so a turn of the previous account can rewrite it after a switch: `account_same` tells whose
# tokens a file holds, and Harness puts the active account back.
def account_capture() -> dict | None:
    try:
        d = json.loads(_auth_file().read_text())
    except (OSError, ValueError, RecursionError):
        return None
    if not isinstance(d, dict) or not isinstance(d.get("tokens"), dict):
        return None
    if not (d["tokens"].get("refresh_token") or d["tokens"].get("access_token")):
        return None
    return d if d.get("auth_mode") in (None, "chatgpt") else None


def account_apply(cred: dict) -> None:
    from maxxing.engines import accounts
    accounts.write_private(_auth_file(), json.dumps(cred))
    _status.update(key=None, ok=False)
    (home() / "auth-error.json").unlink(missing_ok=True)
    limits_file().unlink(missing_ok=True)             # the other account's plan windows


def account_clear() -> None:
    _auth_file().unlink(missing_ok=True)
    _status.update(key=None, ok=False)
    limits_file().unlink(missing_ok=True)


def _identity(cred: dict) -> str:
    """Whose tokens: the `sub` (else the e-mail) claim of the id token, else the account id, else the refresh token.
    (The id token is read, never verified: it only tells two files apart.)"""
    import base64
    t = cred.get("tokens") if isinstance(cred.get("tokens"), dict) else {}
    try:
        part = str(t.get("id_token") or "").split(".")[1]
        claims = json.loads(base64.urlsafe_b64decode(part + "=" * (-len(part) % 4)))
        who = claims.get("sub") or claims.get("email")
        if who:
            return f"user:{who}"
    except (IndexError, ValueError, TypeError, AttributeError):
        pass
    if t.get("account_id"):                           # a workspace id: shared by its members, so only a fallback
        return f"account:{t['account_id']}"
    return f"refresh:{t['refresh_token']}" if t.get("refresh_token") else ""


def account_same(a: dict, b: dict) -> bool:
    ia = _identity(a)
    return bool(ia) and ia == _identity(b)


LOGIN_TIMEOUT_S = 900                 # Codex's code expires after 15 minutes


def login_device(timeout: float = LOGIN_TIMEOUT_S) -> subprocess.Popen:
    """`codex login --device-auth` (ChatGPT plan on a server without a browser): the caller reads the URL and the code
    from its output and waits for it to end. Killed after `timeout` (`proc.mx_timed_out`), or by `login_cancel`."""
    b = binary()
    if not b:
        raise FileNotFoundError("Codex is not installed")
    proc = subprocess.Popen([b, "login", "--device-auth", *BASE_ARGS], env=env_for(dict(os.environ)),
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, text=True,
                            start_new_session=True)
    proc.mx_timed_out = False                               # type: ignore[attr-defined]

    def expire() -> None:
        if proc.poll() is None:
            proc.mx_timed_out = True                        # type: ignore[attr-defined]
            login_cancel(proc)
    t = threading.Timer(timeout, expire)
    t.daemon = True
    t.start()
    return proc


def login_cancel(proc: subprocess.Popen | None) -> None:
    """Stop a sign-in that is waiting for its code (Cancel, a new attempt, the timeout)."""
    if proc is not None and proc.poll() is None:
        try:
            os.killpg(proc.pid, signal.SIGTERM)
        except OSError:
            pass


DEVICE_REFUSED = ("ChatGPT refused the sign-in by code. Turn on \"Device code authorization\" in ChatGPT -> Settings "
                  "-> Security (on a Team, Enterprise or Edu workspace, an admin must also allow it for the "
                  "workspace), then try again.")


def login_error(output: str, rc: int | None, timed_out: bool = False) -> str:
    """A failed `codex login --device-auth` -> what to tell the user ("" = it worked)."""
    if rc == 0 and not timed_out:
        return ""
    text = re.sub(r"\x1b\[[0-9;?]*[A-Za-z]", "", output or "")
    if timed_out:
        return "The code was not entered in time (it expires after 15 minutes): start the sign-in again."
    if re.search(r"device[ _-]?code.{0,80}(fail|not enabled|disabled|denied|forbidden|status [45]\d\d)|"
                 r"(not enabled|disabled).{0,80}device[ _-]?code", text, re.I | re.S):
        return DEVICE_REFUSED
    said = helper.stderr_error(text.splitlines())
    return (said or f"codex login exited with code {rc}")[-400:]


class Driver(helper.HelperEngine):
    id, label = ID, LABEL

    def enforces(self, walled: bool = True) -> dict[str, str]:
        """No rules of its own: in Sandbox mode what a policy shapes is applied by Harness's walls (what is forbidden
        as a whole - writing, the web, an MCP server - is a wall too), outside it nothing is; the budget is the
        helper's."""
        return super().enforces(walled)

    def estimate_cost(self, model: str, usage: dict) -> float:
        return cost_of(model, usage)

    def can_price(self, model: str) -> bool:
        """A budget needs a cost: a model with a list price (the catalogue of prices) on a pay-per-token key; not on
        a ChatGPT plan, which is paid by the month (the tokens of the turn cost nothing known)."""
        name = model or default_model()
        if not name:
            return False
        if not name.startswith("openrouter/") and subscription_signed_in():
            return False
        return cost_of(name, {"input": 1_000_000, "output": 1_000_000}) > 0     # a cheap model never rounds to 0


def main(argv: list[str]) -> int:
    return helper.main(argv, sys.modules[__name__])


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
