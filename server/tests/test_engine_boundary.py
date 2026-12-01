"""The boundary of the engines (docs/dev/ENGINES.md, "The rule"): outside `server/maxxing/engines/`, no file knows
an engine - its id, its module, its CLI, its files, the names of its tools, the fields of its output.

What still does is COUNTED and EXPLAINED, file by file, in engine_boundary.json ({file: {"n": places, "why": the
reason they are still there}}): a ratchet. This test fails when a file knows more than its count (a new leak: put it
behind the contract instead), when a new file appears in the list, when a file knows LESS (lower its count, or remove
its line: the list only shrinks) and when a line has no reason. Some places are not knowledge of an engine at all
but a word the pattern cannot tell apart (a job kind, a program's name, a provider's variable): their reason says so.

    cd server && uv run python tests/test_engine_boundary.py --write      rewrites the list after a cleanup
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
LIST = Path(__file__).with_name("engine_boundary.json")

# the shipped engines' modules (the engines' own SHIPPED list, read without importing the server) and their ids
_SHIPPED = re.search(r"^SHIPPED = \(([^)]*)\)", (ROOT / "server/maxxing/engines/__init__.py").read_text(), re.M)
MODULES = "|".join(re.findall(r"\w+", _SHIPPED.group(1)))
IDS = MODULES.replace("_", "-")

# what only an engine's own module may know
KNOWS = re.compile("|".join([
    rf"""["'](?:{IDS})["']""",                                              # an engine's id
    rf"""engines\.(?:{MODULES}|claude_\w+)\b""",                           # an engine's module
    rf"""engines import [^\n]*\b(?:{MODULES})\b""",
    r"""\b(?:total_cost_usd|modelUsage|parent_tool_use_id|stream_event|contextWindow|permission-prompt-tool)\b""",
    r"""["'](?:Bash|BashOutput|TodoWrite|AskUserQuestion|ExitPlanMode|WebFetch|WebSearch|MultiEdit|NotebookEdit)["']""",
    r"""mcp__""",                                                           # Claude Code's names of MCP tools
    r"""\bclaude_bin\b|["']claude["']\s*,|\bclaude -p\b|\bclaude mcp\b""",   # its CLI
    r"""\.claude\.json|\.credentials\.json|CLAUDE_CODE_\w+|ANTHROPIC_\w+""",  # its files, its environment
]))
SCAN = (("server/maxxing", ("*.py",)), ("web/src", ("*.ts", "*.tsx")))
SKIP = ("server/maxxing/engines/", "web/src/engines/", "web/src/features/claude/", "web/src/i18n/",
        "web/src/features/whatsnew/")


def found() -> dict[str, int]:
    out: dict[str, int] = {}
    for base, globs in SCAN:
        for g in globs:
            for f in sorted((ROOT / base).rglob(g)):
                rel = f.relative_to(ROOT).as_posix()
                if rel.startswith(SKIP) or ".test." in rel:
                    continue
                n = len(KNOWS.findall(f.read_text(errors="replace")))
                if n:
                    out[rel] = n
    return out


def listed() -> dict[str, int]:
    return {f: int(v["n"]) for f, v in json.loads(LIST.read_text()).items()}


def test_no_file_outside_the_engines_learns_more_about_an_engine():
    allowed = listed()
    got = found()
    more = {f: (n, allowed.get(f, 0)) for f, n in got.items() if n > allowed.get(f, 0)}
    assert not more, ("these files know more about an engine than before (found, allowed) - go through the contract "
                      f"(engines.driver / caps / events by kind) instead: {more}")
    less = {f: (got.get(f, 0), n) for f, n in allowed.items() if got.get(f, 0) < n}
    assert not less, f"cleaner than the list (found, listed): run `python tests/test_engine_boundary.py --write`: {less}"


def test_the_list_only_shrinks():
    """The total is written in the list: a commit that raises it shows in review."""
    allowed = listed()
    assert sum(found().values()) <= sum(allowed.values())


def test_every_place_left_has_its_reason():
    """A file of the list says why it still knows an engine: nobody adds one without explaining it."""
    short = [f for f, v in json.loads(LIST.read_text()).items() if len(str(v.get("why") or "")) < 20]
    assert not short, f"give these files a `why` in engine_boundary.json: {short}"


def test_no_capability_is_a_silent_promise():
    """Every key of an engine's CAPS is either enforced by the server or a row of the matrix of Settings -> Engine."""
    from maxxing import engines
    known = set(engines.CAP_ENFORCED) | set(engines.CAP_SHOWN)
    assert set(engines.CAP_KEYS) == known, sorted(set(engines.CAP_KEYS) ^ known)
    ui = (ROOT / "web/src/features/engines/EnginesSettings.tsx").read_text()
    rows = set(re.findall(r"\{ key: '(\w+)', label: 'engines\.cap\.", ui))
    want = set(engines.CAP_KEYS) - {"label", "vendor", "status"}  # the column's heading
    assert rows == want, sorted(rows ^ want)                     # the table of Settings -> Engine shows every key


if __name__ == "__main__":
    if "--write" in sys.argv:
        old = json.loads(LIST.read_text())      # the reasons are kept; a new file gets an empty one to fill in
        LIST.write_text(json.dumps({f: {"n": n, "why": (old.get(f) or {}).get("why", "")}
                                    for f, n in found().items()}, indent=1, sort_keys=True) + "\n")
    got = found()
    print(f"{sum(got.values())} places in {len(got)} files")
    for f, n in sorted(got.items(), key=lambda x: -x[1])[:40]:
        print(f"{n:4d}  {f}")
