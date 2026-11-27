"""`maxxing engines` - the coding agent CLI that runs every turn of Harness (maxxing/engines), from a terminal.

    maxxing engines list [--json]          the active engine and the capability matrix
    maxxing engines use ENGINE             switch the WHOLE of Harness to ENGINE (sessions, agents, crons...): refused
                                           when it is not ready (not installed, no key, not signed in)
    maxxing engines install ENGINE         install (or move to) its pinned version (opencode: a download of ~260 MB)
    maxxing engines model ENGINE MODEL     an engine's default model ("" = its own default); --small: its small model
                                           (titles, summaries); claude-code / codex accept openrouter/<vendor>/<model>
    maxxing engines favorite ENGINE MODEL [--remove]   a model shown in the chat's model picker
    maxxing engines provider ID KEY        select the vault entry (Settings -> Keys) used for a key provider ("" clears)
"""
from __future__ import annotations

import json
import sys

from . import cli


def _configure(p) -> None:
    sub = p.add_subparsers(dest="engines_cmd", required=True)
    s = sub.add_parser("list", help="the active engine and the capability matrix")
    s.add_argument("--json", action="store_true")
    s = sub.add_parser("use", help="switch the whole of Harness to an engine")
    s.add_argument("engine")
    s.add_argument("--before-sign-in", action="store_true",
                   help="switch even if it is not signed in yet (the installer): its sessions say what is missing")
    s = sub.add_parser("install", help="install the pinned version of an engine")
    s.add_argument("engine")
    s = sub.add_parser("model", help="an engine's default model")
    s.add_argument("engine")
    s.add_argument("model")
    s.add_argument("--small", action="store_true", help="its small model (titles, summaries)")
    s = sub.add_parser("favorite", help="a model shown in the chat's model picker")
    s.add_argument("engine")
    s.add_argument("model")
    s.add_argument("--remove", action="store_true")
    s = sub.add_parser("provider", help="the vault entry used for a key provider")
    s.add_argument("provider")
    s.add_argument("key")


def _handler(a) -> int:
    from . import config, engines
    from .api.engines import _state
    c = a.engines_cmd
    if c == "list":
        st = _state()
        if a.json:
            print(json.dumps(st, indent=2))
            return 0
        print(f"Active engine: {st['active']}")
        rows = ("status", "auth", "resume", "steer", "inject", "aside", "plan_mode", "approvals", "modes", "sandbox",
                "memory", "skills", "mcp", "cost", "quotas", "effort", "models", "via", "images", "agents", "oneshot")
        es = st["engines"]
        print(f"{'':12}" + "".join(f"{e['label'][:16]:<18}" for e in es))
        for r in rows:
            def cell(v) -> str:
                return ("yes" if v else "no") if isinstance(v, bool) else (",".join(v) if isinstance(v, list) else str(v))
            print(f"{r:<12}" + "".join(f"{cell(e.get(r))[:16]:<18}" for e in es))
        for e in es:
            if e.get("needs"):
                print(f"{e['label']}: needs {', '.join(e['needs'])}")
        return 0
    if c == "install":
        mod = engines.module(a.engine)
        if mod is None or not hasattr(mod, "install"):
            print(f"nothing to install for {a.engine}", file=sys.stderr)
            return 2
        label = engines.caps(a.engine)["label"]
        print(f"Installing {label} {mod.PIN}...", flush=True)
        ok, msg = mod.install()
        print(f"{label} {msg}" if ok else msg, file=sys.stdout if ok else sys.stderr)
        return 0 if ok else 1
    if c == "use":
        from .api.engines import switch
        try:
            switch(a.engine, force=a.before_sign_in)
        except ValueError as e:
            print(e.args[-1], file=sys.stderr)
            return 2
        print(f"Harness now runs on {engines.caps(a.engine)['label']} (every session at its next message)")
        return 0
    if c in ("model", "favorite"):
        cfg = config.load_config()
        if c == "model":
            patch = {"small_model" if a.small else "model": a.model}
        else:
            favs = [f for f in engines.settings_of(cfg, a.engine)["favorites"] if f != a.model]
            patch = {"favorites": favs if a.remove else favs + [a.model]}
        try:
            config.update_config(**engines.settings_changes(cfg, a.engine, patch))
        except ValueError as e:
            print(str(e), file=sys.stderr)
            return 2
        print(f"{engines.caps(a.engine)['label']}: {patch}")
        return 0
    from . import providers, vault
    p = providers.get(a.provider)
    if not p or p["kind"] != "key":
        print(f"unknown key provider: {a.provider} ({', '.join(x['id'] for x in providers.PROVIDERS if x['kind'] == 'key')})",
              file=sys.stderr)
        return 2
    if a.key and vault.get(a.key) is None:
        print(f"no key named {a.key} in the vault (maxxing keys list)", file=sys.stderr)
        return 2
    cur = dict(config.load_config().get("providers") or {})
    cur[a.provider] = {**(cur.get(a.provider) or {}), "key": a.key}
    config.update_config(providers=cur)
    print(f"{p['label']}: {a.key or 'no key'}")
    return 0


cli.register("engines", "the coding agent that runs Harness (Claude Code, OpenCode...)", _configure, _handler)
