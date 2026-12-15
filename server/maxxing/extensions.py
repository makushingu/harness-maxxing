"""User extensions: `<workspace>/extensions/<id>/`.

    manifest.json  {"id", "name", "type": "widget"|"page"|"view", "icon", "version", "span"?, "ttl"?, "api"?,
                    "agents_view"?: {"name"?, "icon"?} | true}
                   ("name" may be {"en": ..., "fr": ..., "de": ...}: shown in the UI language, else in English)
    api.py         widget: def card(ctx) -> Card   ·   page / API: def handle(ctx, method, path, query, body)
    page.js        page: ES module exporting mount(el, ctx)
    agents-view.html  with "agents_view": a view of the Office of the Agents page, listed in its view menu and drawn in
                   the same sandboxed frame as HTML widgets (the frame also gets the agents, see HtmlWidget.tsx).
                   Any type may declare one; type "view" = an extension that only brings views.

Extensions live outside the code directory so updates never touch them. Each one is isolated:
a broken manifest or an api.py that fails to import only sets that extension's `error`.
api.py is imported with importlib under the module name `mx_ext_<id>`; the module is published
in sys.modules only AFTER exec_module succeeded (never expose a half-initialised module).
Loading (the enabled check + the import) runs under `publishing()` - a lock shared across threads and processes
(flock on state/extensions.lock) that a backup restore also holds while it turns extensions off and writes their
files: a scan never imports code the restore is still holding back.

`ctx` passed to card()/handle(): {"id", "workspace", "state_dir", "secret": fn(name) -> str|None,
"config": {"timezone", "language", "public_url"}, "webhook_data": fn(id_or_name, after=0, limit=100) -> [row]}
(the rows of a "store" webhook, webhooks.py: {id, at, call, data, fields?}).
"""
from __future__ import annotations

import asyncio
import contextlib
import fcntl
import importlib.machinery
import importlib.util
import os
import json
import re
import stat
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from types import ModuleType
from typing import Any, Callable

from . import config

ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,47}\Z")              # \Z: "$" also matches before a final "\n"
TYPES = ("widget", "page", "view")
DEFAULT_TTL = 300
# The extension contract (Card schema, ctx, page ctx, maxxing.api bridge, CSS variables). An extension declares
# the version it was written for in its manifest ("api", default 1). EXT_API goes up when something is ADDED;
# EXT_API_MIN only when a release can no longer run older extensions (announced in the upgrade notes, and the
# update preflight lists the extensions to adapt before updating).
EXT_API = 1
EXT_API_MIN = 1
RESERVED_IDS = {"activity", "tasks", "day", "crons", "server", "backup", "telegram", "customize"}   # built-in widgets
BLOCK_TYPES = {"stat", "stats", "list", "chart", "table", "progress", "markdown", "timeline", "rings"}


@dataclass
class Extension:
    id: str
    dir: Path
    name: str = ""
    names: dict[str, str] = field(default_factory=dict)   # name per language, when the manifest gives several
    type: str = "widget"
    icon: str = "puzzle"
    version: str = ""
    span: int = 1
    ttl: int = DEFAULT_TTL
    api: int = 1                           # extension API version the manifest declares
    has_api: bool = False
    has_page: bool = False
    has_html: bool = False                 # widget drawn by widget.html in a sandboxed frame
    page_v: int | None = None              # page.js mtime (ms): the UI imports page.js?v=<it> (cached until it changes)
    height: int = 260
    # Office view of the Agents page (manifest "agents_view" + agents-view.html): {"name", "names", "icon"}
    agents_view: dict | None = None
    error: str | None = None
    module: ModuleType | None = field(default=None, repr=False)

    def label(self) -> str:
        if self.names:
            lang = str(config.load_config().get("language") or "en")
            return self.names.get(lang) or self.names.get("en") or self.name or self.id
        return self.name or self.id

    def view_info(self) -> dict | None:
        """The Office view it brings ({name, icon} in the UI language), None without one or while in error."""
        v = self.agents_view
        if not v or self.error:
            return None
        names = v.get("names") or {}
        lang = str(config.load_config().get("language") or "en") if names else "en"
        return {"name": names.get(lang) or names.get("en") or v.get("name") or self.label(), "icon": v.get("icon") or self.icon}

    @property
    def enabled(self) -> bool:
        return self.id not in disabled_ids()

    def info(self) -> dict:
        return {"id": self.id, "name": self.label(), "type": self.type, "icon": self.icon,
                "version": self.version, "enabled": self.enabled, "error": self.error,
                "api": self.api, "has_api": self.has_api, "has_page": self.has_page, "span": self.span,
                "has_html": self.has_html, "height": self.height, "page_v": self.page_v,
                "pinned": self.type == "page" and self.id in pinned_ids(), "agents_view": self.view_info(),
                "pin_order": pin_order(self.id)}


_lock = threading.RLock()
_pub_lock = threading.RLock()
_pub_depth = 0


@contextlib.contextmanager
def publishing():
    """Held while extensions are loaded, and by whoever changes extension code + its enabled flag together (backup
    restore): in-process re-entrant lock + an exclusive flock on state/extensions.lock (the CLI restores too)."""
    global _pub_depth
    with _pub_lock:
        fd = None
        if _pub_depth == 0:
            try:
                config.STATE.mkdir(parents=True, exist_ok=True)
                fd = os.open(config.STATE / "extensions.lock", os.O_CREAT | os.O_RDWR, 0o600)
                fcntl.flock(fd, fcntl.LOCK_EX)
            except OSError:
                if fd is not None:
                    os.close(fd)
                fd = None
        _pub_depth += 1
        try:
            yield
        finally:
            _pub_depth -= 1
            if fd is not None:
                os.close(fd)
# Extension code runs on its own few threads: a handle() / card() that never returns (a network call without a
# timeout) only takes one of them, never the server's shared pool (streams, routes, watchers). Calls wait their
# turn (the dashboard asks every widget at once); only when every thread is held by a call past its timeout (stuck
# code) is a new call refused at once (503) instead of waiting for nothing.
EXT_WORKERS = 4
IMPORT_TIMEOUT_S = 10.0
# id -> import thread still running past the deadline: not started again while it runs (unless the extension's own
# files change), or each hot reload would wait the deadline again and leave one more stuck thread
_stuck_imports: dict[str, threading.Thread] = {}
_pool = ThreadPoolExecutor(max_workers=EXT_WORKERS, thread_name_prefix="mx-ext")
_stuck = 0
_busy_lock = threading.Lock()
_stuck_keys: set[str] = set()                      # call keys whose timed-out call still holds a thread


class ExtensionBusy(RuntimeError):
    """Every extension thread is still running earlier calls that timed out (stuck extension code)."""


def _guarded(fn: Callable[..., Any], *args: Any) -> Any:
    """A SystemExit (sys.exit) or KeyboardInterrupt raised by extension code would pass every `except Exception`
    of the server once awaited: turned into a RuntimeError, like _import does."""
    try:
        return fn(*args)
    except Exception:
        raise
    except BaseException as e:
        raise RuntimeError(f"extension stopped ({type(e).__name__})") from None


async def call(fn: Callable[..., Any], *args: Any, timeout: float, key: str | None = None) -> Any:
    """Run extension code on the extension threads, queued when they are all working; TimeoutError after
    `timeout` (waiting included; the thread stays taken until the code returns), ExtensionBusy at once when every
    thread is stuck, or when the call `key` timed out earlier and has not returned yet (a stuck card() reloaded
    again and again would otherwise take every thread)."""
    global _stuck
    with _busy_lock:
        if key is not None and key in _stuck_keys:
            raise ExtensionBusy("timed out: the previous call has not returned yet")
        if _stuck >= EXT_WORKERS:
            raise ExtensionBusy("extensions are busy (earlier calls never returned)")
    cf = _pool.submit(_guarded, fn, *args)
    try:
        return await asyncio.wait_for(asyncio.shield(asyncio.wrap_future(cf)), timeout)
    except asyncio.TimeoutError:
        if not cf.cancel():                          # still queued: dropped; running: holds a thread until it returns
            with _busy_lock:
                _stuck += 1
                if key is not None:
                    _stuck_keys.add(key)

            def done(_f: Any) -> None:
                global _stuck
                with _busy_lock:
                    _stuck -= 1
                    if key is not None:
                        _stuck_keys.discard(key)
            cf.add_done_callback(done)
        raise


_registry: dict[str, Extension] = {}
_scanned = False
_last_sig: tuple = ()
_cards: dict[str, tuple[float, dict]] = {}


def root() -> Path:
    return config.workspace() / "extensions"


def _ext_list(key: str) -> list:
    """config extensions.<key> as a list: a hand-edited value of another type counts as empty."""
    ext = config.load_config().get("extensions")
    d = ext.get(key) if isinstance(ext, dict) else None
    return d if isinstance(d, list) else []


def disabled_ids() -> set[str]:
    return {x for x in _ext_list("disabled") if isinstance(x, str)}


def pinned_ids() -> set[str]:
    """Page extensions shown directly in the sidebar (the others are listed under "Extensions")."""
    return set(_pinned_list())


def _pinned_list() -> list[str]:
    return list(dict.fromkeys(x for x in _ext_list("pinned") if isinstance(x, str)))


def pin_order(eid: str) -> int | None:
    """Place of a pinned page in the sidebar (extensions.pinned keeps the order the user dragged them in)."""
    pins = _pinned_list()
    return pins.index(eid) if eid in pins else None


def set_pinned(eid: str, pinned: bool) -> bool:
    """Persist in config extensions.pinned (a new pin goes last). False if unknown or not a page."""
    ext = get(eid)
    if ext is None or ext.type != "page":
        return False
    with config._lock:
        pins = [x for x in _pinned_list() if x != eid] + ([eid] if pinned else [])
        config.update_config(extensions={"pinned": pins})
    return True


def set_pin_order(order: list[str]) -> list[str]:
    """Reorder the pinned pages: the given ids first, in that order, then the pins it does not mention. Ids that are
    not pinned are ignored (this never pins anything)."""
    with config._lock:
        pins = _pinned_list()
        first = [x for x in dict.fromkeys(order) if x in pins]
        pins = first + [x for x in pins if x not in first]
        config.update_config(extensions={"pinned": pins})
    return pins


def _module_name(eid: str) -> str:
    return "mx_ext_" + eid.replace("-", "_")


MANIFEST_MAX = 256 * 1024       # bytes: a manifest is a few lines of JSON


def _read_manifest(f: Path) -> bytes:
    """The bytes of manifest.json. Never waits on a FIFO or a device (/dev/zero) and never loads a huge file:
    ValueError for anything but a regular file of at most MANIFEST_MAX bytes; FileNotFoundError when missing."""
    fd = os.open(f, os.O_RDONLY | os.O_NONBLOCK)
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise ValueError("manifest.json is not a regular file")
        with os.fdopen(fd, "rb", closefd=False) as fh:
            data = fh.read(MANIFEST_MAX + 1)
    finally:
        os.close(fd)
    if len(data) > MANIFEST_MAX:
        raise ValueError(f"manifest.json is too large (over {MANIFEST_MAX // 1024} KB)")
    return data


def _load_one(d: Path) -> Extension:
    ext = Extension(id=d.name, dir=d)
    try:
        if not ID_RE.match(d.name):
            raise ValueError("folder name must be a lowercase slug (a-z, 0-9, -)")
        try:
            raw = _read_manifest(d / "manifest.json")  # its own ValueError: not a regular file / too large
        except FileNotFoundError:
            raise ValueError("manifest.json is missing") from None
        try:
            m = json.loads(raw.decode())
        except ValueError as e:
            raise ValueError(f"manifest.json is not valid JSON ({e})") from None
        if not isinstance(m, dict):
            raise ValueError("manifest.json must contain an object")
        try:
            json.dumps(m, ensure_ascii=False).encode()
        except UnicodeEncodeError:                     # a lone surrogate ("\ud800") would make the whole list a 500
            raise ValueError("manifest.json contains invalid text (a lone \\uD800-\\uDFFF escape)") from None
        except RecursionError:
            raise ValueError("manifest.json is nested too deeply") from None
        if m.get("id", d.name) != d.name:
            raise ValueError(f"manifest id {m.get('id')!r} differs from the folder name {d.name!r}")
        name, ext.names = _names(m.get("name"), 80)
        ext.name = str(name or d.name)[:80]
        ext.type = m.get("type", "widget")
        if ext.type not in TYPES:
            raise ValueError("type must be widget or page")
        if ext.type == "widget" and d.name in RESERVED_IDS:
            raise ValueError(f"{d.name!r} is the id of a built-in widget - rename the folder")
        try:
            ext.api = int(m.get("api") or 1)
        except (TypeError, ValueError):
            raise ValueError("manifest \"api\" must be a number (the extension API version, e.g. 1)") from None
        if ext.api > EXT_API:
            raise ValueError(f"built for extension API {ext.api}: update Harness Maxxing (this version supports "
                             f"{EXT_API_MIN}-{EXT_API})")
        if ext.api < EXT_API_MIN:
            raise ValueError(f"built for extension API {ext.api}, no longer supported ({EXT_API_MIN}-{EXT_API}): "
                             "ask Harness to update this extension")
        ext.icon = str(m.get("icon") or "puzzle")[:40]
        ext.version = str(m.get("version") or "")[:20]
        ext.span = min(3, max(1, int(m.get("span") or 1)))
        ext.ttl = max(0, int(m.get("ttl", DEFAULT_TTL)))
        ext.has_api = (d / "api.py").is_file()
        ext.has_page = (d / "page.js").is_file()
        if ext.has_page:
            ext.page_v = (d / "page.js").stat().st_mtime_ns // 1_000_000
        ext.has_html = ext.type == "widget" and (d / "widget.html").is_file()
        ext.height = min(800, max(120, int(m.get("height") or 260)))
        ext.agents_view = _agents_view(m.get("agents_view"), d)
        if ext.type == "view" and not ext.agents_view:
            raise ValueError("a view extension declares \"agents_view\" (with agents-view.html)")
        if ext.type == "page" and not ext.has_page:
            raise ValueError("a page extension needs page.js")
        if ext.type == "widget" and not ext.has_api and not ext.has_html:
            raise ValueError("a widget extension needs api.py with card(ctx), or widget.html")
        if ext.has_api and ext.enabled:
            ext.module = _import(ext)
            if ext.type == "widget" and not ext.has_html and not callable(getattr(ext.module, "card", None)):
                raise ValueError("api.py must define card(ctx)")
    except (Exception, SystemExit) as e:               # isolate: one bad extension never breaks the rest
        ext.error = f"{type(e).__name__}: {e}" if not isinstance(e, ValueError) else str(e)
        ext.module = None
    return ext


def _agents_view(raw: Any, d: Path) -> dict | None:
    """The manifest's "agents_view": true or {"name"?: str | {"en", "fr"...}, "icon"?: str}; needs agents-view.html."""
    if raw is None or raw is False:
        return None
    if raw is True:
        raw = {}
    if not isinstance(raw, dict):
        raise ValueError("manifest \"agents_view\" must be true or an object {\"name\", \"icon\"}")
    if not (d / "agents-view.html").is_file():
        raise ValueError("\"agents_view\" needs agents-view.html in the extension folder")
    name, names = _names(raw.get("name"), 40)
    return {"name": str(name or "")[:40], "names": names, "icon": str(raw.get("icon") or "")[:40]}


def _names(raw: Any, cap: int) -> tuple[Any, dict[str, str]]:
    """A manifest name, plain or per language ({"en": ..., "fr": ..., "de": ...}, any language code): (the name,
    the names per language)."""
    if not isinstance(raw, dict):
        return raw, {}
    names = {str(k): str(v)[:cap] for k, v in raw.items() if isinstance(v, str) and v.strip()}
    return names.get("en") or next(iter(names.values()), ""), names


class _SourceOnlyLoader(importlib.machinery.SourceFileLoader):
    """Compiles api.py from its source on every load, never through __pycache__: a .pyc is judged fresh on the
    source's size and whole-second mtime, so an api.py rewritten with the same size within the same second would
    reload its old code."""

    def get_code(self, fullname: str) -> Any:
        return self.source_to_code(self.get_data(self.path), self.path)


def _import(ext: Extension) -> ModuleType:
    name = _module_name(ext.id)
    sys.modules.pop(name, None)
    path = str(ext.dir / "api.py")
    spec = importlib.util.spec_from_file_location(name, path, loader=_SourceOnlyLoader(name, path))
    if spec is None or spec.loader is None:
        raise ImportError("cannot load api.py")
    mod = importlib.util.module_from_spec(spec)
    # Run apart with a deadline: an api.py that blocks or calls sys.exit() while loading must not stop the server
    # from starting (or a rescan). A stuck import keeps its daemon thread; the extension shows the error.
    err: list[BaseException] = []

    def load() -> None:
        try:
            spec.loader.exec_module(mod)               # type: ignore[union-attr]
        except BaseException as e:                     # SystemExit too: stored on the extension
            err.append(e)
    # in sys.modules while it runs, as a normal import (dataclasses reads its own module: annotations in strings);
    # taken out again when it fails, so only a fully initialised module stays published
    sys.modules[name] = mod
    t = threading.Thread(target=load, name=f"mx-ext-import-{ext.id}", daemon=True)
    t.start()
    t.join(IMPORT_TIMEOUT_S)
    if t.is_alive():
        _stuck_imports[ext.id] = t
        sys.modules.pop(name, None)
        raise TimeoutError(f"api.py took more than {IMPORT_TIMEOUT_S:.0f} s to load")
    if err:
        sys.modules.pop(name, None)
        e = err[0]
        if isinstance(e, Exception):
            raise e
        raise RuntimeError(f"api.py stopped while loading ({type(e).__name__}: {e})")
    return mod


def _still_importing(eid: str) -> bool:
    t = _stuck_imports.get(eid)
    if t is not None and t.is_alive():
        return True
    _stuck_imports.pop(eid, None)
    return False


def _folders(r: Path) -> list[Path]:
    """The extension folders. A name that is not UTF-8 is skipped: it would make every list of extensions a 500; so is
    a link back to the extensions folder or above it (`extensions/extensions -> ..`): not an extension, a loop."""
    out = []
    home = r.resolve()
    for d in sorted(r.iterdir()):
        if not d.is_dir() or d.name.startswith((".", "_")):
            continue
        if d.is_symlink():
            try:
                to = d.resolve()
            except (OSError, RuntimeError):
                continue
            if to == home or to in home.parents:
                continue
        try:
            d.name.encode()
        except UnicodeEncodeError:
            continue
        out.append(d)
    return out


def _signature() -> tuple:
    """Folder names + mtimes of manifest/api/page/widget.html/agents-view.html, and whether it is switched off (by
    `maxxing backup release` in another process too): a change triggers a rescan (hot reload)."""
    r = root()
    if not r.is_dir():
        return ()
    def mtime(f: Path) -> int | None:
        try:
            return f.stat().st_mtime_ns
        except OSError:
            return None
    off = disabled_ids()
    return tuple((d.name, d.name in off, *(mtime(d / f) for f in ("manifest.json", "api.py", "page.js", "widget.html",
                                                                  "agents-view.html"))) for d in _folders(r))


def scan(only_if_stale: bool = False) -> list[Extension]:
    """(Re)load every extension folder. Blocking (imports user code). `only_if_stale` (the hot reload): requests that
    saw the same change and waited behind the first one's rescan get its registry instead of importing everything
    again, and only the folders whose files changed or in error are reloaded (the others keep their module and cached
    card)."""
    global _scanned, _last_sig
    exts: dict[str, Extension] = {}
    r = root()
    with publishing():
        sig = _signature()
        with _lock:
            if only_if_stale and _scanned and sig == _last_sig:
                return list(_registry.values())
            same = {e for e in set(sig) & set(_last_sig) if e[0] in _registry} if _scanned else set()
            # one in error is loaded again: a failure may have passed (an import over the deadline, a missing file),
            # except while its import over the deadline is still running (a full scan too: each one would wait the
            # deadline again and leave one more stuck thread)
            keep = {e[0]: _registry[e[0]] for e in same
                    if (only_if_stale and not _registry[e[0]].error) or _still_importing(e[0])}
        if r.is_dir():
            for d in _folders(r):
                exts[d.name] = keep.get(d.name) or _load_one(d)
    with _lock:
        _registry.clear()
        _registry.update(exts)
        for eid in [k for k in _cards if k not in exts or exts[k] is not keep.get(k)]:   # reloaded or gone
            del _cards[eid]
        _scanned = True
        _last_sig = sig
    return list(exts.values())


def all_extensions() -> list[Extension]:
    sig = _signature()
    with _lock:
        if _scanned and sig == _last_sig:
            return list(_registry.values())
    return scan(only_if_stale=True)


def get(eid: str) -> Extension | None:
    return next((e for e in all_extensions() if e.id == eid), None)


def set_enabled(eid: str, enabled: bool) -> bool:
    """Persist in config extensions.disabled and reload that extension. False if unknown."""
    ext = get(eid)
    if ext is None:
        return False
    with publishing():
        with config._lock:
            dis = disabled_ids()
            if enabled:
                dis.discard(eid)
            else:
                dis.add(eid)
            config.update_config(extensions={"disabled": sorted(dis)})
        fresh = _load_one(ext.dir)
    with _lock:
        _registry[eid] = fresh
        _cards.pop(eid, None)
    return True


# ---- calling extension code -----------------------------------------------------------------
def _webhook_data(hook: str, after: int = 0, limit: int = 100) -> list[dict]:
    """The rows of a "store" webhook, by its id or its name (a widget's chart of the sales of a Stripe webhook)."""
    from . import webhooks
    hid = hook if webhooks.HID_RE.match(hook or "") else next(
        (h["id"] for h in webhooks._load() if h["name"].lower() == str(hook or "").lower()), "")
    if not hid:
        return []
    try:
        return webhooks.data(hid, after=int(after or 0), limit=int(limit or 100))
    except webhooks.WebhookError:
        return []


def make_ctx(ext: Extension) -> dict[str, Any]:
    from . import vault
    cfg = config.load_config()
    return {"id": ext.id, "workspace": str(config.workspace()),
            "state_dir": str(config.state_dir("extensions", ext.id)),
            "secret": vault.get, "webhook_data": _webhook_data,
            "config": {"timezone": cfg.get("timezone", "UTC"), "language": cfg.get("language", "en"),
                       "public_url": cfg.get("public_url", "")}}


CARD_MAX = 1_000_000


def clean_card(card: Any) -> dict:
    """Validate a Card returned by extension code (raises ValueError with a readable reason)."""
    if not isinstance(card, dict):
        raise ValueError(f"card() must return a dict, got {type(card).__name__}")
    blocks = card.get("blocks", [])
    if not isinstance(blocks, list):
        raise ValueError("card['blocks'] must be a list")
    out = {k: card[k] for k in ("title", "status", "link", "updated") if k in card}
    out["blocks"] = [b for b in blocks if isinstance(b, dict) and b.get("type") in BLOCK_TYPES]
    if out.get("status") not in (None, "ok", "warn", "error"):
        out.pop("status")
    try:                                               # JSON serialisable as the answer is (NaN/inf, a lone surrogate:
        size = len(json.dumps(out, allow_nan=False, ensure_ascii=False).encode("utf-8"))   # this card fails, not the whole dashboard)
    except UnicodeEncodeError:
        raise ValueError("card text is not valid UTF-8 (lone surrogate)") from None
    if size > CARD_MAX:                                # kept in memory and sent on every refresh of the dashboard
        raise ValueError(f"card is too big ({size // 1024} KB, max {CARD_MAX // 1024} KB)")
    return out


def widget_card(ext: Extension, force: bool = False) -> dict:
    """card(ctx) through the TTL cache. Blocking; raises on extension errors.
    HTML widgets return a card pointing at their widget.html (drawn by the UI in a sandboxed frame); its
    `updated` is the file's mtime (the UI reloads the frame when it changes) or now when forced (refresh button)."""
    if ext.error:
        raise RuntimeError(ext.error)
    if ext.has_html:
        try:
            updated = time.time() if force else (ext.dir / "widget.html").stat().st_mtime
        except OSError:
            updated = time.time()
        return {"blocks": [], "html": f"/ext/{ext.id}/widget.html", "height": ext.height, "updated": updated}
    if ext.module is None:
        raise RuntimeError("extension is disabled")
    with _lock:
        hit = _cards.get(ext.id)
    if hit and not force and time.time() - hit[0] < ext.ttl:
        return hit[1]
    card = clean_card(ext.module.card(make_ctx(ext)))
    card.setdefault("updated", time.time())
    with _lock:
        if _registry.get(ext.id) is ext:          # a rescan meanwhile: this card is the old module's, not cached
            _cards[ext.id] = (time.time(), card)
    return card


def cached_card(ext_id: str) -> dict | None:
    """The last card computed for an extension, however old (shown while a new one is computed)."""
    with _lock:
        hit = _cards.get(ext_id)
    return hit[1] if hit else None


def handler(ext: Extension) -> Callable[..., Any]:
    fn = getattr(ext.module, "handle", None) if ext.module else None
    if not callable(fn):
        raise LookupError("this extension has no handle(ctx, method, path, query, body)")
    return fn
