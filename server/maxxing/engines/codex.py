"""Codex (OpenAI) engine: an adapter that speaks Claude Code's headless protocol to Harness and drives `codex exec`.

    python -m maxxing.engines.codex -p --output-format stream-json --input-format stream-json --verbose \\
        [--session-id ID | --resume ID] [--model M] [--append-system-prompt TEXT] [--mcp-config F] ...

The runner starts it like `claude -p` (engines.command); each user message on stdin runs one
`codex exec --json` (`codex exec resume <thread>` from the second one), its JSONL events translated into Claude Code's
stream-json (assistant / user messages, result). Harness's thread id is kept next to Codex's own thread id
(<state>/engines/codex/threads.json), so `--resume` goes on in the same Codex thread.

What it gives Codex:
- memory: the folder's CLAUDE.md, the files it imports (`@memory.md`) and `--append-system-prompt` (the levels above,
  Harness's notes) as `developer_instructions` - Codex reads AGENTS.md only;
- MCP servers of `--mcp-config` (Harness's browser, devices) as `mcp_servers.<name>`;
- a model: its own (a bare id: the ChatGPT plan it is signed in to, or OPENAI_API_KEY) or `openrouter/...` (the
  OpenRouter key selected in Settings -> Providers, through its Responses API);
- full access (`--dangerously-bypass-approvals-and-sandbox`): `codex exec` asks nothing, the walls Harness wants for a
  turn are refused by the runner (engines.CAPS) rather than half kept.
Its own data lives under <state>/engines/codex (CODEX_HOME), never ~/.codex. Steer = SIGINT to the running exec, the
next message resumes the thread. Cost: Codex reports tokens only (`cost: tokens`).

Stdlib only.
"""
from __future__ import annotations

import ctypes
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

from maxxing.engines import opencode as oc
from maxxing.engines import mcp_bridge, sandbox, skills

PIN = "0.172.0"                      # the Codex version Harness was tested with (bump: docs/dev/ENGINES.md)
ADAPTER_VERSION = "1"
DEFAULT_MODEL = ""                   # "" = Codex's own default for the account
WINDOW = 272_000
SETTINGS = ("engines.codex",)


# what it needs to reach from a sandbox limited to a few sites (engines/sandbox.py): its API, the ChatGPT sign-in
API_DOMAINS = ["api.openai.com", "chatgpt.com", "auth.openai.com", "ab.chatgpt.com", "openrouter.ai"]

def home() -> Path:
    from maxxing import config
    return config.state_dir("engines", "codex")


def _triple() -> tuple[str, str]:
    system = {"Linux": "linux", "Darwin": "darwin", "Windows": "win32"}.get(platform.system(), "linux")
    arch = {"x86_64": "x64", "amd64": "x64", "aarch64": "arm64", "arm64": "arm64"}.get(platform.machine().lower(), "x64")
    rust = {("linux", "x64"): "x86_64-unknown-linux-musl", ("linux", "arm64"): "aarch64-unknown-linux-musl",
            ("darwin", "x64"): "x86_64-apple-darwin", ("darwin", "arm64"): "aarch64-apple-darwin",
            ("win32", "x64"): "x86_64-pc-windows-msvc", ("win32", "arm64"): "aarch64-pc-windows-msvc"}
    return f"{system}-{arch}", rust.get((system, arch), "x86_64-unknown-linux-musl")


def binary() -> str | None:
    """The pinned Codex (installed by Harness), MAXXING_CODEX_BIN (tests), else None."""
    explicit = os.environ.get("MAXXING_CODEX_BIN")
    if explicit:
        return explicit
    plat, rust = _triple()
    b = home() / "npm" / "node_modules" / "@openai" / f"codex-{plat}" / "vendor" / rust / "bin" / "codex"
    return str(b) if b.is_file() else None


def env_for(base: dict[str, str]) -> dict[str, str]:
    """Codex's own folders under Harness' state (auth, sessions, logs), never the user's ~/.codex."""
    env = dict(base)
    h = home() / "codex-home"
    h.mkdir(parents=True, exist_ok=True, mode=0o700)       # CODEX_HOME must exist before Codex starts
    env["CODEX_HOME"] = str(h)
    if env.get("OPENAI_API_KEY") and not (h / "auth.json").is_file():
        env["CODEX_API_KEY"] = env["OPENAI_API_KEY"]        # the OpenAI key selected in Settings -> Providers
    return env


class Threads(oc.Threads):
    """Harness thread id -> {thread: Codex thread id, tokens}. Locked file, atomic writes."""

    def __init__(self) -> None:
        self.path = home() / "threads.json"


def instructions(o: dict, cwd: str) -> str:
    """What Claude Code would load and Codex does not: the folder's CLAUDE.md, its imports, the appended prompt."""
    parts: list[str] = []
    md = Path(cwd) / "CLAUDE.md"
    try:
        parts.append(md.read_text(errors="replace"))
    except OSError:
        pass
    for f in oc.imported_files(cwd):
        try:
            parts.append(f"<!-- {f} -->\n" + Path(f).read_text(errors="replace"))
        except OSError:
            pass
    parts += [x for x in (o.get("--system-prompt"), o.get("--append-system-prompt")) if x]
    parts.append(skills.catalogue(cwd))                        # Harness's skills, read when a task matches
    oc.servers_of(o, cwd, "codex")
    parts.append(mcp_bridge.note(o.get("_mcp_stale") or [], "Codex"))
    return "\n\n".join(p.strip() for p in parts if p and p.strip())


def _toml(v) -> str:
    """A value for `-c key=value` (parsed as TOML: a JSON string or list of strings is valid TOML)."""
    return json.dumps(v, ensure_ascii=False)


def _inline(d: dict) -> str:
    """A TOML inline table of strings."""
    return "{" + ", ".join(f"{_toml(k)} = {_toml(v)}" for k, v in d.items()) + "}"


def config_args(o: dict, cwd: str, model: str) -> list[str]:
    args = ["-c", "check_for_update_on_startup=false", "-c", "features.memories=false"]
    text = instructions(o, cwd)
    if text:
        args += ["-c", f"developer_instructions={_toml(text)}"]
    if (o.get("_walls") or {}).get("no_web_tool"):         # the web forbidden to an agent: its search tool too
        args += ["-c", 'web_search="disabled"']
    # secrets (headers, env values) never on the command line: in Codex's environment, named in its config
    secret_env = o.setdefault("_mcp_env", {})
    for n, (name, s) in enumerate(oc.servers_of(o, cwd, "codex").items()):
        key = re.sub(r"[^A-Za-z0-9_-]", "_", name)
        if s.get("type") == "remote":
            args += ["-c", f"mcp_servers.{key}.url={_toml(s['url'])}"]
            names = {}
            for i, (h, v) in enumerate((s.get("headers") or {}).items()):
                var = f"MX_MCP_{n}_H{i}"
                secret_env[var], names[h] = str(v), var
            if names:
                args += ["-c", f"mcp_servers.{key}.env_http_headers={_inline(names)}"]
        else:
            cmd = s.get("command") or []
            args += ["-c", f"mcp_servers.{key}.command={_toml(cmd[0])}", "-c", f"mcp_servers.{key}.args={_toml(cmd[1:])}"]
            env = s.get("environment") or {}
            secret_env.update({k: str(v) for k, v in env.items()})
            if env:
                args += ["-c", f"mcp_servers.{key}.env_vars={_toml(sorted(env))}"]
    effort = o.get("--effort")
    if effort in ("low", "medium", "high", "xhigh"):
        args += ["-c", f"model_reasoning_effort={_toml(effort)}"]
    if model.startswith("openrouter/"):                     # through OpenRouter's Responses API, its key selected
        args += ["-c", "model_provider=openrouter", "-c", 'model_providers.openrouter.name="OpenRouter"',
                 "-c", 'model_providers.openrouter.base_url="https://openrouter.ai/api/v1"',
                 "-c", 'model_providers.openrouter.env_key="OPENROUTER_API_KEY"',
                 "-c", 'model_providers.openrouter.wire_api="responses"']
    return args


def model_of(o: dict) -> str:
    m = (o.get("--model") or "").strip()
    if m:
        return m
    try:
        from maxxing import config, engines
        return engines.settings_of(config.load_config(), "codex")["model"]
    except Exception:  # noqa: BLE001 - the adapter must run even if the config cannot be read
        return DEFAULT_MODEL


def tool_blocks(item: dict, servers: set[str]) -> list[tuple[dict, dict]]:
    """A completed Codex item -> Claude Code's (tool_use, tool_result) blocks (a file change: one per file)."""
    t = item.get("type")
    uid = str(item.get("id") or f"item_{time.time_ns()}")
    if t == "command_execution":
        out = str(item.get("aggregated_output") or "")
        bad = item.get("status") in ("failed", "declined") or (item.get("exit_code") not in (0, None))
        return [({"type": "tool_use", "id": uid, "name": "Bash", "input": {"command": str(item.get("command") or "")}},
                 {"type": "tool_result", "tool_use_id": uid, "content": out, "is_error": bool(bad)})]
    if t == "file_change":
        out = []
        for n, ch in enumerate(item.get("changes") or []):
            kind = ch.get("kind")
            name = "Write" if kind == "add" else "Edit"
            i = f"{uid}_{n}"
            out.append(({"type": "tool_use", "id": i, "name": name, "input": {"file_path": str(ch.get("path") or "")}},
                        {"type": "tool_result", "tool_use_id": i, "is_error": item.get("status") == "failed",
                         "content": {"add": "Created file", "delete": "Deleted file"}.get(kind, "Updated file")}))
        return out
    if t == "mcp_tool_call":
        res = item.get("result") or {}
        content = res.get("content") if isinstance(res, dict) else res
        text = json.dumps(content) if not isinstance(content, str) else content
        return [({"type": "tool_use", "id": uid, "name": f"mcp__{item.get('server')}__{item.get('tool')}",
                  "input": item.get("arguments") if isinstance(item.get("arguments"), dict) else {}},
                 {"type": "tool_result", "tool_use_id": uid, "content": str(item.get("error") or text or ""),
                  "is_error": bool(item.get("error")) or item.get("status") == "failed"})]
    if t == "web_search":
        return [({"type": "tool_use", "id": uid, "name": "WebSearch", "input": {"query": str(item.get("query") or "")}},
                 {"type": "tool_result", "tool_use_id": uid, "content": json.dumps(item.get("results") or "")[:4000],
                  "is_error": False})]
    if t == "todo_list":
        todos = [{"content": str(x.get("text") or ""), "status": "completed" if x.get("completed") else "pending",
                  "activeForm": str(x.get("text") or "")} for x in item.get("items") or [] if isinstance(x, dict)]
        return [({"type": "tool_use", "id": uid, "name": "TodoWrite", "input": {"todos": todos}},
                 {"type": "tool_result", "tool_use_id": uid, "content": "Todos updated", "is_error": False})]
    return []


class Turn:
    """One user message run by `codex exec --json`; its events translated as they come."""

    def __init__(self, o: dict, tid: str, thread: str | None, model: str, prompt: str, cwd: str, servers: set[str]):
        self.o, self.tid, self.thread, self.model, self.prompt, self.cwd = o, tid, thread, model, prompt, cwd
        self.servers = servers
        self.text = ""
        self.usage = {"input_tokens": 0, "output_tokens": 0, "cache_read_input_tokens": 0,
                      "cache_creation_input_tokens": 0}
        self.errors: list[str] = []
        self.proc: subprocess.Popen | None = None
        self.interrupted = False
        self.steps = 0
        self.cost = 0.0

    def argv(self, binary: str) -> list[str]:
        b = [binary, "exec"]
        common = ["--json", "--skip-git-repo-check", "--dangerously-bypass-approvals-and-sandbox",
                  *config_args(self.o, self.cwd, self.model)]
        name = self.model[len("openrouter/"):] if self.model.startswith("openrouter/") else self.model
        common += ["-m", name] if name else []
        if self.tid.startswith("oneshot-"):                 # a short call (title, summary): no rollout kept
            common.append("--ephemeral")
        if self.thread:
            return b + ["-C", self.cwd, *common, "resume", self.thread, "-"]
        return b + ["-C", self.cwd, *common, "-"]               # the message goes on stdin (it may start with "-")

    def interrupt(self) -> None:
        self.interrupted = True
        if self.proc and self.proc.poll() is None:
            try:
                os.killpg(self.proc.pid, signal.SIGINT)        # Codex records the turn as aborted, the thread stays
            except OSError:
                pass

    def run(self, binary: str, env: dict[str, str]) -> None:
        def child() -> None:
            os.setsid()
            try:
                ctypes.CDLL(None, use_errno=True).prctl(1, signal.SIGKILL)   # PR_SET_PDEATHSIG
            except (OSError, AttributeError):
                pass
        argv = self.argv(binary)
        env = {**env, **(self.o.get("_mcp_env") or {})}         # MCP servers' secrets (config_args)
        self.proc = sandbox.popen(argv, self.o, [str(home())], API_DOMAINS, cwd=self.cwd, env=env,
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
        if self.proc.returncode and not self.interrupted and not self.errors:
            tail = "".join(e for e in err[-20:] if "ERROR" in e or "error" in e).strip()
            self.errors.append(tail[-2000:] or f"codex exited with code {self.proc.returncode}")

    def on(self, ev: dict) -> None:
        t = ev.get("type")
        if t == "thread.started":
            self.thread = self.thread or ev.get("thread_id")
        elif t == "item.completed":
            item = ev.get("item") or {}
            it = item.get("type")
            if it == "agent_message" and str(item.get("text") or "").strip():
                self.text = item["text"]
                self._emit([{"type": "text", "text": item["text"]}], [])
            elif it == "reasoning" and str(item.get("text") or "").strip():
                self._emit([{"type": "thinking", "thinking": item["text"]}], [])
            elif it == "error":
                pass                                         # a notice (fallback transport, missing metadata)
            else:
                pairs = tool_blocks(item, self.servers)
                if pairs:
                    self._emit([u for u, _ in pairs], [r for _, r in pairs])
        elif t == "turn.completed":
            u = ev.get("usage") or {}
            self.usage["input_tokens"] += int(u.get("input_tokens") or 0)
            self.usage["output_tokens"] += int(u.get("output_tokens") or 0) + int(u.get("reasoning_output_tokens") or 0)
            self.usage["cache_read_input_tokens"] += int(u.get("cached_input_tokens") or 0)
            self.usage["cache_creation_input_tokens"] += int(u.get("cache_write_input_tokens") or 0)
            self.steps += 1
        elif t == "turn.failed":
            msg = str((ev.get("error") or {}).get("message") or "Codex error")
            self.errors.append(msg)
            self._emit([{"type": "text", "text": f"API Error (codex): {msg[:1500]}"}], [])

    def _emit(self, blocks: list[dict], results: list[dict]) -> None:
        oc.emit({"type": "assistant", "message": {"model": self.model or "codex", "id": f"msg_{time.time_ns()}",
                                                  "type": "message", "role": "assistant", "content": blocks,
                                                  "usage": {}},
                 "parent_tool_use_id": None, "session_id": self.tid})
        if results:
            oc.emit({"type": "user", "message": {"role": "user", "content": results},
                     "parent_tool_use_id": None, "session_id": self.tid})


def init_event(tid: str, model: str, cwd: str, servers: set[str]) -> dict:
    return {"type": "system", "subtype": "init", "cwd": cwd, "session_id": tid, "model": model or "codex",
            "tools": [], "mcp_servers": [{"name": s, "status": "connected", "source": "harness"} for s in sorted(servers)],
            "permissionMode": "bypassPermissions", "apiKeySource": "env", "engine": "codex",
            "claude_code_version": f"codex-adapter {ADAPTER_VERSION} (Codex {PIN})"}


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
    """A turn's cost at list prices (an estimate on a ChatGPT plan, which is paid by the month); 0 = unknown model."""
    table = prices() if table is None else table
    name = model[len("openrouter/"):] if model.startswith("openrouter/") else model
    p = table.get(name) or table.get(f"openai/{name}")
    if not p:
        return 0.0
    cached = int(usage.get("cache_read_input_tokens") or 0)
    fresh = max(0, int(usage.get("input_tokens") or 0) - cached)       # Codex counts the cached tokens in its input
    return round(fresh * p["prompt"] + cached * p["cache_read"] + int(usage.get("output_tokens") or 0) * p["completion"], 6)


def result_event(turn: Turn, t0: float, total: float = 0.0) -> dict:
    """Claude Code's result; `total`: the cost of the process's turns so far, this one included (as Claude Code)."""
    ok = not turn.errors and not turn.interrupted
    r = {"type": "result", "subtype": "success" if ok else "error_during_execution", "is_error": not ok,
         "duration_ms": int((time.time() - t0) * 1000), "num_turns": turn.steps, "result": turn.text,
         "stop_reason": "end_turn" if ok else None, "session_id": turn.tid, "total_cost_usd": round(total, 6),
         "usage": dict(turn.usage),
         "modelUsage": {turn.model or "codex": {"inputTokens": turn.usage["input_tokens"],
                                                "outputTokens": turn.usage["output_tokens"],
                                                "cacheReadInputTokens": turn.usage["cache_read_input_tokens"],
                                                "cacheCreationInputTokens": turn.usage["cache_creation_input_tokens"],
                                                "costUSD": turn.cost, "contextWindow": WINDOW}},
         "permission_denials": [], "engine": "codex"}
    if turn.errors:
        r["errors"] = turn.errors
    return r


def main(argv: list[str]) -> int:
    o = oc.parse(argv)
    if "--version" in o["flags"] or "-v" in o["flags"]:
        print(f"codex-adapter {ADAPTER_VERSION} (Codex {version() or 'not installed'})")
        return 0
    b = binary()
    stream_in = o.get("--input-format") == "stream-json"
    stream_out = o.get("--output-format") == "stream-json"
    if not b:
        err = "Codex is not installed: Settings -> Engine -> Codex -> Install (or `maxxing engines install codex`)."
        sys.stderr.write(err + "\n")
        if stream_out:
            oc.emit({"type": "result", "subtype": "error_during_execution", "is_error": True, "result": err,
                     "errors": [err], "session_id": o.get("--session-id") or o.get("--resume") or ""})
        return 1
    threads = Threads()
    cwd = os.getcwd()
    tid = o.get("--resume") or o.get("-r") or o.get("--session-id") or f"oneshot-{time.time_ns()}"
    known = threads.get(tid)
    if (o.get("--resume") or o.get("-r")) and not (known or {}).get("thread"):
        err = f"No conversation found with session ID: {tid}"
        sys.stderr.write(err + "\n")
        if stream_out:
            oc.emit({"type": "result", "subtype": "error_during_execution", "is_error": True, "result": "",
                     "errors": [err], "session_id": tid})
        return 1
    if o.get("--session-id") and (known or {}).get("thread"):
        sys.stderr.write(f"Error: Session ID {tid} is already in use.\n")
        return 1
    model = model_of(o)
    err = sandbox.prepare(o)
    if err:
        sys.stderr.write(err + "\n")
        if stream_out:
            oc.emit({"type": "result", "subtype": "error_during_execution", "is_error": True, "result": err,
                     "errors": [err], "session_id": tid})
        return 1
    servers = set(oc.servers_of(o, cwd, "codex"))
    env = env_for(dict(os.environ))
    thread = (known or {}).get("thread")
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
                oc.emit({"type": "control_response",
                         "response": {"subtype": "success", "request_id": ev.get("request_id")}})
                continue
            text = oc._user_text(line)
            if text is not None:
                with cond:
                    messages.append(text)
                    cond.notify()
        eof.set()
        with cond:
            cond.notify()

    def stop(_sig, _frm) -> None:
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
    total = 0.0
    while True:
        with cond:
            while not messages and not eof.is_set():
                cond.wait()
            if not messages:
                return rc
            prompt = messages.pop(0)
        t0 = time.time()
        turn = Turn(o, tid, thread, model, prompt, cwd, servers)
        current[:] = [turn]
        if stream_out:
            oc.emit(init_event(tid, model, cwd, servers))
        turn.run(b, env)
        thread = turn.thread or thread
        if thread and not tid.startswith("oneshot-"):
            threads.set(tid, thread=thread, cwd=cwd, model=model)
        turn.cost = cost_of(model, turn.usage)
        total += turn.cost
        r = result_event(turn, t0, total)
        if stream_out:
            oc.emit(r)
        elif o.get("--output-format") == "json":
            print(json.dumps(r))
        else:
            print(turn.text)
        rc = 0 if not r["is_error"] or turn.interrupted else 1
        if not stream_in:
            return rc


def install(version: str = PIN) -> tuple[bool, str]:
    """Install the pinned Codex binary (npm, this platform's package only, no install scripts)."""
    import shutil
    npm = shutil.which("npm")
    if not npm:
        return False, "npm not found (Node.js is needed to download Codex)"
    d = home() / "npm"
    d.mkdir(parents=True, exist_ok=True)
    plat, _ = _triple()
    pkg = f"@openai/codex-{plat}@npm:@openai/codex@{version}-{plat}"
    p = subprocess.run([npm, "install", "--prefix", str(d), "--no-save", "--ignore-scripts", "--no-audit",
                        "--no-fund", pkg], capture_output=True, text=True, timeout=900)
    if p.returncode or not binary():
        return False, (p.stderr or p.stdout or "npm install failed").strip()[-800:]
    return True, version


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


_models: dict = {"at": 0.0, "list": []}


def models(max_age_s: float = 3600) -> list[str]:
    """Codex's own models (`codex debug models`: its built-in catalogue, works offline), the listed ones."""
    if _models["list"] and time.time() - _models["at"] < max_age_s:
        return list(_models["list"])
    b = binary()
    if not b:
        return []
    try:
        out = subprocess.run([b, "debug", "models"], capture_output=True, text=True, timeout=60,
                             env=env_for(dict(os.environ))).stdout
        data = json.loads(out or "{}")
    except (OSError, subprocess.SubprocessError, ValueError):
        return []
    got = [str(m.get("slug")) for m in data.get("models") or []
           if isinstance(m, dict) and m.get("slug") and m.get("visibility") == "list"]
    if got:
        _models.update(at=time.time(), list=got)
    return got


def signed_in() -> bool:
    """Signed in to a ChatGPT plan or with an API key (`codex login`): its auth.json under CODEX_HOME."""
    return (home() / "codex-home" / "auth.json").is_file()


def info(cfg: dict, keys: set[str]) -> dict:
    """Its state for the API: installed / pinned version, signed in (ChatGPT plan, OpenAI key) or its model going
    through a provider whose key is selected (OpenRouter), what is missing."""
    from maxxing import engines, providers
    installed = version()
    model = engines.settings_of(cfg, "codex")["model"]
    via = engines.provider_of(model)
    ok = (providers.connected(cfg, via) if via else (signed_in() or providers.connected(cfg, "openai")))
    return {"installed": installed, "pinned": PIN, "signed_in": signed_in(),
            "needs": [n for n, missing in (("install", not installed), ("signin" if not via else "key", not ok))
                      if missing]}


def login_device(timeout: float = 900) -> subprocess.Popen:
    """`codex login --device-auth` (ChatGPT plan on a server without a browser): the caller reads the URL and the code
    from its output and waits for it to end."""
    b = binary()
    if not b:
        raise FileNotFoundError("Codex is not installed")
    return subprocess.Popen([b, "login", "--device-auth"], env=env_for(dict(os.environ)), stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, text=True, start_new_session=True)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
