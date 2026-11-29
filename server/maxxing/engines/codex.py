"""Codex (OpenAI) engine: an adapter that speaks Claude Code's headless protocol to Harness and drives `codex exec`.

    python -m maxxing.engines.codex -p --output-format stream-json --input-format stream-json --verbose \\
        [--session-id ID | --resume ID] [--model M] [--append-system-prompt TEXT] [--mcp-config F] ...

The runner starts it like `claude -p` (engines.command); each user message on stdin runs one
`codex exec --json` (`codex exec resume <thread>` from the second one), its JSONL events translated into Claude Code's
stream-json (assistant / user messages, result). Harness's thread id is kept next to Codex's own thread id and the
thread's running cost (<state>/engines/codex/threads.json), so `--resume` goes on in the same Codex thread. The shared
half (arguments, main loop, process, interrupt) is engines/adapter.py.

What it gives Codex, in a profile written for the process (`-p mx-<thread>`: `$CODEX_HOME/mx-<thread>.config.toml`,
never on the command line):
- memory: the folder's CLAUDE.md, the files it imports (`@memory.md`), `--append-system-prompt` (the levels above,
  Harness's notes) and the skills catalogue as `developer_instructions` - Codex reads AGENTS.md only;
- MCP servers (engines/mcp_bridge.py) as `mcp_servers.<name>`, their secrets in Codex's environment only;
- a model: its own (a bare id: the ChatGPT plan it is signed in to, or OPENAI_API_KEY) or `openrouter/...` (the
  OpenRouter key selected in Settings -> Providers, through its Responses API);
- full access (`--dangerously-bypass-approvals-and-sandbox`) inside Harness's sandbox when the turn has walls.
Its own data lives under <state>/engines/codex (CODEX_HOME), never ~/.codex. Tokens, the model that answered and its
context window are read from Codex's own record of the thread (its rollout file), the cost estimated at list prices.

Stdlib only.
"""
from __future__ import annotations

import json
import os
import re
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

from maxxing.engines import adapter, mcp_bridge, skills

ID, LABEL = "codex", "Codex"
TOOL_RULES = False      # matrix `tool_rules`: no rules of its own, "Protect the secrets" hides the files (adapter.main)
FORWARDED_ENV = ("MAXXING_CODEX_BIN", "FAKE_CODEX_DIR")   # what the runner unit receives (the binary, the test double)
PIN = "0.172.0"                      # the Codex version Harness was tested with (bump: docs/dev/ENGINES.md)
ADAPTER_VERSION = "2"
DEFAULT_MODEL = ""                   # "" = Codex's own default for the account (its catalogue's first model)
WINDOW = 272_000                     # when neither Codex nor its catalogue says
SETTINGS = ("engines.codex",)

# what it needs to reach from a sandbox limited to a few sites (engines/sandbox.py): its API, the ChatGPT sign-in
# Codex's own ways around Harness, off: its memory (Harness gives it the memory files), ChatGPT apps / connectors and
# plugins (tools outside Settings -> MCP and an agent's forbidden list), its browser and computer use (outside the
# Harness Browser's rules), hooks, MCP dependencies it would install by itself, a daemon outliving the turn, image
# generation (billed apart from the tokens Harness counts) and tool suggestions. `codex features list` names them.
FEATURES_OFF = [x for f in ("memories", "apps", "plugins", "remote_plugin", "plugin_sharing", "browser_use",
                            "browser_use_external", "computer_use", "hooks", "skill_mcp_dependency_install",
                            "daemon_auto_start", "image_generation", "tool_suggest")
                for x in ("-c", f"features.{f}=false")]
API_DOMAINS = ["api.openai.com", "chatgpt.com", "auth.openai.com", "ab.chatgpt.com", "openrouter.ai"]

# Harness's own CODEX_HOME settings: sign-in in auth.json (never the system keyring: a server has none, and the
# sandbox sees only this folder), no self-update (the version is pinned), no memories of its own (Harness has them)
BASE_CONFIG = ('cli_auth_credentials_store = "file"\ncheck_for_update_on_startup = false\n\n'
               '[features]\nmemories = false\n')
BASE_ARGS = ["-c", 'cli_auth_credentials_store="file"', "-c", "check_for_update_on_startup=false"]


def home() -> Path:
    from maxxing import config
    return config.state_dir("engines", "codex")


def codex_home() -> Path:
    return home() / "codex-home"


RUST = {("linux", "x64"): "x86_64-unknown-linux-musl", ("linux", "arm64"): "aarch64-unknown-linux-musl",
        ("darwin", "x64"): "x86_64-apple-darwin", ("darwin", "arm64"): "aarch64-apple-darwin",
        ("win32", "x64"): "x86_64-pc-windows-msvc", ("win32", "arm64"): "aarch64-pc-windows-msvc"}


def binary() -> str | None:
    """The pinned Codex (installed by Harness), MAXXING_CODEX_BIN (tests), else None."""
    explicit = os.environ.get("MAXXING_CODEX_BIN")
    if explicit:
        return explicit
    system, arch = adapter.machine()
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

def instructions(o: dict, cwd: str) -> str:
    """What Claude Code would load and Codex does not: the folder's CLAUDE.md, its imports, the appended prompt."""
    parts: list[str] = []
    try:
        parts.append((Path(cwd) / "CLAUDE.md").read_text(errors="replace"))
    except OSError:
        pass
    for f in adapter.imported_files(cwd):
        try:
            parts.append(f"<!-- {f} -->\n" + Path(f).read_text(errors="replace"))
        except OSError:
            pass
    parts += [x for x in (o.get("--system-prompt"), o.get("--append-system-prompt")) if x]
    parts.append(skills.catalogue(cwd))                        # Harness's skills, read when a task matches
    adapter.servers_of(o, cwd, ID)
    parts.append(mcp_bridge.note(o.get("_mcp_stale") or [], LABEL))
    return "\n\n".join(p.strip() for p in parts if p and p.strip())


def _toml(v) -> str:
    """A TOML value: a JSON string / list of strings is valid TOML once DEL is escaped too."""
    return json.dumps(v, ensure_ascii=False).replace("\x7f", "\\u007f")


def _key(*parts: str) -> str:
    return ".".join(p if re.fullmatch(r"[A-Za-z0-9_-]+", p) else _toml(p) for p in parts)


_VAR = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


def profile(o: dict, cwd: str, model: str) -> tuple[str, dict[str, str]]:
    """The TOML of this process's profile, and the secrets it names (put in Codex's environment, never in a file)."""
    lines = []
    text = instructions(o, cwd)
    if text:
        lines.append(f"developer_instructions = {_toml(text)}")
    if (o.get("_walls") or {}).get("no_web_tool"):         # the web forbidden to an agent: its search tool too
        lines.append('web_search = "disabled"')
    effort = o.get("--effort")
    if effort in ("low", "medium", "high", "xhigh"):
        lines.append(f"model_reasoning_effort = {_toml(effort)}")
    if model.startswith("openrouter/"):                     # through OpenRouter's Responses API, its key selected
        lines += ['model_provider = "openrouter"', 'model_providers.openrouter.name = "OpenRouter"',
                  'model_providers.openrouter.base_url = "https://openrouter.ai/api/v1"',
                  'model_providers.openrouter.env_key = "OPENROUTER_API_KEY"',
                  'model_providers.openrouter.wire_api = "responses"']
    secrets: dict[str, str] = {}
    for n, (name, s) in enumerate(adapter.servers_of(o, cwd, ID).items()):
        k = re.sub(r"[^A-Za-z0-9_-]", "_", name)
        if s.get("type") == "remote":
            lines.append(f"{_key('mcp_servers', k, 'url')} = {_toml(s['url'])}")
            names = {}
            for i, (h, v) in enumerate((s.get("headers") or {}).items()):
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
    return "mx-" + adapter.safe_name(tid)


def setup(o: dict, cwd: str, tid: str) -> tuple[dict[str, str], set[str]]:
    """Per adapter process: Codex's environment and the profile of this thread (removed when the process ends)."""
    env = env_for(dict(os.environ))
    text, secrets = profile(o, cwd, model_of(o))
    h = codex_home()
    now = time.time()
    for old in h.glob("mx-*.config.toml"):                 # left by a process that was killed
        try:
            if now - old.stat().st_mtime > 2 * 86400:
                old.unlink()
        except OSError:
            pass
    f = h / f"{profile_name(tid)}.config.toml"
    fd = os.open(f, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as fh:
        fh.write(text)
    o["_profile"] = profile_name(tid)
    return {**env, **secrets}, set(adapter.servers_of(o, cwd, ID))


def cleanup(tid: str) -> None:
    (codex_home() / f"{profile_name(tid)}.config.toml").unlink(missing_ok=True)


def model_of(o: dict) -> str:
    m = (o.get("--model") or "").strip()
    if m:
        return m
    try:
        from maxxing import config, engines
        return engines.settings_of(config.load_config(), ID)["model"]
    except Exception:  # noqa: BLE001 - the adapter must run even if the config cannot be read
        return DEFAULT_MODEL


# -- Codex's record of a thread (its rollout file) ------------------------------------------------------------------

def _zero() -> dict:
    return {"input_tokens": 0, "cached_input_tokens": 0, "output_tokens": 0}


def _tokens(u) -> dict:
    u = u if isinstance(u, dict) else {}
    return {k: int(u.get(k) or 0) for k in _zero()}


def claude_usage(u: dict) -> dict:
    """Codex's TokenUsage -> Claude Code's usage. Codex's `input_tokens` holds the cached ones (not added again) and
    its `output_tokens` the reasoning ones (`reasoning_output_tokens` is a part of it)."""
    cached = min(u["cached_input_tokens"], u["input_tokens"])
    return {"input_tokens": u["input_tokens"] - cached, "output_tokens": u["output_tokens"],
            "cache_read_input_tokens": cached, "cache_creation_input_tokens": 0}


class Rollout:
    """Tail of `$CODEX_HOME/sessions/YYYY/MM/DD/rollout-*-<thread>.jsonl`: the model of the turn (`turn_context`),
    the thread's token totals, the last model call's tokens (its context) and the context window (`token_count`)."""

    def __init__(self, thread: str) -> None:
        self.thread, self.path, self.pos = thread, None, 0
        self.model, self.window = "", 0
        self.total: dict | None = None
        self.last: dict | None = None
        self.lock = threading.Lock()

    def poll(self) -> None:
        with self.lock:
            if self.path is None:
                hits = sorted(codex_home().glob(f"sessions/*/*/*/rollout-*-{self.thread}.jsonl"))
                if not hits:
                    return
                self.path = hits[-1]
            try:
                with open(self.path, "rb") as f:
                    f.seek(self.pos)
                    data = f.read()
            except OSError:
                return
            end = data.rfind(b"\n") + 1                    # only whole lines
            self.pos += end
            for line in data[:end].splitlines():
                if b'"token_count"' not in line and b'"turn_context"' not in line:
                    continue
                try:
                    ev = json.loads(line)
                except ValueError:
                    continue
                p = ev.get("payload") or {}
                if ev.get("type") == "turn_context" and p.get("model"):
                    self.model = str(p["model"])
                elif p.get("type") == "token_count" and isinstance(p.get("info"), dict):
                    info = p["info"]
                    tot = info.get("total_token_usage") or info.get("thread_token_usage")
                    if isinstance(tot, dict):
                        self.total = _tokens(tot)
                    if isinstance(info.get("last_token_usage"), dict):
                        self.last = _tokens(info["last_token_usage"])
                    if info.get("model_context_window"):
                        self.window = int(info["model_context_window"])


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


def tool_use(item: dict) -> dict | None:
    """A Codex item -> Claude Code's tool_use block (None: not a tool). A file change: see tool_blocks."""
    t, uid = item.get("type"), str(item.get("id") or "")
    if t == "command_execution":
        return {"type": "tool_use", "id": uid, "name": "Bash", "input": {"command": str(item.get("command") or "")}}
    if t == "mcp_tool_call":
        return {"type": "tool_use", "id": uid, "name": f"mcp__{item.get('server')}__{item.get('tool')}",
                "input": item.get("arguments") if isinstance(item.get("arguments"), dict) else {}}
    if t == "web_search":
        return {"type": "tool_use", "id": uid, "name": "WebSearch", "input": {"query": str(item.get("query") or "")}}
    if t == "todo_list":
        todos = [{"content": str(x.get("text") or ""), "status": "completed" if x.get("completed") else "pending",
                  "activeForm": str(x.get("text") or "")} for x in item.get("items") or [] if isinstance(x, dict)]
        return {"type": "tool_use", "id": uid, "name": "TodoWrite", "input": {"todos": todos}}
    return None


def tool_blocks(item: dict) -> list[tuple[dict, dict]]:
    """A completed Codex item -> Claude Code's (tool_use, tool_result) blocks (a file change: one per file)."""
    t = item.get("type")
    uid = str(item.get("id") or f"item_{time.time_ns()}")
    item = {**item, "id": uid}
    failed = item.get("status") in ("failed", "declined")
    if t == "file_change":
        out = []
        for n, ch in enumerate(item.get("changes") or []):
            kind = ch.get("kind")
            i = f"{uid}_{n}"
            out.append(({"type": "tool_use", "id": i, "name": "Write" if kind == "add" else "Edit",
                         "input": {"file_path": str(ch.get("path") or "")}},
                        {"type": "tool_result", "tool_use_id": i, "is_error": failed,
                         "content": {"add": "Created file", "delete": "Deleted file"}.get(kind, "Updated file")}))
        return out
    use = tool_use(item)
    if use is None:
        return []
    if t == "command_execution":
        content = str(item.get("aggregated_output") or "")
        bad = failed or item.get("exit_code") not in (0, None)
    elif t == "mcp_tool_call":
        res = item.get("result") or {}
        c = res.get("content") if isinstance(res, dict) else res
        content = _error_text(item["error"]) if item.get("error") else (c if isinstance(c, str) else json.dumps(c))
        bad = bool(item.get("error")) or failed
    elif t == "web_search":
        content, bad = f"Searched: {item.get('query') or ''}", failed
    else:
        content, bad = "Todos updated", False
    return [(use, {"type": "tool_result", "tool_use_id": uid, "content": content, "is_error": bool(bad)})]


LIVE = ("command_execution", "mcp_tool_call", "web_search")   # shown as running from item.started
AUTH_ERROR = re.compile(r"refresh[_ ]token|invalid_grant|already used|revoked|token (is )?expired|log ?in again|"
                        r"not logged in|401 Unauthorized", re.I)


class Turn(adapter.Turn):
    """One user message run by `codex exec --json`; its events translated as they come."""

    STOP_SIGNAL = signal.SIGINT                            # Codex records the turn as aborted, the thread stays
    LOST = re.compile(r"no rollout found|thread not found|no conversation found", re.I)

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.real_model = self.model[len("openrouter/"):] if self.model.startswith("openrouter/") else self.model
        self.real_model = self.real_model or default_model()
        self.window = context_window(self.real_model)
        self.held: dict | None = None                      # the last answer, sent with the usage that follows
        self.opened: set[str] = set()                      # tools shown as running (item.started)
        self.todos = ""
        self.notice = ""                                   # Codex's last top-level `error` (a retry notice...)
        self.completed = False
        self.reported: dict | None = None                  # turn.completed usage (when there is no rollout)
        self.ctx: dict = {}
        self.record: Rollout | None = None
        self.before = _zero()
        self.acct = threading.Lock()

    def argv(self, binary: str) -> list[str]:
        b = [binary, "exec", "-C", self.cwd, "--json", "--skip-git-repo-check",
             "--dangerously-bypass-approvals-and-sandbox", *BASE_ARGS, *FEATURES_OFF]
        if self.o.get("_profile"):
            b += ["-p", self.o["_profile"]]
        name = self.model[len("openrouter/"):] if self.model.startswith("openrouter/") else self.model
        b += ["-m", name] if name else []
        if self.tid.startswith("oneshot-"):                 # a short call (title, summary): no rollout kept
            b.append("--ephemeral")
        if self.thread:
            return b + ["resume", self.thread, "-"]
        return b + ["-"]                                    # the message goes on stdin (it may start with "-")

    def run(self, binary: str, env: dict[str, str]) -> None:
        if self.thread:
            self._watch(self.thread)
        stop = threading.Event()

        def tick() -> None:                                 # the budget is checked while Codex works
            while not stop.wait(1.0):
                self.account()
        threading.Thread(target=tick, daemon=True).start()
        try:
            super().run(binary, env)
        finally:
            stop.set()

    def _watch(self, thread: str) -> None:
        self.record = rollout(thread)
        self.before = dict(self.record.total or _zero())

    def account(self) -> None:
        """This turn's tokens, cost, model and context so far, from Codex's record (else what it reported)."""
        with self.acct:
            r = self.record
            if r is not None:
                r.poll()
                self.real_model = r.model or self.real_model
                self.window = r.window or self.window
            if r is not None and r.total is not None:
                tot, b = r.total, self.before
                turn = ({k: tot[k] - b[k] for k in tot} if all(tot[k] >= b[k] for k in tot) else dict(tot))
                if r.last:
                    self.ctx = claude_usage(r.last)
            elif self.reported is not None:
                turn = self.reported
                self.ctx = claude_usage(turn)
            else:
                return
            self.usage = claude_usage(turn)
            self.spend(cost_of(self.real_model, self.usage))

    def on(self, ev: dict) -> None:
        t = ev.get("type")
        if t == "thread.started":
            self.thread = self.thread or ev.get("thread_id")
            if self.thread and self.record is None and not self.tid.startswith("oneshot-"):
                self._watch(self.thread)                    # a new thread: nothing before this turn
                self.before = _zero()
        elif t in ("item.started", "item.updated"):
            item = ev.get("item") or {}
            if item.get("type") in LIVE and item.get("id") and str(item["id"]) not in self.opened:
                self.opened.add(str(item["id"]))
                self._emit([tool_use(item)], [])
            elif item.get("type") == "todo_list":
                self._todos(item)
        elif t == "item.completed":
            item = ev.get("item") or {}
            it = item.get("type")
            if it == "agent_message" and str(item.get("text") or "").strip():
                self.text = item["text"]
                self._emit([{"type": "text", "text": item["text"]}], [], hold=True)
            elif it == "reasoning" and str(item.get("text") or "").strip():
                self._emit([{"type": "thinking", "thinking": item["text"]}], [])
            elif it == "error":
                self.notice = str(item.get("message") or self.notice)   # a notice (ignored settings, fallbacks)
            elif it == "todo_list":
                self._todos(item)
            else:
                pairs = tool_blocks(item)
                uses = [u for u, _ in pairs if u["id"] not in self.opened]
                if pairs:
                    self._emit(uses, [r for _, r in pairs])
        elif t == "turn.completed":
            self.completed = True
            self.steps += 1
            u = ev.get("usage") or {}
            self.reported = _tokens(u)
            self.account()
        elif t == "turn.failed":
            self.completed = True
            self._fail(_error_text(ev.get("error")) or self.notice or "Codex error")
        elif t == "error":                                  # "Reconnecting... 2/5": said if the turn fails
            self.notice = _error_text(ev.get("message") or ev.get("error")) or self.notice

    def _todos(self, item: dict) -> None:
        use = tool_use(item)
        key = json.dumps(use["input"])
        if key != self.todos:
            self.todos = key
            use["id"] = f"{use['id']}_{time.time_ns()}"
            self._emit([use], [{"type": "tool_result", "tool_use_id": use["id"], "content": "Todos updated",
                                "is_error": False}])

    def _fail(self, msg: str) -> None:
        self.errors.append(msg)
        self._emit([{"type": "text", "text": f"API Error (codex): {msg[:1500]}"}], [])
        if AUTH_ERROR.search(msg) and not self.model.startswith("openrouter/"):
            mark_signed_out(msg)

    def done(self) -> None:
        self.account()
        rc = self.proc.returncode if self.proc is not None else 0
        if not self.errors and not self.interrupted:
            said = adapter.stderr_error(self.stderr)
            if rc and not (not self.started and self.thread and self.LOST.search(said)):   # (lost: see main)
                # its own error line (`Error: ...`) first, else the last notice it printed (gave up retrying)
                msg = said if adapter.ERROR_LINE.search(said) else (self.notice or said)
                if msg:
                    self._fail(msg)
            elif not rc and not self.completed and self.notice:
                self._fail(self.notice)
        self._emit([], [])                                  # the answer held back, with the turn's last usage

    def _emit(self, blocks: list[dict], results: list[dict], hold: bool = False) -> None:
        """An assistant message (+ the tool results). The answer is held until the next one, so it carries the
        context of the model call that wrote it (Codex says it after the item)."""
        if blocks or results:
            self.start()                                    # the init event comes first, always
        if self.held is not None:
            held, self.held = self.held, None
            self.account()
            held["message"]["usage"] = dict(self.ctx)
            held["message"]["model"] = self.real_model or held["message"]["model"]
            adapter.emit(held)
        if not blocks and not results:
            return
        msg = {"type": "assistant", "message": {"model": self.real_model or ID, "id": f"msg_{time.time_ns()}",
                                                "type": "message", "role": "assistant", "content": blocks,
                                                "usage": dict(self.ctx)},
               "parent_tool_use_id": None, "session_id": self.tid}
        if hold:
            self.held = msg
            return
        if blocks:
            adapter.emit(msg)
        if results:
            adapter.emit({"type": "user", "message": {"role": "user", "content": results},
                          "parent_tool_use_id": None, "session_id": self.tid})


# -- prices ----------------------------------------------------------------------------------------------------

PRICES_URL = os.environ.get("MAXXING_CODEX_PRICES_URL") or "https://openrouter.ai/api/v1/models"   # tests: file://
PRICES_MAX_AGE = 86400


def prices() -> dict[str, dict]:
    """{model id: {prompt, completion, cache_read} dollars per token} from OpenRouter's public catalogue (list prices,
    OpenAI's models under `openai/`), kept a day in Codex's folder; {} when offline and never fetched."""
    f = home() / "prices.json"
    try:
        hit = json.loads(f.read_text())
        if time.time() - float(hit.get("at") or 0) < PRICES_MAX_AGE:
            return hit.get("models") or {}
    except (OSError, ValueError):
        hit = {}
    try:
        import urllib.request
        with urllib.request.urlopen(urllib.request.Request(PRICES_URL, headers={"User-Agent": "harness"}),
                                    timeout=10) as r:
            data = (json.loads(r.read()) or {}).get("data") or []
    except Exception:  # noqa: BLE001 - offline: the last list, else no estimate
        return hit.get("models") or {}
    got: dict[str, dict] = {}
    for m in data:
        p = (m or {}).get("pricing") or {}
        try:
            got[str(m["id"])] = {"prompt": float(p.get("prompt") or 0), "completion": float(p.get("completion") or 0),
                                 "cache_read": float(p.get("input_cache_read") or p.get("prompt") or 0)}
        except (KeyError, TypeError, ValueError):
            continue
    try:
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(json.dumps({"at": time.time(), "models": got}))
    except OSError:
        pass
    return got


def cost_of(model: str, usage: dict, table: dict | None = None) -> float:
    """Tokens (Claude Code's usage: fresh input, cached input, output) at list prices - an estimate on a ChatGPT plan,
    which is paid by the month; 0 = unknown model."""
    if not model:
        return 0.0
    table = prices() if table is None else table
    name = model[len("openrouter/"):] if model.startswith("openrouter/") else model
    p = table.get(name) or table.get(f"openai/{name}")
    if not p:
        return 0.0
    return round(int(usage.get("input_tokens") or 0) * p["prompt"]
                 + int(usage.get("cache_read_input_tokens") or 0) * p["cache_read"]
                 + int(usage.get("output_tokens") or 0) * p["completion"], 6)


# -- program ---------------------------------------------------------------------------------------------------

def install(version: str = PIN) -> tuple[bool, str]:
    """Install the pinned Codex binary (npm, this platform's package only, no install scripts)."""
    system, arch = adapter.machine()
    plat = f"{system}-{arch}"
    return adapter.npm_install(sys.modules[__name__], f"@openai/codex-{plat}@npm:@openai/codex@{version}-{plat}",
                               version)


def version() -> str | None:
    return adapter.version_of(binary())


_models: dict = {"at": 0.0, "list": []}


def catalogue(max_age_s: float = 86400) -> list[dict]:
    """Codex's built-in model catalogue (`codex debug models`, works offline): [{slug, visibility, priority,
    context_window}], kept a day in its folder (the adapter starts once per session)."""
    if _models["list"] and time.time() - _models["at"] < min(max_age_s, 3600):
        return list(_models["list"])
    f = home() / "models.json"
    try:
        hit = json.loads(f.read_text())
        if hit.get("pin") == PIN and time.time() - float(hit.get("at") or 0) < max_age_s and hit.get("models"):
            _models.update(at=time.time(), list=hit["models"])
            return list(hit["models"])
    except (OSError, ValueError):
        pass
    b = binary()
    if not b:
        return []
    try:
        out = subprocess.run([b, "debug", "models"], capture_output=True, text=True, timeout=60,
                             env=env_for(dict(os.environ))).stdout
        data = json.loads(out or "{}")
    except (OSError, subprocess.SubprocessError, ValueError):
        return []
    got = [{"slug": str(m["slug"]), "visibility": m.get("visibility"), "priority": m.get("priority"),
            "context_window": m.get("context_window")}
           for m in data.get("models") or [] if isinstance(m, dict) and m.get("slug")]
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
    try:
        bad = json.loads((home() / "auth-error.json").read_text())
        if float(bad.get("auth_mtime") or 0) == st.st_mtime:
            return False
    except (OSError, ValueError):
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
    said = adapter.stderr_error(text.splitlines())
    return (said or f"codex login exited with code {rc}")[-400:]


def main(argv: list[str]) -> int:
    return adapter.main(argv, sys.modules[__name__])


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
