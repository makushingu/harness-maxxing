"""`maxxing context audit` - what a session of a topic (or an agent) loads at its start, biggest first, and what has
not been used lately. Read only; sizes are estimates (characters / 4).

    maxxing context audit [<project>/<topic> | <project>/<topic>/<agent>] [--days N] [--json]
"""
from __future__ import annotations

import json
import sys

from . import cli


def _configure(p) -> None:
    sub = p.add_subparsers(dest="ctx_cmd", required=True)
    a = sub.add_parser("audit", help="what a topic's session or an agent loads at its start, and what is unused")
    a.add_argument("target", nargs="?", default="", help="<project>/<topic> or <project>/<topic>/<agent> "
                                                       "(none: the workspace)")
    a.add_argument("--days", type=float, default=30, help="'unused' = not started / called in the last N days (30)")
    a.add_argument("--json", action="store_true")


def _handler(a) -> int:
    from . import context_audit
    try:
        r = context_audit.audit(a.target, a.days)
    except ValueError as e:
        print(e, file=sys.stderr)
        return 2
    if a.json:
        print(json.dumps(r, ensure_ascii=False))
        return 0
    print(f"Context audit of {r['target']}   (estimates: {r['estimate']}, about 30 % off)")
    print(f"Loaded at the start of every turn: ~{r['tokens']:,} tokens, MCP tools not counted\n")
    for g in r["groups"]:
        size = f"~{g['tokens']:,} tokens" if g["tokens"] is not None else "tokens not counted"
        print(f"  {g['count']:>3}  {g['label']}: {size}")
    if r["mcp"]["error"]:
        print(f"       MCP servers not read: {r['mcp']['error']}")
    print("\nBiggest items")
    for i, it in enumerate(r["biggest"], 1):
        print(f"  {i:>2}. ~{it['tokens']:>5,}  {it['kind']:<12} {it['name']}")
    if r["mcp"]["servers"]:
        print(f"\nMCP servers (auto-loading {'on' if r['mcp']['auto'] else 'off'})")
        for s in r["mcp"]["servers"]:
            seen = f"called {s['last_used_days']:g} days ago" if s["last_used_days"] is not None else "no call recorded in 60 days"
            print(f"  {s['name']:<28} {s['scope']:<9} {'loaded' if s['loaded'] else 'not loaded':<11} {seen}")
    u = r["unused"]
    print(f"\nNot used in the last {r['days']:g} days")
    print(f"  skills ({len(u['skills'])}): " + (", ".join(u["skills"][:12]) + (" ..." if len(u["skills"]) > 12 else "") or "none"))
    print(f"  MCP servers loaded ({len(u['mcp'])}): " + (", ".join(u["mcp"]) or "none"))
    if r["suggestions"]:
        print("\nSuggestions")
        for s in r["suggestions"]:
            print(f"  - {s}")
    return 0


cli.register("context", "what a session loads at its start and what is unused: audit (read only)", _configure, _handler)
