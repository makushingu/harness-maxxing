"""The MCP servers of Settings -> MCP for an engine that is not Claude Code. Stdlib only (the adapters run it).

Claude Code reads them from its own config; another engine gets them from its adapter, in Claude Code's format
(then translated by the adapter): Harness's own servers (--mcp-config: the browser, the devices, and with
`mcp_auto` the servers chosen for the turn), plus - when the turn is not restricted (--strict-mcp-config) - every
server Claude Code would load in the folder (mcp_auto.candidates: user scope, then local and approved project ones).
`${VAR}` / `${VAR:-default}` in their values are expanded from the turn's environment (the Keys vault).

An agent's forbidden servers (`mcp__<server>` in --disallowedTools) are never given (sandbox.mcp_allowed).

A server signed in by OAuth in Claude Code (its token in Claude Code's .credentials.json, `mcpOAuth`) gets that
token as an `Authorization` header while it is valid - only a token recorded for the same name AND the same URL.
An expired one is not passed: the server is marked "to reconnect" for that engine (<state>/engines/mcp-auth.json,
shown in Settings -> MCP; its Connect button signs in again through Claude Code, and every engine uses the new
token), and the session is told in its instructions.
"""
from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path

_VAR = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)(?::-([^}]*))?\}")


def _expand(v):
    if isinstance(v, str):
        return _VAR.sub(lambda m: os.environ.get(m.group(1), m.group(2) or ""), v)
    if isinstance(v, list):
        return [_expand(x) for x in v]
    if isinstance(v, dict):
        return {k: _expand(x) for k, x in v.items()}
    return v


def _load(v: str) -> dict:
    try:
        return json.loads(v) if v.lstrip().startswith("{") else json.loads(Path(v).read_text())
    except (OSError, ValueError):
        return {}


def _tokens() -> dict:
    from maxxing import config
    try:
        d = json.loads((config.claude_dir() / ".credentials.json").read_text())
    except (OSError, ValueError):
        return {}
    return d.get("mcpOAuth") if isinstance(d.get("mcpOAuth"), dict) else {}


def _marks_file() -> Path:
    from maxxing import config
    return config.STATE / "engines" / "mcp-auth.json"


def marks() -> dict[str, dict[str, float]]:
    """{server name: {engine: when it was found expired}}."""
    try:
        d = json.loads(_marks_file().read_text())
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def _mark(engine: str, name: str, on: bool) -> None:
    """Mark (or clear) a server to reconnect for an engine: read-modify-write under a machine-wide lock (two turns at
    once), atomic write (unique temp file)."""
    from maxxing import config
    if on == (engine in (marks().get(name) or {})):
        return
    try:
        with config.ProcessLock("mcp-auth"):
            d = marks()
            cur = d.get(name) or {}
            if on:
                cur[engine] = time.time()
            else:
                cur.pop(engine, None)
            if cur:
                d[name] = cur
            else:
                d.pop(name, None)
            _marks_file().parent.mkdir(parents=True, exist_ok=True)
            config.write_json(_marks_file(), d)
    except OSError:
        pass


def _same_url(a, b) -> bool:
    """The token's server is this one: same URL (a token without one is never handed to a server of that name)."""
    if not isinstance(a, str) or not a or not isinstance(b, str):
        return False
    return a.rstrip("/") == b.rstrip("/")


def servers(o: dict, cwd: str, engine: str) -> tuple[dict, list[str]]:
    """({name: Claude Code config}, [server to reconnect]) for this turn of `engine`."""
    out: dict = {}
    for c in o.get("--mcp-config") or []:
        for name, s in (_load(c).get("mcpServers") or {}).items():
            if isinstance(s, dict):
                out[name] = s
    if "--strict-mcp-config" not in o.get("flags", set()):
        try:
            from maxxing import mcp_auto
            users, folder = mcp_auto.candidates(cwd, mcp_auto._read_cfg())   # noqa: SLF001
            for s in users + folder:
                out.setdefault(s.name, s.cfg)
        except (OSError, ValueError, RecursionError, ImportError):
            pass
    from maxxing.engines import sandbox
    out = {n: _expand(s) for n, s in sandbox.mcp_allowed(o, out).items()}
    tokens = list(_tokens().values())
    stale: list[str] = []
    now = time.time() * 1000
    for name, s in list(out.items()):
        if not s.get("url") or any(k.lower() == "authorization" for k in (s.get("headers") or {})):
            continue
        t = next((t for t in tokens if isinstance(t, dict) and t.get("serverName") == name
                  and _same_url(t.get("serverUrl"), s["url"])), None)
        if not t:
            continue                                     # a server without sign-in
        if t.get("accessToken") and float(t.get("expiresAt") or 0) > now + 60_000:
            s["headers"] = {**(s.get("headers") or {}), "Authorization": f"Bearer {t['accessToken']}"}
            _mark(engine, name, False)
        else:
            out.pop(name)
            stale.append(name)
            _mark(engine, name, True)
    return out, stale


def note(stale: list[str], label: str) -> str:
    """The line added to the engine's instructions when a server needs a new sign-in."""
    if not stale:
        return ""
    return (f"Note: the MCP server(s) {', '.join(stale)} need to be connected again (Settings -> MCP -> Connect) "
            f"before {label} can use them; say so if the task needs them.")
