"""Dashboard: built-in widgets + extension widgets. See docs/dev/API.md#dashboard--extensions.

Every widget is computed in a worker thread with a timeout; a failing widget returns
`card: null, error: "<reason>"` and never breaks the page. The page does not wait for a slow widget: after
SOFT_S it is listed with `pending: true` and keeps computing; `GET /widgets/{id}` then joins that same
computation (one at a time per widget). Layout (order + hidden ids, `spans`: the widths chosen by the user,
`desk`: the widgets placed on the desktop of the Windows layout) is
stored in config.json `dashboard`. Hidden widgets are listed (`hidden: true`, card null) so
the UI can offer to show them again; one that is on the desktop keeps its card.
"""
from __future__ import annotations

import asyncio
import logging
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from .. import bus, config, extensions, widgets
from ..security import require_auth
from .settings import _utf8

router = APIRouter(prefix="/api/dashboard", tags=["dashboard"], dependencies=[Depends(require_auth)])
log = logging.getLogger("maxxing.dashboard")
TIMEOUT_S = 20.0
SOFT_S = 1.5
_inflight: dict[str, asyncio.Task] = {}


def _layout() -> dict[str, Any]:
    # config.json can be edited by hand: a layout of the wrong shape is ignored, never a 500 for the whole page
    layout = config.load_config().get("dashboard") or {}
    return layout if isinstance(layout, dict) else {}


def _spans(layout: dict) -> dict[str, int]:
    """The widths chosen by the user (1-3 columns), by widget id."""
    spans = layout.get("spans")
    return {k: v for k, v in spans.items() if isinstance(k, str) and type(v) is int and 1 <= v <= 3} \
        if isinstance(spans, dict) else {}


DESK_MAX = 60


def _desk(layout: dict) -> list[dict[str, Any]]:
    """The widgets on the desktop of the Windows layout: `{id, x, y, w, h}` in pixels, each widget once."""
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    items = layout.get("desk")
    for it in items if isinstance(items, list) else []:
        if not isinstance(it, dict) or not isinstance(it.get("id"), str) or it["id"] in seen:
            continue
        try:
            box = {k: max(lo, min(hi, int(it[k]))) for k, lo, hi in
                   (("x", 0, 20000), ("y", 0, 20000), ("w", 200, 2000), ("h", 120, 2000))}
        except (KeyError, TypeError, ValueError, OverflowError):
            continue
        seen.add(it["id"])
        out.append({"id": it["id"], **box})
    return out[:DESK_MAX]


def _defs() -> list[dict[str, Any]]:
    """Every widget that can be shown, in layout order."""
    defs: list[dict[str, Any]] = [{"id": b.id, "title": widgets.t(b.title), "icon": b.icon, "span": b.span,
                                   "source": "builtin"} for b in widgets.available() if b.id != widgets.CUSTOMIZE_ID]
    for e in extensions.all_extensions():
        if e.type == "widget" and e.enabled:
            # the resolved extension rides along (not sent): no rescan of the folder per widget
            defs.append({"id": e.id, "title": e.label(), "icon": e.icon, "span": e.span, "source": "extension",
                         "_ext": e})
    custom = next(b for b in widgets.BUILTINS if b.id == widgets.CUSTOMIZE_ID)
    defs.append({"id": custom.id, "title": widgets.t(custom.title), "icon": custom.icon, "span": custom.span,
                 "source": "builtin"})
    layout = _layout()
    order = layout.get("order")
    order = [x for x in order if isinstance(x, str)] if isinstance(order, list) else []
    saved_hidden = layout.get("hidden")
    saved_hidden = saved_hidden if isinstance(saved_hidden, list) else []
    # never arranged (no saved order): the default set; once saved, exactly what the user chose
    hidden = {x for x in saved_hidden if isinstance(x, str)} if order else widgets.default_hidden()
    if "usage" in order and "usage" not in hidden and "server" in hidden:
        hidden.discard("server")        # the old "Claude usage" card lives in "Server and usage" now: still shown
    rank = {wid: i for i, wid in enumerate(order)}
    # stable: unknown ids keep the default order, after the saved ones; "Make it yours" stays last until placed
    defs.sort(key=lambda d: rank.get(d["id"], len(order) + (d["id"] == custom.id)))
    spans = _spans(layout)
    on_desk = {it["id"] for it in _desk(layout)}
    for d in defs:
        d["hidden"] = d["id"] in hidden
        d["span"] = spans.get(d["id"], d["span"])
        d["_desk"] = d["id"] in on_desk
    return defs


def _compute(d: dict, force: bool) -> dict:
    if d["source"] == "builtin":
        return widgets.card(d["id"], force)
    ext = d.get("_ext") or extensions.get(d["id"])
    if ext is None:
        raise RuntimeError("extension not found")
    return widgets.strip_none(extensions.widget_card(ext, force))


def _task(d: dict, force: bool) -> asyncio.Task:
    """The running computation of a widget, shared by concurrent requests (a forced one starts afresh)."""
    wid = d["id"]
    task = _inflight.get(wid)
    if task is None or force:
        # extension cards on the extension threads (a stuck card() never takes the server's shared pool)
        run = (asyncio.wait_for(asyncio.to_thread(_compute, d, force), TIMEOUT_S) if d["source"] == "builtin"
               else extensions.call(_compute, d, force, timeout=TIMEOUT_S, key=f"card:{wid}"))
        task = asyncio.ensure_future(run)
        _inflight[wid] = task

        def done(t: asyncio.Task, wid: str = wid) -> None:
            if _inflight.get(wid) is t:
                del _inflight[wid]
            if not t.cancelled():
                t.exception()                          # retrieved: no "never retrieved" warning
        task.add_done_callback(done)
    return task


async def _render(d: dict, force: bool = False, soft: float | None = None) -> dict:
    out = {**{k: v for k, v in d.items() if not k.startswith("_")}, "card": None, "error": None}
    if d["hidden"] and not d.get("_desk"):
        return out
    task = _task(d, force)
    try:
        out["card"] = await (asyncio.wait_for(asyncio.shield(task), soft) if soft else task)
    except asyncio.TimeoutError:
        if soft and not task.done():
            out["pending"] = True
            # past its TTL: the last card stays on screen (flagged) until the new one is patched in
            stale = extensions.cached_card(d["id"]) if d["source"] != "builtin" else None
            if stale is not None:
                out["card"], out["stale"] = widgets.strip_none(stale), True
        else:
            out["error"] = f"timed out after {TIMEOUT_S:.0f} s"
    except extensions.ExtensionBusy as e:
        out["error"] = str(e)
    except ImportError as e:
        out["error"] = f"not available yet ({e.name or e})"
    except Exception as e:
        log.warning("widget %s failed: %s", d["id"], e)
        out["error"] = f"{type(e).__name__}: {e}"[:500]
    return out


@router.get("")
async def dashboard(force: bool = False):
    defs = await asyncio.to_thread(_defs)
    return {"widgets": list(await asyncio.gather(*(_render(d, force, SOFT_S) for d in defs)))}


@router.get("/desk")
def desk_items():
    """The widgets placed on the desktop of the Windows layout, without computing any card."""
    return {"items": _desk(_layout())}


@router.get("/widgets/{wid}")
async def one_widget(wid: str, force: bool = False):
    defs = await asyncio.to_thread(_defs)
    d = next((x for x in defs if x["id"] == wid), None)
    if d is None:
        raise HTTPException(404, detail={"error": "not_found", "message": f"no widget {wid}"})
    return await _render({**d, "hidden": False}, force)


class LayoutIn(BaseModel):
    order: list[str] = []
    hidden: list[str] = []
    # the widths chosen by the user; absent = keep the saved ones
    spans: dict[str, int] | None = None


def _ok_id(x: Any) -> bool:
    # a lone surrogate (valid JSON) cannot be written to the UTF-8 config.json: dropped like any bad id
    return isinstance(x, str) and 0 < len(x) <= 64 and _utf8(x)


def _save(**changes: Any) -> None:
    """Change keys of the saved layout, keeping the others; an empty `spans` / `desk` is not stored."""
    # update_config deep-merges a dict: a width or a desktop widget taken away would stay. The whole value is written.
    with config._lock:                    # noqa: SLF001 - one writer at a time, as update_config
        cfg = config.load_config()
        # read under the lock: two saves at once (a width, a widget moved on the desktop) both keep their change
        saved = cfg.get("dashboard")
        cur = {k: v for k, v in (saved if isinstance(saved, dict) else {}).items()
               if k in ("order", "hidden", "spans", "desk")}
        cur = {"order": cur.get("order") or [], "hidden": cur.get("hidden") or [], **cur, **changes}
        cfg["dashboard"] = {k: v for k, v in cur.items() if k in ("order", "hidden") or v}
        config.save_config(cfg)
    bus.invalidate("extensions")


@router.put("/layout")
def layout(body: LayoutIn):
    def dedupe(xs: list[str]) -> list[str]:
        return list(dict.fromkeys(x for x in xs if _ok_id(x)))[:200]
    changes: dict[str, Any] = {"order": dedupe(body.order), "hidden": dedupe(body.hidden)}
    if body.spans is not None:
        changes["spans"] = _spans({"spans": {k: v for k, v in list(body.spans.items())[:200] if _ok_id(k)}})
    _save(**changes)
    return {"ok": True}


class DeskIn(BaseModel):
    items: list[dict[str, Any]] = []


@router.put("/desk")
def desk(body: DeskIn):
    """The widgets placed on the desktop of the Windows layout (position and size in pixels)."""
    _save(desk=_desk({"desk": [it for it in body.items[:200] if isinstance(it, dict) and _ok_id(it.get("id"))]}))
    return {"ok": True}
