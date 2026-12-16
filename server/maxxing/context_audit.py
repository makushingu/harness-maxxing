"""Context audit: what a session (or an agent) of a topic loads before the first word is typed, and what of it
has not been used lately. Read only: it reads CLAUDE.md files, skills, the MCP servers' declarations and the
session logs, and writes nothing.

Sizes are ESTIMATES: characters / CHARS_PER_TOKEN, the rough rule the rest of Harness uses (about 30 % off for
code or non-English text). The skill listing is the name + description of each skill that Claude may start by
itself (as `depcheck.skill_listing`); an MCP server's tools are not counted (their list is only known when the
server connects), they are named as "not counted".
"""
from __future__ import annotations

import re
import time
from pathlib import Path
from typing import Any

from . import config

CHARS_PER_TOKEN = 4
IMPORT_DEPTH = 5                  # Claude Code follows `@file` imports 5 levels deep
FILE_MAX = 1 << 20                # bytes read of one CLAUDE.md / memory.md
DAYS = 30                         # "lately": the same window as the memory review's idle skills
TOP = 8
FILES_MAX = 100                   # instruction files followed in one audit (a CLAUDE.md that imports a whole tree)

_IMPORT = re.compile(r"(?<![\w@/.-])@((?:~/|\.{1,2}/|/)?[\w./-]*[\w-]\.[A-Za-z0-9]+)")


def tokens(chars: int) -> int:
    return (chars + CHARS_PER_TOKEN - 1) // CHARS_PER_TOKEN


def target_dir(target: str) -> tuple[str, Path]:
    """(path relative to the workspace, folder) of `acme/blog`, `acme/blog/writer` (an agent), a full path
    (`projects/acme/topics/blog`, `.../agents/writer`) or "" (the workspace). ValueError: no such folder."""
    ws = config.workspace()
    t = (target or "").strip().strip("/")
    parts = t.split("/") if t else []
    if parts and parts[0] == "projects":
        rel = t
    elif len(parts) == 2:
        rel = f"projects/{parts[0]}/topics/{parts[1]}"
    elif len(parts) == 3:
        rel = f"projects/{parts[0]}/topics/{parts[1]}/agents/{parts[2]}"
    elif not parts:
        rel = ""
    else:
        raise ValueError(f"{target!r}: use <project>/<topic>, <project>/<topic>/<agent> or its path")
    d = (ws / rel).resolve()
    if ".." in rel.split("/") or not d.is_dir() or (rel and ws.resolve() not in d.parents):
        raise ValueError(f"{target!r}: no such topic or agent in the workspace")
    return rel, d


def _without_code(text: str) -> str:
    text = re.sub(r"^(```|~~~).*?^\1[^\n]*$", "", text, flags=re.S | re.M)       # fenced blocks
    return re.sub(r"`[^`\n]*`", "", text)                                          # inline code


def _read(f: Path) -> str | None:
    try:
        if not f.is_file():
            return None
        with f.open(encoding="utf-8", errors="replace") as fh:
            return fh.read(FILE_MAX)
    except OSError:
        return None


def memory_chain(cwd: Path) -> list[dict]:
    """The instruction files a session started in `cwd` loads: the CLAUDE.md of the folder and of each parent, the
    user's own, and what they import with `@file` (up to IMPORT_DEPTH deep). [{path, chars, tokens, via}]"""
    out: list[dict] = []
    seen: set[Path] = set()
    home = [config.workspace().resolve(), config.claude_dir().resolve()]

    def add(f: Path, via: str, depth: int) -> None:
        f = f.resolve()
        if f in seen or len(out) >= FILES_MAX:
            return
        if via.startswith("@") and not any(f == r or r in f.parents for r in home):
            # an import that leaves the workspace and the Claude folder (a symbolic link, `@/etc/...`, `@~/...`): Claude
            # loads it, so its size counts, but the audit only stats it: no content read, no imports followed from it
            try:
                size = f.stat().st_size if f.is_file() else None
            except OSError:
                size = None
            if size is not None:
                seen.add(f)
                out.append({"path": str(f), "chars": size, "tokens": tokens(size), "via": via + " (outside, size only)"})
            return
        text = _read(f)
        if text is None:
            return
        seen.add(f)
        out.append({"path": str(f), "chars": len(text), "tokens": tokens(len(text)), "via": via})
        if depth >= IMPORT_DEPTH:
            return
        for m in _IMPORT.finditer(_without_code(text)):
            ref = m.group(1)
            add(Path(ref).expanduser() if ref.startswith(("~", "/")) else f.parent / ref, f"@ in {f.name}", depth + 1)

    for d in [cwd.resolve(), *cwd.resolve().parents][::-1]:
        add(d / "CLAUDE.md", "folder chain", 0)
        add(d / "CLAUDE.local.md", "folder chain", 0)
    add(config.claude_dir() / "CLAUDE.md", "user", 0)
    return out


def skills_listing(rel: str) -> list[dict]:
    """The skills a session of `rel` can start and that Claude may start by itself (name + description are in
    every prompt); the ones only started by /name are not listed. [{name, origin, path, chars, tokens}]"""
    from . import skills
    out = []
    for k in skills.for_topic(rel):
        if k.get("hidden"):
            continue
        chars = len(k["folder"]) + len(k.get("description") or "")
        out.append({"name": k["name"], "folder": k["folder"], "origin": k["origin"], "path": k["path"],
                    "chars": chars, "tokens": tokens(chars)})
    return out


def used_skills(days: float) -> set[str]:
    from . import memory_review
    return memory_review._used_skills(time.time() - days * 86400)     # noqa: SLF001 - one reader of the logs


def mcp_servers(rel: str, cwd: Path, days: float) -> dict[str, Any]:
    """The MCP servers a turn of `rel` can get: {auto, servers: [{name, scope, loaded, pinned, last_used}],
    error}. `loaded` follows what the runner does (mcp_auto.plan): with `mcp_auto` off every server; on, the
    topic's own servers, the ones it used lately and the ones an agent pins."""
    from . import agents, mcp_auto
    auto = bool(config.load_config().get("mcp_auto"))
    try:
        cfg = mcp_auto._read_cfg()                                    # noqa: SLF001
        users, folder = mcp_auto.candidates(str(cwd), cfg if isinstance(cfg, dict) else {})
        conns = [mcp_auto.Server(n, "connector", {}) for n in mcp_auto.connectors()]
    except Exception as e:  # noqa: BLE001 - no engine keeps an MCP store, or its config is unreadable
        return {"auto": auto, "servers": [], "error": str(getattr(e, "message", "") or e)[:200]}
    pinned = {mcp_auto.norm(n) for n in agents.load(rel).get("mcp") or []} if agents.is_agent_path(rel) else set()
    last = mcp_auto.used(rel)
    now = time.time()
    rows = []
    for s in [*folder, *users, *conns]:
        n = mcp_auto.norm(s.name)
        when = last.get(n)
        own = s in folder
        rows.append({"name": s.name, "scope": s.scope, "pinned": n in pinned,
                     "loaded": (not auto) or own or n in pinned or n in last,
                     "last_used_days": round((now - when) / 86400, 1) if when else None,
                     "idle": not (when and now - when <= days * 86400)})
    return {"auto": auto, "servers": rows, "error": ""}


def audit(target: str = "", days: float = DAYS) -> dict[str, Any]:
    from . import memory
    rel, cwd = target_dir(target)
    files = memory_chain(cwd)
    skills = skills_listing(rel)
    used = used_skills(days)
    for k in skills:
        k["unused"] = k["name"] not in used and k["folder"] not in used
    mcp = mcp_servers(rel, cwd, days)
    limit, weight = memory.max_lines(), memory.max_bytes()
    for f in files:
        f["over"] = False
        if limit and Path(f["path"]).name == "memory.md" and "outside" not in f["via"]:
            text = _read(Path(f["path"])) or ""
            f["over"] = text.count("\n") + 1 > limit or len(text.encode()) > weight
    groups = [
        {"kind": "instructions", "label": "CLAUDE.md chain (with the memory.md they import)", "count": len(files),
         "tokens": sum(f["tokens"] for f in files)},
        {"kind": "skills", "label": "skills listed in every prompt", "count": len(skills),
         "tokens": sum(k["tokens"] for k in skills)},
        {"kind": "mcp", "label": "MCP servers loaded", "count": sum(1 for s in mcp["servers"] if s["loaded"]),
         "tokens": None},
    ]
    items = [{"kind": "instructions", "name": f["path"], "tokens": f["tokens"]} for f in files] \
        + [{"kind": "skills", "name": k["name"], "tokens": k["tokens"]} for k in skills]
    items.sort(key=lambda x: -x["tokens"])
    res = {"target": rel or "(workspace)", "folder": str(cwd), "days": days, "estimate": f"characters / {CHARS_PER_TOKEN}",
           "tokens": sum(g["tokens"] or 0 for g in groups), "groups": groups, "biggest": items[:TOP],
           "instructions": files, "skills": skills, "mcp": mcp}
    res["unused"] = {"skills": [k["name"] for k in skills if k["unused"]],
                     "mcp": [s["name"] for s in mcp["servers"] if s["loaded"] and s["idle"]]}
    res["suggestions"] = suggestions(res, rel)
    return res


def suggestions(r: dict, rel: str) -> list[str]:
    """What to change, each with a setting or command that already exists."""
    out = []
    for f in r["instructions"]:
        if f["over"]:
            out.append(f"{f['path']} is over the memory limit (~{f['tokens']:,} tokens): run the `memory-compaction` skill")
    own = [k for k in r["skills"] if k["unused"] and k["origin"] in ("user", "workspace")]
    if own:
        out.append(f"{len(own)} skill(s) of yours were not started in {r['days']:g} days "
                   f"(~{sum(k['tokens'] for k in own):,} tokens): move a folder to projects/<project>/.claude/skills so only "
                   "that project lists it, or add `disable-model-invocation: true` to its SKILL.md (only /name starts it)")
    mcp = r["mcp"]
    if not mcp["error"]:
        spare = [s for s in mcp["servers"] if s["loaded"] and s["idle"]]
        if spare and not mcp["auto"]:
            out.append(f"{len(spare)} MCP server(s) are loaded in every turn and unused here lately: turn on "
                       "Settings -> MCP -> load only the servers a session needs (config `mcp_auto`)")
        elif spare:
            out.append("MCP servers loaded here and unused lately: " + ", ".join(s["name"] for s in spare[:5])
                       + (f": `maxxing mcp remove NAME --where {rel}` for one set up for this topic" if rel else ""))
    return out
