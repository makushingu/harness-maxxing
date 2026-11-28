"""Harness' own sandbox around an engine that has none (matrix `sandbox: "harness"`): the whole engine process runs in
bubblewrap with the walls Claude Code's sandbox gets (agent_guard writes them in the `sandbox` block of --settings:
denyRead / allowRead / allowWrite / denyWrite, network.allowedDomains), and an agent's forbidden tools become walls
too, the same for every engine:

  - writing forbidden (Write, Edit, MultiEdit, NotebookEdit)  -> every folder read only (but the engine's own)
  - the web forbidden (WebFetch, WebSearch)                    -> no site but its model provider's API
  - an MCP server forbidden (mcp__<server>, mcp__<server>__*)  -> that server is not given to the engine
                                                                 (mcp_allowed, applied by mcp_bridge.servers)
Any of them boxes the engine (walls() is not None), so the walls below always come with it.

What a wall cannot express (Bash forbidden while writing is allowed, Read forbidden...) is left to the engine's own
rules when it has them (OpenCode's permissions; matrix `tool_rules`), else the turn is refused (`unenforceable`).

The network of a limited sandbox goes through a small CONNECT proxy of the adapter (allow-list of host names) on a
unix socket, exposed inside by socat on 127.0.0.1 (HTTPS_PROXY / HTTP_PROXY / ALL_PROXY), as in Claude Code's own
sandbox; a sandbox without `network` keeps the server's network (a topic's sandbox: any public site).

What keeps an engine running as root inside (no other user to drop to):
  - every capability dropped (`--cap-drop ALL`: no mount, no ptrace of the others), a pid namespace with its own
    /proc (the server's processes and their environment are not there), its own /dev, /sys read only;
  - /run hidden (systemd, D-Bus, Docker sockets) and a seccomp filter on the engine (`SECCOMP_EXEC`, after socat has
    connected the proxy): no AF_UNIX socket, no io_uring - so no `systemd-run`, D-Bus or any other local service that
    would run a command outside;
  - PERSIST read only even where writing is allowed: what runs later outside the sandbox (system and user services,
    crontabs, shell start files, Harness's code, state and extensions, Claude Code's settings).
Inside, the engine runs with full access (nothing else asks): its own folders (sessions, sign-in) are writable, so its
commands could read its sign-in - documented, the same for Claude Code's sign-in variables; its program stays read
only. Stdlib only (the adapters run as `python -m`).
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
from pathlib import Path

WRITE_TOOLS = {"Write", "Edit", "MultiEdit", "NotebookEdit"}
WEB_TOOLS = {"WebFetch", "WebSearch"}
PROXY_PORT = 3128
PROXY_PORTS = {"CONNECT": {443}, "HTTP": {80}}   # what the proxy opens: HTTPS tunnels and plain HTTP, nothing else
DENIED_MAX = 200                                 # host names kept for the error message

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
    "@code", "@state", "@workspace/extensions", "@workspace/.claude", "@workspace/projects/*/.claude",
    "@workspace/projects/*/topics/*/.claude", "@workspace/projects/*/topics/*/.mcp.json",
    "@workspace/projects/*/topics/*/.maxxing.json", "@workspace/projects/*/topics/*/agents/*/agent.json",
    "@workspace/projects/*/topics/*/agents/*/.claude",
    # git hooks and config of the clones in a topic (run by the next `git` outside)
    "@workspace/projects/*/topics/*/.git/hooks", "@workspace/projects/*/topics/*/.git/config",
    "@workspace/projects/*/topics/*/*/.git/hooks", "@workspace/projects/*/topics/*/*/.git/config",
)
SEAL_HOME = ("", ".config", ".local", ".local/share")   # home folders where a missing PERSIST entry is kept missing


def _load(v) -> dict:
    if isinstance(v, dict):
        return v
    if not v:
        return {}
    try:
        return json.loads(v) if str(v).lstrip().startswith("{") else json.loads(Path(v).read_text())
    except (OSError, ValueError):
        return {}


def _names(values) -> list[str]:
    """Tool names of --tools / --disallowedTools values (a string or a list; `Bash(rm -rf:*)` stays one name)."""
    vals = [values] if isinstance(values, str) else list(values or [])
    return [x.strip() for v in vals for x in re.split(r"[,\s]+(?![^()]*\))", str(v)) if x.strip()]


def tool_walls(disallowed=None, allowed=None) -> dict:
    """An agent's forbidden tools (--disallowedTools) and its tool list (--tools: only those) as walls:
    {no_write, no_web, mcp_off: [server], other: [tool the walls cannot express]}."""
    deny = {n.split("(", 1)[0] for n in _names(disallowed)}
    only = {n.split("(", 1)[0] for n in _names(allowed)}
    limited = bool(only) or allowed == ""                    # --tools "": no tool at all
    known = WRITE_TOOLS | WEB_TOOLS | {"Bash", "Read", "Glob", "Grep", "Task", "TodoWrite", "Skill"}

    def off(t: str) -> bool:
        return t in deny or (limited and t not in only)
    out = {"no_write": all(off(t) for t in ("Write", "Edit")), "no_web": all(off(t) for t in WEB_TOOLS),
           "mcp_off": sorted({n.split("__")[1] for n in deny if n.startswith("mcp__") and len(n.split("__")) >= 2}),
           "other": []}
    for t in sorted(t for t in known if off(t)):
        if t in WRITE_TOOLS and out["no_write"] or t in WEB_TOOLS and out["no_web"]:
            continue
        if t == "Bash" and out["no_write"] and out["no_web"]:
            continue                       # a shell that can neither write nor reach a site: reads, like Read/Grep
        if t in ("TodoWrite", "Task", "Skill"):
            continue                       # nothing outside the engine: harmless to leave
        out["other"].append(t)
    return out


def unenforceable(disallowed=None, allowed=None) -> list[str]:
    """The forbidden tools that neither the walls nor a rule-less engine can enforce (the turn is refused)."""
    return tool_walls(disallowed, allowed)["other"]


def walls(o: dict) -> dict | None:
    """The walls of a turn from its parsed arguments (--settings sandbox block + forbidden tools), None = no sandbox.
    {deny_read, allow_read, write: [path] | None (None = everywhere it may write today but PERSIST: no filesystem
     wall), deny_write, domains: [host] | None (None = the server's network), no_web_tool, mcp_off}"""
    sb = (_load(o.get("--settings")).get("sandbox") or {})
    tw = tool_walls(o.get("--disallowedTools"), o.get("--tools"))
    on = bool(sb.get("enabled"))
    if not on and not tw["no_write"] and not tw["no_web"] and not tw["mcp_off"]:
        return None                    # a forbidden MCP server alone is a wall too: it must not be reached from Bash
    fs = sb.get("filesystem") or {} if on else {}
    w = {"deny_read": list(fs.get("denyRead") or []), "allow_read": list(fs.get("allowRead") or []),
         "write": list(fs.get("allowWrite") or []) if on else None, "deny_write": list(fs.get("denyWrite") or []),
         "domains": None, "no_web_tool": tw["no_web"], "mcp_off": tw["mcp_off"]}
    if on and isinstance(sb.get("network"), dict):
        w["domains"] = list(sb["network"].get("allowedDomains") or [])
    if tw["no_write"]:
        w["write"] = []
    if tw["no_web"]:
        w["domains"] = []
    return w


def _server_id(name: str) -> str:
    """A server name as it appears in `mcp__<server>__<tool>` (Claude Code keeps letters, digits, `_` and `-`)."""
    return re.sub(r"[^A-Za-z0-9_-]", "_", str(name))


def mcp_forbidden(o: dict) -> set[str]:
    """The MCP servers (as in tool names) an agent's --disallowedTools forbid: never given to the engine."""
    return {_server_id(n) for n in tool_walls(o.get("--disallowedTools"), o.get("--tools"))["mcp_off"]}


def mcp_allowed(o: dict, servers: dict) -> dict:
    """`servers` ({name: config}) without the ones the turn's agent may not use (mcp_bridge.servers applies it)."""
    off = mcp_forbidden(o)
    return {n: s for n, s in servers.items() if _server_id(n) not in off} if off else dict(servers)


ARCHES = {"x86_64": (0xC000003E, 41), "amd64": (0xC000003E, 41), "aarch64": (0xC00000B7, 198),
          "arm64": (0xC00000B7, 198)}             # machine -> (AUDIT_ARCH, socket syscall number)


def available() -> list[str]:
    """What is missing on this server for the sandbox (same needs as Claude Code's: bubblewrap, socat)."""
    return [b for b in ("bwrap", "socat") if not shutil.which(b)]


def _expand(paths: list[str]) -> list[str]:
    out: list[str] = []
    for p in paths:
        out += sorted(glob.glob(p)) if any(c in p for c in "*?[") else [p]
    return [p for p in dict.fromkeys(out) if os.path.lexists(p)]


def host_allowed(host: str, domains: list[str]) -> bool:
    host = host.lower().rstrip(".")
    for d in domains:
        d = d.lower().strip().rstrip(".")
        if d == "*" or host == d or (d.startswith("*.") and (host == d[2:] or host.endswith(d[1:]))):
            return True
    return False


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
            while b"\r\n\r\n" not in head and len(head) < 65536:
                chunk = c.recv(4096)
                if not chunk:
                    return
                head += chunk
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
            up = socket.create_connection((host, int(port)), timeout=30)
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


# Run inside the sandbox by the adapter's own Python, after socat (when there is a proxy) and before the engine: no new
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
        out.update({"@state": str(config.STATE), "@claude": str(config.claude_dir()),
                    "@workspace": str(config.workspace())})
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


def _writable_env() -> list[str]:
    return [p for p in os.environ.get("MAXXING_SANDBOX_WRITABLE", "").split(":") if p and os.path.isdir(p)]


def wrap(argv: list[str], cwd: str, env: dict[str, str], w: dict, own: list[str], api: list[str]):
    """The engine's command inside bubblewrap: (argv, env, proxy or None). `own`: the engine's folders (sessions,
    sign-in), writable; `api`: the host names its model provider needs (always reachable)."""
    import sys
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
    for p in hidden:
        b += ["--tmpfs", p] if os.path.isdir(p) and not os.path.islink(p) else ["--ro-bind", "/dev/null", p]
    for p in _expand(w.get("allow_read") or []):
        b += ["--ro-bind", p, p]
    if write is not None:
        for p in write:                                      # a writable folder under a denied one comes back
            b += ["--bind", p, p]
        for p in persist:                                    # what would run outside later, even in a writable one
            if _under(p, write) and not _under(p, hidden) and not any(_under(h, [p]) for h in hidden):
                b += ["--ro-bind", p, p]
    else:
        for p in _writable_env():
            b += ["--bind", p, p]
    for p in _expand(w.get("deny_write") or []):
        b += ["--ro-bind", p, p]
    for p in own:
        if os.path.exists(p):
            b += ["--bind", p, p]
            if os.path.isdir(os.path.join(p, "npm")):        # its installed program: read only (it runs outside too)
                b += ["--ro-bind", os.path.join(p, "npm"), os.path.join(p, "npm")]
    prog = os.path.dirname(os.path.realpath(argv[0])) if os.path.isabs(argv[0]) else ""
    if prog:
        b += ["--ro-bind", prog, prog]                       # its program, wherever it is (MAXXING_*_BIN)
    py = os.path.realpath(sys.executable)
    for p in dict.fromkeys((os.path.dirname(py), os.path.realpath(sys.base_prefix))):
        if os.path.isdir(p) and _under(p, hidden):           # the Python of the seccomp step, under a hidden home
            b += ["--ro-bind", p, p]
    if cwd and os.path.isdir(cwd):
        b += ["--chdir", cwd]
    inner = [py, "-I", "-S", "-c", SECCOMP_EXEC, *argv]
    env = dict(env)
    proxy = None
    if w.get("domains") is not None:
        proxy = Proxy(list(dict.fromkeys(list(api) + list(w["domains"]))))
        b += ["--unshare-net", "--bind", proxy.dir, proxy.dir, "--setenv", "MX_PROXY_SOCK", proxy.path]
        url = f"http://127.0.0.1:{PROXY_PORT}"
        for k in ("HTTPS_PROXY", "HTTP_PROXY", "ALL_PROXY", "https_proxy", "http_proxy", "all_proxy"):
            env[k] = url
        env["NO_PROXY"] = env["no_proxy"] = "localhost,127.0.0.1"
        # socat connects the proxy's unix socket BEFORE the filter: the engine itself can open none
        start = (f'socat TCP-LISTEN:{PROXY_PORT},bind=127.0.0.1,fork,reuseaddr UNIX-CONNECT:"$MX_PROXY_SOCK" '
                 f'>/dev/null 2>&1 & i=0; while [ $i -lt 50 ]; do (exec 3<>/dev/tcp/127.0.0.1/{PROXY_PORT}) 2>/dev/null '
                 f'&& break; i=$((i+1)); sleep 0.05; done; exec "$@"')
        return b + ["--", "bash", "-c", start, "mx-sandbox", *inner], env, proxy
    return b + ["--", *inner], env, proxy


def popen(argv: list[str], o: dict, own: list[str], api: list[str], **kw):
    """subprocess.Popen of the engine, inside its walls when the turn has some (o["_walls"], set by `prepare`); the
    network proxy, if any, closes when the engine ends."""
    import subprocess
    w = o.get("_walls")
    if w is None:
        return subprocess.Popen(argv, **kw)
    argv, kw["env"], proxy = wrap(argv, kw.get("cwd") or os.getcwd(), kw.get("env") or dict(os.environ), w, own, api)
    proc = subprocess.Popen(argv, **kw)
    if proxy is not None:
        threading.Thread(target=lambda: (proc.wait(), proxy.close()), daemon=True).start()
    return proc


def prepare(o: dict) -> str:
    """Read the turn's walls into o["_walls"]; the error to answer when they cannot be built here ("" = fine)."""
    o["_walls"] = walls(o)
    if o["_walls"] is None:
        return ""
    missing = available()
    if missing:
        return ("The sandbox cannot run on this server: run `maxxing agents sandbox-setup` as root (missing: "
                + ", ".join(missing) + ").")
    m = os.uname().machine.lower()
    if m not in ARCHES:
        return (f"The sandbox cannot run on this processor ({m}): its filter of local sockets is written for x86-64"
                " and ARM64 only, and Harness never runs a walled turn without it.")
    return ""
