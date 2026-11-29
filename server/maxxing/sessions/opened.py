"""The sessions open on screen, shared by every browser of the user: a session opened on the computer is open on the
phone too (a column there, a tab here), and closing it anywhere closes it everywhere. Ids in the order they
were opened, plus the view to come back to on another device: `tabs` (Tabs or Zones mode) and `front` (the session in
front); each browser keeps its own layout (widths, stacks).

`<state>/open_sessions.json` = `{"ids": [...], "rev": n, "tabs"?: bool, "front"?: id}`; no file = no browser has shared its sessions yet
(`ids: null`). `rev` grows with every change: a browser ignores an answer older than the one it already applied.
"""
from __future__ import annotations

import re
import threading
import time
from pathlib import Path

from .. import bus, config

MAX_OPEN = 60                       # more than a screen ever holds: the oldest ones go
_ID = re.compile(r"\A[A-Za-z0-9_-]{1,64}\Z")
_lock = threading.Lock()


def _file() -> Path:
    return config.state_dir() / "open_sessions.json"


def _ids(value) -> list[str]:
    out: list[str] = []
    for x in value if isinstance(value, list) else ():
        if isinstance(x, str) and _ID.match(x) and x not in out:
            out.append(x)
    return out


def load() -> dict:
    data = config.read_json(_file(), None)
    if not isinstance(data, dict) or not isinstance(data.get("ids"), list):
        return {"ids": None, "rev": 0}
    rev = data.get("rev")
    out = {"ids": _ids(data["ids"]), "rev": rev if isinstance(rev, int) and rev > 0 else 0}
    _view(out, data.get("tabs"), data.get("front"))
    return out


def _view(out: dict, tabs, front) -> None:
    """The mode and the session in front, when well-formed (kept as they were otherwise)."""
    if isinstance(tabs, bool):
        out["tabs"] = tabs
    if isinstance(front, str) and _ID.match(front):
        out["front"] = front


_high: dict[str, int] = {}     # file -> the last rev written by this process


def _next_rev(rev: int) -> int:
    """Never back: a browser ignores an answer older than its own. A damaged file (or one removed while the server
    runs) reads as rev 0, but the browsers still hold the old rev."""
    f = _file()
    new = max(rev, _high.get(str(f), 0)) + 1
    if not rev and (f.exists() or str(f) not in _high):   # damaged, or removed while the server was off (first write
        new = max(new, int(time.time() * 1000))          # of this process): the old rev is unknown, a clock value passes it
    _high[str(f)] = new
    return new


def update(add: list | None = None, remove: list | None = None, order: list | None = None,
           tabs: bool | None = None, front: str | None = None) -> dict:
    """Open (`add`) and close (`remove`) sessions, then put them in `order` (the ones it does not name keep their
    place, after); `tabs` / `front`: the mode and the session in front chosen on this device."""
    opened, closed, wanted = _ids(add), set(_ids(remove)), _ids(order)
    with _lock:
        cur = load()
        ids = [x for x in (cur["ids"] or []) if x not in closed]
        ids += [x for x in opened if x not in ids and x not in closed]
        if wanted:
            rank = {x: i for i, x in enumerate(wanted)}
            ids.sort(key=lambda x: rank.get(x, len(rank)))      # stable: the others stay in their order, at the end
        ids = ids[-MAX_OPEN:]
        new = {"ids": ids, "rev": cur["rev"]}
        _view(new, cur.get("tabs"), cur.get("front"))
        _view(new, tabs, front)
        if cur["ids"] is not None and new == cur:
            return cur
        new["rev"] = _next_rev(cur["rev"])
        config.write_json(_file(), new)
    bus.invalidate("open_sessions")
    return new


def forget(sid: str) -> None:
    """A deleted session is open nowhere."""
    with _lock:
        cur = load()
    if cur["ids"] and sid in cur["ids"]:
        update(remove=[sid])
