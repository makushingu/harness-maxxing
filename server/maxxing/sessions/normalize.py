"""Journal lines -> API.md Event vocabulary.

A journal (`<state>/sessions/<id>.log`) holds Harness's own lines (`mx_*`: the user's messages, notes, the end of a
process...) and the events of the engine. Since the engine contract (docs/dev/ENGINES.md) those are Harness events,
written as the engine's driver gives them (`"v": 2`): served as they are, minus what is only stored (`usage`, a
result's `final_text`). Older journals hold the raw stream-json lines of Claude Code: read through
`engines.claude_code.legacy_events`, stateless per line. Background work (sub-agents, commands) is one `task` event
per change, merged by the UI on the task id.
"""
from __future__ import annotations

import json
import math
import os
import re
from datetime import datetime
from typing import Any, Iterable

from maxxing.engines import contract as C

TOOL_RESULT_MAX = C.TOOL_RESULT_MAX
# a "\\ud800"-style escape not part of a surrogate pair (a text cut inside an emoji): valid JSON, but the lone
# surrogate it decodes to cannot be encoded as UTF-8 (the events response and the search index failed on it)
_LONE_SURROGATE = re.compile(r"\\u[dD][89abAB][0-9a-fA-F]{2}(?!\\u[dD][c-fC-F])"
                             r"|(?<!\\u[dD][89abAB][0-9a-fA-F]{2})\\u[dD][c-fC-F][0-9a-fA-F]{2}")
_SURROGATE_ESC = re.compile(r"\\u[dD][89a-fA-F]")
# a sub-agent line (top-level parent_tool_use_id, a non-empty string) gives no event: recognised on the text so its
# often large tool results are not parsed for nothing (read_back over a long foreground agent)
_PARENT = re.compile(r'"parent_tool_use_id"\s*:\s*"[^"]')
_MX_TYPE = re.compile(r'"type"\s*:\s*"mx_')
_JSON_STR = re.compile(r'"(?:[^"\\]|\\.)*"')


def normalize_lines(lines: Iterable[str]) -> list[dict]:
    out: list[dict] = []
    for line in lines:
        line = line.strip()
        if not line or _sub_agent_line(line):
            continue
        try:
            ev = json.loads(line)
            # JSON carries a surrogate only as a \u escape: cheap checks first, the full pattern is slow on long lines
            if "\\u" in line and _SURROGATE_ESC.search(line) and _LONE_SURROGATE.search(line):
                ev = _no_surrogates(ev)
        except (ValueError, RecursionError):                # not JSON, or nested too deep to read
            continue
        if isinstance(ev, dict):
            try:
                out.extend(normalize(ev))
            except (AttributeError, TypeError, ValueError, ArithmeticError, RecursionError):
                continue                                    # a field of an unexpected type or size: skip that line
    return out


def _sub_agent_line(line: str) -> bool:
    """True only when normalize() would drop the line as sub-agent internals: the last parent_tool_use_id key holds
    a non-empty string at the top level (what follows it closes exactly one object) and the line is not an mx_* one.
    Anything unsure goes through the full parse."""
    if '"parent_tool_use_id"' not in line:
        return False
    m = None
    for m in _PARENT.finditer(line, max(0, len(line) - 4096)):
        pass
    if m is None:
        return False
    if '"parent_tool_use_id"' in line[m.end():]:                # a later duplicate key (null?) is the one json keeps
        return False
    rest = _JSON_STR.sub("", line[m.end() - 2:])               # from the value's opening quote, strings removed
    if rest.count("{") + rest.count("[") - rest.count("}") - rest.count("]") != -1:
        return False
    if not rest.rstrip().endswith("}") or ('"mx_' in line and _MX_TYPE.search(line)):
        return False
    return True


def _no_surrogates(v: Any) -> Any:
    """Lone surrogates -> U+FFFD (pairs are already joined by json.loads)."""
    if isinstance(v, str):
        return v.encode("utf-16", "surrogatepass").decode("utf-16", "replace")
    if isinstance(v, dict):
        return {_no_surrogates(k): _no_surrogates(x) for k, x in v.items()}
    if isinstance(v, list):
        return [_no_surrogates(x) for x in v]
    return v


def _from(f: Any) -> dict | None:
    """Who sent a message (runner._sender). Lines older than `kind` were all sent by another session's turn."""
    if not isinstance(f, dict) or not (f.get("kind") or f.get("session")):
        return None
    out = {"kind": str(f.get("kind") or "session")}
    out.update({k: str(f[k]) for k in ("title", "path", "session") if f.get(k)})
    reps = [{"id": r["id"], "outcome": str(r.get("outcome") or "done")} for r in f.get("reports") or []
            if isinstance(r, dict) and isinstance(r.get("id"), int)]
    if reps:
        out["reports"] = reps
    return out


def normalize(ev: dict) -> list[dict]:
    """One raw event -> 0..n normalised events."""
    t = ev.get("type")
    at = _at(ev)
    if t == "mx_user":
        out = {"type": "user", "text": ev.get("text") or "", "attachments": list(ev.get("attachments") or []),
               "at": at, "source": ev.get("source") or "web"}
        if ev.get("voice"):                   # a voice message sent directly: its transcript follows (mx_voice)
            out["voice"] = [str(v) for v in ev["voice"] if v]
        if isinstance(ev.get("client_ids"), list):  # the web page's ids for this message (a reload checks them)
            out["client_ids"] = [str(c) for c in ev["client_ids"]]
        if ev.get("injected"):                # added to a running turn (POST /inject): not the start of a turn
            out["injected"] = True
        if isinstance(ev.get("mentions"), list):   # the @ of the composer (runner._mentions_shown): drawn as chips
            out["mentions"] = [m for m in ev["mentions"] if isinstance(m, dict) and m.get("label")]
        if sender := _from(ev.get("from")):  # not typed by the owner (runner._sender): drawn as a card
            out["from"] = sender
            if isinstance(ev.get("shown"), str) and ev["shown"].strip():
                out["shown"] = ev["shown"]
        return [out]
    if t == "mx_voice":
        return [{"type": "voice_text", "text": ev.get("text") or "", "error": ev.get("error") or None,
                 **({"stopped": True} if ev.get("stopped") else {}), "at": at}]
    if t == "mx_hide":
        ref = ev.get("ref")
        if not isinstance(ref, (int, float)):
            return []
        return [{"type": "hide", "ref": ref, "hidden": ev.get("hidden") is not False, "at": at}]
    if t == "mx_changes":                 # what the turn changed in git repositories (Changes view)
        repos = [{k: r.get(k) for k in ("root", "name", "branch", "approx", "add", "del", "files", "more")}
                 for r in ev.get("repos") or [] if isinstance(r, dict) and r.get("root")]
        return [{"type": "changes", "n": ev.get("n"), "repos": repos, "at": at}] if repos else []
    if t == "mx_note":
        return [{"type": "note", "text": ev.get("text") or "", "level": ev.get("level") or "info", "at": at}]
    if t == "mx_done":
        if ev.get("code") not in (0, None) and not ev.get("stopped") and not ev.get("timed_out"):
            tail = (ev.get("stderr") or "").strip()
            text = f"Turn failed: {tail[-500:]}" if tail else f"Turn failed (exit code {ev.get('code')})."
            return [{"type": "note", "text": text, "level": "error", "failed": True, "at": at}]   # the turn's end
        return []
    if ev.get("v") == C.VERSION:           # a Harness event, stored as the engine's driver gave it
        if t not in C.SERVED or ev.get("sub") or not _finite(ev):
            return []
        return [_served(ev, at)]
    if C.newer(ev):                        # written by a later Harness (after a rollback): said once per turn,
        if t == "init":                    # never read as another format
            return [{"type": "note", "level": "warn", "at": at, "text":
                     f"This turn was written by a newer version of Harness (journal format {ev.get('v')}): "
                     "update Harness to read it."}]
        return []
    if not isinstance(t, str) or t.startswith("mx_"):
        return []
    # a journal written before Harness stored its own events: the raw lines of Claude Code
    from maxxing.engines import claude_code
    return [_served(e, at) for e in claude_code.legacy_events(ev)]


def _finite(e: dict) -> bool:
    """False for a line whose numbers cannot be sent as JSON (a hand-edited 1e999): it is skipped."""
    for v in e.values():
        if isinstance(v, float) and not math.isfinite(v):
            return False
        if isinstance(v, dict) and any(isinstance(x, float) and not math.isfinite(x) for x in v.values()):
            return False
    return True


_RESULT_ONLY_STORED = ("final_text", "windows", "thread_cost_total", "expires_at", "auto", "ttft_ms", "num_turns")


def _served(e: dict, at: float | None) -> dict:
    """A stored event as the API serves it: without the journal's own keys."""
    out = {k: v for k, v in e.items() if k != "v" and not k.startswith("_")}
    out["at"] = at
    if out["type"] == "result":
        if "cost_usd" not in out:          # an old line the runner did not price: the thread's total
            cost = out.get("thread_cost_total") or 0
            out["cost_usd"] = float(cost) if isinstance(cost, (int, float)) and math.isfinite(cost) else 0.0
        for k in _RESULT_ONLY_STORED:
            out.pop(k, None)
    return out


def _at(ev: dict) -> float | None:
    for k in ("at", "mx_at"):
        v = ev.get(k)
        if isinstance(v, (int, float)):
            return float(v) if math.isfinite(v) else None     # NaN / Infinity cannot be sent as JSON
    ts = ev.get("timestamp")
    if isinstance(ts, str):
        try:
            return datetime.fromisoformat(ts.replace("Z", "+00:00")).timestamp()
        except ValueError:
            return None
    return None


def tool_summary(name: str, inp: dict) -> str:
    """One line for a tool call of Claude Code (old callers; a stored tool_use carries its `summary`)."""
    from maxxing.engines import claude_code
    return claude_code.tool_summary(name, inp)
