"""How agents are chained: a read-only view built from the "agent" triggers (agents.py: chain_after).

`flow(list_agents(counts=False))` -> edges, roots, chains, cycles, too_deep, dangling. Pure: no file, no state.
Used by `maxxing agents flow` and GET /api/agents/flow.
"""
from __future__ import annotations

from .agents import MAX_DEPTH, parse

MAX_CHAINS = 500


def _label(path: str) -> str:
    return path.rsplit("/", 1)[-1]


def flow(agents: list[dict], project: str | None = None) -> dict:
    """agents: what list_agents returns (path, enabled, triggers). project: keep the links that touch it."""
    known = {a["path"]: a for a in agents}
    edges, dangling = [], []
    for a in agents:
        for t in a.get("triggers") or []:
            if t.get("kind") != "agent" or t.get("enabled") is False:
                continue
            src, dst = t.get("agent") or "", a["path"]
            if project and project not in ((parse(src) or ("",))[0], parse(dst)[0]):
                continue
            row = {"from": src, "to": dst, "on": t.get("on") or "ok", "match": t.get("match") or ""}
            (edges if src in known else dangling).append(row)
    nxt: dict[str, list[str]] = {}
    for e in edges:
        if e["to"] not in nxt.setdefault(e["from"], []):
            nxt[e["from"]].append(e["to"])
    targets = {e["to"] for e in edges}
    roots = sorted(s for s in nxt if s not in targets)
    chains, cycles, too_deep = [], [], []
    budget = [MAX_CHAINS]                          # a dense graph has exponentially many paths: stop at a few hundred

    def walk(path: list[str]) -> None:
        if budget[0] <= 0:
            return
        more = nxt.get(path[-1], [])
        for n in more:
            if n in path:                          # A -> B -> A: the runs stop at MAX_DEPTH hops
                loop = path[path.index(n):]
                k = loop.index(min(loop))
                loop = loop[k:] + loop[:k]
                if loop not in cycles:
                    cycles.append(loop)
        more = [n for n in more if n not in path]
        deep = len(path) - 1 >= MAX_DEPTH + 1      # one hop past the limit is enough to say "too deep"
        if not more or deep:
            budget[0] -= 1
            chains.append(path)
            if deep:
                too_deep.append(path)
            return
        for n in more:
            walk(path + [n])

    reached: set[str] = set()

    def mark(n: str) -> None:                      # every agent a walk starts from or leads to
        if n not in reached:
            reached.add(n)
            for m in nxt.get(n, []):
                mark(m)

    for r in roots:
        mark(r)
        walk([r])
    for n in sorted(nxt):                          # loops no root leads to (every member is also a target)
        if n not in reached:
            mark(n)
            walk([n])
    cycles.sort()
    off = sorted({p for p in {e[k] for e in edges for k in ("from", "to")} if not known[p].get("enabled", True)})
    return {"max_depth": MAX_DEPTH, "edges": edges, "roots": roots,
            "chains": [c for c in chains if len(c) > 1], "cycles": cycles,
            "too_deep": [c for c in too_deep if len(c) > 1], "dangling": dangling, "disabled": off}


def _edge_text(e: dict) -> str:
    cond = f"on {e['on']}" + (f', match "{e["match"]}"' if e["match"] else "")
    return f"{_label(e['from'])} -> {_label(e['to'])} ({cond})"


def render_text(f: dict) -> str:
    """Plain lines: the links, the chains from their roots, then what looks wrong."""
    if not f["edges"] and not f["dangling"]:
        return "No agent is chained to another (see `maxxing agents after`)."
    out = [_edge_text(e) for e in f["edges"]]
    if f["chains"]:
        out += ["", "Chains:"] + ["  " + " -> ".join(_label(p) for p in c) for c in f["chains"]]
    for c in f["cycles"]:
        out.append(f"Cycle: {' -> '.join(_label(p) for p in c + c[:1])} (runs stop after {f['max_depth']} hops)")
    for c in f["too_deep"]:
        out.append(f"Too deep: {' -> '.join(_label(p) for p in c)} (more than {f['max_depth']} hops: "
                   "the agents past the limit never start)")
    for e in f["dangling"]:
        out.append(f"Dangling: {e['to']} waits for {e['from']}, which no longer exists")
    for p in f["disabled"]:
        out.append(f"Off: {p}")
    return "\n".join(out)


def render_mermaid(f: dict) -> str:
    """A `graph LR` block (labels are the agent names; the dashed arrows start from missing agents)."""
    ids: dict[str, str] = {}

    def node(p: str) -> str:
        i = ids.setdefault(p, f"n{len(ids)}")
        return f'{i}["{_label(p).replace(chr(34), "")}"]'

    lines = ["graph LR"]
    for e in f["edges"] + f["dangling"]:
        arrow = "-.->" if e in f["dangling"] else "-->"
        lab = " ".join((e["on"] + (f': {e["match"]}' if e["match"] else "")).split())
        lines.append(f'  {node(e["from"])} {arrow}|{lab.replace("|", "/").replace(chr(34), "")}| {node(e["to"])}')
    return "\n".join(lines)
