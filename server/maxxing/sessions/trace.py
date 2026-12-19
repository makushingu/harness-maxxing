"""What a turn did, step by step: model calls and tool calls with their time, tokens and outcome.

Read from the session's journal (journal.py: old raw lines and current events alike) at the moment it is asked (GET /api/sessions/{sid}/turns[/{n}], `maxxing sessions
trace`): nothing more is stored and a running turn pays nothing for it. A turn is what lies between an `mx_user` line
and its `mx_done` (runner.py); The engine's events carry `at`.

Steps:
- `model`: one call to the model = the assistant lines sharing a message id (one line per content block, the same
  usage on each: counted once). `context` = the tokens the call read (new input + cache read + cache written), as
  the API reported them when the answer started. Claude Code does not log what each call wrote: output tokens and
  cost exist per turn only (the `result` line), never per step.
- `tool`: one tool call, from its `tool_use` block to its `tool_result`: `duration_s` between the two, `error`.
- `note`: a line Harness wrote in the turn (`mx_note`: a retry, a limit...).
Steps of a sub-agent have `sub: true`.

A log compacted by `maxxing sessions compact-logs` keeps every line this reads (it clips tool outputs only).

The list of turns (`turns`) is cached per session, keyed on the log's inode, size and mtime: the same log is not read
again, and a log that only grew is read from the start of its last turn (the turns before it are final).
"""
from __future__ import annotations

import json
import os
import threading
from collections import OrderedDict

from ..engines import contract
from . import journal, store

STEPS_MAX = 3000           # steps kept of one turn (the first ones)
PROMPT_MAX = 300
TEXT_MAX = 200
_KEYS = contract.USAGE_KEYS
CACHE_KEEP = 64            # sessions whose list of turns is cached

_cache: OrderedDict[str, dict] = OrderedDict()
_cache_lock = threading.Lock()


def _num(v) -> float | None:
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) and v == v and abs(v) != float("inf") else None


def _tokens(usage) -> dict:
    """The contract's counters (`input, output, cache_read, cache_write`) of a `usage` event or a result's `usage`."""
    u = usage if isinstance(usage, dict) else {}
    out = {}
    for k in _KEYS:
        try:
            out[k] = max(0, int(u.get(k) or 0))
        except (TypeError, ValueError, OverflowError):
            out[k] = 0
    return out


def _new_turn(n: int, ev: dict) -> dict:
    text = ev.get("text") if isinstance(ev.get("text"), str) else ""
    return {"n": n, "at": _num(ev.get("at")), "prompt": text[:PROMPT_MAX], "source": str(ev.get("source") or ""),
            "kind": str(ev.get("kind") or ""), "state": "running", "duration_s": None, "cost_usd": None, "model": "",
            "tokens": {k: 0 for k in _KEYS}, "model_calls": 0, "tool_calls": 0, "errors": 0, "steps_dropped": 0,
            "steps": [], "_calls": {}, "_tools": {}}


def _add_step(t: dict, step: dict) -> dict | None:
    if len(t["steps"]) >= STEPS_MAX:
        t["steps_dropped"] += 1
        return None
    t["steps"].append(step)
    return step


def _call(t: dict, ev: dict, detail: bool) -> dict:
    """A call to the model starts: its `usage` event (one per call; what follows, up to the next one, is its content)."""
    sub = bool(ev.get("sub"))
    model = ev.get("model") if isinstance(ev.get("model"), str) else ""
    tk = _tokens(ev)
    call = {"kind": "model", "at": _num(ev.get("at")), "model": model, "tokens": tk, "sub": sub, "text_chars": 0,
            "thinking": False}
    t["_calls"][sub] = call
    t["model_calls"] += 1
    if not t.get("_reported"):
        for k in tk:
            t["tokens"][k] += tk[k]
    if model and not sub:
        t["model"] = model
    if detail:
        _add_step(t, call)
    return call


def _content(t: dict, ev: dict, detail: bool) -> None:
    """An `assistant`, `thinking` or `tool_use` event: part of the call before it (journal.py gives a call's `usage`
    first); a call that said no usage (a synthetic message) is made here."""
    at = _num(ev.get("at"))
    sub = bool(ev.get("sub"))
    call = t["_calls"].get(sub)
    if call is None:
        call = _call(t, {"at": ev.get("at"), "sub": sub}, detail)
    kind = ev.get("type")
    if kind == "assistant":
        call["text_chars"] += len(ev["text"]) if isinstance(ev.get("text"), str) else 0
    elif kind == "thinking":
        call["thinking"] = True
    elif kind == "tool_use":
        t["tool_calls"] += 1
        name = ev.get("name") if isinstance(ev.get("name"), str) else "?"
        summary = ev.get("summary") if isinstance(ev.get("summary"), str) and ev["summary"] else name
        step = {"kind": "tool", "at": at, "name": name[:TEXT_MAX], "summary": summary[:TEXT_MAX], "sub": sub,
                "duration_s": None, "error": False, "done": False}
        if isinstance(ev.get("id"), str):
            t["_tools"][ev["id"]] = step
        if detail:
            _add_step(t, step)


def _tool_result(t: dict, ev: dict) -> None:
    at = _num(ev.get("at"))
    step = t["_tools"].pop(ev.get("tool_use_id"), None) if isinstance(ev.get("tool_use_id"), str) else None
    if step is None:
        return
    step["done"] = True
    step["error"] = ev.get("is_error") is True
    if step["error"]:
        t["errors"] += 1
    if at is not None and step["at"] is not None:
        step["duration_s"] = round(max(0.0, at - step["at"]), 3)


def _result(t: dict, ev: dict) -> None:
    cost = _num(ev.get("cost_usd")) if ev.get("cost_kind") != "none" else None
    if cost is not None:
        t["cost_usd"] = round(cost, 6)
    if ev.get("ok") is False:
        t["state"] = "failed"
    if isinstance(ev.get("usage"), dict):                  # what Settings -> Usage counts for this turn
        t["tokens"], t["_reported"] = _tokens(ev["usage"]), True
    ms = _num(ev.get("duration_ms"))
    if ms is not None:
        ttft = _num(ev.get("ttft_ms"))
        t["api"] = {"duration_s": round(ms / 1000, 3), "first_token_s": round(ttft / 1000, 3) if ttft is not None else None,
                    "model_turns": ev.get("num_turns") if isinstance(ev.get("num_turns"), int) else None}


def _done(t: dict, ev: dict) -> None:
    end = _num(ev.get("at"))
    if end is not None and t["at"] is not None:
        t["duration_s"] = round(max(0.0, end - t["at"]), 3)
    code = ev.get("code")
    if ev.get("timed_out") is True:
        t["state"] = "timed_out"
    elif ev.get("stopped") is True:
        t["state"] = "stopped"
    elif t["state"] != "failed":
        t["state"] = "done" if code in (0, None) else "failed"
    t["code"] = code if isinstance(code, int) else None


def _close(t: dict, detail: bool) -> dict:
    t.pop("_calls")
    t.pop("_tools")
    # tokens: the turn's `result` line when it has one, else the sum of its model calls (a turn cut short)
    t["tokens_source"] = "result" if t.pop("_reported", False) else "calls"
    for st in t["steps"]:
        if st["kind"] == "model":                          # per call: what it read, never what it wrote (see above)
            tk = st.pop("tokens")
            st["context"] = tk["input"] + tk["cache_read"] + tk["cache_write"]
            st["cache_read"], st["cache_write"] = tk["cache_read"], tk["cache_write"]
    t["total_tokens"] = sum(t["tokens"].values())
    if not detail:
        t.pop("steps")
        t.pop("steps_dropped")
    return t


_TYPES = ("mx_user", "mx_note", "mx_done", "assistant", "thinking", "tool_use", "tool_result", "usage", "result")


def _lines(f, want: int | None, n: int = 0, pos: list | None = None):
    """The lines worth parsing: none before the first message, none of another turn than `want` (found by the cheap
    `mx_user` check; the few message lines are read to tell an added message from a new turn), none after it.
    `n`: turns before the first line. `pos` ([offset of the next line, of the current line, of the last turn]): the
    byte offsets, kept up to date (a binary file)."""
    for raw in f:
        if pos is not None:
            if not raw.endswith(b"\n"):         # still being written: the next read starts at this line
                return
            pos[1] = pos[0]
            pos[0] += len(raw)
            raw = raw.decode("utf-8", errors="replace")
        if '"mx_user"' in raw[:64]:
            try:
                ev = json.loads(raw)
            except ValueError:
                continue
            if not isinstance(ev, dict):
                continue
            if not (ev.get("injected") is True and n):          # a message added to the running turn stays in it
                n += 1
                if pos is not None:
                    pos[2] = pos[1]
                if want is not None and n > want:
                    return
            if want is None or n == want:
                yield raw
        elif n and (want is None or n == want):
            yield raw


def _parse(f, want: int | None, n: int = 0, pos: list | None = None) -> list[dict]:
    """The turns of the lines of `f`: every one without its steps (`want` None), or only turn `want` with them. Old
    (raw) and current journals alike: `journal.events` gives the same events. `n`, `pos`: see _lines."""
    turns: list[dict] = []
    cur: dict | None = None
    detail = want is not None
    for ev in journal.events(_lines(f, want, n, pos), _TYPES, sub=True):
        kind = ev.get("type")
        if kind == "mx_user" and ev.get("injected") is True and cur is not None:
            if detail:
                text = ev.get("text") if isinstance(ev.get("text"), str) else ""
                _add_step(cur, {"kind": "note", "at": _num(ev.get("at")), "level": "info",
                                "text": f"message added: {text}"[:TEXT_MAX]})
            continue
        if kind == "mx_user":
            if cur is not None:                            # a turn without its mx_done (crash): closed as it is
                turns.append(_close(cur, detail))
            n += 1
            cur = _new_turn(n, ev)
            continue
        if cur is None:
            continue
        if kind in ("assistant", "thinking", "tool_use"):
            _content(cur, ev, detail)
        elif kind == "usage":
            _call(cur, ev, detail)
        elif kind == "tool_result":
            _tool_result(cur, ev)
        elif kind == "result":
            _result(cur, ev)
        elif kind == "mx_note" and detail:
            _add_step(cur, {"kind": "note", "at": _num(ev.get("at")), "level": str(ev.get("level") or "info"),
                            "text": str(ev.get("text") or "")[:TEXT_MAX]})
        elif kind == "mx_done":
            _done(cur, ev)
            turns.append(_close(cur, detail))
            cur = None
    if cur is not None:
        turns.append(_close(cur, detail))
    return turns


def _read(sid: str, want: int) -> list[dict]:
    try:
        f = open(store.log_path(sid), encoding="utf-8", errors="replace")
    except (OSError, KeyError):
        return []
    with f:
        return _parse(f, want)


def turns(sid: str) -> list[dict]:
    """Every turn of the session, oldest first, without the steps (cached: see the top of this file)."""
    try:
        f = open(store.log_path(sid), "rb")
    except (OSError, KeyError):
        return []
    with f:
        st = os.fstat(f.fileno())
        key = (st.st_dev, st.st_ino)
        with _cache_lock:
            c = _cache.get(sid)
            if c is not None:
                _cache.move_to_end(sid)
        if c is not None and c["key"] == key and st.st_size == c["size"] and st.st_mtime_ns == c["mtime"]:
            return [dict(t) for t in c["done"] + c["last"]]     # the callers only read: no deep copy
        if c is not None and c["key"] == key and st.st_size > c["size"]:
            done, start = c["done"], c["start"]        # only grew: from the start of its last turn
        else:
            done, start = [], 0
        f.seek(start)
        pos = [start, start, None]
        got = _parse(f, None, len(done), pos)
        if done and not got:                           # its last turn is gone: not an appended log, read it all
            done, pos = [], [0, 0, None]
            f.seek(0)
            got = _parse(f, None, 0, pos)
        if pos[2] is None:                             # no turn yet: the next read starts where this one ended
            pos[2] = pos[0]
        done, last = done + got[:-1], got[-1:]
        entry = {"key": key, "size": pos[0], "mtime": st.st_mtime_ns if pos[0] == st.st_size else -1,
                 "done": done, "last": last, "start": pos[2]}
    with _cache_lock:
        _cache[sid] = entry
        _cache.move_to_end(sid)
        while len(_cache) > CACHE_KEEP:
            _cache.popitem(last=False)
    return [dict(t) for t in done + last]


def turn(sid: str, n: int) -> dict | None:
    """Turn `n` (1 = the first) with its steps; None when the session has no such turn."""
    found = _read(sid, n)
    return found[0] if found else None
