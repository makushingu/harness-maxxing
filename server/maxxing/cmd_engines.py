"""`maxxing engines` - the coding agent CLIs that can run the sessions' turns (maxxing/engines), from a terminal.

    maxxing engines list [--json]          the capability matrix: what each engine does with Harness, installed or not
    maxxing engines install ENGINE         install (or move to) its pinned version (opencode: a download of ~260 MB)
    maxxing engines default ENGINE         the engine of new sessions (claude-code, opencode)
    maxxing engines model ENGINE MODEL     an engine's default model (opencode: provider/model, any provider with its
                                           key in Settings -> Keys; claude-code: an alias or a model id)
    maxxing engines enable|disable         switch the feature on / off (as Settings -> Features); off = Claude Code only
"""
from __future__ import annotations

import json
import sys

from . import cli


def _configure(p) -> None:
    sub = p.add_subparsers(dest="engines_cmd", required=True)
    s = sub.add_parser("list", help="the capability matrix")
    s.add_argument("--json", action="store_true")
    s = sub.add_parser("install", help="install the pinned version of an engine")
    s.add_argument("engine")
    s = sub.add_parser("default", help="the engine of new sessions")
    s.add_argument("engine")
    s = sub.add_parser("model", help="an engine's default model")
    s.add_argument("engine")
    s.add_argument("model")
    sub.add_parser("enable", help="switch Engines on")
    sub.add_parser("disable", help="switch Engines off (every session on Claude Code)")


def _handler(a) -> int:
    from . import config, engines
    from .api.engines import _state
    c = a.engines_cmd
    if c == "list":
        st = _state()
        if a.json:
            print(json.dumps(st, indent=2))
            return 0
        print(f"Engines: {'on' if st['feature'] else 'off'} - default {st['default']}")
        rows = ("status", "auth", "resume", "steer", "inject", "aside", "plan_mode", "approvals", "modes", "sandbox",
                "memory", "skills", "mcp", "cost", "quotas", "effort", "models", "images", "agents", "oneshot")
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
    if c == "default":
        if not engines.usable(a.engine):
            print(f"unknown or unavailable engine: {a.engine}", file=sys.stderr)
            return 2
        config.update_config(engine=a.engine)
        print(f"new sessions: {a.engine}")
        return 0
    if c == "model":
        mod = engines.module(a.engine)
        if mod is None or not hasattr(mod, "model_changes"):
            print(f"no model setting for {a.engine}", file=sys.stderr)
            return 2
        try:
            config.update_config(**mod.model_changes(config.load_config(), a.model))
        except ValueError as e:
            print(str(e), file=sys.stderr)
            return 2
        print(f"{engines.caps(a.engine)['label']} model: {a.model}")
        return 0
    config.update_config(engines_feature=c == "enable")
    print(f"Engines {'on' if c == 'enable' else 'off'}")
    return 0


cli.register("engines", "coding agents that run the sessions (Claude Code, OpenCode...)", _configure, _handler)
