"""The shared half of every helper engine (docs/dev/ENGINES.md, "Adding another engine").

A helper is a small program of ours that drives an engine's CLI once per user message and speaks Harness's own
protocol (engines/contract.py), never another CLI's: `python -m maxxing.engines.<id>`.

    stdin   JSON lines: {"cmd": "start", "spec": TurnSpec} first, then {"cmd": "message", "text"} (one message = one
            turn of the CLI; written while a turn runs, added to that turn when the engine's Turn can: `inject`),
            {"cmd": "interrupt"} (stop the running step, keep the process and the thread: the next message goes on),
            {"cmd": "answer", ...} (the answer to an `ask` event: reserved, no helper engine asks today - an engine
            that asks does it through Harness's approval server, engines/acp.py - the helper says so with an error
            event instead of ignoring it). A field of the start command that this version does not know ends the
            process with an error naming it (a dropped field would be a dropped restriction). End of
            input = finish the running turn, then exit.
    stdout  Harness events, one JSON line each (contract.ev / tool_use / result): per turn `init` when the CLI really
            started, then assistant / thinking / tool_use / tool_result / usage / note, and exactly one `result`.
    stderr  what the CLI said; before any event, a fixed marker line tells why the process cannot go on:
            MARKER_LOST (the thread to go on with is gone) or MARKER_EXISTS (the new thread already exists), and the
            exit code is not 0 - `HelperEngine.start_failure` reads them, the runner starts a new thread or goes on in
            the existing one. SIGTERM = stop the running turn (its thread kept) and exit 143.
    --version prints the helper's and the CLI's version.

What is the same for every engine lives here: the start command, the thread map (`Threads`), the message loop (init /
result events, a lost thread, Stop, the budget), the engine's process (the walls of engines/sandbox.py, its own
process group, a reliable interrupt), the errors of its stderr, the memory files Claude Code would load, the MCP
servers given, the npm install and the version, and the driver (`HelperEngine`: argv, environment, start command).

An engine module (`engines/<id>.py`) gives `ID`, `LABEL`, `PIN`, `ADAPTER_VERSION`, `WINDOW`, `COST_KIND`,
`API_DOMAINS`, `home()`, `binary()`, `version()`, `model_of(spec)`, `setup(run) -> env`, a `Turn` subclass (`argv`,
`on`), `class Driver(HelperEngine)` (`id`, `label`, `enforces()`), and optionally `thread_alive(thread)`,
`cleanup(run)`; its `main(argv)` is `helper.main(argv, module)`.

Stdlib only (the runner imports the drivers; the helpers run without the server's dependencies).
"""
from __future__ import annotations

import ctypes
import fcntl
import json
import math
import os
import platform
import re
import signal
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

from maxxing.engines import contract, mcp_bridge, sandbox

STDERR_KEEP = 2000                    # lines of the engine's stderr kept (the last ones tell why it failed)
GRACE_S = 3.0                         # an interrupted engine has this long to end its turn before its group is killed
MARKER_LOST = "harness: thread lost"          # stderr, before any event: the thread to go on with is gone
MARKER_EXISTS = "harness: thread exists"      # stderr, before any event: the new thread already exists


# -- driver -----------------------------------------------------------------------------------------------------

class HelperEngine(contract.Engine):
    """The driver of an engine run by a helper. A subclass gives `id`, `label` and what differs (`enforces`)."""

    def launch(self, spec: contract.TurnSpec) -> contract.LaunchPlan:
        """The helper's process: `engines.command(id)`, the start command as its first line, the environment of the
        turn - the server's, the vault keys the turn may see, the session's own variables and the one key selected
        for the provider of its model (providers.engine_env; "" removes: never Claude Code's own sign-in)."""
        from maxxing import config, engines, providers
        from maxxing.sessions import spawn
        env = spawn.base_env()
        env.update(spawn.vault_env(keys=spec.keys, path=spec.path))
        env.update({str(k): str(v) for k, v in spec.env.items() if spawn.ENV_NAME_RE.match(str(k))})
        for k, v in providers.engine_env(config.load_config(), self.id, spec.model, agent=spec.agent).items():
            if v:
                env[k] = v
            else:
                env.pop(k, None)
        return contract.LaunchPlan(argv=list(engines.command(self.id)), env=env, cwd=spec.cwd,
                                   first=contract.cmd_start(spec))

    def fork_ask(self, thread: str, question: str, *, cwd: str, model: str = "",
                 policy: "contract.Policy | None" = None, env_extra: dict | None = None, keys=None, path: str = "",
                 timeout: float = 120, tools_off: list[str] | None = None, budget_usd: float | None = None) -> dict:
        """The side question (CAPS aside): an ephemeral turn in plan mode on a copy of Harness's thread `thread`
        (`TurnSpec.fork`: the engine's module copies it and its Turn opens the copy; the thread is never written).
        `cost` is the question's own (helper engines report each turn's cost, not a thread's running total)."""
        spec = contract.TurnSpec(session="aside", cwd=cwd, path=path, model=model, mode="plan", ephemeral=True,
                                 stream=False, fork=thread, mcp_strict=True, policy=policy or contract.Policy(),
                                 tools_off=list(tools_off or []), budget_usd=budget_usd, env=dict(env_extra or {}),
                                 keys=keys)
        return self.run_once(spec, question, timeout)

    def start_failure(self, rc: int, stderr: str, errors: list[str]) -> str:
        if MARKER_EXISTS in stderr:
            return "thread_exists"
        return "thread_lost" if MARKER_LOST in stderr else ""

    def enforces(self, walled: bool = True) -> dict[str, str]:
        """Walls for everything a Policy shapes (engines/sandbox.py), the helper for the budget; no guard, no
        pre-approvals (these engines never ask). These engines have no rules of their own: outside the Sandbox (no
        walls) nothing of the policy is applied."""
        if not walled:
            return {k: "none" for k in contract.ENFORCE_KEYS} | {"budget": "helper"}
        return {"walled": "walls", "hidden": "walls", "read_only": "walls", "network": "walls", "deny": "walls",
                "allow": "none", "guard": "none", "budget": "helper"}

    NEEDS = {"install": ("it is not installed", "Settings -> Engine -> Install, or `maxxing engines install {id}`"),
             "key": ("no key is selected for the provider of its model", "Settings -> Providers"),
             "signin": ("it is not signed in", "Settings -> Engine -> Sign in")}

    def account(self) -> dict:
        """From the module's own state (`info(cfg, keys)`: what it `needs`)."""
        from maxxing import config, engines, vault
        mod = engines.module(self.id)
        try:
            keys = set(vault.exposed_env())
            info = mod.info(config.load_config(), keys) if hasattr(mod, "info") else {}
        except Exception as e:  # noqa: BLE001 - said, not hidden
            return {"ok": False, "method": "", "error": f"its state cannot be read ({e})"[:200], "detail": "",
                    "ends": "", "fix": ""}
        needs = [n for n in info.get("needs") or []]
        if not needs:
            return {"ok": True, "method": "signed in" if info.get("signed_in") else "API key", "error": "",
                    "detail": str(info.get("installed") or ""), "ends": "", "fix": ""}
        why, fix = self.NEEDS.get(needs[0], (needs[0], "Settings -> Engine"))
        return {"ok": False, "method": "", "error": why, "detail": "", "ends": "", "fix": fix.format(id=self.id)}

    def unenforceable(self, tools_off: list[str], deny: list[str]) -> list[str]:
        """Walls can forbid writing, the web and an MCP server as a whole, and keep files out of reach - not one
        command or one site among others."""
        return sandbox.unenforceable(tools_off, deny)


# -- the run ----------------------------------------------------------------------------------------------------

@dataclass
class Run:
    """What a helper process derives from its start command and keeps for all its turns."""
    eng: object                           # the engine module
    spec: contract.TurnSpec
    cwd: str
    tid: str                              # Harness's thread (key of Threads); "oneshot-..." for an ephemeral turn
    model: str
    box: sandbox.Box = field(default_factory=sandbox.Box)
    servers: dict | None = None           # the MCP servers the engine gets (servers_of)
    stale: list = field(default_factory=list)    # servers to reconnect (mcp_bridge.note)


# -- memory and MCP servers --------------------------------------------------------------------------------------

IMPORT = re.compile(r"^@(\S+)\s*$", re.M)


IMPORT_MAX = 400_000                  # bytes of one imported file


def _roots(cwd: str) -> list[str]:
    roots = [os.path.realpath(cwd)]
    try:
        from maxxing import config
        roots.append(os.path.realpath(config.workspace()))
    except Exception:  # noqa: BLE001 - no config: the turn's folder only
        pass
    return roots


def own_text(path: str, cwd: str, policy: "contract.Policy | None" = None) -> str | None:
    """The text of the folder's CLAUDE.md, read OUTSIDE the walls: only when the turn itself could read it (as an
    import: inside the workspace or the turn's folder, links resolved, not hidden nor forbidden) and it is a regular
    file (never a FIFO or a device a turn put there), its first IMPORT_MAX bytes. None: not read."""
    real = os.path.realpath(path)
    if not sandbox._under(real, _roots(cwd)) or sandbox.unreadable(path, policy):
        return None
    return read_import(real)    # the file opened must still be `real`: a folder above swapped for a link leads nowhere


def imported_files(cwd: str, policy: "contract.Policy | None" = None) -> list[str]:
    """The files the folder's CLAUDE.md imports (`@memory.md` lines): Claude Code reads them, other engines do not.
    A helper reads them OUTSIDE the engine's walls and gives their text to the model, so an import is followed only
    when the turn itself could read the file: a regular file inside the workspace or the turn's folder (links
    resolved), that the turn's `policy` neither hides nor forbids to read (`sandbox.unreadable`). The others are
    left out and named on stderr."""
    out: list[str] = []
    md = Path(cwd) / "CLAUDE.md"
    text = own_text(str(md), cwd, policy)
    if text is None:
        return out
    roots = _roots(cwd)
    for rel in IMPORT.findall(text):
        try:
            p = str((md.parent / os.path.expanduser(rel)).resolve())
        except (OSError, RuntimeError, ValueError):     # a link loop, a name the system refuses (changed meanwhile)
            continue
        try:
            ok = (os.path.isfile(p) and os.path.getsize(p) <= IMPORT_MAX and sandbox._under(p, roots)
                  and not sandbox.unreadable(p, policy))
        except OSError:
            ok = False
        if not ok:
            if os.path.lexists(p):
                sys.stderr.write(f"harness: import not followed (outside the workspace, hidden or too large): {rel}\n")
            else:                                  # renamed or deleted: named too, as the docstring promises
                sys.stderr.write(f"harness: import not found: {rel}\n")
            continue
        if p not in out:
            out.append(p)
    return out


def read_import(p: str) -> str | None:
    """The text of a file imported_files() kept, or None. `p` was checked with its links resolved, but it may have
    changed since: never through a link (O_NOFOLLOW, and the file opened must still be `p` itself, so a folder above
    swapped for a link leads nowhere), only a regular file (O_NONBLOCK: a pipe never blocks), at most IMPORT_MAX."""
    import stat
    try:
        fd = os.open(p, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    except OSError:
        return None
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            return None
        if os.path.isdir("/proc/self/fd") and os.readlink(f"/proc/self/fd/{fd}") != p:
            return None
        data = b""
        while len(data) < IMPORT_MAX:
            chunk = os.read(fd, IMPORT_MAX - len(data))
            if not chunk:
                break
            data += chunk
        return data.decode(errors="replace")
    except OSError:
        return None
    finally:
        os.close(fd)


def translate(raw: dict) -> dict:
    """The contract's server configs -> {name: {type: remote, url, headers} | {type: local, command: [..], environment}}
    (OpenCode's own format, read by every helper)."""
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


def servers_of(run: Run) -> dict:
    """The MCP servers given to the engine (engines/mcp_bridge.py: Harness's own, those of Settings -> MCP), minus
    those an agent may not use, translated (`translate`). The ones to reconnect are kept in run.stale; the remote
    ones in run.box.mcp (their hosts are let through the proxy). None for an ephemeral turn."""
    if run.servers is None:
        if run.spec.ephemeral:
            run.servers = {}
            return run.servers
        raw, run.stale = mcp_bridge.servers(run.spec, run.cwd, run.eng.ID)
        base = translate(raw)
        run.box.mcp = base
        out = dict(base)
        relay = run.box.relay
        if relay is not None:                 # walled: its local servers run outside, as Claude Code runs them
            for name, s in list(out.items()):
                if s.get("type") == "local" and s.get("command"):
                    out[name] = {"type": "local", "command": relay.add_mcp(name, s["command"], s.get("environment"))}
        run.servers = out
    return run.servers


def instructions(run: Run) -> str:
    """What the model must know and an engine does not load by itself: the folder's CLAUDE.md, the files it imports
    (only those the turn may read), the turn's own instructions, the skills and the MCP servers to reconnect. An
    ephemeral turn gets only its own instructions (no memory, no skills). For an engine that reads its
    instructions from one file or one field."""
    from maxxing.engines import skills
    spec, cwd = run.spec, run.cwd
    parts: list[str] = []
    if not spec.ephemeral:
        own = own_text(str(Path(cwd) / "CLAUDE.md"), cwd, spec.policy)     # (not a file the turn may not read)
        if own is not None:
            parts.append(own)
        for f in imported_files(cwd, spec.policy):
            text = read_import(f)                                # never through a link put there since the check
            if text is not None:
                parts.append(f"<!-- {f} -->\n" + text)
    parts += [x for x in (spec.instructions, spec.system) if x]
    if not spec.ephemeral:
        parts.append(skills.catalogue(cwd))
        servers_of(run)
        parts.append(mcp_bridge.note(run.stale, run.eng.LABEL))
    return "\n\n".join(p.strip() for p in parts if p and p.strip())


def node_version(node: str | None) -> tuple[int, ...]:
    """(major, minor, patch) of a Node.js program; () when it cannot be run."""
    if not node:
        return ()
    try:
        out = subprocess.run([node, "--version"], capture_output=True, text=True, timeout=30).stdout
    except (OSError, subprocess.SubprocessError):
        return ()
    m = re.search(r"(\d+)\.(\d+)\.(\d+)", out)
    return tuple(int(x) for x in m.groups()) if m else ()


# -- output ----------------------------------------------------------------------------------------------------

EMIT = threading.Lock()


def emit(ev: dict) -> None:
    """Say one event: `v` stamped when missing, and a line on stderr (never silence) when it is not a valid event of
    the contract - the runner drops what it cannot read, so it is not sent."""
    ev = {"v": contract.VERSION, **ev} if isinstance(ev, dict) else ev
    why = contract.check(ev)
    if why:
        sys.stderr.write(f"harness: event dropped, not a valid {contract.VERSION}-event ({why}): "
                         f"{json.dumps(ev, default=str)[:300]}\n")
        sys.stderr.flush()
        return
    with EMIT:
        sys.stdout.write(json.dumps(ev) + "\n")
        sys.stdout.flush()


# -- threads ---------------------------------------------------------------------------------------------------

class Threads:
    """Harness thread id -> {thread: the engine's own id, cwd, model, at}. Locked file, atomic writes (several
    sessions run at once)."""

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
        if d.get("ses") and not d.get("thread"):          # an older map of OpenCode: its key was `ses`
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
    """Its own process group (an interrupt reaches only it) that dies with the helper (SIGKILL by the runner)."""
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

    def __init__(self, run: Run, thread: str | None, prompt: str):
        self.run, self.spec, self.eng = run, run.spec, run.eng
        self.thread, self.model, self.prompt, self.cwd = thread, run.model, prompt, run.cwd
        self.real_model = ""                  # the model that answered, when the engine says
        self.window = 0                       # its context window, when the engine says
        self.text = ""                        # the last answer
        self.cost = 0.0                       # this turn's
        self.usage = contract.usage()         # this turn's tokens
        self.errors: list[str] = []
        self.stderr: list[str] = []
        self.proc: subprocess.Popen | None = None
        self.binary = ""
        self.interrupted = False
        self.finished = False                 # the CLI printed its own end of turn (a subclass sets it in `on`)
        self.budget = self.spec.budget_usd or None
        self.over_budget = False
        self.started = False                  # the engine printed something: the thread is there
        self.lost = False                     # the engine said the thread to resume is gone
        self.broken = False                   # its output could not be read: killed, the turn ends as an error

    # what a subclass gives
    def argv(self, binary: str) -> list[str]:
        raise NotImplementedError

    def on(self, ev: dict) -> None:
        raise NotImplementedError

    def done(self) -> None:
        """After the engine ended (flush what is held, read final figures)."""

    def feed(self) -> None:
        """What the engine reads on its stdin once started: the message, then the end of input. An engine that
        talks both ways (a JSON-RPC agent: engines/acp.py) writes its first request here and keeps the pipe."""
        self.proc.stdin.write(self.prompt)
        self.proc.stdin.close()

    def seen(self, ev: dict) -> None:
        """One JSON line of the engine. By default it proves the engine started (`init`), then it is translated."""
        self.start()
        self.on(ev)

    # the shared part
    def start(self) -> None:
        """The `init` event, once: the CLI really started (or failed after saying something)."""
        if not self.started:
            self.started = True
            emit(contract.ev("init", model=self.real_model or self.model or self.eng.ID, cwd=self.cwd,
                             engine=self.eng.ID))

    def spend(self, cost: float) -> None:
        """This turn's cost so far: past the agent's budget, the turn stops. A cost that is not a finite number (a
        price row gone wrong) is no cost, and under a budget it stops the turn: NaN never reaches the budget."""
        bad = not isinstance(cost, (int, float)) or not math.isfinite(cost)
        self.cost = 0.0 if bad else cost
        if self.budget is not None and (bad or cost >= self.budget) and not self.over_budget:
            self.over_budget = True
            self.interrupt()

    def cost_kind(self) -> str:
        """`reported` (dollars said by the engine), `estimated` (computed from tokens: none when the model is not
        priced), per the engine's COST_KIND."""
        kind = getattr(self.eng, "COST_KIND", "none")
        return "none" if kind == "estimated" and not self.cost else kind

    def result(self, started: float) -> dict:
        """The turn's `result` event."""
        ok = not self.errors and not self.interrupted
        stop = ("done" if ok else "budget" if self.over_budget else "error" if self.errors else "interrupted")
        kind = self.cost_kind()
        return contract.result(ok, stop_reason=stop, cost_usd=self.cost if kind != "none" else None, cost_kind=kind,
                               usage=dict(self.usage), model=self.real_model or self.model or self.eng.ID,
                               duration_ms=int((time.time() - started) * 1000),
                               context_window=self.window or getattr(self.eng, "WINDOW", 0), final_text=self.text,
                               errors=self.errors)

    def run_cli(self, binary: str, env: dict[str, str]) -> None:
        if self.interrupted:                  # cut short before it started: nothing to run
            return
        self.binary = binary
        # bytes in, decoded here: a CLI that prints a broken character must not end the turn (errors="replace")
        # its home is read only in the walls but its running data; its thread's home (thread_home) is its own
        own = [str(self.eng.home())]
        mine = self.eng.home() / "homes" / safe_name(self.run.tid)
        if mine.is_dir() and not mine.is_symlink():
            own.append(str(mine))
        try:
            self.proc = sandbox.popen(self.argv(binary), self.run.box, own, self.eng.API_DOMAINS,
                                      cwd=self.cwd, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                      stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace",
                                      preexec_fn=_child)
        except OSError as e:                  # binary removed or not executable: the turn ends WITH a result
            self.errors.append(f"{self.eng.LABEL} could not start: {e}"[:300])
            return
        if self.interrupted:                  # the interrupt came while it was starting
            self.interrupt()
        try:
            self.feed()
        except (OSError, ValueError):
            pass

        def errs() -> None:
            try:
                for ln in self.proc.stderr:
                    self.stderr.append(ln)
                    del self.stderr[:-STDERR_KEEP]
            except (OSError, ValueError):
                pass
        t = threading.Thread(target=errs, daemon=True)
        t.start()
        try:
            for line in self.proc.stdout:
                try:
                    ev = json.loads(line)
                except ValueError:
                    continue
                if isinstance(ev, dict):
                    self.seen(ev)
        except Exception as e:  # noqa: BLE001 - an event the translator did not expect: the turn ends WITH a result
            self.errors.append(f"{self.eng.LABEL}: Harness could not read its output "
                               f"({type(e).__name__}: {e})"[:300])
            self.broken = True
            self.kill()
        self.proc.wait()
        t.join(2)
        try:
            self.done()
        except Exception as e:  # noqa: BLE001 - same: the figures are missing, the result is still said
            if not self.errors:
                self.errors.append(f"{self.eng.LABEL}: Harness could not read its final figures "
                                   f"({type(e).__name__}: {e})"[:300])
        rc = self.proc.returncode
        if rc and not self.interrupted and not self.broken:
            said = stderr_error(self.stderr)
            if not self.started and self.thread and self.LOST and self.LOST.search(said):
                self.lost = True
                return
            if not self.errors:
                self.errors.append(said or f"{self.eng.LABEL} exited with code {rc}")
        elif not rc and not self.finished and not self.interrupted and not self.broken and not self.errors:
            # exit 0 without its end of turn: killed quietly, cut output - an answer nobody can call whole
            self.errors.append(f"{self.eng.LABEL} ended without a result (it exited without finishing its turn)")

    def kill(self) -> None:
        """The engine and everything it started, now (its group)."""
        p = self.proc
        if p is not None and p.poll() is None:
            try:
                os.killpg(p.pid, signal.SIGKILL)
            except OSError:
                pass

    def inject(self, text: str) -> bool:
        """A message written while this turn runs, added to it (CAPS inject); False: it runs as the next turn."""
        return False

    def interrupt(self) -> None:
        """Cut the turn short: the stop signal to the engine itself (it ends its turn and keeps its thread), its whole
        group killed if it is still there after GRACE_S."""
        p = self.proc
        if p is not None and p.poll() is not None:
            return                            # it ended by itself first: the turn is whole, not cut short
        self.interrupted = True
        if p is None:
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

def read_start() -> contract.TurnSpec | None:
    """The first line of stdin: the start command (None when it is anything else)."""
    try:
        d = json.loads(sys.stdin.readline())
        if isinstance(d, dict) and d.get("cmd") == "start" and isinstance(d.get("spec"), dict):
            if d.get("protocol", contract.VERSION) != contract.VERSION:      # said, never guessed
                sys.stderr.write(f"harness: this helper speaks protocol {contract.VERSION}, Harness sent "
                                 f"{d.get('protocol')}: the engine's module and Harness are not the same version\n")
                return None
            return contract.TurnSpec.from_json(d["spec"])
    except contract.SpecError:
        raise
    except (ValueError, TypeError, RecursionError):
        pass
    return None


def main(argv: list[str], eng) -> int:
    """The helper of the engine module `eng` (docs/dev/ENGINES.md, "The helper protocol")."""
    if "--version" in argv or "-v" in argv:
        print(f"{eng.ID}-helper {eng.ADAPTER_VERSION} ({eng.LABEL} {eng.version() or 'not installed'})")
        return 0

    def fail(err: str) -> int:
        sys.stderr.write(err + "\n")
        emit(contract.result(False, stop_reason="error", cost_kind="none", errors=[err]))
        return 1

    try:
        spec = read_start()
    except contract.SpecError as e:
        return fail(f"harness: {e}")
    if spec is None:
        sys.stderr.write("harness: the first line of the input must be the start command\n")
        return 2
    cwd = spec.cwd or os.getcwd()
    tid = f"oneshot-{time.time_ns()}" if spec.ephemeral else spec.thread

    b = eng.binary()
    if not b:
        return fail(f"{eng.LABEL} is not installed: Settings -> Engine -> {eng.LABEL} -> Install "
                    f"(or `maxxing engines install {eng.ID}`).")
    threads = Threads(eng.home() / "threads.json")
    thread = None
    if spec.ephemeral and spec.fork:          # a side question: the engine's thread of that Harness thread, copied
        thread = threads.get(spec.fork).get("thread")
        if not thread or not getattr(eng, "FORKS", False):
            sys.stderr.write(MARKER_LOST + f": {spec.fork}\n")
            return 1
    if not spec.ephemeral:
        thread = threads.get(tid).get("thread")
        alive = getattr(eng, "thread_alive", None)
        if not spec.fresh and thread and alive and not alive(thread):
            threads.drop(tid)                 # gone on the engine's side: Harness starts a new one and catches up
            thread = None
        if not spec.fresh and not thread:
            sys.stderr.write(MARKER_LOST + f": {tid}\n")
            return 1
        if spec.fresh and thread:
            sys.stderr.write(MARKER_EXISTS + f": {tid}\n")
            return 1
    run = Run(eng=eng, spec=spec, cwd=cwd, tid=tid, model=eng.model_of(spec))
    run.box, err = sandbox.prepare(spec)
    if err:
        return fail(err)
    relay = sandbox.make_relay(run.box, cwd)  # before its config: its MCP servers are pointed at it
    env = eng.setup(run)
    if relay is not None:
        relay.use_env(env)
        import atexit
        atexit.register(relay.close)
    messages: list = []
    cond = threading.Condition()
    current: list[Turn] = []
    eof, stopping = threading.Event(), threading.Event()
    setup = {"on": False, "early": False}      # a message taken, its turn not made yet: an interrupt then is kept

    def reader() -> None:
        for line in sys.stdin:
            try:
                cmd = json.loads(line)
            except ValueError:
                continue
            if not isinstance(cmd, dict):
                continue
            if cmd.get("cmd") == "interrupt":
                with cond:
                    if current:
                        current[-1].interrupt()
                    elif setup["on"] or messages:      # a message waits or its turn is being made: it starts
                        setup["early"] = True          # already interrupted (else nothing runs: nothing to stop)
            elif cmd.get("cmd") == "answer":
                emit(contract.ev("note", level="error", text=f"{eng.LABEL} asks nothing: an answer to a question "
                                 "(`answer`) was ignored."))
            elif cmd.get("cmd") == "message" and isinstance(cmd.get("text"), str):
                with cond:
                    # written while a turn runs: added to it when the engine can (CAPS inject), else the next turn
                    if current and not messages and current[-1].inject(cmd["text"]):
                        continue
                    messages.append(cmd["text"])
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

        def hard() -> None:                   # the turn did not end: what the normal way out would have removed
            for fn in (lambda: getattr(eng, "cleanup", lambda _r: None)(run), lambda: relay and relay.close()):
                try:
                    fn()
                except Exception:  # noqa: BLE001
                    pass
            os._exit(143)
        threading.Timer(GRACE_S + 1, hard).start()
    signal.signal(signal.SIGTERM, stop)
    threading.Thread(target=reader, daemon=True).start()

    rc = 0
    try:
        while True:
            with cond:
                while not messages and not eof.is_set():
                    cond.wait()
                if not messages:
                    return rc
                prompt = messages.pop(0)
                setup["on"] = True
            t0 = time.time()
            turn = eng.Turn(run, thread, prompt)
            with cond:
                current[:] = [turn]
                setup["on"], early, setup["early"] = False, setup["early"], False
            if early:
                turn.interrupt()
            created = sandbox.Created(run.box.walls)
            turn.run_cli(b, env)
            with cond:
                current.clear()               # it ended by itself first: a later interrupt has nothing to stop
                messages[:0] = getattr(turn, "unsent", [])      # messages written during it that it refused
            for path in created.sweep():      # where the policy forbids writing: a file that was not there
                emit(contract.ev("note", level="warn", text=f"{eng.LABEL} created {path}, which this turn may not "
                                                             f"write: Harness moved it to {created.moved.get(path)} "
                                                             "(if you made it meanwhile, move it back)."))
            if turn.lost:                     # the engine lost the thread: said by the marker, no init printed
                threads.drop(tid)
                sys.stderr.write(MARKER_LOST + f": {tid}\n")
                return 1
            turn.start()                      # an engine that failed before printing anything: init, then result
            thread = turn.thread or thread
            if thread and not spec.ephemeral:
                threads.set(tid, thread=thread, cwd=cwd, model=turn.real_model or run.model)
            r = turn.result(t0)
            emit(r)
            rc = 0 if r["ok"] or (turn.interrupted and not turn.over_budget) else 1
            if stopping.is_set():
                return 143
            if not spec.stream:
                return rc
    finally:
        cleanup = getattr(eng, "cleanup", None)
        if cleanup:
            cleanup(run)


# -- install ---------------------------------------------------------------------------------------------------

def machine() -> tuple[str, str]:
    """(system, arch) as npm names them: linux / darwin / win32, x64 / arm64."""
    system = {"Linux": "linux", "Darwin": "darwin", "Windows": "win32"}.get(platform.system(), "linux")
    arch = {"x86_64": "x64", "amd64": "x64", "aarch64": "arm64",
            "arm64": "arm64"}.get(platform.machine().lower(), "x64")
    return system, arch


def node(install: bool = True) -> str | None:
    """The Node.js an engine is downloaded (npm) or run with: the one on PATH, else Harness's own (deps.toml),
    installed now when the server has none yet - a fresh server gets its tools in the background, after the
    installer's engine step, and `TOOLS=0` never installs them."""
    import shutil
    from maxxing import deps
    found = shutil.which("node")
    if found:
        return found
    ours = deps.node_bin()
    if not ours and install:
        try:
            deps.update(["node"], log=lambda *_: None)
        except Exception:  # noqa: BLE001 - said by the caller: no Node.js
            pass
        ours = deps.node_bin()
    return str(ours) if ours else None


def npm_install(eng, pkg: str, version: str) -> tuple[bool, str]:
    """Install one npm package (the engine's binary for this platform) under <home>/npm, no install scripts."""
    import shutil
    n = node()
    npm = shutil.which("npm", path=f"{Path(n).parent}:{os.environ.get('PATH', '/usr/bin:/bin')}") if n else None
    if not npm:
        return False, f"npm not found (Node.js is needed to download {eng.LABEL})"
    d = eng.home() / "npm"
    d.mkdir(parents=True, exist_ok=True)
    env = {**os.environ, "PATH": f"{Path(n).parent}:{os.environ.get('PATH', '/usr/bin:/bin')}"}    # npm runs `node`
    try:
        p = subprocess.run([npm, "install", "--prefix", str(d), "--no-save", "--ignore-scripts", "--no-audit",
                            "--no-fund", pkg], capture_output=True, text=True, timeout=900, env=env)
    except subprocess.TimeoutExpired:
        return False, "npm install did not finish in 15 min"
    except OSError as e:
        return False, f"npm install could not run: {e}"[:800]
    if p.returncode or not eng.binary():
        return False, (p.stderr or p.stdout or "npm install failed").strip()[-800:]
    return True, version


_versions: dict[tuple, str] = {}


def version_of(binary: str | None, env: dict[str, str] | None = None) -> str | None:
    """`<binary> --version` -> its x.y.z, kept until the file changes (the engines page asks at each visit).
    `env`: the environment of that one call (never the server's own, shared by its threads)."""
    if not binary:
        return None
    try:
        st = os.stat(binary)
        key = (binary, st.st_dev, st.st_ino, st.st_mtime_ns, st.st_ctime_ns, st.st_size)   # ctime: npm keeps mtime
    except OSError:
        key = None
    if key and key in _versions:
        return _versions[key]
    try:
        out = subprocess.run([binary, "--version"], capture_output=True, text=True, timeout=30,
                             env=env).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return None
    m = re.search(r"(\d+\.\d+\.\d+\S*)", out)
    got = m.group(1).rstrip(".,;:")[:200] if m else (out[:200] or None)   # ("... CLI 1.2.3." ends a sentence)
    if key and got:                                               # a failure is asked again next time
        if len(_versions) > 64:
            _versions.clear()
        _versions[key] = got
    return got


def thread_home(run: Run) -> Path:
    """<state>/engines/<id>/homes/<thread>: a home of its own for each Harness thread, for a CLI that keeps its
    sessions and ONE global instructions file in its home (two sessions never share instructions). Created."""
    h = run.eng.home() / "homes" / safe_name(run.tid)
    h.mkdir(parents=True, exist_ok=True, mode=0o700)
    return h


def forget_home(run: Run) -> None:
    import shutil
    shutil.rmtree(run.eng.home() / "homes" / safe_name(run.tid), ignore_errors=True)


def vendor_models(default: str, prefix: str, accepted: tuple, max_age_s: float = 3600) -> list[str]:
    """The chat's list of an engine made for one vendor: that vendor's models in the catalogue of the provider of its
    default model (`prefix`), then every model of the vendor's own API when the engine accepts it."""
    from maxxing import providers
    pid = default.split("/", 1)[0]
    out = [m["id"] for m in providers.catalog(pid, max_age_s) if m["id"].startswith(prefix)]
    for p in providers.KEY_PROVIDERS:
        if p["id"] in accepted and p["id"] != pid and p.get("catalog") == "models.dev":
            out += [m["id"] for m in providers.catalog(p["id"], max_age_s)]
    return out


def fill(ns: dict) -> None:
    """The functions most engine modules write the same way, given to a module that did not write them
    (`helper.fill(globals())` at its end): `home`, `binary` (BIN_ENV, else BIN_PATH under its home), `version`,
    `model_setting`, `model_of`, `models` (vendor_models: its VENDOR_MODELS, then its vendor's own API),
    `info` and `main`. A module keeps its own version of any of them by defining it first."""
    eid, mod = ns["ID"], sys.modules[ns["__name__"]]

    def home() -> Path:
        from maxxing import config
        return config.state_dir("engines", eid)

    def binary() -> str | None:
        explicit = os.environ.get(ns["BIN_ENV"])
        if explicit:
            return explicit
        b = ns["home"]() / ns["BIN_PATH"]
        return str(b) if b.exists() else None

    def version() -> str | None:
        return version_of(ns["binary"]())

    def model_setting(cfg: dict) -> str:
        from maxxing import engines
        return engines.settings_of(cfg, eid)["model"] or ns["DEFAULT_MODEL"]

    def model_of(spec) -> str:
        m = (spec.model or "").strip()
        if m and "/" in m:
            return m
        try:
            from maxxing import config
            return ns["model_setting"](config.load_config())
        except Exception:  # noqa: BLE001 - the helper must run even if the config cannot be read
            return ns["DEFAULT_MODEL"]

    def models(max_age_s: float = 3600) -> list[str]:
        from maxxing import providers
        return vendor_models(ns["DEFAULT_MODEL"], ns["VENDOR_MODELS"], ns.get("PROVIDERS", ()), max_age_s)

    def info(cfg: dict, keys: set[str]) -> dict:
        from maxxing import providers
        installed = ns["version"]()
        ok = providers.connected(cfg, ns["model_setting"](cfg).split("/", 1)[0])
        return {"installed": installed, "pinned": ns["PIN"],
                "needs": [n for n, missing in (("install", not installed), ("key", not ok)) if missing]}

    def main_(argv: list[str]) -> int:
        return main(argv, mod)

    for name, fn in (("home", home), ("binary", binary), ("version", version), ("model_setting", model_setting),
                     ("model_of", model_of), ("models", models), ("info", info), ("main", main_)):
        if name not in ns:
            fn.__name__ = name
            ns[name] = fn


def safe_name(tid: str) -> str:
    """A thread id as a file name."""
    return re.sub(r"[^A-Za-z0-9_-]", "_", tid)[:80]
