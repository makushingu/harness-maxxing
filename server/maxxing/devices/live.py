"""Live mode: the voice of a call (Settings -> Voice, cloud) sees a device's screen and acts on it while the person talks.

The browser carries the call: it asks for a picture about once a second (`look`, answered only when the screen changed)
and hands it to the voice model, and runs the model's tool `act` (a few command lines, below) or the person's short
phrases (`instant`, devices/instant.py: no model at all). Every action goes through Claude's own tool path
(devices/tools.py `call`): the same refusals (a device in view mode, paused, used by the person or by another session,
outside the session's access) and the same log, only answered in one line instead of a new picture.

Commands, one a line (coordinates: pixels of the latest picture `look` gave):

    click X Y [left|right|middle] [double]      double X Y        long_press X Y [MS]       move X Y
    drag X1 Y1 X2 Y2 [MS]                       scroll [X Y] DX DY (wheel notches, DY > 0 = down)
    type "text"                                 key CHORD (or: press CHORD; "ctrl+s", "enter", "cmd+space")
    open "App"                                  wait MS (at most 5000)
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import re
import shlex

from . import instant, mode_of, visible
from . import tools
from .hub import DeviceError, Offline, hub

MAX_LINES = 20
MAX_WAIT_MS = 5000
LOOK_MAX_W = 1024                  # what a voice model reads well, and small enough for one picture a second
LOOK_QUALITY = 55


class LiveError(Exception):
    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status, self.code, self.message = status, code, message


def turn_of(sid: str) -> dict:
    """The access of a session's call: that of the session's own turns (its topic folder)."""
    from ..sessions import store
    from . import turns
    m = store.read(sid) if store.is_valid_id(sid) else None
    if m is None:
        raise LiveError(404, "not_found", "No such session")
    path = str(m.get("path") or "").strip("/")
    return {"owner": turns.owner_of(path), "path": path}


def devices_for(sid: str) -> list[dict]:
    """The devices this session's call may use: those of the session's own turns."""
    turn = turn_of(sid)
    out = []
    for d in visible(turn["path"]):
        pub = hub().public(d["id"])
        out.append({"id": d["id"], "name": d["name"], "os": d["os"], "online": pub["online"],
                    "mode": mode_of(d), "screen": hub().function(d, "screen") == "on"})
    return out


def _device(sid: str, ref: str) -> tuple[dict, dict]:
    turn = turn_of(sid)
    dev = next((d for d in visible(turn["path"]) if d["id"] == ref), None)
    if dev is None:
        raise LiveError(404, "not_found", "This device is not available to this session")
    return turn, dev


async def look(sid: str, ref: str, last: str = "") -> dict:
    """The device's screen now: {jpeg, w, h, hash}, or {same, hash} when it did not change since `last`.
    Not one of Claude's requests: the person's live view of the device keeps its pictures."""
    turn, dev = await asyncio.to_thread(_device, sid, ref)
    did = dev["id"]
    if hub().function(dev, "screen") != "on":
        raise LiveError(409, "screen_off", f"{dev['name']}: the Screen function is off")
    if not hub().online(did):
        raise LiveError(409, "offline", f"{dev['name']} is offline")
    try:
        r = await hub().request(did, {"t": "shot", "max_w": LOOK_MAX_W, "quality": LOOK_QUALITY, "live": True})
    except Offline:
        raise LiveError(409, "offline", f"{dev['name']} is offline") from None
    except asyncio.TimeoutError:
        raise LiveError(504, "timeout", f"{dev['name']} did not answer in time") from None
    except DeviceError as e:
        raise LiveError(409, e.code, tools._device_error(dev, e)) from None
    data = str(r.get("jpeg") or "")
    w, h = r.get("w"), r.get("h")
    if not data or not isinstance(w, int) or not isinstance(h, int) or not (0 < w <= LOOK_MAX_W and 0 < h <= 4 * LOOK_MAX_W) \
            or len(data) > tools.SHOT_MAX_DATA:
        raise LiveError(502, "bad_answer", f"{dev['name']} sent no usable picture")
    tools._session.set(sid)
    hub().shots[tools._k(did)] = (w, h)                 # the voice's coordinates are pixels of this picture
    tools._screen_seen(did, r.get("sw_screen"), r.get("sh_screen"))
    d = r.get("display")
    if isinstance(d, int) and not isinstance(d, bool) and 0 <= d < 64:
        tools._screen_of[tools._k(did)] = d
    digest = hashlib.sha256(data.encode()).hexdigest()[:20]
    if last and digest == last:
        return {"same": True, "hash": digest, "w": w, "h": h}
    return {"jpeg": data, "w": w, "h": h, "hash": digest}


_NUM = r"-?\d+(?:\.\d+)?"


def _nums(parts: list[str], n: int, line: str) -> list[float]:
    if len(parts) < n or not all(re.fullmatch(_NUM, p) for p in parts[:n]):
        raise ValueError(f"{line!r}: {n} numbers expected")
    return [float(p) for p in parts[:n]]


def _quoted(rest: str, line: str) -> str:
    rest = rest.strip()
    if rest.startswith('"'):
        try:
            v = json.loads(rest)
        except ValueError:
            raise ValueError(f"{line!r}: a text in double quotes expected") from None
        if not isinstance(v, str):
            raise ValueError(f"{line!r}: a text in double quotes expected")
        return v
    if not rest:
        raise ValueError(f"{line!r}: a text expected")
    return rest


def parse(script: str) -> list[tuple[str, dict]]:
    """Command lines -> device tool calls (`wait` -> ("wait", {"ms"})). ValueError names the first wrong line."""
    lines = [ln.strip() for ln in (script or "").splitlines() if ln.strip() and not ln.strip().startswith("#")]
    if not lines:
        raise ValueError("no command")
    if len(lines) > MAX_LINES:
        raise ValueError(f"at most {MAX_LINES} commands at once")
    out: list[tuple[str, dict]] = []
    for line in lines:
        verb, _, rest = line.partition(" ")
        verb = verb.lower()
        if verb in ("type", "open"):
            text = _quoted(rest, line)
            out.append(("type", {"text": text}) if verb == "type" else ("open_app", {"name": text}))
            continue
        if verb in ("key", "press"):
            keys = rest.strip().lower()
            if not keys or len(keys) > 60:
                raise ValueError(f"{line!r}: a key or a shortcut expected")
            out.append(("key", {"keys": keys}))
            continue
        try:
            parts = shlex.split(rest)
        except ValueError:
            raise ValueError(f"{line!r}: cannot read it") from None
        if verb in ("click", "double"):
            x, y = _nums(parts, 2, line)
            words = {p.lower() for p in parts[2:]}
            if words - {"left", "right", "middle", "double"}:
                raise ValueError(f"{line!r}: click X Y [left|right|middle] [double]")
            button = next((b for b in ("right", "middle") if b in words), "left")
            out.append(("click", {"x": x, "y": y, "button": button, "double": verb == "double" or "double" in words}))
        elif verb == "long_press":
            x, y = _nums(parts, 2, line)
            a: dict = {"x": x, "y": y}
            if len(parts) > 2:
                a["ms"] = _nums(parts[2:], 1, line)[0]
            out.append(("long_press", a))
        elif verb == "move":
            x, y = _nums(parts, 2, line)
            out.append(("move", {"x": x, "y": y}))
        elif verb == "drag":
            x1, y1, x2, y2 = _nums(parts, 4, line)
            a = {"x1": x1, "y1": y1, "x2": x2, "y2": y2}
            if len(parts) > 4:
                a["ms"] = _nums(parts[4:], 1, line)[0]
            out.append(("drag", a))
        elif verb == "scroll":
            if len(parts) == 4:
                x, y, dx, dy = _nums(parts, 4, line)
                out.append(("scroll", {"x": x, "y": y, "dx": dx, "dy": dy}))
            elif len(parts) == 2:
                dx, dy = _nums(parts, 2, line)
                out.append(("scroll", {"dx": dx, "dy": dy}))
            else:
                raise ValueError(f"{line!r}: scroll [X Y] DX DY")
        elif verb == "wait":
            ms = _nums(parts, 1, line)[0]
            out.append(("wait", {"ms": max(0.0, min(MAX_WAIT_MS, ms))}))
        else:
            raise ValueError(f"{line!r}: unknown command {verb!r}")
    return out


def _result_text(res: dict) -> str:
    return " ".join(str(c.get("text") or "") for c in res.get("content") or [] if c.get("type") == "text").strip()


async def run(sid: str, ref: str, calls: list[tuple[str, dict]]) -> dict:
    """Runs the calls in order through Claude's tool path, stops at the first refusal: {ok, done, said}."""
    turn, dev = await asyncio.to_thread(_device, sid, ref)
    did = dev["id"]
    tools._session.set(sid)
    token = tools._live.set(True)
    said: list[str] = []
    done = 0
    try:
        for name, args in calls:
            if name == "wait":
                await asyncio.sleep(args["ms"] / 1000)
                done += 1
                continue
            args = {**args, "device": did}
            if name == "scroll" and "x" not in args:      # at the middle of the picture the voice sees
                sw, sh = tools._space(did, dev)
                args.update(x=sw // 2, y=sh // 2)
            res = await tools.call(turn, sid, name, args)
            text = _result_text(res)
            if res.get("isError"):
                return {"ok": False, "done": done, "said": text or "Refused."}
            done += 1
            if text and text != "Done.":
                said.append(text)
    finally:
        tools._live.reset(token)
    return {"ok": True, "done": done, "said": " ".join(said) or "Done."}


_XY_KEYS = (("x", "y"), ("x1", "y1"), ("x2", "y2"))


def _from_grid(calls: list[tuple[str, dict]], sw: int, sh: int, grid: int) -> list[tuple[str, dict]]:
    """Coordinates on a 0-`grid` grid over the picture (how Gemini points) -> pixels of the picture."""
    out = []
    for name, a in calls:
        a = dict(a)
        for kx, ky in _XY_KEYS:
            if kx in a:
                a[kx] = round(min(grid, max(0.0, a[kx])) * sw / grid)
                a[ky] = round(min(grid, max(0.0, a[ky])) * sh / grid)
        out.append((name, a))
    return out


async def act(sid: str, ref: str, script: str, grid: int = 0) -> dict:
    """`grid` (e.g. 1000): the coordinates are on that grid over the latest picture, not its pixels."""
    try:
        calls = parse(script)
    except ValueError as e:
        return {"ok": False, "done": 0, "said": f"Nothing done: {e}"}
    if grid:
        _turn, dev = await asyncio.to_thread(_device, sid, ref)
        tools._session.set(sid)
        sw, sh = tools._space(dev["id"], dev)
        if not sw or not sh:
            return {"ok": False, "done": 0, "said": "Nothing done: no picture of the screen yet."}
        calls = _from_grid(calls, sw, sh, grid)
    return await run(sid, ref, calls)


async def do_instant(sid: str, ref: str, text: str) -> dict:
    """A short phrase of the person done at once ({matched: false}: it is not one, send it to the session)."""
    _turn, dev = await asyncio.to_thread(_device, sid, ref)
    if mode_of(dev) != "control" or not hub().online(dev["id"]):
        return {"matched": False}
    m = instant.match(text, dev.get("os") or "", (dev["id"], sid))
    if m is None:
        return {"matched": False}
    calls, label = m
    res = await run(sid, ref, calls)
    return {"matched": True, "label": label, **res}
