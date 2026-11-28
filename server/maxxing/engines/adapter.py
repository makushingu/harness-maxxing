"""The shared half of every engine adapter (docs/dev/ENGINES.md, "Adding another engine").

An adapter takes the flags and stdin of `claude -p` and prints Claude Code's stream-json events, driving its own
CLI once per user message. What is the same for every engine lives here: argument parsing, the thread map, the
stdin reader (messages, interrupts), the main loop (init / result events, the thread's running cost, a lost thread,
Stop), the engine's process (sandbox, its own process group, a reliable interrupt), the errors of its stderr, the
memory files Claude Code would load, the MCP servers given, the npm install and the version.

An engine module (`engines/<id>.py`) gives `ID`, `LABEL`, `PIN`, `ADAPTER_VERSION`, `WINDOW`, `API_DOMAINS`,
`home()`, `binary()`, `version()`, `model_of(o)`, `setup(o, cwd, tid) -> (env, servers)`, a `Turn` subclass
(`argv`, `on`) and optionally `thread_alive(thread)`, `cleanup(tid)`; its `main(argv)` is `adapter.main(argv, module)`.

Stdlib only (the runner and the adapters run without the server's dependencies).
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

from maxxing.engines import mcp_bridge, sandbox

# Flags of `claude -p` that take a value (the others are switches): read so their value is never taken as a prompt.
WITH_VALUE = {"--output-format", "--input-format", "--model", "--session-id", "--resume", "-r", "--permission-mode",
              "--settings", "--tools", "--system-prompt", "--append-system-prompt", "--mcp-config",
              "--permission-prompt-tool", "--max-budget-usd", "--effort", "--allowedTools", "--allowed-tools",
              "--disallowedTools", "--disallowed-tools", "--add-dir", "--agents", "--fallback-model"}
MULTI = {"--mcp-config", "--add-dir"}
GRACE_S = 3.0                         # an interrupted engine has this long to end its turn before its group is killed
LOST = "No conversation found with session ID: {tid}"   # what Claude Code says: the runner starts a new thread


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


def load_json(v: str | None) -> dict:
    """A JSON object given inline or as a file path ({} when neither)."""
    if not v:
        return {}
    try:
        return json.loads(v) if v.lstrip().startswith("{") else json.loads(Path(v).read_text())
    except (OSError, ValueError):
        return {}


def user_text(line: str) -> str | None:
    """The text of a stream-json user message, None for anything else."""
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


def budget_of(o: dict) -> float | None:
    """An agent's budget left for this turn (`--max-budget-usd`), None = no limit."""
    try:
        return float(o.get("--max-budget-usd") or 0) or None
    except ValueError:
        return None


# -- memory and MCP servers --------------------------------------------------------------------------------------

IMPORT = re.compile(r"^@(\S+)\s*$", re.M)


def imported_files(cwd: str) -> list[str]:
    """The files the folder's CLAUDE.md imports (`@memory.md` lines): Claude Code reads them, other engines do not."""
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


def translate(raw: dict) -> dict:
    """Claude Code's server configs -> {name: {type: remote, url, headers} | {type: local, command: [..], environment}}
    (OpenCode's own format, read by every adapter)."""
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


def servers_of(o: dict, cwd: str, engine: str) -> dict:
    """The MCP servers given to the engine (engines/mcp_bridge.py: Harness's own, those of Settings -> MCP), minus
    those an agent may not use, translated (`translate`). The ones to reconnect are kept in o["_mcp_stale"]."""
    if "_mcp" not in o:
        raw, o["_mcp_stale"] = mcp_bridge.servers(o, cwd, engine)
        o["_mcp"] = translate(raw)
    out = dict(o["_mcp"])
    for name in (o.get("_walls") or {}).get("mcp_off") or []:
        out.pop(name, None)
    relay = o.get("_relay")
    if relay is not None:                     # walled: its local servers run outside, as Claude Code runs them
        for name, s in list(out.items()):
            if s.get("type") == "local" and s.get("command"):
                out[name] = {"type": "local", "command": relay.add_mcp(name, s["command"], s.get("environment"))}
    return out


# -- output ----------------------------------------------------------------------------------------------------

EMIT = threading.Lock()


def emit(ev: dict) -> None:
    with EMIT:
        sys.stdout.write(json.dumps(ev) + "\n")
        sys.stdout.flush()


def init_event(eng, tid: str, model: str, cwd: str, servers: set[str]) -> dict:
    return {"type": "system", "subtype": "init", "cwd": cwd, "session_id": tid, "model": model or eng.ID,
            "tools": [],
            "mcp_servers": [{"name": s, "status": "connected", "source": "harness"} for s in sorted(servers)],
            "permissionMode": "bypassPermissions", "apiKeySource": "env", "engine": eng.ID,
            "claude_code_version": f"{eng.ID}-adapter {eng.ADAPTER_VERSION} ({eng.LABEL} {eng.PIN})"}


def result_event(eng, turn: "Turn", total: float, t0: float) -> dict:
    """Claude Code's result: `total_cost_usd` and `costUSD` = the thread's running total (Harness takes the
    difference), `usage` = this turn's tokens, `contextWindow` = the model's."""
    ok = not turn.errors and not turn.interrupted
    sub = "success" if ok else "error_max_budget_usd" if turn.over_budget else "error_during_execution"
    model = turn.real_model or turn.model or eng.ID
    u = turn.usage
    r = {"type": "result", "subtype": sub, "is_error": not ok, "duration_ms": int((time.time() - t0) * 1000),
         "num_turns": turn.steps, "result": turn.text, "stop_reason": "end_turn" if ok else None,
         "session_id": turn.tid, "total_cost_usd": round(total, 6), "usage": dict(u),
         "modelUsage": {model: {"inputTokens": u["input_tokens"], "outputTokens": u["output_tokens"],
                                "cacheReadInputTokens": u["cache_read_input_tokens"],
                                "cacheCreationInputTokens": u["cache_creation_input_tokens"],
                                "costUSD": round(total, 6), "contextWindow": turn.window or eng.WINDOW}},
         "permission_denials": [], "engine": eng.ID}
    if turn.errors:
        r["errors"] = turn.errors
    return r


def error_result(tid: str, err: str, result: str | None = None) -> dict:
    return {"type": "result", "subtype": "error_during_execution", "is_error": True,
            "result": err if result is None else result, "errors": [err], "session_id": tid}


# -- threads ---------------------------------------------------------------------------------------------------

class Threads:
    """Harness thread id -> {thread: the engine's own id, cost: running total in dollars, ...}. Locked file, atomic
    writes (several sessions run at once)."""

    def __init__(self, path: Path) -> None:
        self.path = path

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

    def get(self, tid: str) -> dict:
        try:
            d = (json.loads(self.path.read_text()) or {}).get(tid) or {}
        except (OSError, ValueError):
            return {}
        if d.get("ses") and not d.get("thread"):          # OpenCode's map before the shared adapter
            d["thread"] = d["ses"]
        return d

    def set(self, tid: str, **fields) -> None:
        def fn(d: dict) -> None:
            d[tid] = {**(d.get(tid) or {}), **fields, "at": time.time()}
        self._edit(fn)

    def drop(self, tid: str) -> None:
        self._edit(lambda d: d.pop(tid, None))


# -- the engine's process ----------------------------------------------------------------------------------------

def _child() -> None:
    """Its own process group (an interrupt reaches only it) that dies with the adapter (SIGKILL by the runner)."""
    os.setsid()
    try:
        ctypes.CDLL(None, use_errno=True).prctl(1, signal.SIGKILL)   # PR_SET_PDEATHSIG
    except (OSError, AttributeError):
        pass


def _descendants(pid: int) -> list[int]:
    kids: dict[int, list[int]] = {}
    for d in os.listdir("/proc"):
        if not d.isdigit():
            continue
        try:
            stat = Path(f"/proc/{d}/stat").read_text()
            ppid = int(stat[stat.rindex(")") + 2:].split()[1])
        except (OSError, ValueError, IndexError):
            continue
        kids.setdefault(ppid, []).append(int(d))
    out, todo = [], [pid]
    while todo:
        p = todo.pop()
        out.append(p)
        todo += kids.get(p, [])
    return out


def engine_pids(proc: subprocess.Popen, binary: str) -> list[int]:
    """The engine's own process: `proc` itself, or the one running `binary` inside the sandbox (bubblewrap, its
    init, the seccomp step and socat are in between and must not be the ones signalled)."""
    real = os.path.realpath(binary)
    out = []
    for p in _descendants(proc.pid):
        try:
            argv = Path(f"/proc/{p}/cmdline").read_bytes().split(b"\0")[:3]
        except OSError:
            continue
        if any(a and os.path.realpath(a.decode(errors="replace")) == real for a in argv):
            out.append(p)
    return out[:1]


ERROR_LINE = re.compile(r"\b(error|fatal|panicked|denied|refused|unauthorized|forbidden)\b", re.I)


def stderr_error(lines: list[str]) -> str:
    """What the engine said before failing: its error lines (`Error: ...`, `ERROR codex_core: ...`), else its last
    lines without the warnings."""
    lines = [ln.strip() for ln in lines if ln.strip() and not ln.strip().upper().startswith("WARN")]
    keep = [ln for ln in lines if ERROR_LINE.search(ln)] or lines
    return "\n".join(keep[-10:])[-2000:]


class Turn:
    """One user message run by the engine's CLI; its events translated as they come (`on`). A subclass gives
    `argv(binary)` and `on(ev)`; `LOST` = what its CLI says on stderr when the thread to resume is gone."""

    STOP_SIGNAL = signal.SIGINT
    LOST: re.Pattern | None = None

    def __init__(self, eng, o: dict, tid: str, thread: str | None, model: str, prompt: str, cwd: str,
                 servers: set[str]):
        self.eng, self.o, self.tid, self.thread, self.model = eng, o, tid, thread, model
        self.prompt, self.cwd, self.servers = prompt, cwd, servers
        self.real_model = ""                  # the model that answered, when the engine says
        self.window = 0                       # its context window, when the engine says
        self.text = ""
        self.cost = 0.0                       # this turn's
        self.usage = {"input_tokens": 0, "output_tokens": 0, "cache_read_input_tokens": 0,
                      "cache_creation_input_tokens": 0}
        self.errors: list[str] = []
        self.stderr: list[str] = []
        self.proc: subprocess.Popen | None = None
        self.binary = ""
        self.interrupted = False
        self.steps = 0
        self.budget = budget_of(o)
        self.over_budget = False
        self.started = False                  # the engine printed something: the thread is there
        self.lost = False                     # the engine said the thread to resume is gone
        self.on_start = None                  # set by main: prints the init event (once)

    # what a subclass gives
    def argv(self, binary: str) -> list[str]:
        raise NotImplementedError

    def on(self, ev: dict) -> None:
        raise NotImplementedError

    def done(self) -> None:
        """After the engine ended (flush what is held, read final figures)."""

    # the shared part
    def start(self) -> None:
        if not self.started:
            self.started = True
            if self.on_start:
                self.on_start()

    def spend(self, cost: float) -> None:
        """This turn's cost so far: past the agent's budget, the turn stops (as Claude Code does)."""
        self.cost = cost
        if self.budget is not None and cost >= self.budget and not self.over_budget:
            self.over_budget = True
            self.interrupt()

    def run(self, binary: str, env: dict[str, str]) -> None:
        if self.interrupted:                  # cut short before it started: nothing to run
            return
        self.binary = binary
        self.proc = sandbox.popen(self.argv(binary), self.o, [str(self.eng.home())], self.eng.API_DOMAINS,
                                  cwd=self.cwd, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                  stderr=subprocess.PIPE, text=True, preexec_fn=_child)
        if self.interrupted:                  # the interrupt came while it was starting
            self.interrupt()
        try:
            self.proc.stdin.write(self.prompt)
            self.proc.stdin.close()
        except OSError:
            pass
        t = threading.Thread(target=lambda: self.stderr.extend(self.proc.stderr.readlines()), daemon=True)
        t.start()
        for line in self.proc.stdout:
            try:
                ev = json.loads(line)
            except ValueError:
                continue
            if isinstance(ev, dict):
                self.start()
                self.on(ev)
        self.proc.wait()
        t.join(2)
        self.done()
        rc = self.proc.returncode
        if rc and not self.interrupted:
            said = stderr_error(self.stderr)
            if not self.started and self.thread and self.LOST and self.LOST.search(said):
                self.lost = True
                return
            if not self.errors:
                self.errors.append(said or f"{self.eng.LABEL} exited with code {rc}")

    def interrupt(self) -> None:
        """Cut the turn short: the stop signal to the engine itself (it ends its turn and keeps its thread), its whole
        group killed if it is still there after GRACE_S."""
        self.interrupted = True
        p = self.proc
        if p is None or p.poll() is not None:
            return
        pids = engine_pids(p, self.binary) if sys.platform.startswith("linux") else [p.pid]
        try:
            if pids:
                for pid in pids:
                    os.kill(pid, self.STOP_SIGNAL)
            else:                             # not started yet inside its sandbox: nothing to keep
                os.killpg(p.pid, signal.SIGTERM)
        except OSError:
            pass

        def hard() -> None:
            time.sleep(GRACE_S)
            if p.poll() is None:
                try:
                    os.killpg(p.pid, signal.SIGKILL)
                except OSError:
                    pass
        threading.Thread(target=hard, daemon=True).start()


# -- main ------------------------------------------------------------------------------------------------------

def main(argv: list[str], eng) -> int:
    """The adapter of the engine module `eng` (docs/dev/ENGINES.md, "The engine protocol")."""
    o = parse(argv)
    if "--version" in o["flags"] or "-v" in o["flags"]:
        print(f"{eng.ID}-adapter {eng.ADAPTER_VERSION} ({eng.LABEL} {eng.version() or 'not installed'})")
        return 0
    stream_in = o.get("--input-format") == "stream-json"
    stream_out = o.get("--output-format") == "stream-json"
    resume = o.get("--resume") or o.get("-r")
    tid = resume or o.get("--session-id") or f"oneshot-{time.time_ns()}"

    def fail(err: str, result: str | None = None) -> int:
        sys.stderr.write(err + "\n")
        if stream_out:
            emit(error_result(tid, err, result))
        return 1

    b = eng.binary()
    if not b:
        return fail(f"{eng.LABEL} is not installed: Settings -> Engine -> {eng.LABEL} -> Install "
                    f"(or `maxxing engines install {eng.ID}`).")
    threads = Threads(eng.home() / "threads.json")
    cwd = os.getcwd()
    known = threads.get(tid)
    thread = known.get("thread")
    alive = getattr(eng, "thread_alive", None)
    if resume and thread and alive and not alive(thread):
        threads.drop(tid)                     # gone on the engine's side: Harness starts a new one and catches up
        thread = None
    if resume and not thread:
        return fail(LOST.format(tid=tid), "")
    if o.get("--session-id") and thread:
        sys.stderr.write(f"Error: Session ID {tid} is already in use.\n")
        return 1
    model = eng.model_of(o)
    err = sandbox.prepare(o)
    if err:
        return fail(err)
    if not getattr(eng, "TOOL_RULES", True):  # no rules of its own: "Protect the secrets" hides the files instead
        hidden = sandbox.protected(o)
        if o["_walls"] is not None:
            o["_walls"]["deny_read"] = list(dict.fromkeys(list(o["_walls"].get("deny_read") or []) + hidden))
        elif hidden and not sandbox.available():
            o["_walls"] = sandbox.light(hidden)
    relay = sandbox.make_relay(o, cwd)        # before its config: its MCP servers are pointed at it
    env, servers = eng.setup(o, cwd, tid)
    if relay is not None:
        relay.use_env(env)
        import atexit
        atexit.register(relay.close)
    total = float(known.get("cost") or 0.0)
    messages: list = []
    cond = threading.Condition()
    current: list[Turn] = []
    eof, stopping = threading.Event(), threading.Event()

    def reader() -> None:
        for line in sys.stdin:
            try:
                ev = json.loads(line)
            except ValueError:
                continue
            if isinstance(ev, dict) and ev.get("type") == "control_request":
                if (ev.get("request") or {}).get("subtype") == "interrupt" and current:
                    current[-1].interrupt()
                emit({"type": "control_response", "response": {"subtype": "success",
                                                               "request_id": ev.get("request_id")}})
                continue
            text = user_text(line)
            if text is not None:
                with cond:
                    messages.append(text)
                    cond.notify()
        eof.set()
        with cond:
            cond.notify()

    def stop(_sig, _frm) -> None:             # Stop: the running turn ends (its thread kept), then we exit
        stopping.set()
        running = [t for t in current if t.proc is not None and t.proc.poll() is None]
        if not running:
            raise SystemExit(143)
        for t in running:
            t.interrupt()
        threading.Timer(GRACE_S + 1, lambda: os._exit(143)).start()
    signal.signal(signal.SIGTERM, stop)

    if stream_in and o["prompt"] is None:
        threading.Thread(target=reader, daemon=True).start()
    else:
        messages.append(o["prompt"] if o["prompt"] is not None else
                        (sys.stdin.read() if not sys.stdin.isatty() else ""))
        eof.set()

    rc = 0
    try:
        while True:
            with cond:
                while not messages and not eof.is_set():
                    cond.wait()
                if not messages:
                    return rc
                prompt = messages.pop(0)
            t0 = time.time()
            turn = eng.Turn(eng, o, tid, thread, model, prompt, cwd, servers)
            if stream_out:
                turn.on_start = lambda turn=turn: emit(init_event(eng, tid, turn.real_model or model, cwd, servers))
            current[:] = [turn]
            turn.run(b, env)
            if turn.lost:                     # the engine lost the thread: said like Claude Code, no init printed
                threads.drop(tid)
                return fail(LOST.format(tid=tid), "")
            turn.start()                      # an engine that failed before printing anything: init, then result
            thread = turn.thread or thread
            total += turn.cost
            if thread and not tid.startswith("oneshot-"):
                threads.set(tid, thread=thread, cost=round(total, 6), cwd=cwd, model=turn.real_model or model)
            r = result_event(eng, turn, total, t0)
            if stream_out:
                emit(r)
            elif o.get("--output-format") == "json":
                print(json.dumps(r))
            else:
                print(turn.text)
            rc = 0 if not r["is_error"] or (turn.interrupted and not turn.over_budget) else 1
            if stopping.is_set():
                return 143
            if not stream_in:
                return rc
    finally:
        cleanup = getattr(eng, "cleanup", None)
        if cleanup:
            cleanup(tid)


# -- install ---------------------------------------------------------------------------------------------------

def machine() -> tuple[str, str]:
    """(system, arch) as npm names them: linux / darwin / win32, x64 / arm64."""
    system = {"Linux": "linux", "Darwin": "darwin", "Windows": "win32"}.get(platform.system(), "linux")
    arch = {"x86_64": "x64", "amd64": "x64", "aarch64": "arm64",
            "arm64": "arm64"}.get(platform.machine().lower(), "x64")
    return system, arch


def npm_install(eng, pkg: str, version: str) -> tuple[bool, str]:
    """Install one npm package (the engine's binary for this platform) under <home>/npm, no install scripts."""
    import shutil
    npm = shutil.which("npm")
    if not npm:
        return False, f"npm not found (Node.js is needed to download {eng.LABEL})"
    d = eng.home() / "npm"
    d.mkdir(parents=True, exist_ok=True)
    p = subprocess.run([npm, "install", "--prefix", str(d), "--no-save", "--ignore-scripts", "--no-audit",
                        "--no-fund", pkg], capture_output=True, text=True, timeout=900)
    if p.returncode or not eng.binary():
        return False, (p.stderr or p.stdout or "npm install failed").strip()[-800:]
    return True, version


def version_of(binary: str | None) -> str | None:
    """`<binary> --version` -> its x.y.z."""
    if not binary:
        return None
    try:
        out = subprocess.run([binary, "--version"], capture_output=True, text=True, timeout=30).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return None
    m = re.search(r"(\d+\.\d+\.\d+\S*)", out)
    return m.group(1) if m else (out or None)


def safe_name(tid: str) -> str:
    """A thread id as a file name."""
    return re.sub(r"[^A-Za-z0-9_-]", "_", tid)[:80]
