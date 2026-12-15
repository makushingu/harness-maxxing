"""The trash: list, restore and purge what was deleted (files, folders, topics, projects, sessions).

Layout of state_dir('trash') (written by workspace.move_to_trash / trash_session):
    <stamp>-<label>             the deleted file or folder (a project / topic folder, a file...)
    <stamp>-<label>.json        sidecar {original, at, kind?, title?, path?}
    <stamp>-<label>.sessions/   sessions of a deleted project / topic (<sid>.json + <sid>.log)
    <stamp>-<label>.agents/     thread and state of the agents it holds + their cron job ids (agents.to_trash)
    <stamp>-session-<slug>/     one deleted session (<sid>.json + <sid>.log), sidecar kind "session"
    backup-restore-<stamp>/     previous versions saved by a backup restore (no sidecar: listed, not
                                restorable from here - they mirror the workspace tree)
Items older than KEEP_DAYS are hidden from the list and purged when the trash is listed (at most once
per PURGE_EVERY_S).
Item sizes are cached per item, keyed by the (inode, mtime) of the item and of its .sessions folder.
"""
from __future__ import annotations

import errno
import json
import logging
import math
import os
import re
import secrets
import shutil
import threading
import time
from pathlib import Path
from typing import Any

from . import bus, config
from .deps import _size   # bytes an item takes: a link counts for itself, never for what it points to

log = logging.getLogger("maxxing.trash")

KEEP_DAYS = 30
SKIP = {"skills"}                          # internal subfolders (cmd_core keeps old skills there)
PURGE_EVERY_S = 3600

_lock = threading.Lock()
_sizes: dict[str, tuple[tuple, int]] = {}  # item name -> (signature, bytes)
_purged = {"at": 0.0, "dir": ""}
_listing: dict[str, Any] = {"key": None, "items": []}   # the last listing, while no trash entry changed


class TrashError(Exception):
    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status, self.code, self.message = status, code, message


def trash_dir() -> Path:
    return config.state_dir("trash")


def _sig(p: Path) -> tuple:
    try:
        st = p.stat()
    except OSError:
        return ()
    return (st.st_ino, st.st_mtime_ns, st.st_size)


def _item_size(p: Path) -> int:
    """Size of an item + its .sessions folder, walked again only when one of them changed."""
    sess = p.with_name(p.name + ".sessions")
    sig = (_sig(p), _sig(sess))
    with _lock:
        hit = _sizes.get(p.name)
    if hit and hit[0] == sig:
        return hit[1]
    n = _size(p) + _size(sess)
    with _lock:
        _sizes[p.name] = (sig, n)
    return n


def invalidate_sizes() -> None:
    """Forget cached sizes (after something wrote deep inside an existing item, e.g. a backup restore)
    and run the purge on the next listing."""
    with _lock:
        _sizes.clear()
        _listing["key"] = None
        _purged["at"] = 0.0


def _kind(item: Path, side: dict) -> str:
    if side.get("kind") and (item.is_dir() or side["kind"] not in ("project", "topic")):   # older sidecars
        return str(side["kind"])                     # called a deleted file "project-plan.md" a project
    name = re.sub(r"^\d{8}-\d{6}-", "", item.name)
    if name.startswith(("project-", "topic-")) and item.is_dir():
        return name.split("-", 1)[0]
    return "folder" if item.is_dir() else "file"


def _ws_rel(p: Path, real_root: Path | None = None) -> str:
    """p relative to the workspace. Sidecars keep the path as written (config.workspace(), which may be a symbolic
    link: /root/maxxing -> /data/maxxing): tried as written first, then both sides resolved. ValueError: outside."""
    ws = config.workspace()
    try:
        return str(p.relative_to(ws))
    except ValueError:
        pass
    try:
        return str(p.resolve().relative_to(real_root or ws.resolve()))
    except (OSError, RuntimeError) as e:                # RuntimeError: a loop of symbolic links
        raise ValueError(f"{p}: {e}") from None


def _rel(original: str, root: Path | None = None) -> str:
    """Workspace-relative display of an original path (root: the resolved workspace, when known)."""
    try:
        return _ws_rel(Path(original), root)
    except ValueError:
        return original


def _sessions_of(item: Path) -> list[Path]:
    """Session metas kept with a deleted project / topic."""
    d = item.with_name(item.name + ".sessions")
    return sorted(d.glob("*.json")) if d.is_dir() else []


def _side(item: Path) -> dict:
    try:
        d = json.loads(item.with_name(item.name + ".json").read_text())
    except (OSError, ValueError, RecursionError):      # RecursionError: JSON nested too deep
        return {}
    if not isinstance(d, dict):
        return {}
    # A damaged sidecar loses its bad fields, not the whole listing: texts are strings without NUL, the
    # date a finite number.
    side = {k: v for k, v in d.items() if not isinstance(v, str) or ("\0" not in v and _utf8_ok(v))}
    for k in ("original", "path", "title"):
        if k in side and not isinstance(side[k], str):
            del side[k]
    at = side.get("at")
    if at is not None:
        try:
            ok = isinstance(at, (int, float)) and not isinstance(at, bool) and math.isfinite(at)
        except OverflowError:                           # an integer too big for a float
            ok = False
        if not ok:
            del side["at"]
    return side


def _utf8_ok(s: str) -> bool:
    try:
        s.encode()
    except UnicodeEncodeError:                          # a lone surrogate
        return False
    return True


def _is_extra(p: Path) -> bool:
    """A sidecar or a .sessions folder - not a deleted "export.json", which has a sidecar of its own."""
    return p.name.endswith((".json", ".sessions", ".agents")) and not p.with_name(p.name + ".json").exists()


def _deleted_at(p: Path, side: dict) -> float:
    """When it went to the trash. Without a valid date in the sidecar: the newer of the item and its sidecar (the
    item keeps the date of the original file, so an old file would be purged at once). A date more than a day ahead
    (a damaged sidecar, a clock that was ahead) is not valid: it would never be purged and stay first in the list. Dates on disk that are also ahead are
    reset to now."""
    at = side.get("at")
    if at and float(at) <= time.time() + 86400:
        return float(at)
    t = p.lstat().st_mtime
    side_p = p.with_name(p.name + ".json")
    try:
        t = max(t, side_p.lstat().st_mtime)
    except OSError:
        pass
    now = time.time()
    if t > now + 86400:
        # Written while the clock was ahead: the dates on disk are in the future too. Date it from now (on disk, so
        # the next pass sees the same date) and it is purged KEEP_DAYS later instead of never.
        for f in (p, side_p):
            try:
                os.utime(f, (now, now), follow_symlinks=False)
            except (OSError, NotImplementedError):
                pass
        t = now
    return t


def _entries() -> list[Path]:
    t = trash_dir()
    return [p for p in t.iterdir() if p.name not in SKIP and not _is_extra(p)]


def list_items(purge: bool = True) -> list[dict[str, Any]]:
    """Most recent first -> [{id, kind, name, original, at, size, sessions, restorable}]."""
    t = trash_dir()
    if purge:
        with _lock:
            due = time.time() - _purged["at"] >= PURGE_EVERY_S or _purged["dir"] != str(t)
            if due:
                _purged.update(at=time.time(), dir=str(t))
        if due:
            purge_old()
    root = config.workspace().resolve()
    cutoff = time.time() - KEEP_DAYS * 86400
    key = (str(t), str(root), _dir_sig(t))
    with _lock:
        cached = _listing["items"] if _listing["key"] == key else None
    if cached is None:
        cached = _build(t, root)
        with _lock:
            _listing.update(key=key, items=cached)
    # expired items are hidden until the hourly purge removes them
    return [dict(i) for i in cached if not purge or i["at"] >= cutoff]


def _dir_sig(t: Path) -> tuple:
    """(name, inode, mtime, size) of every trash entry: a new, removed or rewritten item or sidecar,
    or a change at the top of an item folder or of its .sessions folder, changes it."""
    out = []
    try:
        with os.scandir(t) as it:
            for e in it:
                try:
                    st = e.stat(follow_symlinks=False)
                except OSError:
                    continue
                out.append((e.name, st.st_ino, st.st_mtime_ns, st.st_size))
    except OSError:
        return ()
    return tuple(sorted(out))


def _build(t: Path, root: Path) -> list[dict[str, Any]]:
    items = []
    entries = _entries()
    with _lock:                                    # drop sizes of items that are gone
        for name in set(_sizes) - {p.name for p in entries}:
            del _sizes[name]
    for p in entries:
        try:
            p.name.encode("utf-8")
        except UnicodeEncodeError:                 # left by an older version: not listable, still emptied/purged
            continue
        side = _side(p)
        try:
            at = _deleted_at(p, side)
        except OSError:                            # removed meanwhile
            continue
        kind = "previous_versions" if not side and p.name.startswith("backup-restore-") else _kind(p, side)
        name = side.get("title") or (Path(side["original"]).name if side.get("original") and kind != "session"
                                      else re.sub(r"^\d{8}-\d{6}-", "", p.name))
        items.append({"id": p.name, "kind": kind, "name": name,
                      "original": side.get("path", "") if kind == "session" else _rel(side.get("original", ""), root),
                      "at": at, "size": _item_size(p),
                      "sessions": 1 if kind == "session" else len(_sessions_of(p)),
                      "restorable": bool(side.get("original"))})
    items.sort(key=lambda i: i["at"], reverse=True)
    return items


def _item(item_id: str) -> Path:
    # longer than a file name: never in the trash (exists() would raise "File name too long", a 500)
    if (not item_id or "/" in item_id or "\x00" in item_id or item_id.startswith(".") or item_id in SKIP
            or len(item_id.encode(errors="replace")) > 255):
        raise TrashError(400, "bad_id", "Invalid trash item")
    p = trash_dir() / item_id
    if not (p.exists() or p.is_symlink()) or _is_extra(p):      # a link whose target is not here is an item too
        raise TrashError(404, "not_found", "Not in the trash (already restored or deleted?)")
    return p


_restore_lock = threading.Lock()


def _place(src: Path, dest: Path) -> None:
    """Rename src to dest, never over something another program put at dest since _free chose it
    (FileExistsError then). A file is linked then unlinked: os.rename would replace what is there."""
    if src.is_dir() and not src.is_symlink():
        os.rename(src, dest)                                # a folder never replaces a file or a non-empty folder
        return
    try:
        os.link(src, dest, follow_symlinks=False)
    except OSError as e:
        if e.errno not in (errno.EPERM, errno.ENOTSUP, errno.EOPNOTSUPP, errno.EMLINK):
            raise
        if os.path.lexists(dest):                           # no hard links on this disk: rename, still never over
            raise FileExistsError(errno.EEXIST, os.strerror(errno.EEXIST), str(dest)) from None
        os.rename(src, dest)
        return
    try:
        src.unlink()
    except OSError:
        log.warning("restored %s, but its copy in the trash could not be removed", dest, exc_info=True)


def _move_back(p: Path, dest: Path) -> None:
    """Put p at dest. Across disks the item is copied to a temporary name next to dest and renamed in place
    before the source is removed, so a source that cannot be removed completely never costs the copy."""
    try:
        _place(p, dest)
        return
    except FileExistsError:
        raise
    except OSError:
        pass
    short = dest.name.encode(errors="surrogateescape")[:180].decode(errors="ignore")   # bytes, not characters: 255 is a byte limit
    tmp = dest.with_name(f".{short}.restoring-{secrets.token_hex(6)}")   # unpredictable: never something there
    if os.path.lexists(tmp):
        raise OSError(f"{tmp} exists")
    try:
        if p.is_dir() and not p.is_symlink():
            shutil.copytree(p, tmp, symlinks=True)
        else:
            shutil.copy2(p, tmp, follow_symlinks=False)
        _place(tmp, dest)
    except OSError:                                         # a copy that stopped half way: no partial copy left
        _rm(tmp)
        raise
    try:                                                    # it is back in place: a source left behind is no failure
        _rm(p)
    except OSError:
        log.warning("restored %s, but its copy in the trash could not be removed", dest, exc_info=True)


def _free(dest: Path) -> Path:
    """dest, or "<name> (restored)", "<name> (restored 2)"... when something has the name now."""
    if not os.path.lexists(dest):                         # a dangling link is something too
        return dest
    stem, suffix = (dest.name, "") if dest.is_dir() else (dest.stem, dest.suffix)   # "v1.2" is a folder, not "v1" + ".2"
    n = 1
    while True:
        tag = " (restored)" if n == 1 else f" (restored {n})"
        room = 255 - len(f"{tag}{suffix}".encode())          # a file name is at most 255 bytes
        short = stem.encode()[:max(room, 1)].decode(errors="ignore") if len(stem.encode()) > room else stem
        cand = dest.with_name(f"{short}{tag}{suffix}")
        if not os.path.lexists(cand):
            return cand
        n += 1


def _free_dir_name(dest: Path) -> Path:
    """Topics and projects need slug names (at most 48 characters): "<name>-restored", "<name>-restored-2"...,
    the name cut to make room for the tag."""
    if not os.path.lexists(dest):
        return dest
    n = 1
    while True:
        tag = "-restored" + ("" if n == 1 else f"-{n}")
        cand = dest.with_name(dest.name[:48 - len(tag)].rstrip("-") + tag)   # still a slug (workspace.SLUG_RE)
        if not os.path.lexists(cand):
            return cand
        n += 1


def _put_sessions(folder: Path, old_prefix: str | None = None, new_prefix: str | None = None) -> int:
    """Move <sid>.json/.log from a trash folder back into the session store (paths remapped)."""
    from .sessions import store
    done, damaged = 0, False
    for meta_p in sorted(folder.glob("*.json")):
        sid = meta_p.stem
        if not store.is_valid_id(sid):
            continue
        if store.meta_path(sid).exists() or store.log_path(sid).exists():   # that id is in use again (or its log is still
            # there): its copy stays in the folder, nothing is overwritten
            damaged = True
            continue
        try:
            meta = json.loads(meta_p.read_text())
        except (OSError, ValueError, RecursionError):
            meta = None
        if not isinstance(meta, dict):                 # damaged: its files stay in the folder, never deleted
            damaged = True
            continue
        path = meta.get("path") if isinstance(meta.get("path"), str) else ""
        if old_prefix is not None and new_prefix is not None and (path == old_prefix or path.startswith(old_prefix + "/")):
            meta["path"] = new_prefix + path[len(old_prefix):]
        meta["state"] = "idle" if meta.get("state") == "running" else meta.get("state", "idle")
        meta.update(pid=None, queue=[])
        try:
            config.write_json(store.meta_path(sid), meta)
            log_p = meta_p.with_suffix(".log")
            if log_p.exists():
                shutil.move(str(log_p), str(store.log_path(sid)))
            meta_p.unlink()
        except (OSError, ValueError):                  # e.g. a title with a lone surrogate, a full disk: the rest goes on
            if meta_p.with_suffix(".log").exists():     # the log did not come back: no half-restored session
                store.meta_path(sid).unlink(missing_ok=True)
            damaged = True
            continue
        done += 1
    if not damaged:
        shutil.rmtree(folder, ignore_errors=True)
    return done


def _in_trash(folder: Path, kind: str) -> bool:
    """A deleted project / topic that was at `folder` waits in the trash."""
    return any(side.get("original") == str(folder) and _kind(p, side) == kind
               for p in _entries() for side in (_side(p),))


def restore(item_id: str) -> dict[str, Any]:
    """Put an item back where it was (a free name next to it if the place is taken now)."""
    p = _item(item_id)
    side = _side(p)
    if not side.get("original"):
        raise TrashError(409, "not_restorable", "This item cannot be restored from here")
    kind = _kind(p, side)
    from . import workspace
    if kind == "session":
        try:
            path = workspace.normalize_path(side.get("path"))
        except ValueError:                                  # not a topic path ("/etc", "../x"): workspace root
            path = ""
        if not (workspace.root() / path).is_dir():          # its topic was deleted since: workspace root
            path = ""
        with _restore_lock:                                 # a double click: the second finds the item gone
            if not p.exists():
                raise TrashError(404, "not_found", "This item is no longer in the trash")
            for mp in p.glob("*.json"):
                try:
                    meta = json.loads(mp.read_text())
                    meta["path"] = path
                    config.write_json(mp, meta)
                except (OSError, ValueError, TypeError, RecursionError):
                    pass
            n = _put_sessions(p)
            if p.exists():                                      # a damaged file stayed: the item stays in the trash
                raise TrashError(409, "not_restorable", "This session file is damaged and cannot be restored")
            p.with_name(p.name + ".json").unlink(missing_ok=True)
        bus.invalidate("sessions", "workspace", "trash")
        return {"ok": True, "kind": kind, "restored_to": path, "sessions": n}
    original = Path(side["original"])
    try:
        if not original.is_absolute() or original.name in ("", ".", ".."):
            raise TrashError(409, "not_restorable", "This item cannot be restored from here")
        rp = original.parent.resolve()                      # not the place itself: a link standing there is no reason to refuse
        parents = [rp, *rp.parents]                         # a sidecar never sends a file out of the roots
    except (OSError, RuntimeError):                         # a name too long, a loop of symbolic links
        raise TrashError(409, "not_restorable", "This item cannot be restored from here") from None
    if not any(r.resolve() in parents for r in (config.workspace(), config.files_root())):
        raise TrashError(409, "not_restorable", "This item cannot be restored from here")
    # Restoring a topic (an agent) first would make a bare project (topic) folder, which then came back as
    # "-restored", apart from what it holds.
    if kind in ("topic", "agent"):
        topic_dir = original.parent.parent
        project_dir = topic_dir.parent.parent if kind == "agent" else topic_dir
        if not project_dir.is_dir() and _in_trash(project_dir, "project"):
            raise TrashError(409, "project_in_trash", "Its project is in the trash: restore the project first")
        if kind == "agent" and not topic_dir.is_dir() and _in_trash(topic_dir, "topic"):
            raise TrashError(409, "topic_in_trash", "Its topic is in the trash: restore the topic first")
    try:
        with _restore_lock:                                 # two restores of the same name must not pick the same free one
            for left in range(9, -1, -1):
                dest = _free_dir_name(original) if kind in ("project", "topic", "agent") else _free(original)
                dest.parent.mkdir(parents=True, exist_ok=True)
                try:
                    _move_back(p, dest)
                    break
                except OSError as e:                        # something else took the name meanwhile: the next free one
                    if not left or e.errno not in (errno.EEXIST, errno.ENOTEMPTY) or not os.path.lexists(dest):
                        raise
    except OSError as e:                                    # the folder it was in is now a file, a read-only disk...
        raise TrashError(409, "not_restorable", f"Cannot put it back there: {e.strerror or e}") from None
    n = 0
    sess = p.with_name(p.name + ".sessions")
    if sess.is_dir():
        try:
            old, new = _ws_rel(original), _ws_rel(dest)
        except ValueError:
            old = new = None
        n = _put_sessions(sess, old, new)
    box = p.with_name(p.name + ".agents")             # the state of its agents (agents.to_trash)
    if box.is_dir():
        try:
            from . import agents
            agents.from_trash(box, _ws_rel(original), _ws_rel(dest))
        except (ValueError, OSError):                       # its crons, thread and state stay in the box
            log.exception("agents of %s not restored (state left in %s)", dest, box)
    p.with_name(p.name + ".json").unlink(missing_ok=True)   # last: what is left without it is purged as orphans
    if sess.is_dir():                                       # conflicting copies stayed: a listed item, not an orphan
        try:
            config.write_json(sess.with_name(sess.name + ".json"),
                              {"original": sess.name, "at": time.time(), "kind": "session",
                               "title": "Sessions left after a restore", "path": ""})
        except (OSError, ValueError):
            log.exception("sessions left in %s", sess)
    if kind == "project":                                   # its agent groups get their conversations back
        try:
            from . import agent_rooms
            agent_rooms.restored(_ws_rel(original), _ws_rel(dest))
        except (ValueError, OSError):
            log.exception("agent group rooms not restored (%s)", dest)
    if kind in ("project", "topic"):
        try:
            workspace._changed("restored", kind, _ws_rel(dest))  # noqa: SLF001
        except (ValueError, AttributeError):
            log.warning("restored %s: workspace change not announced", dest, exc_info=True)
    bus.invalidate("files", "workspace", "sessions", "trash")
    return {"ok": True, "kind": kind, "restored_to": _rel(str(dest)), "sessions": n}


def delete(item_id: str) -> None:
    p = _item(item_id)
    _remove(p)
    bus.invalidate("trash")


def _rm(p: Path) -> None:
    if p.is_dir() and not p.is_symlink():               # a link to a folder: the link goes, never its target
        shutil.rmtree(p, ignore_errors=True)
    else:
        p.unlink(missing_ok=True)


def _remove(p: Path) -> None:
    _rm(p)
    p.with_name(p.name + ".json").unlink(missing_ok=True)
    shutil.rmtree(p.with_name(p.name + ".sessions"), ignore_errors=True)
    shutil.rmtree(p.with_name(p.name + ".agents"), ignore_errors=True)


def _drop_orphans(older_than: float) -> None:
    """Sidecars, .sessions and .agents folders whose item is gone (a restore cut short, a crash): never listed,
    so removed here once they are older than `older_than` seconds (a delete in progress writes its sidecar
    first)."""
    cutoff = time.time() - older_than
    for p in list(trash_dir().iterdir()):
        suffix = next((s for s in (".json", ".sessions", ".agents") if p.name.endswith(s)), None)
        if suffix is None or p.name in SKIP or p.with_name(p.name + ".json").exists():
            continue
        base = p.with_name(p.name[:-len(suffix)])
        try:
            if base.exists() or base.is_symlink() or p.lstat().st_mtime >= cutoff:
                continue
        except OSError:
            continue
        _rm(p)


def empty() -> int:
    items = _entries()
    for p in items:
        _remove(p)
    _drop_orphans(60)
    bus.invalidate("trash")
    from . import cleanup                  # its scan of the last minute must not count this space again
    cleanup.forget()
    return len(items)


def purge_old(days: int = KEEP_DAYS) -> int:
    cutoff = time.time() - days * 86400
    n = 0
    for p in _entries():
        try:
            at = _deleted_at(p, _side(p))
        except OSError:                                 # a broken link or an item removed meanwhile
            continue
        if at < cutoff:
            _remove(p)
            n += 1
    _drop_orphans(days * 86400)
    return n


def trash_session(sid: str, only_if=None) -> Path:
    """Move one session (meta + log) into the trash, restorable from Settings -> Trash. `only_if(meta)`: checked again
    on the meta read under its lock, KeyError when it no longer holds (an automatic purge decided on an older read)."""
    from .sessions import store
    from .sessions.service import _text
    meta = store.read(sid) or {}
    slug = re.sub(r"[^a-z0-9]+", "-", (_text(meta.get("title")) or "session").lower()).strip("-")[:40] or "session"
    stamp = time.strftime("%Y%m%d-%H%M%S")
    base = f"{stamp}-session-{slug}"
    dest, n = trash_dir() / base, 1
    # The name is reserved by creating its sidecar exclusively (as workspace.move_to_trash does): empty() or a second
    # delete in the same second must not take the folder before its sidecar exists.
    while True:
        sidecar = dest.with_name(dest.name + ".json")
        if not os.path.lexists(dest):
            try:
                os.close(os.open(sidecar, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))
                break
            except FileExistsError:
                pass
        n += 1
        dest = trash_dir() / f"{base}-{n}"
    # under the meta lock: an edit already under way (end of a turn, a rename) finishes before the move, and one
    # waiting for the lock then finds no meta (KeyError) instead of writing it back next to the trashed copy
    with store._flock(sid):                             # noqa: SLF001
        moved: list[tuple[Path, Path]] = []
        try:
            if only_if is not None and not only_if(store.read(sid) or {}):
                raise KeyError(sid)
            config.write_json(sidecar, {"original": sid, "at": time.time(), "kind": "session",
                                        "title": _text(meta.get("title")) or "Session",
                                        "path": _text(meta.get("path"))})
            dest.mkdir(parents=True)
            for ext in (".json", ".log"):
                src = store._path(sid, ext)                 # noqa: SLF001 - same package family
                if src.exists():
                    shutil.move(str(src), str(dest / f"{sid}{ext}"))
                    moved.append((dest / f"{sid}{ext}", src))
        except BaseException:
            for done, src in moved:                         # the session stays in the store, not half in the trash
                try:
                    shutil.move(str(done), str(src))
                except OSError:
                    log.exception("putting back %s failed", src)
            shutil.rmtree(dest, ignore_errors=True)
            sidecar.unlink(missing_ok=True)
            raise
    store.remove(sid)                                   # locks and run markers
    bus.invalidate("trash")
    return dest
