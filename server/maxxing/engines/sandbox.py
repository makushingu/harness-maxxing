"""Harness' own sandbox around an engine that has none (matrix `sandbox: "harness"`): the whole engine process runs in
bubblewrap with the walls Claude Code's sandbox gets (agent_guard writes them in the `sandbox` block of --settings:
denyRead / allowRead / allowWrite / denyWrite, network.allowedDomains), and an agent's forbidden tools become walls
too, the same for every engine:

  - writing forbidden (Write, Edit, MultiEdit, NotebookEdit)  -> every folder read only (but the engine's own)
  - the web forbidden (WebFetch, WebSearch)                    -> no site but its model provider's API
  - an MCP server forbidden (mcp__<server>, mcp__<server>__*)  -> that server is not given to the engine

What a wall cannot express (Bash forbidden while writing is allowed, Read forbidden...) is left to the engine's own
rules when it has them (OpenCode's permissions; matrix `tool_rules`), else the turn is refused (`unenforceable`).

The network of a limited sandbox goes through a small CONNECT proxy of the adapter (allow-list of host names) on a
unix socket, exposed inside by socat on 127.0.0.1 (HTTPS_PROXY / HTTP_PROXY / ALL_PROXY), as in Claude Code's own
sandbox; a sandbox without `network` keeps the server's network (a topic's sandbox: any public site).

Inside, the engine runs with full access (nothing else asks): its own folders (binary, sessions, sign-in) are
writable, so its commands could read its sign-in - documented, the same for Claude Code's sign-in variables.
Stdlib only (the adapters run as `python -m`).
"""
from __future__ import annotations

import glob
import json
import os
import select
import shutil
import socket
import tempfile
import threading
from pathlib import Path

WRITE_TOOLS = {"Write", "Edit", "MultiEdit", "NotebookEdit"}
WEB_TOOLS = {"WebFetch", "WebSearch"}
PROXY_PORT = 3128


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
    import re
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
    {deny_read, allow_read, write: [path] | None (None = everywhere it may write today: no filesystem wall),
     deny_write, domains: [host] | None (None = the server's network), no_web_tool, mcp_off}"""
    sb = (_load(o.get("--settings")).get("sandbox") or {})
    tw = tool_walls(o.get("--disallowedTools"), o.get("--tools"))
    on = bool(sb.get("enabled"))
    if not on and not tw["no_write"] and not tw["no_web"]:
        return None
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
                rest = b""
            else:                                           # http://host[:port]/path
                hp = target.split("://", 1)[-1].split("/", 1)[0]
                host, _, port = hp.rpartition(":") if ":" in hp else (hp, "", "80")
                rest = head
            host = host.strip("[]")
            if not host_allowed(host, self.domains):
                self.denied.append(host)
                c.sendall(b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\n\r\n")
                return
            up = socket.create_connection((host, int(port or 443)), timeout=30)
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


def wrap(argv: list[str], cwd: str, env: dict[str, str], w: dict, own: list[str], api: list[str]):
    """The engine's command inside bubblewrap: (argv, env, proxy or None). `own`: the engine's folders (binary,
    sessions, sign-in), writable; `api`: the host names its model provider needs (always reachable)."""
    b = ["bwrap", "--die-with-parent", "--unshare-pid", "--unshare-ipc", "--unshare-uts", "--ro-bind", "/", "/",
         "--dev", "/dev", "--proc", "/proc"]
    write = None if w.get("write") is None else [p for p in w["write"] if os.path.isdir(p) or os.path.isfile(p)]
    if write is None:                                        # no filesystem wall: what root may write today
        b[b.index("--ro-bind")] = "--bind"
    else:                                                    # a /tmp of its own (other turns' files stay out)
        write += [p for p in os.environ.get("MAXXING_SANDBOX_WRITABLE", "").split(":") if p and os.path.isdir(p)]
        b += ["--tmpfs", "/tmp"]
        if cwd and (cwd + "/").startswith("/tmp/") and os.path.isdir(cwd):
            b += ["--ro-bind", cwd, cwd]                     # its folder stays visible (read only unless writable)
        for p in write:
            b += ["--bind", p, p]
    for p in _expand(w.get("deny_read") or []):
        b += ["--tmpfs", p] if os.path.isdir(p) and not os.path.islink(p) else ["--ro-bind", "/dev/null", p]
    for p in _expand(w.get("allow_read") or []):
        b += ["--ro-bind", p, p]
    if write is not None:
        for p in write:                                      # a writable folder under a denied one comes back
            b += ["--bind", p, p]
    for p in _expand(w.get("deny_write") or []):
        b += ["--ro-bind", p, p]
    for p in own:
        if os.path.exists(p):
            b += ["--bind", p, p]
    prog = os.path.dirname(os.path.realpath(argv[0])) if os.path.isabs(argv[0]) else ""
    if prog and not any(prog == p or prog.startswith(p.rstrip("/") + "/") for p in own):
        b += ["--ro-bind", prog, prog]                       # its program, wherever it is (MAXXING_*_BIN)
    if cwd and os.path.isdir(cwd):
        b += ["--chdir", cwd]
    env = dict(env)
    proxy = None
    if w.get("domains") is not None:
        proxy = Proxy(list(dict.fromkeys(list(api) + list(w["domains"]))))
        b += ["--unshare-net", "--bind", proxy.dir, proxy.dir, "--setenv", "MX_PROXY_SOCK", proxy.path]
        url = f"http://127.0.0.1:{PROXY_PORT}"
        for k in ("HTTPS_PROXY", "HTTP_PROXY", "ALL_PROXY", "https_proxy", "http_proxy", "all_proxy"):
            env[k] = url
        env["NO_PROXY"] = env["no_proxy"] = "localhost,127.0.0.1"
        start = (f'socat TCP-LISTEN:{PROXY_PORT},bind=127.0.0.1,fork,reuseaddr UNIX-CONNECT:"$MX_PROXY_SOCK" '
                 f'>/dev/null 2>&1 & i=0; while [ $i -lt 50 ]; do (exec 3<>/dev/tcp/127.0.0.1/{PROXY_PORT}) 2>/dev/null '
                 f'&& break; i=$((i+1)); sleep 0.05; done; exec "$@"')
        return b + ["--", "bash", "-c", start, "mx-sandbox", *argv], env, proxy
    return b + ["--", *argv], env, proxy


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
    return ""
