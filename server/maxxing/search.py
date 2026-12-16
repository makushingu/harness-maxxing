"""Workspace-wide full-text search: one SQLite FTS5 index (stdlib, no service) over the session
messages, the text files of the workspace (memory.md / CLAUDE.md flagged as "memory") and the tasks.
See docs/dev/API.md#search.

- `<state>/search.db`: `items` (one row per message / file / task, `src` = where it comes from) +
  `fts` (external-content FTS5 over items.title/body, kept in sync by triggers) + `src` (signature of
  what was indexed: log offset, file mtime/size, tasks.json signature).
- Incremental: a session log is read from the last indexed offset (a rewritten log - compact-logs -
  is reindexed); a file is reindexed when its mtime/size changes; gone sources are dropped.
- Tokenizer `unicode61 remove_diacritics 2` (tache = tâche) with prefix indexes: every word of 3+
  characters of the query is a prefix ("fac" finds "facture"; "fa" is the word "fa"), all words must
  match, in any order. Ranked with BM25, the title weighs 4x the body. A session's title sits on its
  title row only (not on each message row): a title match never crowds out the other sessions, and a
  rename rewrites one row. Results are deduplicated in SQL (best row per session / file / task), and a
  broad query ranks only its RANK_MAX newest matching rows.
- Refresh: a background loop (api/search.py, every 30 s) and, before each query, the sessions only
  (cheap: one stat per log, only the new bytes are read). The loop re-reads the memory files (CLAUDE.md /
  memory.md at their known places: a few stats) every pass, and walks the other files only every
  FILES_EVERY_S (a direct `refresh()` always does both).
- Files: every CLAUDE.md / memory.md of the workspace root, the projects, the topics and the agents is indexed,
  outside any cap (an agent's are titled "memory.md · agent <a> (<p>/<t>)"). The other text files are spread
  fairly: one budget per topic and per agent (or per project / the workspace root for files outside topics), a cap on the entries a walk visits, and a global MAX_FILES -
  the walk stops as soon as a cap is reached. Data files (.json, .csv, .xml, .svg...) are not indexed.
  Rows that no longer follow these rules are dropped by the next full pass (FILE_RULES in meta: when it
  changes, the database is VACUUMed once so it shrinks on disk).
- Hybrid mode (off by default): with `search_embed_model` set (an embeddings model of Local models) the loop also
  stores a vector per row in `vec` (same ids as `items`, dropped with their row), and `hybrid()` fuses the BM25
  ranking with the cosine ranking (reciprocal rank fusion). No model, no Local models, a failing call: plain text search.
- WAL: a refresh that changed rows ends with `wal_checkpoint(TRUNCATE)` (short busy timeout: a query
  holding a snapshot makes it a no-op until the next pass), and `journal_size_limit` caps what an
  automatic checkpoint leaves behind, so search.db-wal stays small instead of keeping its high-water mark.
"""
from __future__ import annotations

import array
import contextlib
import json
import logging
import math
import operator
import os
import re
import sqlite3
import stat
import threading
import time
import zlib
from pathlib import Path
from typing import Callable

from . import config

log = logging.getLogger("maxxing.search")

SCHEMA_VERSION = "2"                 # 2: session title on the title row only (see _migrate)
KINDS = ("session", "file", "memory", "task", "group")   # group: the conversations of the agent groups
TEXT_EXT = {".md", ".markdown", ".txt", ".rst", ".org", ".py", ".js", ".mjs", ".cjs", ".ts", ".tsx", ".jsx",
            ".css", ".scss", ".html", ".htm", ".vue", ".svelte", ".astro", ".php", ".rb", ".go", ".rs", ".java",
            ".kt", ".swift", ".c", ".h", ".cpp", ".cs", ".sh", ".bash", ".zsh", ".sql", ".yaml", ".yml", ".toml",
            ".ini", ".cfg", ".conf", ".env.example", ".tex"}   # not .json/.csv/.tsv/.xml/.svg: data, not text to search
SKIP_DIRS = {".git", "node_modules", "__pycache__", ".venv", "venv", ".cache", ".next", "dist", "build",
             ".mypy_cache", ".pytest_cache", "attachments", ".nuxt", ".svelte-kit", "vendor", "coverage",
             "worktrees"}                  # the separate copies of Code mode (worktrees.py): the clone is indexed
SKIP_FILES = {"tasks.json", "package-lock.json", "yarn.lock", "pnpm-lock.yaml", "uv.lock", "poetry.lock"}
MEMORY_NAMES = {"memory.md", "claude.md", "memory-archive.md"}
MAX_FILE_BYTES = 256 * 1024          # bigger text files are skipped (generated data, dumps)
MAX_MEMORY_BYTES = 4 * 1024 * 1024   # memory files: memory-archive.md only grows (compaction adds to it), still read
MAX_FILES = 20_000                   # other text files, whole workspace (memory files are not counted)
BUCKET_MIN, BUCKET_MAX = 50, 1_000    # per topic / project / root: MAX_FILES // buckets, clamped to this range
MAX_SCAN_ENTRIES = 20_000            # directory entries one bucket's walk may visit (big data folders)
FILES_EVERY_S = 600                  # background loop: full walk of the files at most this often
FILE_RULES = "3"                     # bump when the indexing rules change: rows are cleaned, then VACUUM
MAX_MESSAGE_CHARS = 20_000
READ_CHUNK = 4 * 1024 * 1024         # session log bytes read per pass and session
WAL_LIMIT = 4 * 1024 * 1024          # journal_size_limit: bytes the WAL keeps after a checkpoint
CHECKPOINT_BUSY_MS = 200             # a TRUNCATE checkpoint waits at most this long for readers
RANK_MAX = 5_000                     # a query ranks at most this many matching rows (the newest ones)
# Rows replaced as logs and files change leave free pages behind: after a files walk, search.db is VACUUMed when more
# than VACUUM_FREE of it is free (and it is at least VACUUM_MIN_BYTES), at most every VACUUM_EVERY_S.
VACUUM_FREE = 0.25
VACUUM_MIN_BYTES = 4 * 1024 * 1024
VACUUM_EVERY_S = 86400

_lock = threading.RLock()          # writer: refreshes (one connection)
_rlock = threading.Lock()          # reader: queries use their own connection (WAL), never wait on a refresh
SESSIONS_FRESH_S = 0.5      # a search right after another one does not stat every session again (a keystroke burst)
_state = {"sessions_at": 0.0, "full_at": 0.0, "files_at": 0.0}
# session key -> (meta stat, log stat) when it was last fully indexed: an unchanged session is skipped
_seen: dict[str, tuple] = {}


# ---- storage ---------------------------------------------------------------------------------
def db_path() -> Path:
    return config.STATE / "search.db"


def _connect() -> sqlite3.Connection:
    if not db_path().exists():
        os.close(os.open(db_path(), os.O_CREAT | os.O_WRONLY, 0o600))
    con = sqlite3.connect(db_path(), timeout=10, check_same_thread=False)
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("PRAGMA synchronous=NORMAL")
    con.execute(f"PRAGMA journal_size_limit={WAL_LIMIT}")
    con.executescript("""
        CREATE TABLE IF NOT EXISTS meta(k TEXT PRIMARY KEY, v TEXT);
        CREATE TABLE IF NOT EXISTS src(key TEXT PRIMARY KEY, sig TEXT);
        CREATE TABLE IF NOT EXISTS items(
            id INTEGER PRIMARY KEY, src TEXT NOT NULL, kind TEXT NOT NULL, ref TEXT NOT NULL,
            path TEXT NOT NULL DEFAULT '', title TEXT NOT NULL DEFAULT '', body TEXT NOT NULL DEFAULT '',
            at REAL);
        CREATE INDEX IF NOT EXISTS items_src ON items(src);
        CREATE VIRTUAL TABLE IF NOT EXISTS fts USING fts5(
            title, body, content='items', content_rowid='id',
            tokenize="unicode61 remove_diacritics 2", prefix='2 3');
        CREATE TABLE IF NOT EXISTS vec(id INTEGER PRIMARY KEY, v BLOB NOT NULL);
        CREATE TRIGGER IF NOT EXISTS items_vd AFTER DELETE ON items BEGIN DELETE FROM vec WHERE id = old.id; END;
        CREATE TRIGGER IF NOT EXISTS items_vu AFTER UPDATE OF title, body ON items BEGIN
            DELETE FROM vec WHERE id = old.id; END;
        CREATE TRIGGER IF NOT EXISTS items_ai AFTER INSERT ON items BEGIN
            INSERT INTO fts(rowid, title, body) VALUES (new.id, new.title, new.body); END;
        CREATE TRIGGER IF NOT EXISTS items_ad AFTER DELETE ON items BEGIN
            INSERT INTO fts(fts, rowid, title, body) VALUES ('delete', old.id, old.title, old.body); END;
    """ + _AU_TRIGGER)
    row = con.execute("SELECT v FROM meta WHERE k='schema'").fetchone()
    if row is None:
        con.execute("INSERT INTO meta VALUES('schema', ?)", (SCHEMA_VERSION,))
        con.commit()
    return con


# OF title, body: a session moved to another topic changes the path of its rows without re-indexing them
_AU_TRIGGER = """
        CREATE TRIGGER IF NOT EXISTS items_au AFTER UPDATE OF title, body ON items BEGIN
            INSERT INTO fts(fts, rowid, title, body) VALUES ('delete', old.id, old.title, old.body);
            INSERT INTO fts(rowid, title, body) VALUES (new.id, new.title, new.body); END;
"""


def _migrate(con: sqlite3.Connection) -> None:
    """Bring an index built by an older version up to SCHEMA_VERSION (writer connection, under _lock)."""
    row = con.execute("SELECT v FROM meta WHERE k='schema'").fetchone()
    if row and row[0] == SCHEMA_VERSION:
        return
    # 1 -> 2: the session title was copied into every message row (a session whose title matched filled the
    # results on its own, and a rename re-indexed all its messages): keep it on the title row only. One pass
    # over the message rows, once.
    t0 = time.monotonic()
    con.execute("DROP TRIGGER IF EXISTS items_au")
    con.executescript(_AU_TRIGGER)
    con.execute("UPDATE items SET title='' WHERE kind='session' AND body!='' AND title!=''")
    con.execute("INSERT OR REPLACE INTO meta VALUES('schema', ?)", (SCHEMA_VERSION,))
    con.commit()
    log.info("search index moved to schema %s in %.1f s", SCHEMA_VERSION, time.monotonic() - t0)


_con: sqlite3.Connection | None = None
_con_path: Path | None = None


def _db() -> sqlite3.Connection:
    """One connection per process (guarded by _lock); reopened when the state dir changes (tests)."""
    global _con, _con_path
    if _con is None or _con_path != db_path():
        if _con is not None:
            _con.close()
        try:
            _con = _connect()
            _migrate(_con)
        except sqlite3.DatabaseError as e:               # not a database / malformed: the index is only a cache
            log.warning("search index unreadable (%s): rebuilding it", e)
            if _con is not None:
                _con.close()
            for suffix in ("", "-wal", "-shm"):
                with contextlib.suppress(OSError):
                    os.unlink(str(db_path()) + suffix)
            _con = _connect()
            _migrate(_con)
        _con_path = db_path()
        _state.update(sessions_at=0.0, full_at=0.0, files_at=0.0)   # another index: nothing is fresh
        _seen.clear()
    return _con


_ADD = "INSERT INTO items(src, kind, ref, path, title, body, at) VALUES (?,?,?,?,?,?,?)"
_SIGN = "INSERT OR REPLACE INTO src(key, sig) VALUES (?, ?)"


def _drop(con: sqlite3.Connection, key: str) -> None:
    con.execute("DELETE FROM items WHERE src=?", (key,))
    con.execute("DELETE FROM src WHERE key=?", (key,))


# ---- sessions --------------------------------------------------------------------------------
def _log_ident(p: Path) -> str:
    """Inode + first bytes: changes when compact-logs rewrites the file."""
    try:
        with open(p, "rb") as f:
            head = f.read(256)
        return f"{os.stat(p).st_ino}:{zlib.crc32(head):x}"
    except OSError:
        return ""


def _stamp(v) -> float | None:
    """A session's updated/created as SQLite can store it: a finite number of sane size, else None."""
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) or abs(v) >= 2 ** 53:
        return None
    return v


def _clean(v) -> str:
    """Text SQLite can store: a lone surrogate (valid in JSON, not in UTF-8) would stop the whole index pass."""
    return str(v).encode("utf-8", "replace").decode("utf-8")


def _stat_key(p: Path) -> tuple | None:
    try:
        st = p.stat()
    except OSError:
        return None
    return st.st_ino, st.st_mtime_ns, st.st_size


def _index_sessions(con: sqlite3.Connection) -> None:
    from .sessions import normalize, store
    known = {k for (k,) in con.execute("SELECT key FROM src WHERE key LIKE 's:%'")}
    alive = set()
    ids = list(store.list_ids())
    for k in [k for k, v in _seen.items() if k.startswith("s:") and v[:1] == ("skip",) and k[2:] not in ids]:
        del _seen[k]                                         # a session that was deleted meanwhile
    for sid in ids:
        key = f"s:{sid}"
        alive.add(key)
        p = store.log_path(sid)
        stamp = (_stat_key(store.meta_path(sid)), _stat_key(p))
        if key in known and _seen.get(key) == stamp and None not in stamp:
            continue                                         # neither the meta nor the log changed
        if _seen.get(key) == ("skip", stamp):                # no log / unreadable meta, and still the same files
            alive.discard(key)
            continue
        _seen.pop(key, None)
        m = store.read(sid)
        size = stamp[1][2] if stamp[1] else -1
        if m is None or size < 0:                            # unreadable / no log: drop its rows
            alive.discard(key)
            _seen[key] = ("skip", stamp)                     # and do not read its meta again until a file changes
            continue
        title, path = _clean(m.get("title") or "Untitled"), _clean(m.get("path") or "")
        row = con.execute("SELECT sig FROM src WHERE key=?", (key,)).fetchone()
        sig = json.loads(row[0]) if row else None
        read_all = True
        ident = _log_ident(p)
        if sig and (sig.get("ident") != ident or sig.get("offset", 0) > size):
            _drop(con, key)                                  # log rewritten: start over
            sig = None
        if sig is None:
            sig = {"offset": 0, "ident": ident, "title": title, "path": path}
            # a title row, so a session is found by its name even before any message is indexed
            con.execute(_ADD,
                        (key, "session", sid, path, title, "", _stamp(m.get("updated")) or _stamp(m.get("created"))))
        elif sig.get("title") != title or sig.get("path") != path:   # renamed, or moved to another topic
            if sig.get("title") != title:                    # the title row only (messages have no title)
                con.execute("UPDATE items SET title=? WHERE src=? AND body=''", (title, key))
            if sig.get("path") != path:                      # not indexed: no FTS work (items_au)
                con.execute("UPDATE items SET path=? WHERE src=?", (path, key))
            sig["title"], sig["path"] = title, path
        if sig["offset"] < size:
            with open(p, "rb") as f:
                f.seek(sig["offset"])
                chunk = f.read(READ_CHUNK)
            read_all = len(chunk) < READ_CHUNK               # what is left is at most an unterminated last line
            end = chunk.rfind(b"\n") + 1                     # complete lines only
            if not end and len(chunk) == READ_CHUNK:
                # One line longer than READ_CHUNK (an old unclipped tool result, a huge paste): skip it,
                # or the session would stop being indexed and re-read on every query.
                sig["offset"] += _skip_line(p, sig["offset"] + len(chunk)) - sig["offset"]
            if end:
                lines = chunk[:end].decode("utf-8", "replace").split("\n")
                for ev in normalize.normalize_lines(lines):
                    txt = ev.get("text")
                    if ev.get("type") in ("user", "assistant", "voice_text") and isinstance(txt, str) and txt.strip():
                        con.execute(_ADD, (key, "session", sid, path, "", txt[:MAX_MESSAGE_CHARS], ev.get("at")))
                sig["offset"] += end
        new = json.dumps(sig)
        if not row or new != row[0]:                         # unchanged (a log ending in a cut line): no write
            con.execute(_SIGN, (key, new))
        # all read - or only a cut last line left (a runner killed mid-write): skipped until something changes
        if sig["offset"] >= size or read_all:
            _seen[key] = stamp
    for key in known - alive:
        _drop(con, key)
        _seen.pop(key, None)


def _index_groups(con: sqlite3.Connection) -> None:
    """The conversations of the agent groups (<state>/agents/rooms/<p>__<g>.jsonl, at most 2 MB each), while Agents is
    on: a title row (the group's name), then one row per message ("@writer: ..."), only the new lines read (as the
    session logs). A room rewritten (trimmed, a member moved) or a changed group.json is indexed again from the start."""
    from . import agent_rooms, agents
    known = {k for (k,) in con.execute("SELECT key FROM src WHERE key LIKE 'g:%'")}
    alive = set()
    try:
        rooms = sorted(config.state_dir("agents", "rooms").glob("*.jsonl")) if agents.feature_on() else []
    except OSError:
        rooms = []
    for f in rooms:
        parts = f.stem.split("__")
        path = agent_rooms.group_path(*parts) if len(parts) == 2 else ""
        if not path or not agent_rooms.exists(path):
            continue
        key = f"g:{path}"
        alive.add(key)
        stamp = (_stat_key(f), _stat_key(agent_rooms.folder(path) / agent_rooms.GROUP_FILE))
        if None in stamp:
            alive.discard(key)
            continue
        if key in known and _seen.get(key) == stamp:
            continue
        _seen.pop(key, None)
        try:
            g = agent_rooms.load(path)
            hs = agent_rooms.handles(g)
        except Exception:  # noqa: BLE001 - a broken group is skipped, the next refresh tries again
            alive.discard(key)
            continue
        row = con.execute("SELECT sig FROM src WHERE key=?", (key,)).fetchone()
        sig = json.loads(row[0]) if row else None
        ino, size = stamp[0][0], stamp[0][2]
        if sig and (sig.get("ino") != ino or sig.get("offset", 0) > size or sig.get("group") != list(stamp[1])):
            _drop(con, key)
            sig = None
        if sig is None:
            sig = {"ino": ino, "offset": 0, "group": list(stamp[1])}
            con.execute(_ADD,
                        (key, "group", path, path, _clean(g.get("name") or parts[1]), "", stamp[0][1] / 1e9))
        if sig["offset"] < size:
            with open(f, "rb") as fh:
                fh.seek(sig["offset"])
                chunk = fh.read(READ_CHUNK)
            end = chunk.rfind(b"\n") + 1                     # complete lines only
            for line in chunk[:end].decode("utf-8", "replace").split("\n"):
                try:
                    m = json.loads(line)
                except (ValueError, RecursionError):         # RecursionError: a line of 100000 "["
                    continue
                raw = m.get("text") if isinstance(m, dict) and m.get("kind") == "message" else None
                text = raw.strip() if isinstance(raw, str) else ""
                if not text:
                    continue
                author = str(m.get("author") or "")
                who = "Owner" if author == "me" else "@" + hs.get(author, agent_rooms.slug(author))
                con.execute(_ADD,
                            (key, "group", path, path, "", _clean(f"{who}: {text}")[:MAX_MESSAGE_CHARS],
                             m.get("at") if isinstance(m.get("at"), (int, float)) else None))
            sig["offset"] += end
        con.execute(_SIGN, (key, json.dumps(sig)))
        if sig["offset"] >= size:
            _seen[key] = stamp
    for key in known - alive:
        _drop(con, key)
        _seen.pop(key, None)


def _skip_line(p: Path, pos: int) -> int:
    """Offset just past the next newline at or after `pos` (end of file if none)."""
    with open(p, "rb") as f:
        f.seek(pos)
        while True:
            block = f.read(1024 * 1024)
            if not block:
                return f.tell()
            i = block.find(b"\n")
            if i >= 0:
                return pos + i + 1
            pos += len(block)


# ---- files -----------------------------------------------------------------------------------
def _text_file(name: str) -> bool:
    low = name.lower()
    if low in SKIP_FILES:
        return False
    return Path(low).suffix in TEXT_EXT or low.endswith(".env.example") or low in MEMORY_NAMES


def _index_one(con: sqlite3.Connection, base: str, fp: str, st: os.stat_result, known: dict) -> None:
    key = f"f:{fp}"
    sig = f"{st.st_mtime_ns}:{st.st_size}"
    if known.get(key) == sig:
        return
    try:
        raw = Path(fp).read_bytes()
    except OSError:
        return
    _drop(con, key)
    if b"\0" in raw[:4096]:                                  # binary with a text extension: no rows
        con.execute(_SIGN, (key, sig))
        return
    name = os.path.basename(fp)
    kind = "memory" if name.lower() in MEMORY_NAMES else "file"
    rel = os.path.relpath(fp, base)
    m = _AGENT_MEM_RE.match(rel) if kind == "memory" else None
    if m:                                                    # an agent's role / memory: its name in the title
        name = f"{name} · agent {m.group(3)} ({m.group(1)}/{m.group(2)})"
    # The relative path heads the body: "acme blog" finds projects/acme/topics/blog/notes.md.
    con.execute(_ADD,
                (key, kind, fp, fp, name, f"{rel}\n{raw.decode('utf-8', 'replace')}", st.st_mtime))
    con.execute(_SIGN, (key, sig))


def _file_stat(fp: str, base: str) -> os.stat_result | None:
    """stat of a file worth reading, else None: only regular files (reading a FIFO named notes.md would block
    the whole index), and a link only when it points inside the workspace (else any file the service can
    read - a key, a config - would land in the index and the search results). A name that is not valid UTF-8
    (here or in a parent folder) is skipped: SQLite cannot store it and the whole pass would fail on it."""
    try:
        fp.encode("utf-8")
        st = os.stat(fp)
        if not stat.S_ISREG(st.st_mode):
            return None
        if os.path.islink(fp):
            root = os.path.realpath(base)
            real = os.path.realpath(fp)
            if not _within(real, root):
                return None
            # a link named notes.md must not bring in a file the walk would not index under its own name (.env)
            target = os.path.basename(real)
            if target.startswith(".") or not _text_file(target):
                return None
            # the folders the walk skips stay skipped through a link
            if any(d in SKIP_DIRS or d.startswith(".") for d in Path(os.path.relpath(real, root)).parts[:-1]):
                return None
    except (OSError, ValueError):                            # UnicodeEncodeError is a ValueError
        return None
    return st


def _within(real: str, root: str) -> bool:
    try:
        return os.path.commonpath([real, root]) == root
    except ValueError:
        return False


def _subdirs(d: str, base: str) -> list[str]:
    """Sub-folders of `d`; a linked folder only when it points inside the workspace (as _file_stat does for files)."""
    try:
        out, root = [], os.path.realpath(base)
        if not _within(os.path.realpath(d), root):                       # projects/, topics/, agents/ linked outside
            return []
        for e in os.scandir(d):
            if not e.is_dir(follow_symlinks=True) or e.name in SKIP_DIRS or e.name.startswith("."):
                continue
            if e.is_symlink():
                real = os.path.realpath(e.path)
                if not _within(real, root):
                    continue
                # the folders the walk skips stay skipped through a link (as in _file_stat), the target itself included
                if any(n in SKIP_DIRS or n.startswith(".") for n in Path(os.path.relpath(real, root)).parts):
                    continue
            out.append(e.path)
        return sorted(out)
    except OSError:
        return []


_AGENT_MEM_RE = re.compile(r"^projects/([^/]+)/topics/([^/]+)/agents/([^/]+)/[^/]+$")


def _layout(base: str) -> tuple[list[str], list[tuple[str, set[str]]]]:
    """(folders holding the memory files, buckets = (folder, sub-folders it must not walk)).
    Memory folders: the root, every project, every topic, every agent. Buckets: every agent, every topic without
    its agents/ folder, every project without its topics/ folder, the root without projects/."""
    mem, buckets = [base], []
    projects = os.path.join(base, "projects")
    for pdir in _subdirs(projects, base):
        mem.append(pdir)
        tdir = os.path.join(pdir, "topics")
        topics = _subdirs(tdir, base)
        mem += topics
        for t in topics:
            adir = os.path.join(t, "agents")
            agents = _subdirs(adir, base)
            mem += agents
            buckets += [(a, set()) for a in agents]
            buckets.append((t, {adir} if agents else set()))
        buckets.append((pdir, {tdir}))
    buckets.append((base, {projects}))
    return mem, buckets


def _index_memory(con: sqlite3.Connection, base: str, mem_dirs: list[str], known: dict) -> set[str]:
    alive = set()
    for d in mem_dirs:
        try:
            entries = [e for e in os.scandir(d) if e.is_file() and e.name.lower() in MEMORY_NAMES]
        except OSError:
            continue
        for e in entries:
            _take(con, base, e.path, known, alive)
    return alive


def _take(con: sqlite3.Connection, base: str, fp: str, known: dict, alive: set[str]) -> bool:
    """Index `fp` when it is a file worth reading (see _file_stat) of at most MAX_FILE_BYTES (MAX_MEMORY_BYTES for a
    memory file). -> it was."""
    st = _file_stat(fp, base)
    if st is None or st.st_size > (MAX_MEMORY_BYTES if os.path.basename(fp).lower() in MEMORY_NAMES else MAX_FILE_BYTES):
        return False
    alive.add(f"f:{fp}")
    _index_one(con, base, fp, st, known)
    return True


def _walk_bucket(con: sqlite3.Connection, base: str, root: str, skip: set[str], budget: int, known: dict,
                 alive: set[str]) -> tuple[int, bool]:
    """Index up to `budget` text files under `root`; memory files met on the way (deeper than the known places)
    are indexed outside the budget. -> (files counted, the walk was cut by a cap)."""
    count = scanned = 0
    for cur, dirs, files in os.walk(root):
        dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS and not d.startswith(".")
                         and os.path.join(cur, d) not in skip)
        scanned += len(files) + len(dirs)
        for name in sorted(files):
            if count >= budget:
                return count, True
            fp = os.path.join(cur, name)
            if name.lower() in MEMORY_NAMES:
                if f"f:{fp}" not in alive:
                    _take(con, base, fp, known, alive)
            elif _text_file(name) and _take(con, base, fp, known, alive):
                count += 1
        if scanned >= MAX_SCAN_ENTRIES:
            return count, True
    return count, False


def _index_files(con: sqlite3.Connection, deep: bool = True) -> dict:
    """Memory files always; with `deep`, the other files too (and the rows outside the rules are dropped)."""
    base = str(config.workspace())
    known = {k: s for k, s in con.execute("SELECT key, sig FROM src WHERE key LIKE 'f:%'")}
    mem_dirs, buckets = _layout(base)
    alive = _index_memory(con, base, mem_dirs, known)
    if not deep:
        for key in known:                                   # a memory file deleted since the last pass
            if os.path.basename(key).lower() in MEMORY_NAMES and key not in alive and not os.path.exists(key[2:]):
                _drop(con, key)
        return {"memory": len(alive), "deep": False}
    per = max(BUCKET_MIN, min(BUCKET_MAX, MAX_FILES // max(1, len(buckets))))
    total, cut = 0, 0
    for root, skip in buckets:
        left = MAX_FILES - total
        if left <= 0:
            cut += 1
            continue
        n, was_cut = _walk_bucket(con, base, root, skip, min(per, left), known, alive)
        total += n
        cut += was_cut
    gone = set(known) - alive
    for key in gone:
        _drop(con, key)
    return {"memory": len(mem_dirs), "files": total, "buckets": len(buckets), "per_bucket": per,
            "cut": cut, "dropped": len(gone), "deep": True}


# ---- tasks -----------------------------------------------------------------------------------
def _index_tasks(con: sqlite3.Connection) -> None:
    from .api import tasks as tasks_api
    p = tasks_api.tasks_path()
    try:
        st = os.stat(p)
        sig = f"{st.st_mtime_ns}:{st.st_size}"
    except OSError:
        sig = "none"
    row = con.execute("SELECT sig FROM src WHERE key='t:tasks'").fetchone()
    if row and row[0] == sig:
        return
    con.execute("DELETE FROM items WHERE src='t:tasks'")
    try:
        data = tasks_api.load(copy_=False) if sig != "none" else {"tasks": []}   # read only: the shared cache
    except Exception:                                        # corrupt file: keep nothing, retry later
        data = {"tasks": []}
    for t in data.get("tasks", []):
        if not isinstance(t, dict) or not t.get("id"):
            continue
        body = "\n".join(filter(None, [t.get("notes") or "", " ".join(t.get("labels") or [])]))
        con.execute(_ADD, ("t:tasks", "task", t["id"], t.get("topic_path") or "", t.get("title") or "", body,
                           t.get("updated")))
    con.execute(_SIGN, ("t:tasks", sig))


# ---- refresh ---------------------------------------------------------------------------------
def refresh(full: bool = True, deep: bool | None = True) -> None:
    """Bring the index up to date (sessions always; memory files and tasks when `full`; the other files
    when `deep` - None = only if the last walk is older than FILES_EVERY_S, what the background loop asks)."""
    with _lock:
        con = _db()
        vacuum = walk = False
        try:
            before = con.total_changes
            _index_sessions(con)
            _index_groups(con)
            _state["sessions_at"] = time.time()
            if full:
                walk = deep if deep is not None else time.time() - _state["files_at"] >= FILES_EVERY_S
                info = _index_files(con, walk)
                _index_tasks(con)
                _state["full_at"] = time.time()
                if walk:
                    _state["files_at"] = time.time()
                    _state["files"] = info
                    row = con.execute("SELECT v FROM meta WHERE k='file_rules'").fetchone()
                    if not row or row[0] != FILE_RULES:
                        con.execute("INSERT OR REPLACE INTO meta VALUES('file_rules', ?)", (FILE_RULES,))
                        vacuum = info.get("dropped", 0) > 0
            con.commit()
        except Exception:
            con.rollback()
            _seen.clear()                                    # what was marked as indexed was rolled back
            log.exception("search index refresh failed")
            return
        if vacuum:                                          # rules changed and rows went away: give the space back
            try:
                # FTS5 keeps deleted rows as tombstones in its segments: rebuild it from items, then VACUUM
                con.execute("INSERT INTO fts(fts) VALUES('rebuild')")
                con.commit()
                checkpoint(con)
                con.execute("VACUUM")
                log.info("search index cleaned up and compacted (%s)", _state.get("files"))
            except sqlite3.Error as e:
                log.warning("search index VACUUM skipped: %s", e)
        elif walk:
            reclaim(con)
        if con.total_changes != before:
            checkpoint(con)


def reclaim(con: sqlite3.Connection | None = None, force: bool = False) -> bool:
    """VACUUM search.db when too much of it is free pages (see VACUUM_FREE). -> True when it ran."""
    with _lock:
        con = con or _db()
        if not force and time.time() - _state.get("vacuum_at", 0.0) < VACUUM_EVERY_S:
            return False
        try:
            pages = con.execute("PRAGMA page_count").fetchone()[0]
            free = con.execute("PRAGMA freelist_count").fetchone()[0]
            size = con.execute("PRAGMA page_size").fetchone()[0]
        except sqlite3.Error:
            return False
        if not pages or pages * size < VACUUM_MIN_BYTES or free / pages <= VACUUM_FREE:
            return False
        _state["vacuum_at"] = time.time()
        try:
            checkpoint(con)
            con.execute("VACUUM")
            checkpoint(con)
        except sqlite3.Error as e:
            log.warning("search index VACUUM skipped: %s", e)
            return False
        log.info("search index compacted: %d of %d pages were free", free, pages)
        return True


def checkpoint(con: sqlite3.Connection | None = None) -> tuple[int, int, int] | None:
    """Copy the WAL into search.db and truncate it -> (busy, wal frames, frames copied), None on error.
    busy=1: a reader held an older snapshot (nothing truncated, the next pass tries again)."""
    with _lock:
        con = con or _db()
        try:
            con.execute(f"PRAGMA busy_timeout={CHECKPOINT_BUSY_MS}")
            return tuple(con.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone())
        except sqlite3.Error as e:
            log.info("search index checkpoint skipped: %s", e)
            return None
        finally:
            con.execute("PRAGMA busy_timeout=10000")


def optimize() -> None:
    with _lock:
        con = _db()
        con.execute("INSERT INTO fts(fts) VALUES('optimize')")
        con.commit()
        checkpoint(con)


# ---- query -----------------------------------------------------------------------------------
_WORD = re.compile(r"\w+", re.UNICODE)


def fts_query(q: str) -> str | None:
    """User text -> FTS5 query: every word is required, as a prefix when it has 3+ characters (a 2-letter
    prefix matches most of the index: "de", "th"...)."""
    words = _WORD.findall(q or "")[:12]
    if not words:
        return None
    return " ".join(f'"{w}"*' if len(w) >= 3 else f'"{w}"' for w in words)


# words too common to tell anything in a loose query (the strict query keeps them: all words must match anyway)
_COMMON = frozenset("""the and for are but not you your our with that this what which when where who how was were has have had
does did can could will would should from into about than then them they their there here been being its out all any
les des une que qui quoi dans pour par sur avec sans est sont pas plus tout tous cette ces nos notre vos votre mon ton
son ses mes elle ils elles nous vous leur quel quelle quels quelles comment quand ont été fait faire dit moi toi aux
déjà maintenant aussi donc mais car""".split())


def fts_query_any(q: str) -> str | None:
    """The loose query of recall (`maxxing search`): ANY word of 3+ characters, as a prefix. BM25 then puts first the
    rows that hold the most and the rarest of them, so one word too many no longer hides the answer."""
    words = list(dict.fromkeys(w for w in _WORD.findall(q or "") if len(w) >= 3 and w.lower() not in _COMMON))[:16]
    if not words:
        return None
    return " OR ".join(f'"{w}"*' for w in words)


_rcon: sqlite3.Connection | None = None
_rcon_path: Path | None = None


def _reader() -> sqlite3.Connection:
    global _rcon, _rcon_path
    if _rcon is None or _rcon_path != db_path():
        if _rcon is not None:
            _rcon.close()
        _rcon, _rcon_path = _connect(), db_path()
    return _rcon


SNIPPET_SQL_MAX = 64 * 1024        # characters of a text above which its excerpt is cut in Python (_excerpt)


def _excerpt(body: str, q: str, n_words: int) -> str:
    """snippet() of FTS5 for a long text: about n_words words around the first word starting with a word of `q`,
    the hit between \x02 and \x03; the start of the text when no word is found as written (accents...)."""
    hit = None
    terms = list(dict.fromkeys(re.findall(r"\w+", q.lower())))
    # words of 1-2 letters ("le", "a") only when the query has nothing else: they would win over the word looked for
    terms = [t for t in terms if len(t) >= 3] or terms
    for term in terms:
        m = re.search(r"(?<!\w)" + re.escape(term) + r"\w*", body, re.IGNORECASE)
        if m and (hit is None or m.start() < hit.start()):
            hit = m
    if hit is None:
        words = body[:2000].split()
        return " ".join(words[:n_words]) + ("…" if len(words) > n_words else "")
    before = body[max(0, hit.start() - 600):hit.start()].split()
    keep = (n_words - 1) // 2
    if before and hit.start() > 0 and not body[hit.start() - 1].isspace():
        before = before[:-1]                           # a word glued to the hit (a quote...) is cut with it
    rest = body[hit.end():hit.end() + 1200].split()
    after = rest[:n_words - 1 - min(keep, len(before))]
    head = before[-keep:] if keep else []
    out = " ".join([*head, "\x02" + hit.group(0) + "\x03", *after])
    return ("…" if len(before) > len(head) or hit.start() > 600 else "") + out + \
        ("…" if len(rest) > len(after) or body[hit.end() + 1200:].strip() else "")


def search(q: str, kinds: list[str] | None = None, limit: int = 30,
           cancelled: Callable[[], bool] | None = None, *, loose: bool = False, not_session: str = "",
           snippet: int = 16) -> dict:
    """`cancelled`: True once nobody waits for the answer (the palette sent the next query): stops waiting for
    the reader and interrupts the query. `loose`: any word instead of all (fts_query_any); `not_session`: a session
    left out (the one that asks); `snippet`: words shown around the hit (64 at most)."""
    t0 = time.perf_counter()
    gone = cancelled or (lambda: False)
    match = fts_query_any(q) if loose else fts_query(q)
    wanted = [k for k in (kinds or KINDS) if k in KINDS]
    if not match or not wanted or len(q.strip()) < 2:
        return {"results": [], "took_ms": 0}
    # Sessions are brought up to date first (one stat per log, only new bytes are read), so a message that
    # just arrived is found - unless a refresh is already running: then the query does not wait for it
    # (the request threads are shared with the whole API). Files and tasks follow the background loop.
    if _lock.acquire(blocking=False):
        try:
            _db()                                            # (re)opens the index of the current state dir
            if _state["full_at"] == 0 or time.time() - _state["sessions_at"] >= SESSIONS_FRESH_S:
                refresh(full=_state["full_at"] == 0)         # nothing built yet (just started): build it
        finally:
            _lock.release()
    marks = ",".join("?" * len(wanted))
    from . import jarvis
    # Jarvis's rows are left out in SQL: filtered after the LIMIT they would take the places of the visible ones
    skip = ("AND items.path != ? AND items.path NOT LIKE ? ESCAPE '\\'", (jarvis.PREFIX, jarvis.PREFIX + "/%")) \
        if jarvis.hides(jarvis.PREFIX) else ("", ())
    if not_session:
        skip = (skip[0] + " AND NOT (items.kind = 'session' AND items.ref = ?)", (*skip[1], not_session))
    while not _rlock.acquire(timeout=0.05):                  # one reader: queries take turns
        if gone():
            return {"results": [], "took_ms": 0, "cancelled": True}
    try:
        if gone():
            return {"results": [], "took_ms": 0, "cancelled": True}
        con = _reader()
        con.set_progress_handler(lambda: 1 if gone() else 0, 20_000)
        try:
            # only the RANK_MAX newest matching rows are ranked: the rowid of the oldest of them bounds the query
            # (a rowid range is cheap for FTS5; `rowid IN (...)` would run the match once per row)
            floor = con.execute(
                f"""SELECT MIN(id) FROM (SELECT fts.rowid AS id FROM fts JOIN items ON items.id = fts.rowid
                    WHERE fts MATCH ? AND items.kind IN ({marks}) {skip[0]} ORDER BY fts.rowid DESC LIMIT ?)""",
                (match, *wanted, *skip[1], RANK_MAX)).fetchone()[0] or 0
            # best row per session / file / task (bare columns of MIN)
            # (MATERIALIZED: bm25 cannot run inside the aggregate itself)
            best = con.execute(
                f"""WITH hits AS MATERIALIZED (
                        SELECT items.kind AS kind, items.ref AS ref, items.path AS path, items.title AS title,
                               items.at AS at, fts.rowid AS id, bm25(fts, 4.0, 1.0) AS score
                        FROM fts JOIN items ON items.id = fts.rowid
                        WHERE fts MATCH ? AND fts.rowid >= ? AND items.kind IN ({marks}) {skip[0]})
                    SELECT kind, ref, path, title, at, id, MIN(score) AS best FROM hits
                    GROUP BY kind, ref ORDER BY best LIMIT ?""",
                (match, floor, *wanted, *skip[1], limit)).fetchall()
            # snippets of the shown rows only: snippet() tokenizes the whole text again, so running it on every
            # matching row (thousands for a common prefix) cost ten times the ranking itself
            n_words = max(4, min(64, int(snippet)))
            ids = [r[5] for r in best]
            # snippet() costs the square of the text's size (26 s on a 4 MB memory-archive.md, holding the reader):
            # a long text gets its excerpt cut in Python around the first hit
            big = {i: b for i, b in con.execute(
                f"SELECT id, body FROM items WHERE id IN ({','.join('?' * len(ids))}) AND length(body) > ?",
                (*ids, SNIPPET_SQL_MAX)).fetchall()} if ids else {}
            small = [i for i in ids if i not in big]
            snips = dict(con.execute(
                f"""SELECT rowid, snippet(fts, 1, char(2), char(3), '…', {n_words}) FROM fts
                    WHERE fts MATCH ? AND rowid IN ({','.join('?' * len(small))})""",
                (match, *small)).fetchall()) if small else {}
            snips.update({i: _excerpt(b, q, n_words) for i, b in big.items()})
            rows = [(kind, ref, path, title, at, snips.get(rid) or "", score)
                    for kind, ref, path, title, at, rid, score in best]
            untitled = [f"{r[0][0]}:{r[1]}" for r in rows if r[0] in ("session", "group") and not r[3]]
            titles = dict(con.execute(
                f"SELECT ref, title FROM items WHERE body='' AND src IN ({','.join('?' * len(untitled))})",
                untitled).fetchall()) if untitled else {}
        except sqlite3.OperationalError:
            if gone():                                       # interrupted by the progress handler
                return {"results": [], "took_ms": 0, "cancelled": True}
            raise
        finally:
            con.set_progress_handler(None, 0)
    finally:
        _rlock.release()
    out = []
    for kind, ref, path, title, at, snip, score in rows:
        if jarvis.hides(path):
            continue
        title = title or titles.get(ref) or "Untitled"       # a message row: the title of its session
        if not snip.strip() and kind in ("session", "group"):
            snip = title
        out.append({"kind": kind, "id": ref, "path": path, "title": title, "snippet": snip, "at": at,
                    "score": round(-score, 3)})
    return {"results": out, "took_ms": round((time.perf_counter() - t0) * 1000, 1)}


# ---- hybrid mode: text + vectors ----------------------------------------------------------------
EMBED_BATCH = 16                     # texts per call to the embeddings model
EMBED_PASS = 128                     # rows embedded per background pass (newest first): the backlog drains by itself
EMBED_MIN_CHARS = 20                 # shorter rows (title rows, "ok") carry nothing to embed
EMBED_CHARS = 2000                   # characters of a row sent to the model
EMBED_RETRY_S = 300                  # after a failed call, the loop leaves the model alone this long
RRF_K = 60                           # reciprocal rank fusion: 1 / (RRF_K + rank)
_embed_down_at = 0.0


def embed_model() -> str:
    """The embeddings model of Local models used by the hybrid mode ("" = off, the default)."""
    from . import local_models
    cfg = config.load_config()
    model = cfg.get("search_embed_model")
    return model.strip() if isinstance(model, str) and local_models.enabled() else ""


def _embed(texts: list[str], model: str) -> list[list[float]] | None:
    """Vectors from the Local models gateway of this server (the only address called), None when it cannot answer."""
    import httpx
    from . import local_models
    try:
        with httpx.Client(timeout=60, trust_env=False) as c:      # no HTTP(S)_PROXY: the key stays on this machine
            r = c.post(f"{local_models.urls()['local_url']}/embeddings", json={"model": model, "input": texts},
                       headers={"Authorization": f"Bearer {local_models.default_key_value()}"})
        r.raise_for_status()
        data = sorted(r.json()["data"], key=lambda d: d["index"])
        vecs = [[float(x) for x in d["embedding"]] for d in data]
        return vecs if len(vecs) == len(texts) and all(vecs) else None
    except (httpx.HTTPError, ValueError, KeyError, TypeError) as e:
        log.debug("embeddings unavailable: %s", e)
        return None


def _pack(v: list[float]) -> bytes:
    norm = math.sqrt(sum(x * x for x in v)) or 1.0
    return array.array("f", (x / norm for x in v)).tobytes()


def embed_pending(limit: int = EMBED_PASS) -> int:
    """Store the vectors of the newest rows that have none (background loop). -> rows embedded; 0 when the hybrid
    mode is off, nothing is left, or the model did not answer (tried again after EMBED_RETRY_S)."""
    global _embed_down_at
    model = embed_model()
    if not model or time.time() - _embed_down_at < EMBED_RETRY_S:
        return 0
    with _lock:
        con = _db()
        row = con.execute("SELECT v FROM meta WHERE k='embed_model'").fetchone()
        if not row or row[0] != model:                       # another model: its vectors do not compare
            con.execute("DELETE FROM vec")
            con.execute("INSERT OR REPLACE INTO meta VALUES('embed_model', ?)", (model,))
            con.commit()
        rows = con.execute(
            "SELECT i.id, i.title, i.body FROM items i LEFT JOIN vec ON vec.id = i.id "
            "WHERE vec.id IS NULL AND length(i.body) >= ? ORDER BY i.id DESC LIMIT ?", (EMBED_MIN_CHARS, limit)).fetchall()
    done = 0
    for i in range(0, len(rows), EMBED_BATCH):
        batch = rows[i:i + EMBED_BATCH]
        vecs = _embed([f"{t}\n{b}"[:EMBED_CHARS] for _, t, b in batch], model)      # the model is called unlocked
        if vecs is None:
            _embed_down_at = time.time()
            break
        with _lock:
            con = _db()
            for (rid, _, body), v in zip(batch, vecs):       # a row rewritten meanwhile is left for the next pass
                con.execute("INSERT OR REPLACE INTO vec SELECT id, ? FROM items WHERE id = ? AND body = ?",
                            (_pack(v), rid, body))
            con.commit()
        done += len(batch)
    return done


def _semantic(q: str, wanted: list[str], limit: int, not_session: str, snippet: int, model: str) -> list[dict]:
    """The rows closest in meaning to `q` (cosine), best row per session / file / task; [] when nothing can be said."""
    from . import jarvis
    qv = _embed([q], model)
    if qv is None:
        return []
    qa = array.array("f", _pack(qv[0]))
    with _rlock:
        con = _reader()
        built = con.execute("SELECT v FROM meta WHERE k='embed_model'").fetchone()
        if not built or built[0] != model:          # vectors of another model (changed, not yet re-embedded)
            return []
        marks = ",".join("?" * len(wanted))
        rows = con.execute(
            f"SELECT i.kind, i.ref, i.path, i.title, i.at, i.body, vec.v FROM vec JOIN items i ON i.id = vec.id "
            f"WHERE i.kind IN ({marks}) ORDER BY vec.id DESC LIMIT ?", (*wanted, RANK_MAX)).fetchall()
    best: dict[tuple, tuple] = {}
    for kind, ref, path, title, at, body, blob in rows:
        v = array.array("f")
        v.frombytes(blob)
        if len(v) != len(qa) or (kind == "session" and ref == not_session) or jarvis.hides(path):
            continue
        sim = sum(map(operator.mul, qa, v))
        if sim > 0 and ((kind, ref) not in best or sim > best[(kind, ref)][0]):
            best[(kind, ref)] = (sim, kind, ref, path, title, at, body)
    out = []
    for sim, kind, ref, path, title, at, body in sorted(best.values(), key=lambda x: -x[0])[:limit]:
        out.append({"kind": kind, "id": ref, "path": path, "title": title or "Untitled", "at": at,
                    "snippet": _excerpt(body, q, max(4, min(64, int(snippet)))), "score": round(sim, 3)})
    return out


def hybrid(q: str, kinds: list[str] | None = None, limit: int = 30,
           cancelled: Callable[[], bool] | None = None, *, loose: bool = False, not_session: str = "",
           snippet: int = 16) -> dict:
    """`search()` fused with the meaning-based ranking by reciprocal rank fusion. Same answer plus `mode`: "hybrid",
    or "text" when the hybrid mode is off or the model did not answer (then it is exactly `search()`)."""
    text = search(q, kinds, limit * 2, cancelled, loose=loose, not_session=not_session, snippet=snippet)
    model = embed_model()
    wanted = [k for k in (kinds or KINDS) if k in KINDS]
    sem = _semantic(q, wanted, limit * 2, not_session, snippet, model) \
        if model and wanted and len(q.strip()) >= 2 and not text.get("cancelled") else []
    if not sem:
        return {**text, "results": text["results"][:limit], "mode": "text"}
    fused: dict[tuple, dict] = {}
    for ranking in (text["results"], sem):
        for rank, r in enumerate(ranking):
            hit = fused.setdefault((r["kind"], r["id"]), {**r, "score": 0.0})
            if "\x02" in r["snippet"] and "\x02" not in hit["snippet"]:
                hit["snippet"] = r["snippet"]                # keep the excerpt that marks the matching words
            hit["score"] += 1 / (RRF_K + rank + 1)
    results = sorted(fused.values(), key=lambda r: -r["score"])[:limit]
    for r in results:
        r["score"] = round(r["score"], 4)
    return {"results": results, "took_ms": text["took_ms"], "mode": "hybrid"}


def stats() -> dict:
    with _lock:
        con = _db()
        counts = dict(con.execute("SELECT kind, COUNT(DISTINCT ref) FROM items GROUP BY kind").fetchall())
    try:
        size = db_path().stat().st_size
    except OSError:
        size = 0
    return {"counts": counts, "bytes": size, "refreshed_at": _state["full_at"] or None,
            "files_walked_at": _state["files_at"] or None, "files": _state.get("files")}
