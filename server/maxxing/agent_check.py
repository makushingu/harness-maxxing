"""Readiness of an agent (`maxxing agents check`, GET /api/agents/{p}/{t}/{a}/check): what would make a run fail or
stop alone, found before it runs. Reads files only (its role, memory, agent.json, the vault's names, Claude Code's MCP
config, its thread): no network call, never a secret's value.

Each item: {level: "error"|"warning"|"info", code, text, fix}. Codes: key_not_given, key_missing, key_check_failed,
key_unknown, mcp_missing, mcp_pinned_missing, mcp_not_pinned, browser_off, devices_off, path_missing, path_temporary,
role_long, memory_long, schedule_rules, schedule_mismatch, broken, runs.

An item the owner knows about can be ignored (`maxxing agents check <agent> --ignore CODE[:SUBJECT]`): kept in the
agent's state, shown as one info line. `subject` is the path of path_* items, the job id of schedule_rules, the time
(or "hourly") of schedule_mismatch.
"""
from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path

from . import agents

ROLE_MAX = 12_000                       # characters of CLAUDE.md beyond which a role tends to contradict itself
MEMORY_MAX = 12_000                     # characters of memory.md: read at every run, rules in it drift from the role
SCHEDULE_PROMPT_MAX = 600               # characters of a schedule's message beyond which it carries rules of its own
RUNS_DAYS = 7
PATHS_MAX = 30                          # paths of a role looked at
TEXT_MAX = 200_000                      # characters of role + memory searched

DOLLAR_RE = re.compile(r"\$\{?([A-Z][A-Z0-9_]{1,63})\b")
WORD_RE = re.compile(r"(?<![A-Za-z0-9_])([A-Z][A-Z0-9]*(?:_[A-Z0-9]+)+|[A-Z][A-Z0-9]{2,})(?![A-Za-z0-9_])")
TOOL_RE = re.compile(r"[A-Za-z0-9_-]+")       # words that may be an MCP tool name (the MCP store tells which)
PATH_RE = re.compile(r"(?<![\w.~$/:@-])(/(?:[\w.@+-]+/)*[\w.@+-]+/?)(?![\w<{*$/])")
# shell and Harness variables a role may name that are not keys of the vault
NOT_KEYS = {"HOME", "PATH", "USER", "PWD", "SHELL", "TMPDIR", "LANG", "TERM", "TZ", "HOSTNAME", "OLDPWD", "RANDOM",
            "SECONDS", "LINENO", "IFS", "UID", "EUID", "PPID", "REPLY", "OPTARG", "OPTIND", "BASH_SOURCE"}
NOT_KEY_PREFIXES = ("MAXXING_", "CLAUDE_", "ANTHROPIC_", "XDG_", "LC_", "BASH_", "GIT_", "NODE_", "PYTHON")
BROWSER_SERVER, DEVICES_SERVER = "maxxing-browser", "harness-devices"


def _item(level: str, code: str, text: str, fix: str = "", subject: str = "") -> dict:
    return {"level": level, "code": code, "text": text, "fix": fix, "subject": subject}


# ---- ignored items -----------------------------------------------------------------------------
def ignored(path: str) -> list[str]:
    v = agents._read_state(path).get("check_ignore")       # noqa: SLF001
    return [str(x) for x in v if isinstance(x, str)] if isinstance(v, list) else []


def set_ignored(path: str, add: list[str] = (), remove: list[str] = ()) -> list[str]:
    """Add / remove entries "code" or "code:subject" -> the list now."""
    agents._must_exist(path)       # noqa: SLF001
    with agents._lock:              # noqa: SLF001
        st = agents._read_state(path)       # noqa: SLF001
        gone = {str(x).strip() for x in remove}
        cur = [x for x in ignored(path) if x not in gone]
        for x in add:
            x = str(x).strip()[:300]
            if x and x not in cur:
                cur.append(x)
        cur = cur[:100]                                    # what is kept is what is shown
        st["check_ignore"] = cur
        agents._write_state(path, st)       # noqa: SLF001
    return cur


def _is_ignored(item: dict, ign: list[str]) -> bool:
    return item["code"] in ign or (bool(item.get("subject")) and f"{item['code']}:{item['subject']}" in ign)


def _read(f: Path) -> str:
    try:
        return f.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def _ref(path: str) -> str:
    p = agents.parse(path)
    return "/".join(p) if p else path


def _keys_arg(names: list[str]) -> str:
    return "keys='" + json.dumps(names) + "'"


def _keys(path: str, a: dict, text: str) -> list[dict]:
    from . import vault
    try:
        have = {r["name"] for r in vault.list_secrets()}
        checks = vault.checks()
    except Exception:  # noqa: BLE001 - an unreadable vault: nothing to compare with
        have, checks = set(), {}
    mine = list(a["keys"])
    ref = _ref(path)
    out: list[dict] = []
    named = {m for m in DOLLAR_RE.findall(text)}
    words = {m for m in WORD_RE.findall(text) if m in have}
    asked = sorted({*named, *words} - set(mine))
    give = [k for k in asked if k in have]
    for k in give:
        out.append(_item("error", "key_not_given", f"Its role or memory uses the key {k}, which its runs do not get.",
                         f"maxxing agents set {ref} {_keys_arg(mine + give)}  (or Settings -> Keys on its page)"))
    for k in asked:
        if k in have or k in NOT_KEYS or k.startswith(NOT_KEY_PREFIXES) or vault.is_reserved(k):
            continue
        out.append(_item("warning", "key_unknown", f"Its role or memory uses ${k}, which is not a key of the vault.",
                         f"If it is a secret: add it in Settings -> Keys (printf %s \"$VALUE\" | maxxing keys set {k}), "
                         f"then: maxxing agents set {ref} {_keys_arg(mine + [k])}"))
    for k in mine:
        if k not in have:
            out.append(_item("error", "key_missing", f"The key {k} it gets is not in the vault: its runs miss it.",
                             f"Add it in Settings -> Keys (printf %s \"$VALUE\" | maxxing keys set {k}), or remove it: "
                             f"maxxing agents set {ref} {_keys_arg([x for x in mine if x != k])}"))
        elif (c := checks.get(k)) and c.get("ok") is False:
            out.append(_item("error", "key_check_failed", f"The check of the key {k} failed: {c.get('out') or '?'}",
                             f"Replace the key in Settings -> Keys, then: maxxing keys check {k}"))
    return out


def _mcp(path: str, a: dict, text: str) -> list[dict]:
    from . import config, mcp_auto
    found = {srv for w in set(TOOL_RE.findall(text)) if (srv := mcp_auto.tool_server(w))}
    out: list[dict] = []
    ref = _ref(path)
    browser_on = bool((a.get("browser") or {}).get("enabled"))
    if mcp_auto.norm(BROWSER_SERVER) in found and not browser_on:
        out.append(_item("warning", "browser_off", "Its role uses the Harness Browser, which "
                                                   "is off for this agent: its runs do not get those tools.",
                         f"maxxing agents set {ref} browser.enabled=true  (or Browser on its settings)"))
    if mcp_auto.norm(DEVICES_SERVER) in found and not a.get("devices"):
        out.append(_item("warning", "devices_off", "Its role uses the devices, but no device "
                                                   "is turned on for this agent.",
                         f"maxxing agents set {ref} devices='[\"<device id>\"]'  (or Devices on its settings)"))
    found -= {mcp_auto.norm(n) for n in mcp_auto.TURN_NAMES}
    pinned = list(a.get("mcp") or [])
    if not found and not pinned:
        return out
    cwd = str(agents.folder(path))
    try:
        known = mcp_auto.known_names(cwd)
        everywhere = set(known) - set(mcp_auto.known_names(None))    # the folder's own servers: always loaded
    except Exception:  # noqa: BLE001 - the MCP store cannot be read
        return out
    by_norm = {mcp_auto.norm(n): n for n in known}
    auto = bool(config.load_config().get("mcp_auto"))
    used = set()
    if auto:
        for p in (path, agents.topic_of(path)):
            try:
                used |= set(mcp_auto.used(p))
            except Exception:  # noqa: BLE001
                pass
    pinned_norm = {mcp_auto.norm(n) for n in pinned}
    for n in pinned:
        if mcp_auto.norm(n) not in by_norm:
            out.append(_item("error", "mcp_pinned_missing", f"The MCP server {n} pinned for its runs is no longer in "
                                                            "Claude Code.",
                             f"Add it again in Settings -> MCP, or unpin it: maxxing agents set {ref} "
                             f"mcp='{json.dumps([x for x in pinned if x != n])}'"))
    for s in sorted(found):
        if s not in by_norm:
            out.append(_item("error", "mcp_missing", f"Its role uses the MCP server {s}, which is not "
                                                     "set up in Claude Code.",
                             "Add it in Settings -> MCP (or: maxxing mcp add ...)"))
        elif auto and s not in pinned_norm and s not in used and by_norm[s] not in everywhere:
            name = by_norm[s]
            out.append(_item("warning", "mcp_not_pinned", f"The MCP server {name} it uses may be missing in a run: "
                                                          "MCP auto-loading gives a run only the servers its topic "
                                                          "used lately.",
                             f"Pin it: maxxing agents set {ref} mcp='{json.dumps(pinned + [name])}'  "
                             "(or MCP servers on its settings)"))
    return out


def _paths(role: str) -> list[dict]:
    out: list[dict] = []
    seen: set[str] = set()
    for m in PATH_RE.finditer(role):
        p = m.group(1).rstrip(".,;:")
        if p in seen or len(p) < 2:
            continue
        seen.add(p)
        top = p.strip("/").split("/", 1)[0]
        if not top or not os.path.isdir("/" + top):          # "/api/agents", "and/or": not a path of this server
            continue
        if len(seen) > PATHS_MAX:
            break
        parts = p.strip("/").split("/")
        temp = parts[0] == "tmp" or "tmp" in parts[:-1] or (parts[-1] == "tmp" and p.endswith("/"))
        if not os.path.exists(p):
            out.append(_item("error", "path_missing", f"Its role cites {p}, which does not exist"
                                                      + (" (a temporary folder, cleaned since?)." if temp else "."),
                             "Put the file in the agent's folder (or the topic) and change the role to cite it there.", p))
        elif temp:
            out.append(_item("warning", "path_temporary", f"Its role cites {p}, in a temporary folder that may be "
                                                          "cleaned.",
                             "Move it into the agent's folder (or the topic) and change the role to cite it there.", p))
    return out


def _runs(path: str) -> dict:
    since = time.time() - RUNS_DAYS * 86400
    msgs = agents.thread(path, 500)
    chat = {m.get("session") for m in msgs if m.get("kind") == "run" and m.get("owner")}   # the owner's conversation
    res = [m for m in msgs if m.get("kind") == "result" and m.get("session") not in chat and not m.get("group")
           and isinstance(m.get("at"), (int, float)) and m["at"] >= since]
    ok = sum(1 for m in res if m.get("ok") is not False)
    timed = sum(1 for m in res if m.get("ok") is False and "timeout" in str(m.get("text") or "").lower())
    try:
        pending = agents.pending_changes(path)
    except Exception:  # noqa: BLE001
        pending = 0
    total = len(res)
    autonomy = round(100 * ok / total) if total else None
    text = (f"Last {RUNS_DAYS} days: {total} run{'s' * (total != 1)}, {ok} ok, {total - ok} failed"
            + (f" ({timed} hit the time limit)" if timed else "")
            + (f"; autonomy {autonomy} %" if autonomy is not None else "")
            + (f"; {pending} change request{'s' * (pending != 1)} waiting for your OK" if pending else "") + ".")
    return {"runs": total, "ok": ok, "failed": total - ok, "timed_out": timed, "pending_changes": pending,
            "autonomy": autonomy, "text": text}


def _schedules(path: str) -> list[dict]:
    """A schedule whose message repeats rules: they are not updated with the role and end up contradicting it."""
    out = []
    for j in agents.cron_jobs(path):
        prompt = str(j.get("prompt") or j.get("message") or "")
        if len(prompt) > SCHEDULE_PROMPT_MAX:
            out.append(_item("warning", "schedule_rules",
                             f"The message of its schedule {j.get('id') or '?'} ({j.get('schedule') or '?'}) is "
                             f"{len(prompt):,} characters long: rules written there are not updated with its role.",
                             "Keep the schedule's message to what this run is (\"hourly check: section 3 of your "
                             "role\") and put the rules in its role (CLAUDE.md).", str(j.get("id") or "")))
    return out


# ---- a role that says other times than its schedules ----------------------------------------------
HOURLY_RE = re.compile(r"(?i)(?<!\w)(?:toutes les heures|chaque heure|passage horaire|every hour|each hour|hourly|"
                       r"st\u00fcndlich|cada hora|ogni ora)(?!\w)")
RUN_RE = re.compile(r"(?i)(?<!\w)(?:passages?|runs?|lancements?|crons?|schedules?|routines?|scheduled|planifi\w*|"
                    r"daily|quotidien\w*|tours?)(?!\w)")
TIME_RE = re.compile(r"(?<![\d:.,/])([01]?\d|2[0-3])\s?(?:h|:)\s?([0-5]\d)(?![\d:])(?:\s?([aApP])\.?[mM]\.?(?!\w))?")
BEFORE_TIME_RE = re.compile(r"(?i)(?:(?<!\w)(?:\u00e0|a|at|vers|d\u00e8s|from|um|las|alle)|[(,\-\u2013])\s*$")
DATE_RE = re.compile(r"\d{1,2}[/.-]\d{1,2}|\d{4}-\d{2}-\d{2}")    # "le 03/12 à 15 h 30": a moment, not a run time
HOURLY_MIN = 12             # fires a day from which a schedule is "hourly"


def _fires(jobs: list[dict]) -> tuple[set[tuple[int, int]], int]:
    """(hour, minute) of the enabled recurring jobs, and the most fires a day of one of them."""
    from . import crons
    times: set[tuple[int, int]] = set()
    most = 0
    for j in jobs:
        if not j.get("enabled", True) or not j.get("schedule"):
            continue
        try:
            e = crons.parse(str(j["schedule"]))
        except Exception:  # noqa: BLE001 - an invalid schedule is the scheduler's to report
            continue
        if e.reboot:
            continue
        times |= {(h, m) for h in e.hours for m in e.minutes}
        most = max(most, len(e.hours) * len(e.minutes))
    return times, most


def _mismatch(role: str, jobs: list[dict]) -> list[dict]:
    """The role says the agent runs hourly, or at a time, that none of its schedules has: one of them is stale (a
    schedule changed from a session, a role not updated), and the runs follow rules written for other times."""
    if not any(j.get("schedule") for j in jobs):
        return []                                          # started otherwise (feed, webhooks, Telegram, by hand)
    times, most = _fires(jobs)
    out: list[dict] = []
    say = ", ".join(f"{j.get('id')} {j.get('schedule')}{'' if j.get('enabled', True) else ' (off)'}" for j in jobs
                    if j.get("schedule"))
    fix = ("Change the role (CLAUDE.md) or the schedule (maxxing agents cron <agent> --job ID --schedule ...) so they "
           "say the same; ignore it if the role is right (maxxing agents check <agent> --ignore schedule_mismatch:"
           "SUBJECT).")
    if HOURLY_RE.search(role) and most < HOURLY_MIN:
        out.append(_item("warning", "schedule_mismatch", f"Its role says it runs every hour, but no schedule of it "
                                                         f"does ({say}).", fix.replace("SUBJECT", "hourly"), "hourly"))
    seen: set[str] = set()
    for line in role.splitlines():
        if not RUN_RE.search(line):
            continue
        for m in TIME_RE.finditer(line):
            if not BEFORE_TIME_RE.search(line[max(0, m.start() - 12):m.start()]):
                continue                                   # "1 h 30 after": a length of time, not a time
            if DATE_RE.search(line[max(0, m.start() - 20):m.start()]):
                continue
            h, mi = int(m.group(1)), int(m.group(2))
            if m.group(3) and h <= 12:                     # "6:30 PM" is 18:30, "12:15 AM" is 00:15
                h = h % 12 + (12 if m.group(3) in "pP" else 0)
            key = f"{h:02d}:{mi:02d}"
            if (h, mi) in times or key in seen:
                continue
            seen.add(key)
            out.append(_item("warning", "schedule_mismatch", f"Its role names a run at {key}, but no schedule of it "
                                                             f"runs then ({say}).", fix.replace("SUBJECT", key), key))
            if len(seen) >= 3:
                return out
    return out


def check(path: str) -> dict:
    """The readiness report of one agent -> {path, display_name, ready, problems, items, runs}."""
    agents._must_exist(path)       # noqa: SLF001
    a = agents.load(path)
    f = agents.folder(path)
    role, memory = _read(f / "CLAUDE.md"), _read(f / "memory.md")
    text = (role + "\n" + memory)[:TEXT_MAX]
    items: list[dict] = []
    if a.get("broken"):
        items.append(_item("error", "broken", f"{agents.AGENT_FILE} cannot be read: the agent is off.",
                           f"Fix or replace {path}/{agents.AGENT_FILE}."))
    items += _keys(path, a, text)
    items += _mcp(path, a, text)
    items += _paths(role[:TEXT_MAX])
    if len(role) > ROLE_MAX:
        items.append(_item("warning", "role_long", f"Its role is {len(role):,} characters long (over {ROLE_MAX:,}): "
                                                   "long roles get contradictory.",
                           "Shorten it: keep the rules, move the reference material to files it reads when needed."))
    if len(memory) > MEMORY_MAX:
        items.append(_item("warning", "memory_long", f"Its memory is {len(memory):,} characters long (over "
                                                     f"{MEMORY_MAX:,}): it is read at every run, and rules kept there "
                                                     "drift from its role.",
                           "Keep dated facts in memory.md and move the rules to its role (CLAUDE.md); old facts go "
                           "to memory-archive.md (skill memory-compaction)."))
    items += _schedules(path)
    items += _mismatch(role[:TEXT_MAX], agents.cron_jobs(path))
    ign = ignored(path)
    skipped = [x for x in items if x["level"] != "info" and _is_ignored(x, ign)]
    items = [x for x in items if x not in skipped]
    if skipped:
        items.append(_item("info", "ignored", f"{len(skipped)} item{'s' * (len(skipped) != 1)} ignored on purpose: "
                                              + ", ".join(sorted({x['code'] + (':' + x['subject'] if x['subject'] else '')
                                                                  for x in skipped})) + ".",
                           "maxxing agents check <agent> --unignore CODE[:SUBJECT] shows it again."))
    runs = _runs(path)
    order = {"error": 0, "warning": 1, "info": 2}
    items.sort(key=lambda x: order[x["level"]])
    problems = sum(1 for x in items if x["level"] != "info")
    items.append(_item("info", "runs", runs["text"]))
    return {"path": path, "display_name": a.get("name") or agents.parse(path)[2], "ready": problems == 0,
            "problems": problems, "errors": sum(1 for x in items if x["level"] == "error"), "items": items,
            "runs": runs}


def check_all() -> list[dict]:
    return [check(x["path"]) for x in agents.list_agents(counts=False)]
