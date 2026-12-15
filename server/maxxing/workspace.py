"""Workspace layout: projects and topics (folders Claude works in).

    <workspace>/CLAUDE.md, memory.md
    <workspace>/projects/<p>/CLAUDE.md, memory.md
    <workspace>/projects/<p>/topics/<t>/CLAUDE.md, memory.md

Each CLAUDE.md starts with a heading, the level's description, then `@memory.md` (Claude Code
imports the memory file). A session started in a topic folder therefore loads the workspace,
project and topic context (Claude Code reads every CLAUDE.md of the cwd and its parents).

*Topic path* = path relative to the workspace: "" (root), "projects/<p>", "projects/<p>/topics/<t>", or an agent
folder "projects/<p>/topics/<t>/agents/<a>" (agents.py: a session can run there too).
"""
from __future__ import annotations

import asyncio
import contextlib
import contextvars
import copy
import hashlib
import inspect
import unicodedata
import json
import logging
import os
import re
import shutil
import stat
import threading
import time
from pathlib import Path
from typing import Any, Callable, Iterator

from . import bus, config

log = logging.getLogger("maxxing.workspace")
SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,47}\Z")
_PATH_RE = re.compile(r"^projects/([a-z0-9][a-z0-9-]{0,47})"
                      r"(?:/topics/([a-z0-9][a-z0-9-]{0,47})(?:/agents/([a-z0-9][a-z0-9-]{0,47}))?)?\Z")
_callbacks: list[Callable[..., Any]] = []


class WorkspaceError(Exception):
    """Error with an API code and HTTP status (mapped by api/workspace.py)."""

    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status, self.code, self.message = status, code, message


# ---- paths ---------------------------------------------------------------------------------
_root_now: contextvars.ContextVar[Path | None] = contextvars.ContextVar("workspace_root", default=None)


def root() -> Path:
    r = _root_now.get()
    return r if r is not None else config.workspace()


@contextlib.contextmanager
def _one_root() -> Iterator[None]:
    """Inside: root() is read once (a tree asks for it for every project and topic)."""
    token = _root_now.set(config.workspace())
    try:
        yield
    finally:
        _root_now.reset(token)


def check_slug(name: str) -> str:
    if not isinstance(name, str) or not SLUG_RE.match(name):
        raise WorkspaceError(400, "invalid_name",
                             "Use 1-48 lowercase letters, digits or dashes (starting with a letter or digit)")
    return name


def normalize_path(path: str | None) -> str:
    """Canonical topic path ("" for the root). ValueError when malformed."""
    p = (path or "").strip().strip("/")
    if p in ("", "."):
        return ""
    if not _PATH_RE.match(p):
        raise ValueError(f"invalid topic path: {path!r}")
    return p


def topic_dir(path: str) -> Path:
    """Folder of a topic path (must exist). ValueError when invalid or missing."""
    p = normalize_path(path)
    d = root() / p if p else root()
    if not d.is_dir():
        raise ValueError(f"topic not found: {path!r}")
    return d


def project_dir(project: str) -> Path:
    return root() / "projects" / project


def topic_path(project: str, topic: str | None = None) -> str:
    return f"projects/{project}" + (f"/topics/{topic}" if topic else "")


# ---- small files read on every tree / topic list --------------------------------------------
# The tree reads each project's and topic's CLAUDE.md and .maxxing.json: a parsed file is kept while its stat
# (inode, mtime, size, ctime) is unchanged. A file changed less than RACY_S ago is read again (a rewrite within
# the same timestamp tick and with the same size would look unchanged); the writes made here drop their entry.
RACY_S = 2.0
_files: dict[str, tuple[tuple, Any]] = {}
_FILES_MAX = 4096


def _cached(path: Path, parse: Callable[[Path], Any]) -> Any:
    key = str(path)
    try:
        st = os.stat(path)
        ident: tuple | None = (st.st_ino, st.st_mtime_ns, st.st_size, st.st_ctime_ns)
        settled = time.time() - max(st.st_mtime, st.st_ctime) > RACY_S
    except OSError:
        ident, settled = None, True
    hit = _files.get(key)
    if hit is not None and hit[0] == ident:
        return hit[1]
    value = parse(path)
    if settled:
        if len(_files) >= _FILES_MAX:
            _files.clear()
        _files[key] = (ident, value)
    else:
        _files.pop(key, None)
    return value


def _forget(path: Path) -> None:
    _files.pop(str(path), None)


# ---- CLAUDE.md -----------------------------------------------------------------------------
def _heading(kind: str, name: str) -> str:
    return "# Workspace" if kind == "workspace" else f"# {kind.capitalize()} {name}"


def _section_safe(description: str) -> str:
    """A description stays one section: a `## ` line would end it when read back (the rest hidden in CLAUDE.md, out
    of reach of the Role window, and kept by every later save), so it becomes `### `; a `@memory.md` line (an end of
    the section too) is dropped. Project and topic descriptions are refused before (check_description)."""
    return "\n".join("#" + ln if ln.startswith("## ") else ln
                     for ln in description.splitlines() if ln.strip() != "@memory.md")


def _render_claude_md(kind: str, name: str, description: str) -> str:
    desc = _section_safe(description).strip()
    return _heading(kind, name) + "\n\n" + (desc + "\n\n" if desc else "") + "@memory.md\n"


def read_description(folder: Path) -> str:
    """Text between the first heading of CLAUDE.md and the `@memory.md` line (or next ## heading)."""
    return _cached(folder / "CLAUDE.md", _parse_description)


SMALL_FILE_MAX = 64 * 1024      # CLAUDE.md / .maxxing.json / .order.json: read at most this much of a regular file


def _read_small(f: Path) -> str:
    """The start of a regular file; "" for a pipe, a device (/dev/zero), a missing or unreadable file."""
    try:
        fd = os.open(f, os.O_RDONLY | os.O_NONBLOCK)
    except OSError:
        return ""
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            return ""
        with os.fdopen(fd, "rb", closefd=False) as fh:
            return fh.read(SMALL_FILE_MAX).decode("utf-8", "replace")
    except (OSError, MemoryError):
        return ""
    finally:
        os.close(fd)


def _parse_description(f: Path) -> str:
    lines = _read_small(f).splitlines()
    if not lines:
        return ""
    out, started = [], False
    for ln in lines:
        if not started:
            started = ln.startswith("# ")
            continue
        if ln.strip() == "@memory.md" or ln.startswith("## "):
            break
        out.append(ln)
    return "\n".join(out).strip()


def _write_claude_md(folder: Path, kind: str, name: str, description: str | None) -> None:
    """Rewrite heading (+ description when given) keeping whatever the user added after it."""
    f = folder / "CLAUDE.md"
    if description is not None:
        description = _section_safe(description)
    try:       # bytes that are not UTF-8 (café in latin-1) go back as they came: surrogateescape, never U+FFFD
        lines = f.read_bytes().decode("utf-8", errors="surrogateescape").splitlines()
    except OSError:
        lines = []
    desc = read_description(folder) if description is None else description
    _forget(f)
    if not lines:
        _put_text(f, _render_claude_md(kind, name, desc))
        return
    if not any(ln.startswith("# ") for ln in lines):     # no heading (edited by hand): one on top, the rest kept
        head = [_heading(kind, name), ""] + ([desc.strip(), ""] if desc.strip() else [])
        _put_text(f, "\n".join(head + lines) + "\n")
        return
    start = next(i for i, ln in enumerate(lines) if ln.startswith("# "))
    end = next((i for i in range(start + 1, len(lines))
                if lines[i].strip() == "@memory.md" or lines[i].startswith("## ")), len(lines))
    if description is None:                              # the description stays as written, byte for byte
        head = [_heading(kind, name)] + lines[start + 1:end]
    else:
        head = [_heading(kind, name), ""] + ([desc.strip(), ""] if desc.strip() else [])
    rest = lines[end:] or ["@memory.md"]
    _put_text(f, "\n".join(lines[:start] + head + rest) + "\n")


def _put_text(f: Path, text: str) -> None:
    """Write through a temporary file: a crash never leaves CLAUDE.md empty. Surrogate escapes become their bytes."""
    tmp = f.with_name(f"{f.name}.{os.getpid()}-{threading.get_ident()}.tmp")   # its own name: two writers never share one
    try:
        tmp.write_bytes(text.encode("utf-8", errors="surrogateescape"))
        os.replace(tmp, f)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def _init_level(folder: Path, kind: str, name: str, description: str) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    if not (folder / "CLAUDE.md").exists():
        (folder / "CLAUDE.md").write_text(_render_claude_md(kind, name, description))
    if not (folder / "memory.md").exists():
        (folder / "memory.md").write_text(f"{_heading(kind, name)} - memory\n\n")


def ensure_root() -> Path:
    """Create the workspace root files when missing (idempotent)."""
    r = root()
    _init_level(r, "workspace", "", "Shared context for every session. Each project and topic below "
                "has its own CLAUDE.md and memory.md.")
    (r / "projects").mkdir(exist_ok=True)
    return r


# ---- tree ----------------------------------------------------------------------------------
def _session_stats() -> dict[str, dict[str, int]]:
    """path -> {sessions, archived, running, unread, errors} (archived sessions excluded from sessions/unread/errors;
    errors = the unread ones whose last turn failed: the counter turns red)."""
    try:
        from .sessions import service
        sessions = service.list_sessions(archived=None)
    except Exception:
        log.exception("session stats failed")
        return {}
    stats: dict[str, dict[str, int]] = {}
    for s in sessions:
        st = stats.setdefault(s["path"], {"sessions": 0, "archived": 0, "running": 0, "unread": 0, "errors": 0})
        st["archived" if s["archived"] else "sessions"] += 1
        st["running"] += s["state"] == "running"
        st["unread"] += bool(s["unread"]) and not s["archived"]
        st["errors"] += bool(s["unread"]) and not s["archived"] and s["state"] == "error"
    return stats


def _topic_obj(project: str, name: str, stats: dict, threads: dict) -> dict:
    path = topic_path(project, name)
    st = stats.get(path, {})
    thread = threads.get(path)
    folder = project_dir(project) / "topics" / name
    mode = _folder_meta(folder).get("permission_mode")
    return {"name": name, "project": project, "path": path,
            "description": read_description(folder),
            "permission_mode": mode if mode in PERMISSION_MODES else "",
            "allowed_tools": topic_allowed_tools(path),
            "session_order": topic_session_order(path),
            "session_count": st.get("sessions", 0), "archived_count": st.get("archived", 0), "running": st.get("running", 0),
            "unread": st.get("unread", 0), "errors": st.get("errors", 0), "telegram_thread": thread if isinstance(thread, int) else None,
            "agents": _agents_of(project, name, stats)}


def _agents_of(project: str, topic: str, stats: dict) -> list[dict]:
    from . import agents
    try:
        return agents.list_in_topic(project, topic, stats)
    except Exception:
        log.exception("agents of %s/%s", project, topic)
        return []


def _dirs(folder: Path) -> list[str]:
    try:
        return sorted(p.name for p in folder.iterdir() if p.is_dir() and SLUG_RE.match(p.name))
    except OSError:
        return []


# ---- order chosen by drag and drop in the Sessions tree ------------------------------------------
# Projects: projects/.order.json {"projects": [...]}; topics: "topics" in projects/<p>/.maxxing.json (moves with
# the project). Names not listed (new ones) come after, alphabetically; stale names are ignored.
ORDER_FILE = ".order.json"


def _ordered(names: list[str], order: object) -> list[str]:
    order = [n for n in order if isinstance(n, str)] if isinstance(order, list) else []
    rank = {n: i for i, n in enumerate(dict.fromkeys(order))}
    return sorted(names, key=lambda n: (0, rank[n]) if n in rank else (1, n))


def _parse_order(f: Path) -> object:
    try:
        return json.loads(_read_small(f)).get("projects")
    except (ValueError, AttributeError, RecursionError):
        return None


def project_names() -> list[str]:
    return _ordered(_dirs(root() / "projects"), _cached(root() / "projects" / ORDER_FILE, _parse_order))


def topic_names(project: str) -> list[str]:
    return _ordered(_dirs(project_dir(project) / "topics"), _meta(project).get("topics"))


def set_project_order(names: list[str]) -> list[str]:
    known = set(_dirs(root() / "projects"))
    order = [n for n in dict.fromkeys(names) if isinstance(n, str) and n in known]
    config.write_json(root() / "projects" / ORDER_FILE, {"projects": order})
    _forget(root() / "projects" / ORDER_FILE)
    bus.invalidate("workspace")                       # order only: no rename/delete for the Telegram hooks
    return project_names()


def set_topic_order(project: str, names: list[str]) -> list[str]:
    if not project_dir(check_slug(project)).is_dir():
        raise WorkspaceError(404, "not_found", f"Project {project!r} not found")
    known = set(_dirs(project_dir(project) / "topics"))
    with _meta_lock:
        meta = _meta(project)
        meta["topics"] = [n for n in dict.fromkeys(names) if isinstance(n, str) and n in known]
        _forget(project_dir(project) / META_FILE)
        config.write_json(project_dir(project) / META_FILE, meta)
    bus.invalidate("workspace")
    return topic_names(project)


SESSION_ORDER_MAX = 500
_SESSION_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


def topic_session_order(path: str) -> list[str]:
    """Sessions of a topic in the order chosen by drag and drop (ids; "sessions" in the topic's .maxxing.json). The
    tree shows the sessions not listed (new ones) first, by activity, then these in this order."""
    try:
        ids = _folder_meta(topic_dir(path)).get("sessions")
    except (ValueError, OSError):
        return []
    return [i for i in ids if isinstance(i, str) and _SESSION_ID_RE.fullmatch(i)][:SESSION_ORDER_MAX] if isinstance(ids, list) else []


def set_topic_session_order(project: str, topic: str, ids: list[str]) -> list[str]:
    d = project_dir(check_slug(project)) / "topics" / check_slug(topic)
    if not d.is_dir():
        raise WorkspaceError(404, "not_found", f"Topic {project}/{topic} not found")
    from .sessions import store
    here = topic_path(project, topic)            # only this topic's sessions (fullmatch: "$" lets a final "\n" in)
    order = [i for i in dict.fromkeys(ids) if isinstance(i, str) and _SESSION_ID_RE.fullmatch(i)
             and (store.read_cached(i) or {}).get("path") == here][:SESSION_ORDER_MAX]
    with _meta_lock:
        _set_folder_meta(d, "sessions", order)
    bus.invalidate("workspace")
    return topic_session_order(topic_path(project, topic))


def _rename_in_order(names: list, old: str, new: str) -> list:
    return [new if n == old else n for n in names] if isinstance(names, list) else names


# ---- folder settings: project emoji, topic permission mode (<folder>/.maxxing.json: moves with the folder) ----
META_FILE = ".maxxing.json"
PERMISSION_MODES = ("bypass", "sandbox", "acceptEdits", "default", "ask")


def _parse_meta(f: Path) -> dict:
    try:
        data = json.loads(_read_small(f))
        return data if isinstance(data, dict) else {}
    except (ValueError, RecursionError):      # RecursionError: JSON nested too deep
        return {}


def _folder_meta(folder: Path) -> dict:
    """<folder>/.maxxing.json - a copy the caller may change."""
    return copy.deepcopy(_cached(folder / META_FILE, _parse_meta))


# Every read-modify-write of a .maxxing.json (two writers at once - an "Always allow" and the browser setting of the
# same topic - kept only the last one's change).
_meta_lock = config.ProcessLock("folder-meta")


def _set_folder_meta(folder: Path, key: str, value: str | list | dict) -> None:
    with _meta_lock:
        meta = _folder_meta(folder)
        if value:
            meta[key] = value
        else:
            meta.pop(key, None)
        _forget(folder / META_FILE)
        if meta:
            config.write_json(folder / META_FILE, meta)
        else:
            (folder / META_FILE).unlink(missing_ok=True)


def _meta(project: str) -> dict:
    return _folder_meta(project_dir(project))


def topic_permission_mode(path: str) -> str:
    """The topic's own permission mode for Claude turns ("" = the global setting). `path` = projects/<p>/topics/<t>.
    An agent folder: the agent's mode (agent.json), else its topic's."""
    from . import agents
    if agents.is_agent_path(path):
        own = agents.load(path)["permission_mode"] if agents.exists(path) else ""
        return own if own in PERMISSION_MODES else topic_permission_mode(agents.topic_of(path))
    try:
        folder = topic_dir(path)
        meta = _folder_meta(folder)
    except (ValueError, OSError):
        return ""
    mode = meta.get("permission_mode")
    if mode in PERMISSION_MODES or (mode in (None, "") and (meta or not _meta_unreadable(folder / META_FILE))):
        return mode or ""
    # a mode that is set but unknown (a typo) or a .maxxing.json that cannot be read (cut by a crash): never the
    # global setting (bypass by default), which would take a sandboxed topic out of its sandbox
    log.warning("%s: permission mode %r not understood, the topic asks before acting (default)",
                path, mode if meta else "unreadable .maxxing.json")
    return "default"


def _a_hole(f: Path) -> bool:
    """`f` is kept missing by a walled turn (engines/sandbox.Holes: its ledger names it): an empty mount point, not a
    file cut by a crash."""
    d = config.STATE / "engines" / "holes"
    try:
        ledgers = list(d.glob("*.json"))
    except OSError:
        return False
    for led in ledgers:
        try:
            if str(f) in (json.loads(led.read_text()).get("paths") or []):
                return True
        except (OSError, ValueError, AttributeError):
            continue
    return False


def _meta_unreadable(f: Path) -> bool:
    """A .maxxing.json that exists but is not a JSON object (empty file included)."""
    try:
        if not f.is_file():
            return False
        if f.stat().st_size == 0 and _a_hole(f):
            return False                        # the empty mount point a walled turn keeps there: no settings
        data = json.loads(_read_small(f))
    except (ValueError, RecursionError, OSError):
        return True
    return not isinstance(data, dict)


ALLOWED_MAX = 100             # "Always allow" rules of a topic
RULE_MAX = 500


def topic_allowed_tools(path: str) -> list[str]:
    """The topic's "Always allow" rules (engines/rules.py: neutral `shell(git status)`, `fetch(domain:x)`, or an
    engine's own words such as Claude Code's `Bash(git status)` written before), added from an Allow of a session in
    mode ask. They pass without asking in modes ask and default.
    `.maxxing.json` is out of Claude's reach (deny rule): a session cannot allow itself more."""
    from . import agents
    if agents.is_agent_path(path):
        return []
    try:
        rules = _folder_meta(topic_dir(path)).get("allowed_tools")
    except (ValueError, OSError):
        return []
    return [r for r in rules if isinstance(r, str) and r][:ALLOWED_MAX] if isinstance(rules, list) else []


def _utf8_ok(s: str) -> bool:
    try:
        s.encode("utf-8")
        return True
    except UnicodeEncodeError:                      # a lone surrogate (valid JSON): the topic file cannot store it
        return False


def check_allowed_tools(rules: list) -> list[str]:
    out: list[str] = []
    for r in rules:
        r = r.strip() if isinstance(r, str) else ""
        if not r or len(r) > RULE_MAX or any(c in r for c in "\x00\n\r") or not _utf8_ok(r):
            raise WorkspaceError(400, "bad_rule", "allowed_tools: one tool rule per entry, one line each")
        if r not in out:
            out.append(r)
    if len(out) > ALLOWED_MAX:
        raise WorkspaceError(400, "too_many_rules", f"allowed_tools: at most {ALLOWED_MAX} rules")
    return out


def add_topic_allowed_tool(path: str, rule: str) -> list[str]:
    """Adds one rule to a topic (an "Always allow" of a request). Returns the topic's rules."""
    d = topic_dir(path)
    if not d.is_dir():
        raise WorkspaceError(404, "not_found", f"Topic {path} not found")
    with _meta_lock:
        rules = topic_allowed_tools(path)
        rules = check_allowed_tools(rules + [rule])
        _set_folder_meta(d, "allowed_tools", rules)
    _changed("updated", "topic", path)
    return rules


def set_topic_permission_mode(path: str, mode: str) -> None:
    """One topic's permission mode ("" = the global setting): "Full access" of a request of a sandboxed session."""
    d = topic_dir(path)
    if not d.is_dir():
        raise WorkspaceError(404, "not_found", f"Topic {path} not found")
    with _meta_lock:
        _set_folder_meta(d, "permission_mode", check_permission_mode(mode))
    _changed("updated", "topic", path)


def folder_browser(path: str) -> dict:
    """The `browser` block {enabled?, profile?} of a project's or a topic's .maxxing.json ({} when none)."""
    try:
        raw = _folder_meta(topic_dir(path)).get("browser")
    except ValueError:
        return {}
    return raw if isinstance(raw, dict) else {}


def set_folder_browser(path: str, block: dict | None) -> None:
    """Write (or remove, with an empty block) the `browser` block of a project's or a topic's .maxxing.json."""
    _set_folder_meta(topic_dir(path), "browser", block or "")


def check_permission_mode(value: str) -> str:
    v = (value or "").strip()
    if v and v not in PERMISSION_MODES:
        raise WorkspaceError(400, "bad_permission_mode", "permission_mode: bypass, sandbox, acceptEdits, default, ask or empty")
    return v


def project_emoji(project: str) -> str:
    """The emoji the user chose for a project ("" when none)."""
    e = _meta(project).get("emoji")
    return e if isinstance(e, str) else ""


DESCRIPTION_MAX = 2000


def check_description(value: str | None) -> str | None:
    """A description must be writable as UTF-8 (a lone surrogate would fail half-way through a create)."""
    if value is None:
        return None
    if len(value) > DESCRIPTION_MAX:
        raise WorkspaceError(400, "bad_description", f"The description is limited to {DESCRIPTION_MAX} characters")
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        raise WorkspaceError(400, "bad_description", "The description contains an invalid character") from None
    if any(c < " " and c not in "\n\t" for c in value):      # a NUL or other control character would land in CLAUDE.md
        raise WorkspaceError(400, "bad_description", "The description cannot hold control characters")
    # CLAUDE.md ends the description at these lines: kept in it, the rest would come back outside of it after an update
    if any(ln.strip() == "@memory.md" or ln.startswith("## ") for ln in value.splitlines()):
        raise WorkspaceError(400, "bad_description", "The description cannot hold a line `@memory.md` or one starting with `## `")
    return value


def check_emoji(value: str) -> str:
    """One emoji (a few code points: flags, skin tones, ZWJ sequences) - not words."""
    v = (value or "").strip()
    if not v:
        return ""
    try:
        v.encode()
    except UnicodeEncodeError:                          # a lone surrogate: valid JSON, not storable
        raise WorkspaceError(400, "bad_emoji", "Use a single emoji") from None
    # no control, format (bidi marks...) or separator characters, except the joiner and variation selector of emoji
    if (len(v) > 8 or any(c.isspace() or c.isascii() and c.isalnum() for c in v) or all(c.isascii() for c in v)
            or any(unicodedata.category(c) in ("Cc", "Cf", "Zs", "Zl", "Zp") and c not in "\u200d\ufe0f" for c in v)
            or not any(unicodedata.category(c) in ("So", "Sk") or "\U0001f1e6" <= c <= "\U0001f1ff" for c in v)):
        raise WorkspaceError(400, "bad_emoji", "Use a single emoji")
    return v


def set_project_emoji(project: str, emoji: str) -> None:
    _set_folder_meta(project_dir(project), "emoji", emoji)


# The color of a project in the sessions sidebar: "<hue>/<chroma>" in OKLCH (hue 0-359, chroma 0-0.4, three decimals
# at most); the lightness comes from the theme, so one value reads well in light and dark.
_COLOR_RE = re.compile(r"(\d{1,3})/(0(?:\.\d{1,3})?)")
COLOR_MAX_CHROMA = 0.4


def _parse_color(value: object) -> str | None:
    """The canonical form of a valid color ("150/0.16", "7/0"), None when invalid."""
    m = _COLOR_RE.fullmatch(value) if isinstance(value, str) else None
    if not m or int(m.group(1)) > 359 or float(m.group(2)) > COLOR_MAX_CHROMA:
        return None
    return f"{int(m.group(1))}/{float(m.group(2)):g}"


def project_color(project: str) -> str:
    """The color the user chose for a project ("hue/chroma" in OKLCH, "" when none or not understood)."""
    return _parse_color(_meta(project).get("color")) or ""


def check_color(value: str) -> str:
    """A color to store: "" (no color) or "hue/chroma", hue an integer 0-359, chroma 0-0.4 (3 decimals at most)."""
    v = (value or "").strip()
    if not v:
        return ""
    color = _parse_color(v)
    if color is None:
        raise WorkspaceError(400, "bad_color", "Use hue/chroma: a hue 0-359 and a chroma 0-0.4, e.g. 150/0.16")
    return color


def _project_obj(name: str, stats: dict, threads: dict) -> dict:
    topics = [_topic_obj(name, t, stats, threads) for t in topic_names(name)]
    own = stats.get(topic_path(name), {}).get("sessions", 0)
    count = own + sum(t["session_count"] + sum(a["session_count"] for a in t["agents"]) for t in topics)
    return {"name": name, "path": topic_path(name), "description": read_description(project_dir(name)),
            "emoji": project_emoji(name), "color": project_color(name), "topics": topics, "session_count": count}


def _threads() -> dict:
    return config.load_config().get("telegram", {}).get("threads") or {}


def tree() -> dict:
    stats = _session_stats()
    threads = _threads()
    with _one_root():
        from . import jarvis
        projects = [_project_obj(p, stats, threads) for p in project_names() if not jarvis.hides(topic_path(p))]
        return {"root": str(root()), "projects": projects}


def list_topics() -> list[dict]:
    from . import jarvis
    out = []
    with _one_root():
        for p in project_names():
            if jarvis.hides(topic_path(p)):
                continue
            for t in topic_names(p):
                out.append({"path": topic_path(p, t), "project": p, "name": t,
                            "description": read_description(project_dir(p) / "topics" / t)})
    return out


def has_topic() -> bool:
    """Whether one topic is shown (list_topics() is not empty), without reading any description."""
    from . import jarvis
    with _one_root():
        return any(not jarvis.hides(topic_path(p)) and topic_names(p) for p in project_names())


def get_project(name: str) -> dict:
    if not project_dir(check_slug(name)).is_dir():
        raise WorkspaceError(404, "not_found", f"Project {name!r} not found")
    return _project_obj(name, _session_stats(), _threads())


def get_topic(project: str, name: str) -> dict:
    if not (project_dir(check_slug(project)) / "topics" / check_slug(name)).is_dir():
        raise WorkspaceError(404, "not_found", f"Topic {project}/{name} not found")
    return _topic_obj(project, name, _session_stats(), _threads())


# ---- mutations -----------------------------------------------------------------------------
def create_project(name: str, description: str = "") -> dict:
    check_slug(name)
    from . import jarvis
    if name == jarvis.PROJECT:
        raise WorkspaceError(409, "reserved", f"{name!r} is kept for Jarvis (Settings -> Features): pick another name")
    check_description(description)
    ensure_root()
    d = project_dir(name)
    if os.path.lexists(d):
        raise WorkspaceError(409, "exists", f"Project {name!r} already exists")
    _init_level(d, "project", name, description or "")
    (d / "topics").mkdir(exist_ok=True)
    _changed("created", "project", topic_path(name))
    return get_project(name)


def create_topic(project: str, name: str, description: str = "") -> dict:
    check_slug(name)
    check_description(description)
    if not project_dir(check_slug(project)).is_dir():
        raise WorkspaceError(404, "not_found", f"Project {project!r} not found")
    d = project_dir(project) / "topics" / name
    if os.path.lexists(d):
        raise WorkspaceError(409, "exists", f"Topic {project}/{name} already exists")
    _init_level(d, "topic", name, description or "")
    _changed("created", "topic", topic_path(project, name))
    return get_topic(project, name)


def update_project(project: str, name: str | None = None, description: str | None = None,
                   emoji: str | None = None, color: str | None = None) -> dict:
    d = project_dir(check_slug(project))
    if not d.is_dir():
        raise WorkspaceError(404, "not_found", f"Project {project!r} not found")
    check_description(description)
    new = check_slug(name) if name and name != project else project
    if new != project:
        from . import jarvis
        if new == jarvis.PROJECT:
            raise WorkspaceError(409, "reserved", f"{new!r} is kept for Jarvis (Settings -> Features): pick another name")
    color = check_color(color) if color is not None else None     # refused before anything changes
    sessions = _check_rename(topic_path(project), topic_path(new))
    if emoji is not None:
        set_project_emoji(project, check_emoji(emoji))
    if color is not None:
        _set_folder_meta(project_dir(project), "color", color)
    if new != project:
        _rename(topic_path(project), topic_path(new), sessions)
        try:
            f = root() / "projects" / ORDER_FILE
            data = json.loads(f.read_text())
            data["projects"] = _rename_in_order(data.get("projects"), project, new)
            _forget(f)
            config.write_json(f, data)
        except (OSError, ValueError, AttributeError, RecursionError):
            pass
    _write_claude_md(project_dir(new), "project", new, description)
    _changed_or_renamed("project", topic_path(project), topic_path(new))
    return get_project(new)


def update_topic(project: str, topic: str, name: str | None = None, description: str | None = None,
                 permission_mode: str | None = None, allowed_tools: list | None = None) -> dict:
    d = project_dir(check_slug(project)) / "topics" / check_slug(topic)
    if not d.is_dir():
        raise WorkspaceError(404, "not_found", f"Topic {project}/{topic} not found")
    check_description(description)
    new = check_slug(name) if name and name != topic else topic
    sessions = _check_rename(topic_path(project, topic), topic_path(project, new))
    mode = check_permission_mode(permission_mode) if permission_mode is not None else None
    tools = check_allowed_tools(allowed_tools) if allowed_tools is not None else None
    if mode is not None:
        _set_folder_meta(d, "permission_mode", mode)
    if tools is not None:
        _set_folder_meta(d, "allowed_tools", tools)
    if new != topic:
        _rename(topic_path(project, topic), topic_path(project, new), sessions)
        with _meta_lock:
            meta = _meta(project)
            if isinstance(meta.get("topics"), list):
                meta["topics"] = _rename_in_order(meta["topics"], topic, new)
                _forget(project_dir(project) / META_FILE)
                config.write_json(project_dir(project) / META_FILE, meta)
    _write_claude_md(project_dir(project) / "topics" / new, "topic", new, description)
    _changed_or_renamed("topic", topic_path(project, topic), topic_path(project, new))
    return get_topic(project, new)


def _check_rename(old: str, new: str) -> list[dict] | None:
    """Refuse a rename that cannot happen; the sessions under `old` (read once) go on to `_rename`."""
    if new == old:
        return None
    sessions = _ensure_idle(old)
    from . import worktrees
    if any(worktrees.live(s) for s in sessions):     # its path is not remapped: the session would run in the topic
        raise WorkspaceError(409, "has_copy", "A session works on a separate copy here: finish or discard the copy "
                                              "before renaming")
    if os.path.lexists(root() / new):
        raise WorkspaceError(409, "exists", f"{new} already exists")
    return sessions


def _changed_or_renamed(kind: str, old: str, new: str) -> None:
    if new != old:
        _changed("renamed", kind, new, old)
    else:
        _changed("updated", kind, new)


def delete_project(project: str) -> None:
    d = project_dir(check_slug(project))
    if not d.is_dir():
        raise WorkspaceError(404, "not_found", f"Project {project!r} not found")
    _delete(topic_path(project), "project")


def delete_topic(project: str, topic: str) -> None:
    d = project_dir(check_slug(project)) / "topics" / check_slug(topic)
    if not d.is_dir():
        raise WorkspaceError(404, "not_found", f"Topic {project}/{topic} not found")
    _delete(topic_path(project, topic), "topic")


def _under(path: str, prefix: str) -> bool:
    return path == prefix or path.startswith(prefix + "/")


def _sessions_under(prefix: str) -> list[dict]:
    from .sessions import service
    return [s for s in service.list_sessions(archived=None) if _under(s["path"], prefix)]


def _ensure_idle(prefix: str) -> list[dict]:
    sessions = _sessions_under(prefix)
    if any(s["state"] == "running" for s in sessions):
        raise WorkspaceError(409, "has_running_sessions", "Stop the running sessions first")
    return sessions


def _rename(old: str, new: str, sessions: list[dict] | None = None) -> None:
    """Move the folder, then remap session paths, Claude transcripts and Telegram mappings."""
    if sessions is None:
        sessions = _ensure_idle(old)
    src, dst = root() / old, root() / new
    if os.path.lexists(dst):
        raise WorkspaceError(409, "exists", f"{new} already exists")
    shutil.move(str(src), str(dst))
    from .sessions import service
    service.remap_paths(old, new, sessions)
    _remap_telegram(old, new)
    from . import agents
    try:
        agents.remap(old, new)
    except OSError:
        log.exception("agent state files not moved (%s -> %s)", old, new)


def _remap_telegram(old: str, new: str) -> None:
    """Keep telegram.threads / telegram.agent_threads keyed by the new topic paths."""
    with config._lock:
        cfg = config.load_config()
        tg = cfg.get("telegram") or {}
        changed = False
        for key in ("threads", "agent_threads"):
            m = tg.get(key) or {}
            for k in [k for k in m if _under(k, old)]:
                m[new + k[len(old):]] = m.pop(k)
                changed = True
        if changed:
            config.save_config(cfg)


def _delete(prefix: str, kind: str) -> None:
    sessions = _ensure_idle(prefix)
    from . import agents
    inside = agents.under(prefix) if kind in ("project", "topic") else [prefix] if kind == "agent" else []
    hooks = agents.hook_ids(inside)                 # read while their agent.json is still there
    dest = move_to_trash(root() / prefix, label=f"{kind}-{prefix.rsplit('/', 1)[-1]}", kind=kind)
    from .sessions import service
    service.trash_sessions([s["id"] for s in sessions], dest.parent / (dest.name + ".sessions"))
    agents.to_trash(inside, dest)                   # their thread and state go with them (back with a restore)
    agents.drop_hooks(hooks)                        # their webhook URLs stop answering
    if kind in ("project", "topic"):                # its agents' cron jobs and Telegram threads go too
        agents.deleted_with(prefix, inside)
    if kind == "project":                           # its agent groups' conversations go to the Trash with it
        from . import agent_rooms
        try:
            agent_rooms.deleted_with(prefix.split("/")[1], dest)
        except OSError:
            log.exception("agent group rooms not moved (%s)", prefix)
    _changed("deleted", kind, prefix)


def move_to_trash(src: Path, label: str | None = None, kind: str | None = None) -> Path:
    """Move a file/folder into state_dir('trash') with a `.json` sidecar keeping its origin
    (`kind` project / topic: only for a workspace delete, never from the name of a file)."""
    trash = config.state_dir("trash")
    stamp = time.strftime("%Y%m%d-%H%M%S")
    label = label or src.name
    raw = os.fsencode(label)
    if len(raw) > 200:                                   # room for the stamp, "-<n>" and ".sessions" (255 bytes)
        # decode, not fsdecode: a cut inside a multi-byte character would leave lone surrogates in the item id,
        # which the trash listing then fails to encode (500 on the whole Trash page)
        label = raw[:180].decode("utf-8", "ignore") + "-" + hashlib.sha1(raw).hexdigest()[:10]
    else:                                                # a name that is not UTF-8: same reason
        label = raw.decode("utf-8", "replace")
    base = f"{stamp}-{label}"
    dest, n = trash / base, 1
    # The name is reserved by creating its sidecar exclusively: two deletes of the same name in the same second
    # picked the same name and the second one replaced the first file in the trash (lost for good).
    while True:
        sidecar = dest.with_name(dest.name + ".json")
        # the companions of a workspace delete (.sessions, .agents) share the name: none may be taken by another item
        if not any(os.path.lexists(dest.with_name(dest.name + x)) for x in ("", ".sessions", ".agents")):
            try:
                os.close(os.open(sidecar, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))
                break
            except FileExistsError:
                pass
        n += 1
        dest = trash / f"{base}-{n}"
    # The sidecar first (a file never sits in the trash without it), its path in UTF-8: one that is not comes back
    # under a readable name.
    side: dict = {"original": os.fsencode(str(src)).decode("utf-8", "replace"), "at": time.time()}
    side["kind"] = kind or ("folder" if src.is_dir() else "file")
    copied = False
    try:
        config.write_json(sidecar, side)
        if src.is_dir() and not src.is_symlink():
            # What shutil.move does for a folder, in two steps so a failure tells which one stopped
            try:
                os.rename(src, dest)
            except OSError:
                if Path(os.path.realpath(dest)).is_relative_to(os.path.realpath(src)):
                    raise                                # the trash inside the folder: never copy it into itself
                shutil.copytree(src, dest, symlinks=True)
                copied = True
                shutil.rmtree(src)
        else:
            shutil.move(str(src), str(dest))
    except BaseException:
        if copied:
            # The folder is complete in the trash and may be half removed where it was: its copy is the only whole
            # one, it keeps its sidecar so it can be restored (and is not purged as an orphan).
            raise
        # The original is still whole: a copy that stopped half way must not stay in the trash as a duplicate.
        if os.path.lexists(src) and os.path.lexists(dest):
            if src.is_dir() and not src.is_symlink():
                shutil.rmtree(dest, ignore_errors=True)
            else:
                dest.unlink(missing_ok=True)
        sidecar.unlink(missing_ok=True)
        raise
    bus.invalidate("trash")
    return dest


# ---- change notifications ------------------------------------------------------------------
def on_change(cb: Callable[..., Any]) -> None:
    """Register `cb()` or `cb(change)` (sync or async), called after any project/topic create,
    update, rename or delete. change = {action, kind, path, old_path}."""
    _callbacks.append(cb)


def _changed(action: str, kind: str, path: str, old_path: str | None = None) -> None:
    change = {"action": action, "kind": kind, "path": path, "old_path": old_path}
    for cb in list(_callbacks):
        try:
            res = cb(change) if _wants_arg(cb) else cb()
            if inspect.isawaitable(res):
                _schedule(res)
        except Exception:
            log.exception("workspace on_change callback failed")
    bus.invalidate("workspace", "sessions")


def _wants_arg(cb: Callable[..., Any]) -> bool:
    try:
        return any(p.kind in (p.POSITIONAL_ONLY, p.POSITIONAL_OR_KEYWORD, p.VAR_POSITIONAL)
                   for p in inspect.signature(cb).parameters.values())
    except (TypeError, ValueError):
        return True


def _schedule(coro: Any) -> None:
    try:
        asyncio.get_running_loop().create_task(coro)
    except RuntimeError:
        loop = bus._loop
        if loop is not None:
            asyncio.run_coroutine_threadsafe(coro, loop)
        else:
            coro.close()


def describe(path: str) -> dict:
    """Small helper for other modules: {path, project, topic, agent, name, description} of a session path
    (name = the last level: the agent, else the topic, else the project)."""
    p = normalize_path(path)
    m = _PATH_RE.match(p) if p else None
    folder = topic_dir(p)
    return {"path": p, "project": m.group(1) if m else None, "topic": m.group(2) if m else None,
            "agent": m.group(3) if m else None,
            "name": (m.group(3) or m.group(2) or m.group(1)) if m else "", "description": read_description(folder)}

