"""The skills of Harness for an engine that does not read Claude Code's folders: the same SKILL.md files (Claude
Code's skills folder, then `.claude/skills` of the session's folder and of every folder above it in the workspace -
the nearer one wins on a name), given as a short catalogue in the engine's instructions. The engine reads a SKILL.md
when a task matches, as Claude Code does (only the names and descriptions are sent up front). Stdlib only."""
from __future__ import annotations

import os
import stat
from pathlib import Path

MAX_SKILLS = 120
MAX_DESC = 300
INTRO = ("## Skills\nSkills are written procedures for specific tasks. When a task matches one, first read its "
         "SKILL.md (the path below) and follow it; it may point to other files of its folder.")


def _front(text: str) -> dict:
    """The front matter as Settings -> Skills reads it (folded values, top-level keys only)."""
    from maxxing.skills import _front as front
    return front(text)


def _head(f: Path, n: int = 4000) -> str:
    """The first n bytes of a regular file (never a pipe or a device that would block or never end, and never
    a link: `maxxing.skills._read` refuses those for the same reason - a link could read any file of the
    server, and the two readers of one SKILL.md must agree)."""
    fd = os.open(f, os.O_RDONLY | os.O_NONBLOCK | getattr(os, "O_NOFOLLOW", 0))
    with os.fdopen(fd, "rb") as fh:
        if not stat.S_ISREG(os.fstat(fh.fileno()).st_mode):
            raise OSError(f"{f}: not a regular file")
        return fh.read(n).decode("utf-8", errors="replace")


def folders(cwd: str) -> list[Path]:
    """Where the skills are, farthest first: Claude Code's own folder, then the workspace down to `cwd` - and,
    when `cwd` is outside the workspace (a worktree in the state folder, a topic launched elsewhere), its own
    folder at least: the project's `.claude/skills` are never lost."""
    from maxxing import config
    out = [config.claude_dir() / "skills"]
    here = Path(cwd).resolve()
    try:
        ws = config.workspace().resolve()
        chain = [p for p in [here, *here.parents] if p == ws or ws in p.parents]
    except Exception:  # noqa: BLE001 - no workspace: the folder itself
        chain = [here]
    out += [p / ".claude" / "skills" for p in reversed(chain or [here])]
    return out


def found(cwd: str) -> dict[str, dict]:
    """{name: {description, path}} of every skill the session's folder sees."""
    out: dict[str, dict] = {}
    for d in folders(cwd):
        try:
            entries = sorted(d.iterdir())
        except OSError:
            continue
        for s in entries:
            f = s / "SKILL.md"
            try:
                fm = _front(_head(f))
            except OSError:
                continue
            if fm.get("disable-model-invocation", "").lower() == "true":
                out.pop(fm.get("name") or s.name, None)    # only started by /name: never offered to an engine
                continue
            name = fm.get("name") or s.name
            out[name] = {"description": (fm.get("description") or "")[:MAX_DESC], "path": str(f)}
    return out


def catalogue(cwd: str) -> str:
    """The text added to the engine's instructions ("" = no skill)."""
    sk = found(cwd)
    if not sk:
        return ""
    lines = [f"- {n}: {v['description']} ({v['path']})" for n, v in sorted(sk.items())[:MAX_SKILLS]]
    return INTRO + "\n" + "\n".join(lines)
