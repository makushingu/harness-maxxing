"""Tool rules: what a turn may or may not call, written once for every engine (docs/dev/ENGINES.md, Policy).

A rule is a string, in a Policy (`deny`, `allow`), in an agent's tool lists, in a topic's "Always allow" list:

    kind                 every tool of that kind                    shell   edit   web_search   mcp
    kind(pattern)        only the calls the pattern matches         shell(git push:*)   edit(/srv/site/**)
                                                                    read(/home/me/.ssh/**)   fetch(domain:example.com)
                                                                    mcp(github)   mcp(github/create_issue)
    Name / Name(pattern) a tool by the name its engine gives it     Grep   Bash(npm test:*)   mcp__github__create_issue

`kind` is one of contract.TOOL_KINDS. A path pattern is absolute (`/**` = all a folder holds, `*` inside a name).
A native rule (a tool's own name) is given as it is to the engine that has such a tool; for the other engines it
counts by the kind of that tool when Harness knows it (`NATIVE_KIND`: the names of Claude Code, which the rules
written before the contract use), else it is ignored. Stdlib only.
"""
from __future__ import annotations

import re

from maxxing.engines.contract import TOOL_KINDS

_RULE = re.compile(r"^([A-Za-z_][\w-]*)(?:\((.*)\))?$", re.S)

# Claude Code's tool names -> kind: how a native rule written for it counts on another engine
NATIVE_KIND = {
    "Bash": "shell", "BashOutput": "shell", "KillShell": "shell", "Read": "read", "NotebookRead": "read",
    "Write": "write", "Edit": "edit", "MultiEdit": "edit", "NotebookEdit": "edit", "Grep": "search", "Glob": "search",
    "LS": "search", "WebFetch": "fetch", "WebSearch": "web_search", "Task": "subagent", "Agent": "subagent",
    "TodoWrite": "todo", "Skill": "skill", "ExitPlanMode": "plan", "AskUserQuestion": "ask_user",
}


def parse(rule: str) -> tuple[str, str, bool]:
    """A rule -> (kind, pattern, native). A native rule gives the kind of its tool ("other" when unknown) and
    native=True; `mcp__server__tool` gives ("mcp", "server/tool"). ("", "", False): not a rule."""
    m = _RULE.match((rule or "").strip())
    if not m:
        return "", "", False
    name, arg = m.group(1), m.group(2) or ""
    if name in TOOL_KINDS:
        return name, arg, False
    if name.startswith("mcp__"):
        srv, _, tool = name[5:].partition("__")
        return "mcp", f"{srv}/{tool}" if tool else srv, True
    return NATIVE_KIND.get(name, "other"), arg, True


def is_native(rule: str) -> bool:
    return parse(rule)[2]


def rule(kind: str, pattern: str = "") -> str:
    return f"{kind}({pattern})" if pattern else kind


def read(path: str) -> str:
    return f"read({path})"


def edit(path: str) -> str:
    return f"edit({path})"


def shell(pattern: str) -> str:
    return f"shell({pattern})"


def fetch(domain: str) -> str:
    return f"fetch(domain:{domain})"


def mcp(server: str, tool: str = "") -> str:
    return f"mcp({server}/{tool})" if tool else f"mcp({server})"


def kinds(rules: list[str]) -> set[str]:
    """The kinds a list of rules forbids or allows as a whole (rules without a pattern)."""
    out = set()
    for r in rules or []:
        kind, arg, _ = parse(r)
        if kind and not arg:
            out.add(kind)
    return out


def mcp_servers(rules: list[str]) -> set[str]:
    """The MCP servers a list of rules names as a whole (`mcp(server)`, `mcp__server`)."""
    out = set()
    for r in rules or []:
        kind, arg, _ = parse(r)
        if kind == "mcp" and arg and "/" not in arg:
            out.add(arg)
    return out
