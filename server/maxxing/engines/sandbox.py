"""Harness' own sandbox around an engine that has none (CAPS `sandbox: "harness"`): the whole engine process runs in
bubblewrap with the walls of the turn's `Policy` (engines/contract.py: `walled`, `write`, `read_only`, `hidden`,
`read`, `network`, `outside`), and an agent's forbidden tools become walls too, the same for every engine:

  - writing forbidden (rules `write` and `edit`)               -> every folder read only (but the engine's own)
  - the web forbidden (rules `fetch` and `web_search`)         -> no site but its model provider's API
  - an MCP server forbidden (`mcp(<server>)`, `mcp__<server>__*`) -> that server is not given to the engine
                                                                 (mcp_allowed, applied by mcp_bridge.servers)
Any of them boxes the engine (walls_of() is not None), so the walls below always come with it.

The policy's path rules (`read(path)`, `edit(path)`) are walls too: the files are hidden or read only. What a wall
cannot express (a shell forbidden while writing is allowed, reading forbidden...) is refused (`unenforceable`):
these engines apply no rule of their own. Walls exist only for a turn in Sandbox mode (the policy's
`walled`); outside it the engine runs as it is (CAPS `rules: "sandbox"`: the deny rules and "Protect the secrets" are
not applied, an agent that has rules of its own is refused - engines.unsupported).

The network of a limited sandbox goes through a small CONNECT proxy of the helper (allow-list of host names) on a
unix socket, exposed inside by socat on 127.0.0.1 (HTTPS_PROXY / HTTP_PROXY / ALL_PROXY), as in Claude Code's own
sandbox; a sandbox without `network` keeps the server's network (a topic's sandbox: any public site).

`maxxing` inside runs outside the walls (Policy.outside), as a plain `maxxing …` does in Claude Code's sandbox: every
`maxxing` of the PATH is a client of a relay of the helper (CliRelay), which runs the real command in the turn's unit,
where the agent guard checks it like any other.

What keeps an engine running as root inside (no other user to drop to):
  - every capability dropped (`--cap-drop ALL`: no mount, no ptrace of the others), a pid namespace with its own
    /proc (the server's processes and their environment are not there), its own /dev, /sys read only;
  - /run hidden (systemd, D-Bus, Docker sockets) and a seccomp filter on the engine (`SECCOMP_EXEC`, after socat has
    connected the proxy): no AF_UNIX socket, no io_uring - so no `systemd-run`, D-Bus or any other local service that
    would run a command outside;
  - PERSIST read only even where writing is allowed: what runs later outside the sandbox (system and user services,
    crontabs, shell start files, Harness's code, state and extensions, Claude Code's settings).
Inside, the engine runs with full access (nothing else asks): its own folders (sessions, sign-in) are writable, so its
commands could read its sign-in - documented, the same for Claude Code's sign-in variables; its program, what it
loads at its next start and the other threads' homes stay read only (OWN_RW, OWN_RO). Stdlib only (the helpers run as
`python -m`).
"""
from __future__ import annotations

import glob
import json
import os
import re
import select
import shutil
import socket
import tempfile
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

from maxxing.engines import rules as R

WRITE_KINDS = ("write", "edit")                  # forbidden together: every folder read only
WEB_KINDS = ("fetch", "web_search")              # forbidden together: no site
PATH_KINDS = ("read", "write", "edit")           # the kinds a path pattern is written for
HARMLESS = ("subagent", "todo", "skill", "plan", "ask_user", "other")    # nothing outside the engine: left to it
PROXY_PORT = 3128
PROXY_PORTS = {"CONNECT": {443}, "HTTP": {80}}   # what the proxy opens: HTTPS tunnels and plain HTTP, nothing else
DENIED_MAX = 200                                 # host names kept for the error message
HELLO_TIMEOUT = 30                               # seconds a client of the proxy or the relay has to send its request

# Where a write outlives the turn and runs outside the sandbox (persistence): read only in EVERY walled sandbox, even
# where writing is allowed (an agent with the web forbidden could else leave a cron, a unit or a shell start file that
# reaches the web after the turn). `~/` = the server's home; `@state`, `@code`, `@claude`, `@workspace` = Harness's
# folders (config); globs are expanded. A missing `~/` file cannot be created either: its folder (the home, ~/.config,
# ~/.local, ~/.local/share) becomes read only, its other entries writable again (see `_seal`).
PERSIST = (
    # the system: services, timers, cron / at, packages, boot, profiles
    "/etc", "/usr", "/boot", "/var/spool", "/var/lib/systemd", "/var/lib/dpkg", "/var/lib/apt",
    # the home's start files and what runs as root later
    "~/.bashrc", "~/.bash_profile", "~/.bash_login", "~/.profile", "~/.bash_logout", "~/.zshrc", "~/.zprofile",
    "~/.zshenv", "~/.zlogin", "~/.pam_environment", "~/.ssh", "~/.gitconfig", "~/.npmrc", "~/.config/git",
    "~/.config/systemd", "~/.config/autostart", "~/.config/environment.d", "~/.local/bin", "~/.local/share/claude",
    "~/.claude.json", "@claude",
    # Harness: its code, its state (vault, crons, settings), what its server loads, the owner's settings of a topic
    "@code", "@state", "@workspace/extensions", "@workspace/engines", "@workspace/.claude", "@workspace/projects/*/.claude",
    "@workspace/projects/*/topics/*/.claude", "@workspace/projects/*/topics/*/.mcp.json",
    "@workspace/projects/*/topics/*/.maxxing.json", "@workspace/projects/*/topics/*/agents/*/agent.json",
    "@workspace/projects/*/topics/*/agents/*/.claude",
    # git hooks and config of the clones in a topic (run by the next `git` outside)
    "@workspace/projects/*/topics/*/.git/hooks", "@workspace/projects/*/topics/*/.git/config",
    "@workspace/projects/*/topics/*/*/.git/hooks", "@workspace/projects/*/topics/*/*/.git/config",
    "@workspace/projects/*/topics/*/*/*/.git/hooks", "@workspace/projects/*/topics/*/*/*/.git/config",
)
SEAL_HOME = ("", ".config", ".local", ".local/share")   # home folders where a missing PERSIST entry is kept missing


def parsed(rules) -> list[tuple[str, str, str]]:
    """Tool rules -> [(kind, pattern, name as written)]: `Bash(rm -rf:*)` is ("shell", "rm -rf:*", "Bash")."""
    out = []
    for r in rules or []:
        kind, arg, _native = R.parse(str(r))
        if kind:
            out.append((kind, arg.strip(), str(r).strip().split("(", 1)[0]))
    return out


def tool_walls(deny=(), policy_deny=()) -> dict:
    """An agent's forbidden tools (`deny`: TurnSpec.tools_off) and the Policy's deny rules as walls:
    {no_write, no_web, mcp_off: [server], other: [rule the walls cannot express]}. The Policy's path rules
    (`read(/x/**)`, `edit(/x)`) are not walls of this kind: they hide files (`protected`) or are the engine's own."""
    mine, theirs = parsed(deny), parsed(policy_deny)
    every = mine + theirs
    whole = {k for k, a, _ in every if not a}                # kinds forbidden as a whole
    out = {"no_write": set(WRITE_KINDS) <= whole, "no_web": set(WEB_KINDS) <= whole,
           # a rule on one tool of a server forbids the server: a wall cannot tell its tools apart
           "mcp_off": sorted({a.split("/", 1)[0] for k, a, _ in every if k == "mcp" and a}), "other": []}
    for own, rs in ((True, mine), (False, theirs)):
        for kind, arg, name in rs:
            if kind == "mcp" or kind in HARMLESS:
                continue
            if not own and kind in PATH_KINDS and arg.startswith("/"):
                continue                                     # hidden files / the engine's rules, not a wall
            if kind in WRITE_KINDS and out["no_write"] or kind in WEB_KINDS and out["no_web"]:
                continue
            if kind == "shell" and out["no_write"] and out["no_web"]:
                continue                       # a shell that can neither write nor reach a site: reads, like Read/Grep
            if name not in out["other"]:
                out["other"].append(name)
    return out


def unenforceable(deny=(), policy_deny=()) -> list[str]:
    """The forbidden tools that neither the walls nor a rule-less engine can enforce (the turn is refused)."""
    return tool_walls(deny, policy_deny)["other"]


def walls_of(spec) -> dict | None:
    """The walls of a turn from its TurnSpec (the policy's `walled` shape + the forbidden tools), None = no sandbox
    (a turn outside Sandbox mode has no walls: the forbidden tools of an agent are refused there, never half applied).
    {deny_read, allow_read, write: [path] | None (None = everywhere it may write today but PERSIST: no filesystem
     wall), deny_write, domains: [host] | None (None = the server's network), no_web_tool, mcp_off, outside}.
    Without bubblewrap the walls cannot be built: `prepare` refuses the turn with the way to fix it."""
    p = spec.policy
    if not p.walled:
        return None
    tw = tool_walls(spec.tools_off, p.deny)
    hide = protected(p)             # the path rules of the policy are walls too (a hidden file needs no second wall:
    keep = [k for k in unwritable(p) if not _under(k, list(p.hidden) + hide)]            # mounting it read only would show it again)
    w = {"deny_read": list(dict.fromkeys(list(p.hidden) + hide)), "allow_read": list(p.read), "write": list(p.write),
         "deny_write": list(dict.fromkeys(list(p.read_only) + keep)), "domains": None, "no_web_tool": tw["no_web"],
         "mcp_off": tw["mcp_off"], "outside": list(p.outside)}
    if p.network is not None:
        w["domains"] = list(p.network)
    if tw["no_write"]:
        w["write"] = []
    if tw["no_web"]:
        w["domains"] = []
    return w


def _server_id(name: str) -> str:
    """A server name as it appears in `mcp__<server>__<tool>` (Claude Code keeps letters, digits, `_` and `-`)."""
    return re.sub(r"[^A-Za-z0-9_-]", "_", str(name))


def mcp_forbidden(spec) -> set[str]:
    """The MCP servers (as in tool names) the turn's rules forbid: never given to the engine."""
    return {_server_id(n) for n in tool_walls(spec.tools_off, spec.policy.deny)["mcp_off"]}


def mcp_allowed(spec, servers: dict) -> dict:
    """`servers` ({name: config}) without the ones the turn's agent may not use (mcp_bridge.servers applies it): none
    when `mcp` as a whole is forbidden."""
    if any(k == "mcp" and not a for k, a, _ in parsed(list(spec.tools_off) + list(spec.policy.deny))):
        return {}
    off = mcp_forbidden(spec)
    return {n: s for n, s in servers.items() if _server_id(n) not in off} if off else dict(servers)


@dataclass
class Box:
    """What a helper carries from its start to its engine's process: the walls (None = no sandbox), the relay of
    its `maxxing` commands and local MCP servers (made before the engine's config, which points at it), the remote
    MCP servers it reaches itself ({name: {type: remote, url}})."""
    walls: dict | None = None
    relay: "CliRelay | None" = None
    mcp: dict = field(default_factory=dict)


ARCHES = {"x86_64": (0xC000003E, 41), "amd64": (0xC000003E, 41), "aarch64": (0xC00000B7, 198),
          "arm64": (0xC00000B7, 198)}             # machine -> (AUDIT_ARCH, socket syscall number)


def available() -> list[str]:
    """What is missing on this server for the sandbox (same needs as Claude Code's: bubblewrap, socat)."""
    return [b for b in ("bwrap", "socat") if not shutil.which(b)]


GLOB_DEPTH = 4                      # folders a `/**/` may stand for (a topic's file: projects/<p>/topics/<t>/<file>)


def _expand(paths: list[str]) -> list[str]:
    """Paths and globs -> the paths that exist. `/**/` stands for 0 to GLOB_DEPTH folders (a bounded listing: never
    a walk of the whole workspace at each turn); a trailing `/**` is the folder itself."""
    out: list[str] = []
    for p in paths:
        p = p[:-3] if p.endswith("/**") else p
        if "/**/" in p:
            head, _, tail = p.partition("/**/")
            for n in range(GLOB_DEPTH + 1):
                out += sorted(glob.glob("/".join([head, *["*"] * n, tail])))
        else:
            out += sorted(glob.glob(p)) if any(c in p for c in "*?[") else [p]
    return [p for p in dict.fromkeys(out) if os.path.lexists(p)]


def host_allowed(host: str, domains: list[str]) -> bool:
    host = host.lower().rstrip(".")
    for d in domains:
        d = d.lower().strip().rstrip(".")
        if d == "*" or host == d or (d.startswith("*.") and (host == d[2:] or host.endswith(d[1:]))):
            return True
    return False


def _local_ip(addr: str) -> bool:
    """An address of the server itself (loopback, link-local, unspecified): the proxy runs in the server's network,
    where it would open the services kept there."""
    import ipaddress
    try:
        ip = ipaddress.ip_address(addr.split("%", 1)[0])
    except ValueError:
        return False
    ip = getattr(ip, "ipv4_mapped", None) or ip
    return ip.is_loopback or ip.is_link_local or ip.is_unspecified


class Proxy:
    """A CONNECT (and plain HTTP) proxy on a unix socket that lets only allowed host names through."""

    def __init__(self, domains: list[str]):
        self.domains = domains
        self.dir = tempfile.mkdtemp(prefix="mx-sbx-")
        self.path = os.path.join(self.dir, "proxy.sock")
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.bind(self.path)
        self.sock.listen(64)
        self.denied: list[str] = []
        threading.Thread(target=self._serve, daemon=True).start()

    def close(self) -> None:
        try:
            try:
                self.sock.shutdown(socket.SHUT_RDWR)        # wakes its accept(): close() alone does not
            except OSError:
                pass
            self.sock.close()
        finally:
            shutil.rmtree(self.dir, ignore_errors=True)

    def _serve(self) -> None:
        while True:
            try:
                c, _ = self.sock.accept()
            except OSError:
                return
            threading.Thread(target=self._one, args=(c,), daemon=True).start()

    def _one(self, c: socket.socket) -> None:
        try:
            head = b""
            end = time.monotonic() + HELLO_TIMEOUT          # a mute or slow client does not keep its thread
            while b"\r\n\r\n" not in head and len(head) < 65536:
                _until(c, end)
                chunk = c.recv(4096)
                if not chunk:
                    return
                head += chunk
            c.settimeout(None)
            line = head.split(b"\r\n", 1)[0].decode("latin-1")
            method, target = (line.split(" ") + ["", ""])[:2]
            if method.upper() == "CONNECT":
                host, _, port = target.rpartition(":")
                rest, ports = b"", PROXY_PORTS["CONNECT"]
            else:                                           # http://host[:port]/path
                hp = target.split("://", 1)[-1].split("/", 1)[0]
                host, _, port = hp.rpartition(":") if ":" in hp.lstrip("[").split("]")[-1] else (hp, "", "80")
                rest, ports = head, PROXY_PORTS["HTTP"]
            host = host.strip("[]")
            if not host_allowed(host, self.domains) or not port.isdigit() or int(port) not in ports:
                if len(self.denied) < DENIED_MAX and host not in self.denied:
                    self.denied.append(host)
                c.sendall(b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\n\r\n")
                return
            # resolved once and checked BEFORE connecting (nothing reaches the server's own services, and a name that
            # changes its address between a check and the connection gains nothing): then that very address
            addrs = [a[4][0] for a in socket.getaddrinfo(host, int(port), type=socket.SOCK_STREAM)]
            if not addrs or any(_local_ip(a) for a in addrs):
                if len(self.denied) < DENIED_MAX and host not in self.denied:
                    self.denied.append(host)
                c.sendall(b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\n\r\n")
                return
            up = socket.create_connection((addrs[0], int(port)), timeout=30)
            if _local_ip(up.getpeername()[0]):              # an allowed name that leads to the server itself
                up.close()
                if len(self.denied) < DENIED_MAX and host not in self.denied:
                    self.denied.append(host)
                c.sendall(b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\n\r\n")
                return
            up.settimeout(None)
            if rest:
                up.sendall(rest)
            else:
                c.sendall(b"HTTP/1.1 200 Connection established\r\n\r\n")
            socks = [c, up]
            while True:
                r, _, _ = select.select(socks, [], [], 300)
                if not r:
                    break
                for s in r:
                    data = s.recv(65536)
                    if not data:
                        return
                    (up if s is c else c).sendall(data)
        except (OSError, ValueError):
            pass
        finally:
            c.close()


# `maxxing` run by the engine inside its walls goes out through this relay, like a plain `maxxing …` in Claude Code's
# sandbox (excludedCommands): inside, every `maxxing` of the PATH is a small client (CLI_SHIM); outside, the helper
# (in the turn's unit, so the agent guard finds the turn by its cgroup, never by an environment the turn could change)
# runs the real command and streams it back. Without it the command would run inside the walls, Harness's state read
# only or hidden: nothing found, nothing written, and the agent guard misreading the turn. Frames both ways: one kind
# byte + a 4-byte big-endian length + the bytes. In: H {token, argv, cwd} first, then I (stdin) ... E (end of stdin);
# out: O (stdout), R (stderr), X (exit code, decimal). The token (a sandbox's own, in its environment only) keeps any
# other local process from running a command through it.
CLI_PORT = 3129                     # inside a sandbox with its own network; else a free port of the server's loopback
CLI_ARGS_MAX = 4096
CLI_FRAME_MAX = 1 << 20
CLI_SHIM = r'''
import json, os, socket, struct, sys, threading

def _send(s, kind, data):
    s.sendall(kind + struct.pack(">I", len(data)) + data)

def _exact(s, n):
    b = b""
    while len(b) < n:
        chunk = s.recv(n - len(b))
        if not chunk:
            return None
        b += chunk
    return b

args = sys.argv[1:]
port, token = os.environ.get("MX_CLI_PORT", ""), os.environ.get("MX_CLI_TOKEN", "")
if args[:1] == ["--mx-relay"] and len(args) >= 3:   # an MCP server: its engine may give it a filtered environment
    port, token, args = args[1], args[2], args[3:]
mcp = ""
if args[:1] == ["--mx-mcp"] and len(args) >= 2:
    mcp, args = args[1], args[2:]
try:
    s = socket.create_connection(("127.0.0.1", int(port)), timeout=30)
    s.settimeout(None)
except (KeyError, ValueError, OSError) as e:
    sys.stderr.write("maxxing: Harness cannot be reached from this sandbox (%s)\n" % e)
    sys.exit(1)
try:
    cwd = os.getcwd()
except OSError:
    cwd = ""
lock = threading.Lock()
_send(s, b"H", json.dumps({"token": token, "argv": args, "cwd": cwd, "mcp": mcp}).encode())

def _feed():
    try:
        while True:
            b = os.read(0, 65536)
            if not b:
                break
            with lock:
                _send(s, b"I", b)
        with lock:
            _send(s, b"E", b"")
    except OSError:
        pass

threading.Thread(target=_feed, daemon=True).start()
code = 1
while True:
    head = _exact(s, 5)
    if head is None:
        sys.stderr.write("maxxing: the connection to Harness was cut\n")
        break
    data = _exact(s, struct.unpack(">I", head[1:])[0]) or b""
    if head[:1] == b"O":
        sys.stdout.buffer.write(data); sys.stdout.buffer.flush()
    elif head[:1] == b"R":
        sys.stderr.buffer.write(data); sys.stderr.buffer.flush()
    elif head[:1] == b"X":
        code = int(data or b"1")
        break
sys.stdout.flush()
os._exit(code)
'''


def _frame(kind: bytes, data: bytes) -> bytes:
    import struct
    return kind + struct.pack(">I", len(data)) + data


def _until(c: socket.socket, end: float) -> None:
    """The time left before `end` (time.monotonic) as the socket's timeout: a client sending a byte now and then
    cannot stretch it."""
    left = end - time.monotonic()
    if left <= 0:
        raise socket.timeout("too slow")
    c.settimeout(left)


def _read_frame(c: socket.socket, end: float | None = None) -> tuple[bytes, bytes] | None:
    import struct
    head = _recv_exact(c, 5, end)
    if head is None:
        return None
    n = struct.unpack(">I", head[1:])[0]
    if n > CLI_FRAME_MAX:
        return None
    data = _recv_exact(c, n, end) if n else b""
    return None if data is None else (head[:1], data)


def _recv_exact(c: socket.socket, n: int, end: float | None = None) -> bytes | None:
    b = b""
    while len(b) < n:
        if end is not None:
            _until(c, end)
        chunk = c.recv(n - len(b))
        if not chunk:
            return None
        b += chunk
    return b


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


RELAY_ENV = "MAXXING_CLI_RELAY"     # set by the relay on the `maxxing` it runs (never by the turn: it sends argv only)


class CliRelay:
    """Runs the `maxxing` commands of a sandboxed engine outside its walls (see CLI_SHIM): `cli` the real command,
    `env` and `cwd` the turn's (a folder that only exists inside, its own /tmp, or one outside `roots` - the folders
    the turn writes - falls back to the turn's). Its commands carry RELAY_ENV: the agent guard knows they come from
    inside the walls, where nothing asked the owner (agent_guard.check_cli)."""

    def __init__(self, cli: str | None, env: dict[str, str], cwd: str, python: str, port: int = CLI_PORT,
                 outside: bool = True, roots: list[str] | None = None):
        import secrets
        self.cli, self.env, self.cwd = cli, dict(env), cwd
        self.roots = [os.path.realpath(r) for r in [cwd, *(roots or [])] if r]
        self.outside = outside                               # Policy.outside names `maxxing`: its commands run here
        self.token = secrets.token_hex(32)
        self.dir = tempfile.mkdtemp(prefix="mx-cli-")
        self.path = os.path.join(self.dir, "cli.sock")
        self.shim = os.path.join(self.dir, "maxxing")
        with open(self.shim, "w") as f:
            f.write(f"#!{python} -IS\n" + CLI_SHIM)
        os.chmod(self.shim, 0o755)
        self.port = port
        self.python = python
        self.mcp: dict[str, tuple[list[str], dict[str, str]]] = {}     # name -> (command, its own environment)
        self.procs: set = set()
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.bind(self.path)
        self.sock.listen(16)
        threading.Thread(target=self._serve, daemon=True).start()

    def use_env(self, env: dict[str, str]) -> None:
        """The turn's environment (the engine's, before its walls): its commands run with it, the first `maxxing` of
        its PATH is the one run."""
        self.env = dict(env)
        self.cli = harness_cli(self.env)[0] if self.outside else None

    def add_mcp(self, name: str, command: list[str], environment: dict[str, str] | None = None) -> list[str]:
        """A local MCP server run outside the walls, as Claude Code runs its own: -> the command the engine starts
        instead (the shim, which carries the relay's address and token on its command line)."""
        self.mcp[name] = ([str(x) for x in command], {str(k): str(v) for k, v in (environment or {}).items()})
        return [self.python, "-IS", self.shim, "--mx-relay", str(self.port), self.token, "--mx-mcp", name]

    def close(self) -> None:
        try:
            try:
                self.sock.shutdown(socket.SHUT_RDWR)        # wakes its accept(): close() alone does not
            except OSError:
                pass
            self.sock.close()
        finally:
            for p in list(self.procs):
                _kill(p)
            shutil.rmtree(self.dir, ignore_errors=True)

    def _serve(self) -> None:
        while True:
            try:
                c, _ = self.sock.accept()
            except OSError:
                return
            threading.Thread(target=self._one, args=(c,), daemon=True).start()

    def _one(self, c: socket.socket) -> None:
        import hmac
        import subprocess
        p = None
        try:
            first = _read_frame(c, time.monotonic() + HELLO_TIMEOUT)    # a mute or slow client does not keep its thread
            c.settimeout(None)
            if first is None or first[0] != b"H":
                return
            h = json.loads(first[1])
            argv = h.get("argv") if isinstance(h, dict) else None
            if (not isinstance(argv, list) or len(argv) > CLI_ARGS_MAX or not all(isinstance(a, str) for a in argv)
                    or not hmac.compare_digest(str(h.get("token") or "").encode(), self.token.encode())):
                return
            cwd = h.get("cwd") if isinstance(h.get("cwd"), str) and os.path.isdir(h["cwd"]) else self.cwd
            if not _under(os.path.realpath(cwd), self.roots):
                cwd = self.cwd          # inside, /tmp is the sandbox's own; and a folder the turn does not write is not
                #                         one its commands run from outside
            name = h.get("mcp") or ""
            if name:                                         # one of the turn's MCP servers, nothing else
                if not isinstance(name, str) or name not in self.mcp or argv:
                    return
                cmd, own_env = self.mcp[name]
                env = {**self.env, **own_env}
            elif self.cli:
                cmd, env = [self.cli, *argv], {**self.env, RELAY_ENV: "1"}
            else:
                return
            p = subprocess.Popen(cmd, cwd=cwd, env=env, stdin=subprocess.PIPE,
                                 stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            self.procs.add(p)
            lock = threading.Lock()

            def pump(src, kind):
                try:
                    for chunk in iter(lambda: src.read1(65536), b""):
                        with lock:
                            c.sendall(_frame(kind, chunk))
                except (OSError, ValueError):
                    _kill(p)

            outs = [threading.Thread(target=pump, args=(p.stdout, b"O"), daemon=True),
                    threading.Thread(target=pump, args=(p.stderr, b"R"), daemon=True)]
            for t in outs:
                t.start()

            def feed():
                try:
                    while True:
                        fr = _read_frame(c)
                        if fr is None:                       # the client is gone: so is its command
                            _kill(p)
                            return
                        if fr[0] == b"E":
                            p.stdin.close()
                            return
                        if fr[0] == b"I":
                            p.stdin.write(fr[1])
                            p.stdin.flush()
                except (OSError, ValueError):
                    try:
                        p.stdin.close()
                    except OSError:
                        pass

            threading.Thread(target=feed, daemon=True).start()
            code = p.wait()
            for t in outs:
                t.join(timeout=5)
            with lock:
                c.sendall(_frame(b"X", str(code if code >= 0 else 128 - code).encode()))
        except (OSError, ValueError, RecursionError):          # a malformed frame (too deep a JSON): refused
            if p is not None:
                _kill(p)
        finally:
            if p is not None:
                self.procs.discard(p)
            c.close()


def _kill(p) -> None:
    try:
        if p.poll() is None:
            p.kill()
    except OSError:
        pass


def harness_cli(env: dict[str, str]) -> tuple[str | None, list[str]]:
    """(the `maxxing` command the relay runs outside, the paths a shim covers inside): the first `maxxing` of the
    turn's PATH (a test instance's own wrapper), the usual /usr/local/bin one and the CLI of this Python's venv."""
    import sys
    first = shutil.which("maxxing", path=env.get("PATH") or os.defpath)
    venv = os.path.join(os.path.dirname(sys.executable), "maxxing")
    # a link (/usr/local/bin/maxxing -> the venv's) is covered through its target: bubblewrap mounts on files only
    paths = list(dict.fromkeys(os.path.realpath(x) for x in (first, "/usr/local/bin/maxxing", venv)
                               if x and os.path.isfile(x)))
    return (first or (venv if os.path.isfile(venv) else None)), paths


# Run inside the sandbox by the helper's own Python, after socat (when there is a proxy) and before the engine: no new
# privileges, then a seccomp filter (refuses socket(AF_UNIX) and io_uring_setup with EPERM, kills a foreign
# syscall ABI), then exec. Self-contained: `python -I -S -c SECCOMP_EXEC engine args...`.
SECCOMP_EXEC = r"""
import ctypes, os, struct, sys
A = %r
m = os.uname().machine.lower()
if m not in A:
    sys.stderr.write("sandbox: no seccomp filter for the processor " + m + "\n"); os._exit(126)
arch, sock = A[m]
ALLOW, DENY, KILL = 0x7FFF0000, 0x00050001, 0x80000000
LD, JEQ, JGE, RET = 0x20, 0x15, 0x35, 0x06
f = [(LD, 0, 0, 4), (JEQ, 1, 0, arch), (RET, 0, 0, KILL), (LD, 0, 0, 0), (JGE, 5, 0, 0x40000000),
     (JEQ, 2, 0, sock), (JEQ, 3, 0, 425), (RET, 0, 0, ALLOW), (LD, 0, 0, 16), (JEQ, 0, 1, 1), (RET, 0, 0, DENY),
     (RET, 0, 0, ALLOW)]
class P(ctypes.Structure):
    _fields_ = [("len", ctypes.c_ushort), ("filter", ctypes.c_void_p)]
buf = ctypes.create_string_buffer(b"".join(struct.pack("=HBBI", *x) for x in f))
prog = P(len(f), ctypes.addressof(buf))
libc = ctypes.CDLL(None, use_errno=True)
z = ctypes.c_ulong(0)
if libc.prctl(38, ctypes.c_ulong(1), z, z, z) != 0 or libc.prctl(22, ctypes.c_ulong(2), ctypes.byref(prog), z, z) != 0:
    sys.stderr.write("sandbox: seccomp refused: " + os.strerror(ctypes.get_errno()) + "\n"); os._exit(126)
try:
    os.execvp(sys.argv[1], sys.argv[1:])
except OSError as e:
    sys.stderr.write("sandbox: " + sys.argv[1] + ": " + str(e) + "\n"); os._exit(127)
""" % ({k: v for k, v in ARCHES.items()},)


def _harness_dirs() -> dict[str, str]:
    """`@` names of PERSIST: Harness's folders (none when its config cannot be read: the system ones still apply)."""
    out = {"@code": str(Path(__file__).resolve().parents[3])}
    try:
        from maxxing import config
        out.update({"@state": os.path.realpath(config.STATE), "@claude": os.path.realpath(config.claude_dir()),
                    "@workspace": os.path.realpath(config.workspace())})   # resolved, as the writable folders are
    except Exception:  # noqa: BLE001 - a broken config never opens the walls: the rest of the list stands
        pass
    return out


def _homes() -> list[str]:
    import pwd
    out = [os.environ.get("HOME") or ""]
    try:
        out.append(pwd.getpwuid(os.getuid()).pw_dir)
    except KeyError:
        pass
    return [h.rstrip("/") for h in dict.fromkeys(out) if h and h != "/" and os.path.isdir(h)]


def persist_paths() -> tuple[list[str], list[str]]:
    """(the PERSIST paths that exist, the `~/` ones that do not: kept missing by sealing their folder)."""
    names, there, missing = _harness_dirs(), [], []
    for p in PERSIST:
        if p.startswith("~/"):
            cands = [h + p[1:] for h in _homes()]
        elif p.startswith("@"):
            key, _, rest = p.partition("/")
            if key not in names:
                continue
            cands = [names[key] + ("/" + rest if rest else "")]
        else:
            cands = [p]
        for c in cands:
            got = sorted(glob.glob(c)) if any(ch in c for ch in "*?[") else [c]
            for g in got:
                if os.path.lexists(g):
                    there.append(os.path.realpath(g) if os.path.islink(g) and os.path.exists(g) else g)
                elif p.startswith("~/"):
                    missing.append(g)
    return list(dict.fromkeys(there)), list(dict.fromkeys(missing))


DIR_NAMES = (".claude", "hooks", "extensions", "engines")     # PERSIST entries that are folders, not files


def holes(write: list[str]) -> list[tuple[str, bool]]:
    """[(path, is a folder)] of the PERSIST entries of the workspace that do not exist yet but could be created
    inside a folder the turn may write (`.mcp.json`, `.claude/settings.json`, `agent.json`... of a topic): a write
    there would be loaded later outside the sandbox. Each is kept missing for the turn (`Holes`)."""
    names = _harness_dirs()
    ws = names.get("@workspace")
    out: list[tuple[str, bool]] = []
    held = _held()
    for p in PERSIST:
        if not p.startswith("@workspace/") or ws is None:
            continue
        pat = ws + p[len("@workspace"):]
        for parent in sorted(glob.glob(os.path.dirname(pat))):
            path = os.path.join(parent, os.path.basename(pat))
            if (os.path.lexists(path) and not _held_hole(path, held)) or os.path.islink(parent) \
                    or not _under(parent, write):
                continue
            out.append((path, os.path.basename(pat) in DIR_NAMES))
    return list(dict.fromkeys(out))


class Holes:
    """The PERSIST entries that do not exist yet, kept missing while a walled turn runs: each is bound over (read
    only; bubblewrap makes the empty mount point itself), so the turn cannot create it - and the empty mount points
    are removed when the turn ends. A process killed before that leaves them: the paths are written to a ledger BEFORE
    the turn starts, and the next walled turn (`sweep_stale`) removes what is still empty - a content is never
    touched, and the turn could not have written one (read only)."""

    def __init__(self, found: list[tuple[str, bool]]):
        self.found = found
        self.empty = ""
        self.ledger: Path | None = None
        if not found:
            return
        import tempfile
        self.empty = tempfile.mkdtemp(prefix="mx-hole-")                    # what a folder is bound over
        d = _holes_dir()
        if d is not None:
            self.ledger = d / f"{os.getpid()}-{id(self)}.json"
            self.ledger.write_text(json.dumps({"pid": os.getpid(), "paths": [p for p, _ in found]}))

    def args(self) -> list[str]:
        out: list[str] = []
        for p, is_dir in self.found:
            out += ["--ro-bind", self.empty if is_dir else "/dev/null", p]
        return out

    def close(self) -> None:
        held = _held(self.ledger)             # a hole another running turn keeps too: removing it would unmount it there
        _remove_empty([p for p, _ in self.found if p not in held])
        if self.empty:
            shutil.rmtree(self.empty, ignore_errors=True)
        if self.ledger is not None:
            self.ledger.unlink(missing_ok=True)


def _holes_dir() -> Path | None:
    state = _harness_dirs().get("@state")
    if not state:
        return None
    d = Path(state) / "engines" / "holes"
    try:
        d.mkdir(parents=True, exist_ok=True, mode=0o700)
    except OSError:
        return None
    return d


def _held(skip: Path | None = None) -> set[str]:
    """The paths kept missing by the walled turns still running (their ledgers, but `skip`)."""
    d = _holes_dir()
    out: set[str] = set()
    if d is None:
        return out
    for f in d.glob("*.json"):
        if f == skip:
            continue
        try:
            data = json.loads(f.read_text())
            if Path(f"/proc/{int(data['pid'])}").exists():
                out.update(str(x) for x in data.get("paths") or [])
        except (OSError, ValueError, KeyError, TypeError):
            pass
    return out


def _held_hole(p: str, held: set[str]) -> bool:
    """`p` is the empty mount point of another running turn's hole: still a hole, not an entry that exists."""
    try:
        return p in held and not os.path.islink(p) and (
            (os.path.isdir(p) and not os.listdir(p)) or (os.path.isfile(p) and os.path.getsize(p) == 0))
    except OSError:
        return False


def _remove_empty(paths: list[str]) -> None:
    """The empty file or empty folder at each path (a mount point left behind); anything else is not ours."""
    for p in paths:
        try:
            if os.path.islink(p):
                continue
            if os.path.isdir(p):
                os.rmdir(p)
            elif os.path.isfile(p) and os.path.getsize(p) == 0:
                os.unlink(p)
        except OSError:
            pass


def sweep_stale() -> None:
    """The mount points of walled turns whose process was killed (a ledger of a process that is gone)."""
    d = _holes_dir()
    if d is None:
        return
    for f in d.glob("*.json"):
        try:
            data = json.loads(f.read_text())
            pid = int(data["pid"])
            if pid != os.getpid() and Path(f"/proc/{pid}").exists():
                continue                      # a turn still running
            if pid == os.getpid():
                continue
            _remove_empty([str(x) for x in data.get("paths") or []])
        except (OSError, ValueError, KeyError, TypeError):
            pass
        f.unlink(missing_ok=True)


def _under(p: str, roots) -> bool:
    return any(p == r or p.startswith(r.rstrip("/") + "/") for r in roots)


def _seal(missing: list[str], persist: list[str]) -> list[str]:
    """bwrap arguments that keep the missing `~/` PERSIST files missing: their folder read only, its other entries
    writable again (folders of SEAL_HOME only, outermost first; links stay links)."""
    out: list[str] = []
    for h in _homes():
        for rel in SEAL_HOME:
            d = os.path.join(h, rel) if rel else h
            if os.path.islink(d) or not os.path.isdir(d) or not any(os.path.dirname(m) == d for m in missing):
                continue
            out += ["--ro-bind", d, d]
            try:
                entries = sorted(os.listdir(d))
            except OSError:
                continue
            for e in entries:
                q = os.path.join(d, e)
                if q not in persist and not os.path.islink(q) and (os.path.isdir(q) or os.path.isfile(q)):
                    out += ["--bind", q, q]
    return out


# An engine's home (<state>/engines/<id>) stays writable for a walled turn (its running data, its threads' homes), but
# what the engine loads at its next start - outside the walls, as root - does not: its config (OpenCode's home/config:
# opencode.json, plugins, agents) and the startup files of Codex's CODEX_HOME (.env, AGENTS.md, hooks, exec rules,
# skills, plugins, memories...). OWN_RO: read only when there, kept missing when not (`Holes`; a `*` pattern only when
# there: Harness rewrites its profiles before each start). The rest of CODEX_HOME stays writable: Codex keeps its data
# there (sessions/, its sqlite databases with their -wal / -shm files, auth.json refreshed, history, caches).
OWN_RO = ("codex-home/config.toml", "codex-home/*.config.toml", "codex-home/managed_config.toml",
          "codex-home/requirements.toml", "codex-home/.env", "codex-home/AGENTS.md", "codex-home/AGENTS.override.md",
          "codex-home/hooks.json", "codex-home/hooks", "codex-home/rules", "codex-home/skills", "codex-home/plugins",
          "codex-home/memories", "codex-home/prompts", "home/config")
OWN_DIRS = ("hooks", "rules", "skills", "plugins", "memories", "prompts", "config")    # OWN_RO entries that are folders


def own_ro(own: list[str]) -> tuple[list[str], list[tuple[str, bool]]]:
    """(bwrap arguments binding the OWN_RO entries of the engine's folders that exist read only, [(path, is a folder)]
    of those that do not: kept missing for the turn by `Holes`)."""
    args: list[str] = []
    gaps: list[tuple[str, bool]] = []
    held = _held()
    for p in own:
        if not os.path.isdir(p) or os.path.islink(p):
            continue
        for pat in OWN_RO:
            q = os.path.join(p, pat)
            parent = os.path.dirname(q)
            if any(ch in pat for ch in "*?["):
                args += [a for g in sorted(glob.glob(q)) if os.path.exists(g) for a in ("--ro-bind", g, g)]
            elif _held_hole(q, held):                          # another running turn's hole: one for this turn too
                gaps.append((q, os.path.basename(q) in OWN_DIRS))
            elif os.path.exists(q):
                args += ["--ro-bind", q, q]
            elif os.path.isdir(parent) and not os.path.islink(parent) and not os.path.lexists(q):
                gaps.append((q, os.path.basename(q) in OWN_DIRS))
    return args, gaps


def _writable_env() -> list[str]:
    return [p for p in os.environ.get("MAXXING_SANDBOX_WRITABLE", "").split(":") if p and os.path.isdir(p)]


def _pins(paths: list[str], write: list[str]) -> list[str]:
    """bwrap arguments binding over itself each folder between a writable folder and a path kept read only (or
    missing) in it: a mount point can be neither renamed nor removed, so the turn cannot move that folder away and
    make a new one in its place (with a `.git/config`, a `.mcp.json`... of its own, loaded later outside)."""
    out: list[str] = []
    seen: set[str] = set()
    for p in paths:
        tops = [x.rstrip("/") for x in write if _under(p, [x]) and p != x]
        if not tops:
            continue
        top, chain, d = max(tops, key=len), [], os.path.dirname(p)
        while d != top and _under(d, [top]):
            chain.append(d)
            d = os.path.dirname(d)
        for d in reversed(chain):
            if d not in seen and os.path.isdir(d) and not os.path.islink(d):
                seen.add(d)
                out += ["--bind", d, d]
    return out


# An engine's home (<state>/engines/<id>) also holds what runs later OUTSIDE the walls, as root: its program (npm/,
# node/, venv/, bin/), Harness's files about it (threads.json, prices.json...), the other threads' homes (homes/<t>)
# and the config the engine loads at its next start (MCP servers, plugins). A walled turn writes only the folders the
# engine keeps its running data in (OWN_RW: Codex's CODEX_HOME, OpenCode's XDG folders, Copilot's cache) and its own
# thread's home (helper.thread_home, given as a second `own`); in those, what the engine loads at its next start stays
# read only, or missing (OWN_RO, above).
OWN_RW = ("codex-home", "home", "cache")


def _own_mounts(own: list[str]) -> list[str]:
    """bwrap arguments of the engine's own folders: the first (its home) read only but its OWN_RW folders (each bound
    over itself: a mount point can be neither renamed nor replaced, so what is read only inside it stays so) and
    their OWN_RO entries; the next ones (the thread's home) writable."""
    out: list[str] = []
    for i, p in enumerate(own):
        if not os.path.exists(p):
            continue
        if i or not os.path.isdir(p):
            out += ["--bind", p, p]
            continue
        out += ["--ro-bind", p, p]
        for name in OWN_RW:
            q = os.path.join(p, name)
            if os.path.isdir(q) and not os.path.islink(q):
                out += ["--bind", q, q]
        for pat in OWN_RO:
            for q in sorted(glob.glob(os.path.join(p, pat))):
                if os.path.exists(q):
                    out += ["--ro-bind", q, q]
    return out


def relay_port(w: dict) -> int:
    """Where the shim reaches the relay: a fixed port in a network of its own, else a free port of the loopback."""
    return CLI_PORT if w.get("domains") is not None else _free_port()


def make_relay(box: Box, cwd: str) -> CliRelay | None:
    """The relay of a walled turn (box.relay), made before the engine's config so its MCP servers can be pointed at
    it (`helper.servers_of`); its command and environment come with `CliRelay.use_env`. None without walls."""
    import sys
    w = box.walls
    if w is None:
        return None
    r = CliRelay(None, {}, cwd, os.path.realpath(sys.executable), relay_port(w),
                  "maxxing" in w.get("outside", ["maxxing"]), list(w.get("write") or []))
    box.relay = r
    return r


def _hide(hidden: list[str]) -> list[str]:
    out: list[str] = []
    for p in hidden:
        if os.path.islink(p):                                # bwrap cannot mount over a link: hide what it points to
            p = os.path.realpath(p)
            if not os.path.exists(p):                        # a broken link: nothing behind it to read
                continue
        out += ["--tmpfs", p] if os.path.isdir(p) else ["--ro-bind", "/dev/null", p]
    return out


def wrap(argv: list[str], cwd: str, env: dict[str, str], w: dict, own: list[str], api: list[str],
         relay: CliRelay | None = None):
    """The engine's command inside bubblewrap: (argv, env, [what to close when it ends: the proxy, the relay of its
    `maxxing` commands when made here]). `own`: the engine's folders (sessions, sign-in), writable; `api`: the host
    names its model provider and its remote MCP servers need (always reachable); `relay`: the turn's (make_relay)."""
    import sys
    py = os.path.realpath(sys.executable)
    turn_env, env = dict(env), dict(env)
    closers: list = []
    b = ["bwrap", "--die-with-parent", "--unshare-pid", "--unshare-ipc", "--unshare-uts", "--unshare-cgroup-try",
         "--cap-drop", "ALL", "--ro-bind", "/", "/", "--dev", "/dev", "--proc", "/proc", "--ro-bind", "/sys", "/sys",
         "--tmpfs", "/run"]                                  # /run: systemd, D-Bus, Docker sockets
    dns = os.path.realpath("/etc/resolv.conf")
    if dns.startswith("/run/") and os.path.isfile(dns):
        b += ["--ro-bind", dns, dns]
    persist, missing = persist_paths()
    hidden = _expand(w.get("deny_read") or [])
    write = None if w.get("write") is None else [p for p in w["write"] if os.path.isdir(p) or os.path.isfile(p)]
    if write is None:                                        # no filesystem wall: what root may write today...
        b[b.index("--ro-bind")] = "--bind"
        b += _seal(missing, persist)
        for p in persist:                                    # ...but what would run outside later
            b += ["--ro-bind", p, p]
    else:                                                    # a /tmp of its own (other turns' files stay out)
        write += _writable_env()
        b += ["--tmpfs", "/tmp"]
        if cwd and (cwd + "/").startswith("/tmp/") and os.path.isdir(cwd):
            b += ["--ro-bind", cwd, cwd]                     # its folder stays visible (read only unless writable)
        for p in write:
            b += ["--bind", p, p]
    b += _hide(hidden)
    for p in _expand(w.get("allow_read") or []):
        b += ["--ro-bind", p, p]
    if write is not None:
        kept = [p for p in persist                           # what would run outside later, even in a writable one
                if _under(p, write) and not _under(p, hidden) and not any(_under(h, [p]) for h in hidden)]
        sweep_stale()
        gaps = Holes([h for h in holes(write) if not _under(h[0], hidden)])     # ...and what does not exist yet
        closers.append(gaps)
        for p in write:                                      # a writable folder under a denied one comes back
            b += ["--bind", p, p]
        b += _pins(kept + [p for p, _ in gaps.found] + _expand(w.get("deny_write") or []), write)
        b += _hide([h for h in hidden if any(_under(x, [p]) and x != p for p in write    # ...its hidden parts do not
                                             for x in (h, os.path.realpath(h)))])
        for p in kept:
            b += ["--ro-bind", p, p]
        b += gaps.args()
    else:
        for p in _writable_env():
            b += ["--bind", p, p]
    ro = _expand(w.get("deny_write") or [])
    shown = _expand(w.get("allow_read") or []) + (write or [])
    hid = hidden + [os.path.realpath(h) for h in hidden]
    ro = [p for p in ro if not any(_under(x, hid) and not _under(x, shown)      # under a hidden folder: mounting it
                                   for x in (p, os.path.realpath(p)))]         # read only would show it again
    for p in ro:
        b += ["--ro-bind", p, p]
    b += _hide([h for h in hidden if any(_under(x, [p]) for p in ro         # what was hidden there stays hidden
                                         for x in (h, os.path.realpath(h)))])
    b += _own_mounts(own)
    _, missing_own = own_ro(own)                             # what it loads at its next start, missing: kept missing
    if missing_own:
        sweep_stale()
        own_gaps = Holes(missing_own)
        b += own_gaps.args()
        closers.append(own_gaps)
    prog = os.path.dirname(os.path.realpath(argv[0])) if os.path.isabs(argv[0]) else ""
    if prog:
        b += ["--ro-bind", prog, prog]                       # its program, wherever it is (MAXXING_*_BIN)
    for p in dict.fromkeys((os.path.dirname(py), os.path.realpath(sys.base_prefix))):
        if os.path.isdir(p) and _under(p, hidden):           # the Python of the seccomp step, under a hidden home
            b += ["--ro-bind", p, p]
    if cwd and os.path.isdir(cwd):
        b += ["--chdir", cwd]
    inner = [py, "-I", "-S", "-c", SECCOMP_EXEC, *argv]
    links: list[tuple[int, str]] = []                        # (port on 127.0.0.1 inside, unix socket outside)
    if w.get("domains") is not None:
        proxy = Proxy(list(dict.fromkeys(list(api) + list(w["domains"]))))
        closers.append(proxy)
        b += ["--unshare-net", "--ro-bind", proxy.dir, proxy.dir, "--setenv", "MX_PROXY_SOCK", proxy.path]
        url = f"http://127.0.0.1:{PROXY_PORT}"
        for k in ("HTTPS_PROXY", "HTTP_PROXY", "ALL_PROXY", "https_proxy", "http_proxy", "all_proxy"):
            env[k] = url
        env["NO_PROXY"] = env["no_proxy"] = "localhost,127.0.0.1"
        links.append((PROXY_PORT, proxy.path))
    if relay is None:                                        # its `maxxing` commands run outside, as in Claude Code
        relay = _own_relay(turn_env, cwd, py, w, closers)
    if relay is not None:
        b += _relay_mounts(relay, turn_env, hidden, env)
        links.append((relay.port, relay.path))
    if not links:
        return b + ["--", *inner], env, closers
    # socat connects the unix sockets BEFORE the filter: the engine itself can open none
    return b + ["--", "bash", "-c", _socat(links) + 'exec "$@"', "mx-sandbox", *inner], env, closers


def _own_relay(env: dict[str, str], cwd: str, py: str, w: dict, closers: list) -> CliRelay | None:
    """A relay for this one process (no box.relay: tests, a direct call), closed with it."""
    cli, _ = harness_cli(env)
    if not cli or "maxxing" not in w.get("outside", ["maxxing"]):
        return None
    relay = CliRelay(cli, env, cwd, py, relay_port(w), roots=list(w.get("write") or []))
    closers.append(relay)
    return relay


def _relay_mounts(relay: CliRelay, turn_env: dict[str, str], hidden: list[str], env: dict[str, str]) -> list[str]:
    """Its folder (read only: the shim cannot be changed) and the shim over every `maxxing` of the PATH."""
    b = ["--ro-bind", relay.dir, relay.dir]
    for p in harness_cli(turn_env)[1] if relay.outside else []:
        if not _under(p, hidden):
            b += ["--ro-bind", relay.shim, p]
    env["MX_CLI_PORT"], env["MX_CLI_TOKEN"] = str(relay.port), relay.token
    return b


def _socat(links: list[tuple[int, str]]) -> str:
    """Shell that exposes each unix socket on its 127.0.0.1 port inside, then waits until they answer."""
    start = "".join(f'socat TCP-LISTEN:{port},bind=127.0.0.1,fork,reuseaddr UNIX-CONNECT:"{path}" >/dev/null 2>&1 & '
                    for port, path in links)
    return start + "".join(f'i=0; while [ $i -lt 50 ]; do (exec 3<>/dev/tcp/127.0.0.1/{port}) 2>/dev/null && break; '
                           f'i=$((i+1)); sleep 0.05; done; ' for port, _ in links)


def _args_fd(argv: list[str]) -> tuple[list[str], int]:
    """bwrap's options moved into a file it reads (`--args FD`): one bind per topic's PERSIST entry makes the command
    line grow with the workspace, past the kernel's limit (E2BIG) with thousands of topics."""
    cut = argv.index("--")
    fd = os.memfd_create("mx-bwrap-args")
    try:
        data = b"".join(os.fsencode(a) + b"\0" for a in argv[1:cut])
        while data:
            data = data[os.write(fd, data):]
        os.lseek(fd, 0, os.SEEK_SET)
    except BaseException:
        os.close(fd)
        raise
    return [argv[0], "--args", str(fd), *argv[cut:]], fd


def popen(argv: list[str], box: Box, own: list[str], api: list[str], **kw):
    """subprocess.Popen of the engine, inside its walls when the turn has some (box.walls, made by `prepare`); the
    network proxy and the relay of its `maxxing` commands close when the engine ends."""
    import subprocess
    w = box.walls
    if w is None:
        return subprocess.Popen(argv, **kw)
    api = list(api) + mcp_hosts(box)                        # its remote MCP servers: reached by the engine itself
    argv, kw["env"], closers = wrap(argv, kw.get("cwd") or os.getcwd(), kw.get("env") or dict(os.environ), w, own, api,
                                    box.relay)
    fd = -1
    try:
        argv, fd = _args_fd(argv)
        kw["pass_fds"] = tuple(kw.get("pass_fds") or ()) + (fd,)
        proc = subprocess.Popen(argv, **kw)
    except BaseException:
        for c in closers:
            c.close()
        raise
    finally:
        if fd >= 0:
            os.close(fd)
    if closers:
        threading.Thread(target=lambda: (proc.wait(), [c.close() for c in closers]), daemon=True).start()
    return proc


def protected(policy) -> list[str]:
    """The files the policy's `read(path)` deny rules name ("Protect the secrets", a rule written by hand), hidden
    by the walls of a Sandbox turn: the engine has no rules to refuse them with. ~/.ssh stays (git and ssh of its
    commands need it, as Claude Code's do); the vault, the secret files and Harness's own SSH key go."""
    home = os.path.realpath(os.environ.get("HOME") or os.path.expanduser("~"))
    return [p for p in _abs_rules(policy, ("read",))
            if not _under(os.path.realpath(p.split("*")[0]), [os.path.join(home, ".ssh")])]


def _abs_rules(policy, kinds: tuple) -> list[str]:
    """The absolute paths (globs kept, `/**` removed) of the policy's deny rules of these kinds."""
    out: list[str] = []
    for r in policy.deny:
        kind, arg, native = R.parse(str(r))
        if kind not in kinds or not arg.startswith("/") or (native and not arg.startswith("//")):
            continue                     # (a rule in Claude Code's words: `//path` is absolute, `/path` is not)
        p = arg[1:] if arg.startswith("//") else arg
        p = p[:-3] if p.endswith("/**") else p
        if p not in out:
            out.append(p)
    return out


def unwritable(policy) -> list[str]:
    """The files the policy forbids to change (`edit(path)` / `write(path)` deny rules: a topic's own settings, the
    servers' list): read only inside the walls of a Sandbox turn. A file that does not exist yet cannot be mounted
    read only: `Created` removes it after the turn."""
    return _abs_rules(policy, WRITE_KINDS)


class Created:
    """What a Sandbox turn created where the policy forbids writing (walls keep an existing file
    unwritten, they cannot keep a missing one missing): `sweep()` after the turn takes those files away and names
    them. Nothing tells them from a file the owner created there meanwhile (a first agent, a project's MCP
    servers): each one is moved to `moved[path]`, under the server's state, never deleted."""

    def __init__(self, walls: dict | None):
        self.moved: dict[str, str] = {}
        self.patterns = list((walls or {}).get("deny_write") or [])
        self.before = set(_expand(self.patterns))
        self.links: set[tuple[str, str]] = set()             # the links already on the way to them (a workspace)
        for pat in self.patterns:
            fixed = []
            for part in os.path.dirname(pat).split("/"):
                if any(ch in part for ch in "*?["):
                    break
                fixed.append(part)
            self.links |= _links_on("/".join(fixed))

    def sweep(self) -> list[str]:
        made = [p for p in _expand(self.patterns) if p not in self.before]
        gone = []
        for p in made:
            if not _links_on(os.path.dirname(p)) <= self.links:
                continue                                     # a link the turn made: removing would act outside
            try:
                from maxxing import config
                dest = Path(tempfile.mkdtemp(prefix=time.strftime("%Y%m%d-%H%M%S-"),
                                             dir=config.state_dir("engines", "swept"))) / os.path.basename(p)
                shutil.move(p, dest)
                self.moved[p] = str(dest)
                gone.append(p)
            except OSError:
                pass
        return gone


def _links_on(path: str, depth: int = 0) -> set[tuple[str, str]]:
    """The symbolic links among `path` and its parents, with where they point, and those on the way of their targets
    (a link that was already there whose target folder the turn replaced with a link of its own)."""
    out: set[tuple[str, str]] = set()
    cur = "/"
    for part in path.strip("/").split("/"):
        if not part:
            continue
        cur = os.path.join(cur, part)
        if os.path.islink(cur):
            try:
                to = os.readlink(cur)
            except OSError:
                continue
            out.add((cur, to))
            if depth < 40:                                   # a loop of links: the kernel stops at 40 too
                out |= _links_on(os.path.join(os.path.dirname(cur), to), depth + 1)
    return out


def unreadable(path: str, policy) -> bool:
    """May a helper NOT read `path` on behalf of the turn (it runs outside the walls): Harness's state (the vault),
    a path the policy hides (`hidden`) or forbids to read (its `read(...)` deny rules, globs included)."""
    import fnmatch
    real = os.path.realpath(path)
    names = _harness_dirs()
    if "@state" in names and _under(real, [os.path.realpath(names["@state"])]):
        return True
    if policy is None:
        return False
    for h in _expand([str(x) for x in policy.hidden]):
        if _under(real, [os.path.realpath(h)]):
            return True
    for r in policy.deny:
        kind, arg, native = R.parse(str(r))
        if kind != "read" or not arg.startswith("/") or (native and not arg.startswith("//")):
            continue
        pat = arg[1:] if arg.startswith("//") else arg
        base = pat[:-3] if pat.endswith("/**") else pat
        if any(c in base for c in "*?["):
            if fnmatch.fnmatch(real, base) or fnmatch.fnmatch(real, base.rstrip("/") + "/*"):
                return True
        elif _under(real, [os.path.realpath(base)]):
            return True
    return False


def mcp_hosts(box: Box) -> list[str]:
    """Host names of the turn's remote MCP servers (box.mcp, helper.servers_of): Claude Code reaches them outside
    its sandbox, an engine from inside, through the proxy."""
    from urllib.parse import urlsplit
    off = {_server_id(n) for n in (box.walls or {}).get("mcp_off") or []}
    out = []
    for name, s in box.mcp.items():
        if _server_id(name) in off or not isinstance(s, dict) or s.get("type") != "remote":
            continue
        try:
            host = urlsplit(str(s.get("url") or "")).hostname
        except ValueError:
            host = None
        local = host and (host.lower().rstrip(".") == "localhost" or host.lower().endswith(".localhost")
                          or _local_ip(host))
        if host and not local and host not in out:          # the server's own loopback: never let through
            out.append(host)
    return out


def prepare(spec) -> tuple[Box, str]:
    """The turn's Box (walls from the spec's policy) and the error to answer when its walls cannot be built here
    ("" = fine)."""
    box = Box(walls=walls_of(spec))
    if box.walls is None:
        return box, ""
    missing = available()
    if missing:
        return box, ("The sandbox cannot run on this server: run `maxxing agents sandbox-setup` as root (missing: "
                     + ", ".join(missing) + ").")
    m = os.uname().machine.lower()
    if m not in ARCHES:
        return box, (f"The sandbox cannot run on this processor ({m}): its filter of local sockets is written for "
                     "x86-64 and ARM64 only, and Harness never runs a walled turn without it.")
    return box, ""
