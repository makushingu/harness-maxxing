"""Read a session's journal as Harness events, whatever wrote it.  STDLIB ONLY.

A journal line is one of:
  - a line of Harness itself (`mx_user`, `mx_note`, `mx_done`, `mx_changes`...): given as it is;
  - an event of the engine in the contract's vocabulary (`"v": 2`, engines/contract.py): given as it is;
  - a raw line of Claude Code (journals older than the contract): translated by its driver, so the caller sees the
    same events - `usage` included, one per call to the model.

Everything that needs figures or texts from a journal (costs, tokens, windows, the last answer, a conversation)
reads it through here and only knows the contract. The API's events (what the UI draws) are `normalize.py`'s.
"""
from __future__ import annotations

import json
from typing import Iterable, Iterator

from maxxing.engines import contract as C

# what raw line of an old journal an event of the contract came from (to skip the others without parsing them)
_LEGACY_SOURCE = {"init": "system", "task": "system", "note": "system", "assistant": "assistant",
                  "thinking": "assistant", "tool_use": "assistant", "usage": "assistant", "tool_result": "user",
                  "result": "result"}


def _markers(types: Iterable[str]) -> tuple[str, ...]:
    names = set(types) | {_LEGACY_SOURCE[t] for t in types if t in _LEGACY_SOURCE}
    return tuple(f'"type": "{n}"' for n in names) + tuple(f'"type":"{n}"' for n in names)


def events(lines: Iterable[str], types: Iterable[str] | None = None, sub: bool = False) -> Iterator[dict]:
    """The events of journal `lines`, in order. `types`: only these (`mx_*` names and contract types) - the other
    lines are not even parsed. An event of the engine carries `"v": 2`; what a sub-agent said (`sub: true`: its tool
    calls, results, usage; an old journal only) is given only with `sub=True`."""
    want = set(types) if types is not None else None
    marks = _markers(want) if want is not None else ()
    seen: set[str] = set()                               # message ids whose usage was given (an old journal)
    legacy = None
    for line in lines:
        if want is not None and not any(m in line for m in marks):
            continue
        try:
            ev = json.loads(line)
        except (ValueError, RecursionError):
            continue
        if not isinstance(ev, dict):
            continue
        t = ev.get("type")
        if isinstance(t, str) and t.startswith("mx_") or ev.get("v") == C.VERSION:
            if isinstance(t, str) and (want is None or t in want) and (sub or not ev.get("sub")):
                yield ev
            continue                                     # a line of ours whose `type` is not text: skipped, not raised
        if C.newer(ev):
            continue                                     # a later Harness wrote it: not ours to guess
        if legacy is None:
            from maxxing import engines
            legacy = engines.legacy()
        try:
            out = legacy.translate(ev, seen)
        except (AttributeError, TypeError, ValueError, ArithmeticError, RecursionError):
            continue                                     # a field of an unexpected type: that line is skipped
        at = ev.get("mx_at") if isinstance(ev.get("mx_at"), (int, float)) else ev.get("at")
        for e in out:
            et = e.get("type")                           # a line of an unexpected shape skips itself, never the
            if (e.get("sub") and not sub) or not isinstance(et, str) or et not in C.STORED \
                    or (want is not None and et not in want):
                continue                                 # whole session (a TypeError here hid it from the list)
            if isinstance(at, (int, float)):
                e.setdefault("at", at)
            yield e


def read(sid: str, types: Iterable[str] | None = None, tail: int | None = None, sub: bool = False) -> Iterator[dict]:
    """The events of session `sid`'s journal (`tail`: only its last bytes, from a line start)."""
    from maxxing.sessions import store
    try:
        f = open(store.log_path(sid), "rb")
    except (OSError, KeyError):
        return
    with f:
        if tail is not None:
            f.seek(0, 2)
            size = f.tell()
            f.seek(max(0, size - tail))
            if size > tail:
                f.readline()                             # the cut line
        yield from events((raw.decode("utf-8", "replace") for raw in f), types, sub)


def last(sid: str, type: str, tail: int = 512 * 1024) -> dict | None:
    """The last event of a type in the end of the journal."""
    out = None
    for e in read(sid, (type,), tail):
        out = e
    return out
