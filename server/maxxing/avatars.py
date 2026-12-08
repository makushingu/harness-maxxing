"""Special characters made on this server: `<workspace>/avatars/<id>.json`. See docs/user/30-agents.md.

A special character replaces the whole head of an agent's pixel character (hair, face and accessory are not drawn;
the outfit, the breath, the blink, the glance and the sleep stay), like the built-in ones (frog, big brain, giga chad:
SPECIALS in web/src/features/agents/pixels.ts). It is data, never code: pixel maps on the 16x16 grid and a few
colours, checked here; what is wrong refuses the file (`check`) or leaves it out of the list (`list_specials`), so a
character can never break the interface. They live in the workspace: an update never touches them, the memory backup
keeps them. Claude makes them (skill `maxxing-avatar`) when the owner asks from the character editor (+ tile).

    {"schema": 1, "name": "Robot",
     "colors": {"p": "#9aa3b5", "P": "#5d6577"},          # letters of this character (max 12)
     "body":   {"y": 1, "rows": ["...ppppp", ...]},       # the head: drawn above the neck (rows 0-11), it nods
     "bust":   {"y": 12, "rows": ["..cccppp"]},           # optional: over the shirt (rows 12-15), it stays still
     "eyes":   {"y": 7, "rows": ["....k..."]},            # open eyes (hidden by the blink, they glance left/right)
     "blink":  {"y": 7, "rows": ["...kk..."]},            # optional: the eyes closed, shown a moment every 8 s
     "asleep": {"y": 7, "rows": ["...kk..."]}}            # optional: the eyes of the agent switched off

A row has 16 characters, or 8 = the left half, mirrored. '.' = nothing; a letter = a colour of `colors` or a role of
the built-in palette (ROLES: k ink, w white, r red, s skin, b cheek, h hair, c outfit, y gold...): `s`, `h` and `c`
follow the skin, hair colour and outfit picked for the agent.
"""
from __future__ import annotations

import json
import os
import re
import stat
from pathlib import Path
from typing import Any

from . import config

SCHEMA = 1
GRID = 16
NECK = 12                    # = NECK in pixels.ts: the head (rows < NECK) nods, the bust does not
MAX_BYTES = 16_000
MAX_SPECIALS = 60
MAX_COLORS = 12
ID_RE = re.compile(r"\A[a-z0-9][a-z0-9-]{0,31}\Z")       # \Z: `$` also matches before a final newline
# names of Object.prototype: pixels.ts looks the built-in characters up in an object literal, where these resolve
JS_RESERVED = frozenset({"constructor", "__proto__", "__definegetter__", "__definesetter__", "__lookupgetter__",
                         "__lookupsetter__", "hasownproperty", "isprototypeof", "propertyisenumerable",
                         "tolocalestring", "tostring", "valueof"})
HEX_RE = re.compile(r"^#[0-9a-fA-F]{6}\Z")
# the letters palette() of pixels.ts resolves (the character's own colours may not take them, nor 'o': the outline)
ROLES = set("kwrgGsbhjcCaAyYfFemMdn")
BUILT_IN = ("frog", "bigbrain", "chad")
LAYERS = ("body", "bust", "eyes", "blink", "asleep")


class SpecialError(ValueError):
    pass


def is_id(sid: Any) -> bool:
    """A name a special character may take (its file name), built-in or not."""
    return isinstance(sid, str) and bool(ID_RE.match(sid)) and sid not in JS_RESERVED


def avatars_dir() -> Path:
    return config.workspace() / "avatars"


def _layer(name: str, v: Any, letters: set[str]) -> dict:
    if not isinstance(v, dict) or not isinstance(v.get("y"), int) or not isinstance(v.get("rows"), list) or not v["rows"]:
        raise SpecialError(f"{name}: needs {{\"y\": row, \"rows\": [...]}}")
    y, rows = v["y"], v["rows"]
    if y < 0 or y + len(rows) > GRID:
        raise SpecialError(f"{name}: rows {y}-{y + len(rows) - 1} go off the 16x16 grid")
    out = []
    for i, r in enumerate(rows):
        if not isinstance(r, str) or len(r) not in (8, 16):
            raise SpecialError(f"{name}: row {y + i} must have 8 (left half, mirrored) or 16 characters")
        bad = {c for c in r if c != "." and c not in letters}
        if bad:
            raise SpecialError(f"{name}: row {y + i} uses {''.join(sorted(bad))!r}, not in colors nor a built-in role")
        out.append(r)
    if name != "bust" and y + len(rows) > NECK:
        raise SpecialError(f"{name}: must stay above the neck (rows 0-11): the head nods on its own")
    if name == "bust" and y < NECK:
        raise SpecialError("bust: starts at row 12 or lower (the head is `body`)")
    return {"y": y, "rows": out}


def clean(data: Any, sid: str) -> dict:
    """The character as the UI gets it, or SpecialError saying what is wrong."""
    if not is_id(sid) or sid in BUILT_IN or sid == "none":
        raise SpecialError(f"{sid!r}: the file name must be lowercase letters, digits and dashes (not a built-in name)")
    if not isinstance(data, dict) or data.get("schema", SCHEMA) != SCHEMA:
        raise SpecialError(f"not a special character of schema {SCHEMA}")
    colors = data.get("colors") or {}
    if not isinstance(colors, dict) or len(colors) > MAX_COLORS:
        raise SpecialError(f"colors: at most {MAX_COLORS} letters")
    for k, v in colors.items():
        if not (isinstance(k, str) and len(k) == 1 and k.isascii() and k.isalpha() and k not in ROLES and k != "o"):
            raise SpecialError(f"colors: {k!r} must be one ASCII letter that is not a built-in role ({''.join(sorted(ROLES))}) nor 'o'")
        if not (isinstance(v, str) and HEX_RE.match(v)):
            raise SpecialError(f"colors: {k!r} must be #rrggbb")
    letters = ROLES | set(colors)
    name = data.get("name")
    if not isinstance(name, str) or not name.strip() or len(name) > 40:
        raise SpecialError("name: 1-40 characters")
    out: dict[str, Any] = {"id": sid, "name": name.strip(), "colors": dict(colors)}
    for ln in LAYERS:
        if ln in data and data[ln] is not None:
            out[ln] = _layer(ln, data[ln], letters)
        elif ln in ("body", "eyes"):
            raise SpecialError(f"{ln}: missing")
    return out


def _read(path: Path) -> bytes:
    """At most MAX_BYTES of a regular file: a FIFO, a device or a symlink is refused, never read (it could block)."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError as e:
        raise SpecialError(f"not a regular file: {e.strerror}") from None
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise SpecialError("not a regular file")
        with os.fdopen(fd, "rb") as fh:
            fd = -1
            raw = fh.read(MAX_BYTES + 1)
    finally:
        if fd >= 0:
            os.close(fd)
    if len(raw) > MAX_BYTES:
        raise SpecialError(f"larger than {MAX_BYTES} bytes")
    return raw


def load(path: Path) -> dict:
    raw = _read(path)
    try:
        data = json.loads(raw.decode("utf-8"))
    except (OSError, ValueError, RecursionError) as e:      # RecursionError: a JSON nested too deep, under MAX_BYTES
        raise SpecialError(f"not readable JSON: {e}") from None
    return clean(data, path.stem)


def list_specials() -> tuple[list[dict], list[str]]:
    """(the valid characters sorted by name, one warning per file left out)."""
    d = avatars_dir()
    out, warnings = [], []
    if d.is_dir():
        files = sorted(d.glob("*.json"))
        for f in files[:MAX_SPECIALS]:
            try:
                out.append(load(f))
            except (SpecialError, OSError) as e:
                warnings.append(f"{f.name}: {e}")
        warnings += [f"{f.name}: too many characters (max {MAX_SPECIALS})" for f in files[MAX_SPECIALS:]]
    return sorted(out, key=lambda s: s["name"].lower()), warnings


def remove(sid: str) -> None:
    """Deletes the file; agents wearing it go back to their own head (their avatar keeps the id)."""
    if not ID_RE.match(sid):
        raise SpecialError("unknown special character")
    f = avatars_dir() / f"{sid}.json"
    if not f.is_file():
        raise SpecialError("unknown special character")
    try:
        f.unlink()
    except FileNotFoundError:                     # deleted meanwhile (another request): same answer as unknown
        raise SpecialError("unknown special character") from None


SHIRT = {"y": NECK, "rows": ["...cccCs", "..cccccc", "..cccccc", "..cccccc"]}     # = SHIRT in pixels.ts


def _row(r: str) -> str:
    return r if len(r) == GRID else r + r[::-1]


def ascii(it: dict) -> str:
    """The character as 16 lines of letters (shirt, bust, head, eyes), for `maxxing agents special check --show`."""
    g = [["."] * GRID for _ in range(GRID)]
    for ln in (SHIRT, it.get("bust"), it["body"], it["eyes"]):
        if ln:
            for dy, r in enumerate(ln["rows"]):
                for x, c in enumerate(_row(r)):
                    if c != ".":
                        g[ln["y"] + dy][x] = c
    return "\n".join(f"{y:2} " + "".join(row) for y, row in enumerate(g))
