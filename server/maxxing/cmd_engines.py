"""`maxxing engines` - the coding agent CLI that runs every turn of Harness (maxxing/engines), from a terminal.

    maxxing engines list [--json]          the active engine and the capability matrix
    maxxing engines use ENGINE             switch the WHOLE of Harness to ENGINE (sessions, agents, crons...): refused
                                           when it is not ready (not installed, no key, not signed in)
    maxxing engines install ENGINE         install (or move to) its pinned version (opencode: a download of ~260 MB)
    maxxing engines model ENGINE MODEL     an engine's default model ("" = its own default); --small: its small model
                                           (titles, summaries); claude-code / codex accept openrouter/<vendor>/<model>
    maxxing engines favorite ENGINE MODEL [--remove]   a model shown in the chat's model picker
    maxxing engines provider ID KEY        select the vault entry (Settings -> Keys) used for a key provider ("" clears)
    maxxing engines accounts [ENGINE]      the subscription accounts of every engine that has some (or of ENGINE)
    maxxing engines accounts use ENGINE ID make that account the live one (ID or its name; a running turn keeps its own)
    maxxing engines test ENGINE [--only WORD]   run the conformance scenarios against an engine of your own (its folder,
                                           its conformance.json, or its id in <workspace>/engines): a state and a
                                           workspace of their own in a temporary folder, nothing of yours is touched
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
    s = sub.add_parser("accounts", help="the subscription accounts of an engine: list, or `use ENGINE ID`")
    s.add_argument("words", nargs="*", help="[ENGINE] | use ENGINE ID")
    s.add_argument("--json", action="store_true")
    s = sub.add_parser("test", help="run the conformance scenarios against an engine of your own")
    s.add_argument("engine", help="its folder, its conformance.json, or its id in <workspace>/engines")
    s.add_argument("--only", default="", help="only the scenarios whose name contains this")
    s.add_argument("--json", action="store_true")


def _clock(ts: float) -> str:
    """"14:05" in the workspace time zone (Settings -> General), as the limit retry says it, not the server's clock."""
    from datetime import datetime

    from . import crons
    return datetime.fromtimestamp(ts, crons.tz()).strftime("%H:%M")


def _accounts(a) -> int:
    """Never prints a credential: id, name, state."""
    from . import engines
    from .engines import accounts
    w = list(a.words)
    if w and w[0] == "use":
        if len(w) != 3:
            print("usage: maxxing engines accounts use ENGINE ID", file=sys.stderr)
            return 2
        eng, ref = w[1], w[2]
        if not accounts.supported(eng):
            print(f"{eng}: no accounts for this engine", file=sys.stderr)
            return 2
        items = accounts.public(eng)["accounts"]
        hit = next((i for i in items if i["id"] == ref), None)
        same = [i for i in items if i["label"].lower() == ref.lower()]
        if hit is None and len(same) > 1:
            print(f"{eng}: several accounts are named {ref!r}, give its id: " + ", ".join(i["id"] for i in same),
                  file=sys.stderr)
            return 2
        hit = hit or (same[0] if same else None)
        if hit is None:
            print(f"{eng}: no account {ref!r} (maxxing engines accounts {eng})", file=sys.stderr)
            return 2
        accounts.use(eng, hit["id"])
        print(f"{engines.caps(eng)['label']}: {hit['label']} is the live account (a running turn keeps its own)")
        return 0
    if len(w) > 1:
        print("usage: maxxing engines accounts [ENGINE] | use ENGINE ID", file=sys.stderr)
        return 2
    ids = w or [e for e in engines.registry() if accounts.supported(e)]
    if w and not accounts.supported(w[0]):
        print(f"{w[0]}: no accounts for this engine", file=sys.stderr)
        return 2
    out = {e: accounts.public(e) for e in ids}
    if a.json:
        print(json.dumps(out, indent=2))
        return 0
    for e, d in out.items():
        print(f"{engines.caps(e)['label']} (automatic switch: {'on' if d['auto'] else 'off'})")
        if not d["accounts"]:
            print("  no account (not signed in)")
        for i in d["accounts"]:
            lim = f"  limit reached, back at {_clock(i['limited_until'])}" if i["limited_until"] else ""
            print(f"  {i['id']}  {i['label']}{'  [active]' if i['active'] else ''}{lim}")
    return 0


def _test(a) -> int:
    """The scenarios live in the product's tests/ folder (server/tests/engine_scenarios.py, plain functions: no pytest)."""
    import shutil
    import tempfile
    from pathlib import Path

    from . import config
    here = Path(__file__).resolve().parents[1] / "tests"
    if not (here / "engine_scenarios.py").is_file():
        print(f"The conformance scenarios are not in this installation ({here / 'engine_scenarios.py'}).", file=sys.stderr)
        return 2
    target = Path(a.engine).expanduser()
    if not target.exists():
        target = Path(config.workspace()) / "engines" / a.engine
    if not target.is_dir() and not target.is_file():
        print(f"{a.engine}: no such folder or file, and no engine of that id in {target.parent}", file=sys.stderr)
        return 2
    sys.path.insert(0, str(here))
    import engine_scenarios as S
    try:
        desc = S.load(target)
    except ValueError as e:
        print(f"{e}\nAn engine declares itself in a conformance.json next to its engine.py "
              "(model: docs/dev/engine-template/conformance.json, format: server/tests/engine_scenarios.py `load`).",
              file=sys.stderr)
        return 2
    root = Path(tempfile.mkdtemp(prefix="maxxing-engine-test-"))
    label = {"ok": "ok  ", "skip": "n/a ", "FAIL": "FAIL"}

    def show(row: dict) -> None:
        if a.json:
            return
        print(f"  {label[row['status']]} {row['name'].replace('_', ' ')}  ({row['seconds']} s)", flush=True)
        if row["why"]:
            print(f"       {'not applicable: ' if row['status'] == 'skip' else ''}{row['why']}", flush=True)
    if not a.json:
        print(f"Engine {desc['id']} ({desc['source']}), scenarios run in {root}", flush=True)
    try:
        rows = S.run(desc, root, a.only, show)
    finally:
        shutil.rmtree(root, ignore_errors=True)
    n = {k: sum(r["status"] == k for r in rows) for k in ("ok", "skip", "FAIL")}
    if a.json:
        print(json.dumps(rows, indent=2))
    else:
        for r in rows:
            if r["status"] == "FAIL":
                print(f"\n--- {r['name']}\n{r.get('trace', '')}")
        print(f"{n['ok']} passed, {n['skip']} not applicable, {n['FAIL']} failed")
    return 1 if n["FAIL"] or not rows else 0


def _handler(a) -> int:
    from . import config, engines
    from .api.engines import _state
    c = a.engines_cmd
    if c == "test":
        return _test(a)
    if c == "accounts":
        return _accounts(a)
    if c == "list":
        st = _state()
        if a.json:
            print(json.dumps(st, indent=2))
            return 0
        print(f"Active engine: {st['active']}")
        rows = ("status", "rules", "auth", "resume", "steer", "inject", "aside", "plan_mode", "approvals", "modes", "sandbox",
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
            for n in e.get("note") or []:
                print(f"{e['label']}: {n}")
        return 0
    if c == "install":
        mod = engines.module(a.engine)
        if mod is None or not hasattr(mod, "install"):
            print(f"nothing to install for {a.engine}", file=sys.stderr)
            return 2
        label = engines.caps(a.engine)["label"]
        print(f"Installing {label} {mod.PIN}...", flush=True)
        ok, msg = engines.install(a.engine)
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
            have = engines.settings_of(cfg, a.engine)["favorites"]
            favs = [f for f in have if f != a.model]
            if not a.remove and a.model not in have and len(have) >= engines.FAVORITES_MAX:
                print(f"{engines.caps(a.engine)['label']}: already {engines.FAVORITES_MAX} favorites, the most there "
                      "can be: remove one first (--remove)", file=sys.stderr)
                return 2
            patch = {"favorites": favs if a.remove else favs + [a.model]}
        try:
            changes = engines.settings_changes(cfg, a.engine, patch)
            if "engines" in changes:                   # this engine only: the others as they are now (deep merge)
                changes["engines"] = {a.engine: changes["engines"][a.engine]}
            config.update_config(**changes)
        except ValueError as e:
            print(str(e), file=sys.stderr)
            return 2
        print(f"{engines.caps(a.engine)['label']}: {patch}")
        return 0
    from .api.providers import select_key
    try:
        p = select_key(a.provider, a.key)
    except ValueError as e:
        print(e.args[-1], file=sys.stderr)
        return 2
    print(f"{p['label']}: {a.key.strip() or 'no key'}")
    return 0


cli.register("engines", "the coding agent that runs Harness (Claude Code, OpenCode...)", _configure, _handler)
