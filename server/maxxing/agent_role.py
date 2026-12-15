"""An agent's role (its CLAUDE.md) changed in a traced way: taught, proposed, restored.

    teach      the owner (any session of the workspace, or the agent's conversation on itself) adds a dated rule
               under a section of the role (`maxxing agents teach`)
    propose    a run of the agent (on itself), its conversation or the compaction job writes a whole new role: an
               owner card (an approval request of kind agent_role) with its reason and a line diff, Apply / Refuse
               (`maxxing agents propose-role`); at most one waits per agent, a new one replaces it
    restore    the owner puts back an older version (`maxxing agents role-history` / `role-restore`)

Every write keeps the role it replaces in <state>/agents/<key>.roles (the last KEEP versions, JSON), is atomic, and
posts a "Changed its role" line in the agent's thread. A proposal never writes the role: only the owner's Apply does.
"""
from __future__ import annotations

import difflib
import hashlib
import re
import secrets as _secrets
import time
from typing import Any

from . import config

ROLE_FILE = "CLAUDE.md"
KEEP = 20                        # versions kept
TEACH_MAX = 2000                 # characters of a taught rule
PROPOSAL_MAX = 60 * 1024         # bytes of a proposed role
SECTION_DEFAULT = "Owner's rules"
DIFF_LINES = 400                 # lines of diff kept on the card
DIFF_CHARS = 30000
ROLE_KIND = "agent_role"
ROLE_TOOL = "Agent role"
WHY_MAX = 500

_lock = config.ProcessLock("agent-role")


class RoleError(Exception):
    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status, self.code, self.message = status, code, message


# ---- the role and its versions ---------------------------------------------------------------------
def _role_file(path: str):
    from . import agents
    return agents.folder(path) / ROLE_FILE


def read(path: str) -> str:
    try:
        return _role_file(path).read_bytes().decode("utf-8", errors="replace")
    except OSError:
        return ""


def _hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8", errors="surrogateescape")).hexdigest()


def _versions_file(path: str):
    from . import agents
    return agents._state_file(path, "roles")


def _versions(path: str) -> list[dict]:
    v = config.read_json(_versions_file(path), {}) or {}
    items = v.get("versions") if isinstance(v, dict) else None
    return [x for x in items or [] if isinstance(x, dict) and isinstance(x.get("text"), str)
            and isinstance(x.get("version"), int)]


def history(path: str) -> list[dict]:
    """The kept versions, newest first: {version, at, by, why, chars} (`why`: the change that replaced it)."""
    _exists(path)
    return [{k: x.get(k) for k in ("version", "at", "by", "why")} | {"chars": len(x["text"])}
            for x in reversed(_versions(path))]


def _exists(path: str) -> None:
    from . import agents
    if not agents.exists(path):
        raise RoleError(404, "not_found", f"Agent {path!r} not found")


def _scan(text: str) -> None:
    from . import backup
    kinds = backup.scan_bytes(text.encode("utf-8", errors="surrogateescape"))
    if kinds:
        raise RoleError(400, "secret", "Refused: this text looks like it holds a secret (" + ", ".join(kinds) +
                        "). A role never holds a key or a password: put it in Settings -> Keys and name the key.")


def _write(path: str, text: str, *, by: str, why: str) -> int:
    """Write the role atomically, keeping the one it replaces as a new version. -> that version's number."""
    from . import agents, workspace
    f = _role_file(path)
    with _lock:
        old = read(path)
        if old == text:
            return 0
        items = _versions(path)
        n = max((x["version"] for x in items), default=0) + 1
        items = (items + [{"version": n, "at": time.time(), "by": by, "why": why[:WHY_MAX], "text": old}])[-KEEP:]
        config.write_json(_versions_file(path), {"versions": items})
        old_h = agents._hash_regular(f)
        workspace._put_text(f, text)
        workspace._forget(f)
        _follow_snapshots(path, old_h, agents._hash_regular(f))
    agents._invalidate()
    return n


def _follow_snapshots(path: str, old_h: str, new_h: str) -> None:
    """The runs in progress compare the role at their end with its start (agents._changed_since): a traced change
    made meanwhile is not theirs. Only a snapshot that still saw the role as it was just before moves on (a run that
    edited the role by hand keeps being caught)."""
    from . import agents
    with agents._edit_state(path) as st:
        for snap in (st.get("snapshots") or {}).values():
            files = snap.get("files") if isinstance(snap, dict) else None
            if isinstance(files, dict) and files.get(ROLE_FILE) == old_h:
                files[ROLE_FILE] = new_h


def _posted(path: str, detail: str, version: int, **extra: Any) -> None:
    from . import agents
    agents.post(path, "note", f"Changed its role: {detail}", status="changed_chat", files=[ROLE_FILE],
                detail=detail[:300], role_version=version, **extra)


# ---- teach -------------------------------------------------------------------------------------------
def _section_name(section: str | None) -> str:
    s = " ".join(str(section or "").split()).lstrip("#").strip()[:80]
    return s or SECTION_DEFAULT


def with_rule(role: str, rule: str, section: str, day: str) -> str:
    """The role with `- <day>: <rule>` at the end of `## <section>` (made before the `@memory.md` line, else at the
    end, when missing)."""
    bullet = f"- {day}: {rule}"
    lines = role.splitlines()
    head = f"## {section}"
    at = next((i for i, ln in enumerate(lines) if ln.strip().lower() == head.lower()), -1)
    if at >= 0:
        end = next((i for i in range(at + 1, len(lines))
                    if lines[i].startswith("#") and re.match(r"^#{1,2} ", lines[i]) or lines[i].strip() == "@memory.md"),
                   len(lines))
        last = end
        while last > at + 1 and not lines[last - 1].strip():
            last -= 1
        out = lines[:last] + ([""] if last == at + 1 else []) + [bullet] + lines[last:end]
        if end < len(lines) and out[-1].strip():
            out.append("")
        out += lines[end:]
    else:
        mem = max((i for i, ln in enumerate(lines) if ln.strip() == "@memory.md"), default=-1)
        block = [head, "", bullet, ""]
        if mem >= 0:
            before = lines[:mem]
            while before and not before[-1].strip():
                before.pop()
            out = before + ([""] if before else []) + block + lines[mem:]
        else:
            body = list(lines)
            while body and not body[-1].strip():
                body.pop()
            out = body + ([""] if body else []) + block[:-1]
    return "\n".join(out) + "\n"


def teach(path: str, rule: str, section: str | None = None, by: str = "owner") -> dict:
    """The owner's lasting rule, added to the role. -> {version, section, rule}."""
    _exists(path)
    rule = " ".join(str(rule or "").split())
    if not rule:
        raise RoleError(400, "empty", "Nothing to teach: give the rule or decision")
    if len(rule) > TEACH_MAX:
        raise RoleError(400, "too_long", f"A rule is at most {TEACH_MAX} characters ({len(rule)} given): keep it "
                                         "short, or change the role itself")
    _scan(rule)
    sec = _section_name(section)
    day = time.strftime("%Y-%m-%d")
    with _lock:
        n = _write(path, with_rule(read(path), rule, sec, day), by=by, why=f"taught: {rule}")
    _posted(path, rule, n)
    return {"version": n, "section": sec, "rule": rule}


def restore(path: str, version: int, by: str = "owner") -> dict:
    _exists(path)
    with _lock:
        hit = next((x for x in _versions(path) if x["version"] == version), None)
        if not hit:
            raise RoleError(404, "no_version", f"No version {version} of this role (see `maxxing agents role-history`)")
        n = _write(path, hit["text"], by=by, why=f"restored version {version}")
    _posted(path, f"restored version {version}", n)
    return {"version": n, "restored": version}


# ---- proposals ---------------------------------------------------------------------------------------
def diff(old: str, new: str) -> dict:
    """{diff, plus, minus, cut}: the unified line diff (cut to DIFF_LINES / DIFF_CHARS), lines added / removed."""
    lines = list(difflib.unified_diff(old.splitlines(), new.splitlines(), "role", "proposed", n=2, lineterm=""))[2:]
    plus = sum(1 for ln in lines if ln.startswith("+"))
    minus = sum(1 for ln in lines if ln.startswith("-"))
    kept, size = [], 0
    for ln in lines:
        if len(kept) >= DIFF_LINES or size + len(ln) > DIFF_CHARS:
            break
        kept.append(ln[:2000])
        size += len(kept[-1]) + 1
    return {"diff": "\n".join(kept), "plus": plus, "minus": minus, "cut": len(kept) < len(lines)}


def _pending(path: str) -> list[dict]:
    from . import approvals
    return [d for d in approvals._all() if d.get("kind") == ROLE_KIND and d.get("status") == "pending"
            and d.get("agent_path") == path]


def propose(path: str, text: str, why: str, session: str = "", by: str = "agent") -> dict:
    """A whole new role, waiting for the owner (never written here). -> {request, plus, minus, replaced}."""
    from . import agents, approval_mcp, approvals
    _exists(path)
    why = " ".join(str(why or "").split())[:WHY_MAX]
    if not why:
        raise RoleError(400, "no_reason", "Say why the role should change: --why \"reason\"")
    raw = text.encode("utf-8", errors="surrogateescape")
    if len(raw) > PROPOSAL_MAX:
        raise RoleError(413, "too_long", f"A role is at most {PROPOSAL_MAX // 1024} KB ({len(raw) // 1024} KB "
                                         "given): make it shorter")
    if not text.strip():
        raise RoleError(400, "empty", "The proposed role is empty")
    _scan(text + "\n" + why)
    cur = read(path)
    if cur == text:
        raise RoleError(400, "same", "The proposed role is the role as it is: nothing to change")
    d = diff(cur, text)
    now = time.time()
    rid = _secrets.token_hex(8)
    req = {"id": rid, "kind": ROLE_KIND, "session": session, "agent_path": path, "tool": ROLE_TOOL,
           "input": {"description": f"{why} (+{d['plus']} / -{d['minus']} lines)"},
           "role": text, "base": _hash(cur), "why": why, "by": by, **d,
           "at": now, "expires": now + agents.CHANGE_TTL_S, "status": "pending"}
    replaced = []
    with approvals._lock:
        for old in _pending(path):
            old.update(status="deny", message="Replaced by a newer proposal", decided_at=now, decided_by="agent",
                       replaced=True)
            approval_mcp.write_atomic(approvals._file(old["id"]), old)
            replaced.append(old["id"])
        approvals.folder().mkdir(parents=True, exist_ok=True, mode=0o700)
        approval_mcp.write_atomic(approvals._file(rid), req)
    approvals._invalidate()
    return {"request": rid, "plus": d["plus"], "minus": d["minus"], "replaced": replaced}


def card(d: dict) -> dict:
    """What the owner's card shows of a proposal (approvals.public)."""
    from . import logs
    return {"why": str(d.get("why") or ""), "diff": logs.redact(str(d.get("diff") or "")),
            "plus": int(d.get("plus") or 0), "minus": int(d.get("minus") or 0), "cut": bool(d.get("cut"))}


def problem(d: dict) -> str:
    """Why a proposal cannot be applied now ("" = it can): its agent is gone, or its role changed since."""
    from . import agents
    path = str(d.get("agent_path") or "")
    if not agents.exists(path):
        return f"The agent {path or '?'} no longer exists (deleted or moved): nothing applied."
    if not isinstance(d.get("role"), str):
        return "This proposal has no role to apply: nothing applied."
    if d.get("base") != _hash(read(path)):
        return "The role changed since this proposal: nothing applied. Ask the agent to propose again."
    return ""


def _note(path: str, note: str) -> None:
    from . import agents
    with agents._edit_state(path) as st:
        for k in ("chat_notes", "run_notes"):        # heard by its next turn, conversation or run
            st[k] = ([*st.get(k, [])] if isinstance(st.get(k), list) else [])[-9:] + [note]


def decided(d: dict) -> None:
    """The owner answered a proposal: written when applied; the agent hears of it at its next turn."""
    from . import agents
    path = str(d.get("agent_path") or "")
    if not agents.exists(path) or d.get("replaced"):
        return
    why = str(d.get("why") or "")
    if d.get("status") == "allow":
        try:
            with _lock:                         # checked again where it is written: a teach / restore since problem()
                stale = d.get("base") != _hash(read(path))
                n = 0 if stale else _write(path, str(d.get("role") or ""), by="owner", why=f"proposal applied: {why}")
            if stale:
                note = f"Your role proposal ({why}) was not applied: the role changed since. Propose again."
                agents.post(path, "note", f"Role proposal not applied ({why}): the role changed since.", status="error")
            else:
                _posted(path, f"proposal applied ({why})", n, approval=d.get("id"))
                note = f"The owner applied your role proposal ({why}): your CLAUDE.md is the new role."
        except OSError as e:
            note = f"The owner applied your role proposal ({why}), but it could not be written: {e}"
            agents.post(path, "note", f"The role could not be written: {e}", status="error")
    elif d.get("stale"):
        note = f"Your role proposal ({why}) was not applied: {d.get('message') or 'the role changed since'}"
    else:
        note = f"The owner refused your role proposal ({why})" + (f": {d['message']}" if d.get("message") else ".")
    _note(path, note)


def take_run_notes(path: str) -> str:
    """What the owner answered since the agent's last run (its role proposals), said once."""
    from . import agents
    return agents._take_chat_notes(path, "run_notes")