"""A task of the board and the session that does it: its branch, its pull request, its checks.

A task started from the Tasks page keeps the id of its session (`session`). While that session has a separate copy
(worktrees.py), `work` says where the code is: {branch, github, pr, checks, merged}. Read on GitHub by the round of
the pull request watch (api/code.py, every prwatch.INTERVAL) and right after Harness opens the pull request or
merges the copy; a task closed by hand without a pull request is no longer read. Once the pull request is merged
(or the copy merged here), the task is done and the copy is removed - only when worktrees.remove loses nothing,
else it stays for the user. One round at a time: a round asked while one runs is done right after it.

tasks.json is written only when something changed; a task whose session was deleted keeps what it had.

Chains: a task may wait for others (`after`, ids of the board). Starting a session for a task (the owner's click)
starts its chain: every task that waits for it, directly or not, and has no session yet gets `chain` - the owner's
one click for the whole chain. `advance` (each round) starts the session of a chained task once every task it waits
for is done, in the task's topic, on a separate copy of the repository its first done task worked in (its base then
holds what was merged). A task that waits more than STALL_S says so once in the notifications: never a silent
wait without end. A task waited for that was deleted no longer holds anything.

Split: "Split" asks a session in plan mode, in the task's topic, for 2 to SPLIT_MAX smaller tasks, each able to wait
for the ones before it; its answer ends with a ```tasks block. `split_settle` (each round) reads it into the task's
`split` {session, state: running | ready | failed, items, why}; nothing is created before the owner accepts
(`split_accept`): the new tasks then sit on the board, in the same topic and project, with their `after`.
"""
from __future__ import annotations

import json
import logging
import re
import threading
import time
from pathlib import Path

from . import codediff, gitview, worktrees
from .codediff import GitError

log = logging.getLogger("maxxing.taskflow")

STALL_S = 24 * 3600         # a chained task waiting this long is said once in the notifications
SPLIT_MAX = 8
_SPLIT_BLOCK = re.compile(r"```tasks\s*\n(.*?)\n```", re.S)


def _edit(change, strict: bool = False) -> bool:
    """Apply `change(tasks) -> bool` to the board and save it when it returns True (retried on an outside edit).
    A damaged tasks.json: False, or board.CorruptFile raised when `strict` (a request must not read it as no task)."""
    from .api import tasks as board
    for _ in range(3):
        try:
            with board._lock:
                data = board.load()
                if not change(data["tasks"]):
                    return False
                board.save(data)
            return True
        except board._Changed:
            continue
        except board.CorruptFile:
            if strict:
                raise
            return False
    return False


def link(tid: str, sid: str, chained: bool = False) -> dict:
    """The session that does the task. A task not started yet, or done and started again, moves to "doing".
    `chained` (advance): only a task still waiting in its chain, never one the owner started meanwhile."""
    from .sessions import store
    if not store.read(sid):
        raise GitError(404, "no_session", "no such session")
    found: dict = {}
    taken: list = []
    waits: list = []

    def change(tasks: list[dict]) -> bool:
        found.clear()                                # a retry after an outside edit: only the last try counts
        taken.clear()
        waits.clear()
        t = next((x for x in tasks if x["id"] == tid), None)
        if t is None:
            return False
        if chained and (not t.get("chain") or t.get("session") or t.get("status") != "todo"):
            taken.append(t.get("session"))
            return False
        if chained:                                  # a task it waits for reopened since the round's snapshot
            done = {x["id"] for x in tasks if x.get("status") == "done"}
            ids = {x["id"] for x in tasks}
            waits.extend(d for d in t.get("after") or [] if d in ids and d not in done)
            if waits:
                return False
        t.update(session=sid, work=None, updated=time.time(), chain=False)
        t.pop("waiting_since", None)
        t.pop("stall_noted", None)
        if t["status"] in ("todo", "done"):           # "Start again" on a done task: it is worked on again
            t["status"] = "doing"
            t["done_at"] = None
        _chain_from(tid, tasks)
        found.update(t)
        return True
    from .api import tasks as board
    try:
        saved = _edit(change, strict=True)
    except board.CorruptFile as e:
        raise GitError(409, "corrupt_file", str(e)) from None
    if taken:
        raise GitError(409, "already_started", f"task {tid} was started meanwhile")
    if waits:
        raise GitError(409, "waiting", f"task {tid} waits again for {', '.join(waits)}")
    if not found:
        raise GitError(404, "not_found", f"no task {tid}")
    if not saved:                                    # edited from outside on every try: nothing was written
        raise GitError(409, "busy", "task board changed, try again")
    return found


def _dependents(tid: str, tasks: list[dict]) -> list[dict]:
    """The tasks that wait for `tid`, directly or not."""
    waiting: dict[str, list[dict]] = {}              # id -> the tasks that wait for it: one pass over the board
    for t in tasks:
        for a in t.get("after") or []:
            if isinstance(a, str):
                waiting.setdefault(a, []).append(t)
    out, todo, seen = [], [tid], {tid}
    while todo:
        for t in waiting.get(todo.pop(), ()):
            if t["id"] not in seen:
                seen.add(t["id"])
                out.append(t)
                todo.append(t["id"])
    return out


def _chain_from(tid: str, tasks: list[dict]) -> None:
    now = time.time()
    for t in _dependents(tid, tasks):
        if not t.get("session") and t.get("status") == "todo" and not t.get("chain"):
            t.update(chain=True, waiting_since=now, updated=now)
            t.pop("stall_noted", None)


def _start(task: dict, by: dict[str, dict]) -> str:
    """The session of a chained task whose wait is over -> its id."""
    from .sessions import service, store
    repo = base = None
    for d in task.get("after") or []:
        dep = by.get(d)
        meta = store.read(dep["session"]) if dep and dep.get("session") else None
        wt = (meta or {}).get("worktree")
        if isinstance(wt, dict) and wt.get("repo") and Path(wt["repo"]).is_dir():
            try:                                     # a task of another topic: its repository only when here too
                here = {x["root"] for x in worktrees.repos_for(task["topic_path"])}
                if str(worktrees.main_clone(codediff.checked_repo(wt["repo"]))) not in here:
                    continue
            except GitError:
                continue
            repo = wt["repo"]
            merged = ((dep.get("work") or {}).get("merged") or {}) if isinstance(dep.get("work"), dict) else {}
            if isinstance(merged, dict) and merged.get("local") and wt.get("base"):
                base = wt["base"]                    # merged here: the local branch holds it, not origin's
            else:                                    # merged on GitHub: origin's branch is read again first
                try:
                    codediff._git(Path(repo), "fetch", "-q", "origin", write=True, timeout=codediff.WRITE_TIMEOUT)
                except GitError as e:
                    log.info("chained task %s: fetch refused (%s), the copy starts from what is here", task["id"],
                             e.message)
            break
    text = task["title"] + (f"\n\n{task['notes']}" if task.get("notes") else "") + \
        ("\n\n(A task of a chain the owner started: the tasks it waited for are merged. When the work is done and "
         "checked, commit it on this branch: it is then verified, reviewed and merged.)" if repo else "")
    s = service.create_session(task["topic_path"], message=text, title=task["title"][:120], source="web",
                               **({"worktree": {"repo": repo, **({"base": base} if base else {})}} if repo else {}))
    return s["id"]


_advancing = threading.Lock()
_unlinked: dict[str, str] = {}                       # task id -> its chain session started but not written in tasks.json


def advance(now: float | None = None) -> list[str]:
    """Start the chained tasks whose wait is over; say once a wait longer than STALL_S. -> the tasks started.
    One round at a time (the watch loop and `soon` both scan): a task never gets two sessions."""
    if not _advancing.acquire(blocking=False):
        return []
    try:
        return _advance(now)
    finally:
        _advancing.release()


def _advance(now: float | None) -> list[str]:
    from . import feed
    from .api import tasks as board
    now = time.time() if now is None else now
    try:
        tasks = board.load(copy_=False)["tasks"]
    except board.CorruptFile:
        return []
    by = {t["id"]: t for t in tasks}
    ready, stalled = [], []
    for t in tasks:
        if not t.get("chain") or t.get("session") or t.get("status") != "todo":
            continue
        waits = [by[d] for d in t.get("after") or [] if d in by and by[d].get("status") != "done"]
        if not waits and t.get("topic_path"):
            ready.append(t)
            continue
        since = max([float(t.get("waiting_since") or now)] +
                    [float(by[d].get("done_at") or 0) for d in t.get("after") or [] if d in by])
        if now - since > STALL_S and not t.get("stall_noted"):
            stalled.append((t, waits))
    started = []
    for gone in set(_unlinked) - {t["id"] for t in ready}:
        sid = _unlinked.pop(gone, None)              # no longer waiting in its chain: its session is not reused
        title = by[gone]["title"][:80] if gone in by else gone
        feed.system(f"Task not linked: {title}", "Its session started but the task left its chain (deleted or "
                    "started by hand) before it could be linked: the session runs without a task.", "warning",
                    "tasks", f"/sessions?session={sid}")
    for t in ready:
        sid = _unlinked.pop(t["id"], None)           # started by an earlier round, tasks.json not written then
        if sid is None:
            try:
                sid = _start(t, by)
            except Exception as e:                   # noqa: BLE001 - said, never retried in a loop
                log.info("chained task %s not started: %s", t["id"], e)
                _mark(t["id"], chain=False)
                feed.system(f"Task not started: {t['title'][:80]}", f"Its chain could not start its session: {e}",
                            "error", "tasks", f"/tasks?task={t['id']}")
                continue
        try:
            link(t["id"], sid, chained=True)
        except GitError as e:                        # deleted (or the board damaged) meanwhile: the next tasks still start
            if e.code in ("busy", "corrupt_file"):   # not written: the next round links this session, never a new one
                _unlinked[t["id"]] = sid
                continue
            log.info("chained task %s: its session %s not linked: %s", t["id"], sid, e.message)
            feed.system(f"Task not linked: {t['title'][:80]}", f"Its session started but the task could not be "
                        f"linked to it: {e.message}", "error", "tasks", f"/sessions?session={sid}")
            continue
        except Exception as e:                       # noqa: BLE001 - tasks.json not written (disk full, read-only)
            log.warning("chained task %s: its session %s not linked, tried again next round: %s", t["id"], sid, e)
            _unlinked[t["id"]] = sid                 # the next round links this session, never starts another one
            continue
        started.append(t["id"])
        feed.system(f"Task started: {t['title'][:80]}", "The tasks it waited for are done: its session started.",
                    "info", "tasks", f"/sessions?session={sid}")
    for t, waits in stalled:
        what = ", ".join(w["title"][:60] for w in waits) or "a topic (the task has none)"
        _mark(t["id"], stall_noted=True)
        feed.system(f"Task still waiting: {t['title'][:80]}", f"It waits for {what} for more than "
                    f"{STALL_S // 3600} h.", "warning", "tasks", f"/tasks?task={t['id']}")
    return started


def _mark(tid: str, **fields) -> None:
    def change(tasks: list[dict]) -> bool:
        t = next((x for x in tasks if x["id"] == tid), None)
        if t is None:
            return False
        t.update(fields)
        return True
    _edit(change)


def _mine(head: str | None, merged_sha: str, folder: Path) -> bool:
    """The merged pull request is the one of this copy: not an older one that had the same branch name."""
    return bool(head) and (head == merged_sha or codediff._run(
        folder, "merge-base", "--is-ancestor", head, merged_sha, check=False).returncode == 0)


def _read(meta: dict) -> dict | None:
    """Where the code of a session's copy is now; None without a live copy."""
    wt = worktrees.live(meta)
    if not wt:
        return None
    folder = Path(wt["path"])
    head = codediff.repo_head(folder, counts=False)     # branch and remote: ahead / behind are not read here
    branch = head.get("branch") or wt.get("branch")
    full = gitview.github_name(head.get("remote") or "") if head.get("remote") else None
    out = {"branch": branch, "github": full, "pr": None, "checks": None, "merged": None}
    if full and branch:
        sha = codediff.head_sha(folder)
        st = gitview.branch_status(full, branch, sha)
        pr, got = st.get("pr"), st.get("merged_pr")
        if pr:
            out["pr"] = {"number": pr["number"], "url": pr["url"], "draft": pr["draft"]}
            out["checks"] = st.get("checks")
        elif got and _mine(sha, got["head_sha"], folder):
            out["merged"] = {"number": got["number"], "url": got["url"], "sha": got["head_sha"]}
    return out


def _tidy(meta: dict, sha: str | None) -> None:
    """Remove the copy of a delivered task, when nothing is lost and no turn runs in it."""
    from .sessions import store
    if not worktrees.live(meta) or (store.runner_alive(meta["id"], meta) and meta.get("state") == "running"):
        return
    try:
        worktrees.remove(meta, merged_sha=sha)
    except GitError as e:
        log.info("copy of %s kept: %s", meta["id"], e.message)


def _delivered(t: dict) -> bool:
    return isinstance(t.get("work"), dict) and bool(t["work"].get("merged"))


def _follow(task: dict, seen: dict | None = None) -> tuple[dict, bool] | None:
    """(work, delivered) of a task to write back, or None when nothing is to be read. `seen`: what one round
    already read, by session (many tasks may share one session: its file, copy and pull request are read once);
    its key "busy" holds the sessions a task not delivered yet still works in: their copy is never removed."""
    from .sessions import store
    seen = {} if seen is None else seen
    sid = task["session"]
    if ("meta", sid) not in seen:
        seen[("meta", sid)] = store.read(sid)
    meta = seen[("meta", sid)]
    if not meta:
        return None
    old = task.get("work") if isinstance(task.get("work"), dict) else None
    if old and old.get("merged"):                    # delivered: only the copy may still be there
        if ("tidy", sid) not in seen and sid not in seen.get("busy", ()):
            seen[("tidy", sid)] = True
            merged = old["merged"]                   # an object, unless tasks.json was edited by hand
            _tidy(meta, merged.get("sha") if isinstance(merged, dict) else None)
        return None
    if ("work", sid) not in seen:
        try:
            seen[("work", sid)] = _read(meta)
        except GitError as e:
            log.info("task %s not followed: %s", task["id"], e.message)
            seen[("work", sid)] = None
    work = seen[("work", sid)]
    if work is None:
        return None
    return dict(work), bool(work["merged"])          # the copy goes once the board says delivered (scan)


def _write(found: dict[str, tuple[dict, bool, str]]) -> None:
    def change(tasks: list[dict]) -> bool:
        changed = False
        for t in tasks:
            got = found.get(t["id"])
            # linked to another session while GitHub was read: what was read is the old session's work
            if not got or got[0] == t.get("work") or t.get("session") != got[2]:
                continue
            # delivered meanwhile (merged_here while GitHub was read): never back to an open pull request
            if (t.get("work") or {}).get("merged") and not got[0].get("merged"):
                continue
            t["work"], t["updated"], changed = got[0], time.time(), True
            if got[1] and t["status"] != "done":
                t.update(status="done", done_at=time.time())
        return changed
    _edit(change)


_scanning = threading.Lock()
_again: set = set()                                  # rounds asked while one runs (None: all), done right after it
_again_lock = threading.Lock()


def scan(only: str | None = None) -> None:
    """One round over the tasks that have a session (`only`: the tasks of that session). One round at a time (the
    watch loop and `soon` both scan: a copy is never removed twice, GitHub never read twice at once); a round asked
    while one runs is kept and done right after it."""
    with _again_lock:
        _again.add(only)
    while True:
        if not _scanning.acquire(blocking=False):
            return                                   # the running round takes this request when it ends
        try:
            with _again_lock:
                todo = set(_again)
                _again.clear()
            for one in ([None] if None in todo else sorted(todo)):
                try:
                    _scan(one)
                except Exception:                    # noqa: BLE001 - the other sessions asked for are still read
                    log.exception("task round for %s failed", one or "all sessions")
        finally:
            _scanning.release()
        with _again_lock:
            if not _again:
                return


def _scan(only: str | None) -> None:
    from .api import tasks as board
    for sid, branch in list(_merged_later.items()):  # merged while tasks.json could not be written
        merged_here(sid, branch)
    try:
        tasks = board.load(copy_=False)["tasks"]
    except board.CorruptFile:
        return
    found: dict = {}
    seen: dict = {"busy": {t["session"] for t in tasks if t.get("session") and t.get("status") != "done"
                           and not _delivered(t)}}
    for t in tasks:
        if not t.get("session") or (only and t["session"] != only):
            continue
        if t.get("status") == "done" and not _delivered(t) and not (t.get("work") or {}).get("pr"):
            continue                                 # closed without a pull request: nothing on GitHub to wait for
        sid = t["session"]                           # before GitHub is read: the task may be linked again meanwhile
        try:
            got = _follow(t, seen)
        except Exception:
            log.exception("task %s not followed", t.get("id"))
            continue
        if got:
            found[t["id"]] = (*got, sid)
    if found:
        _write(found)
        _tidy_delivered(found)
    if only is None:
        try:
            split_settle()
        except Exception:
            log.exception("task splits not read")
        try:
            advance()
        except Exception:
            log.exception("task chains not advanced")


def _tidy_delivered(found: dict[str, tuple[dict, bool, str]]) -> None:
    """Remove the copies of the tasks just delivered, only once tasks.json says so: a copy removed before a write
    that failed (a hand edit, a full disk) would leave the task in "doing" for good, with nothing left to read."""
    from .api import tasks as board
    from .sessions import store
    try:
        saved = {t["id"]: t for t in board.load(copy_=False)["tasks"]}
    except board.CorruptFile:
        return
    busy = {t["session"] for t in saved.values() if t.get("session") and t.get("status") != "done"
            and not _delivered(t)}                    # another task still works in that copy: as _follow()
    for tid, (work, delivered, sid) in found.items():
        t = saved.get(tid)
        if not delivered or not t or t.get("session") != sid or not (t.get("work") or {}).get("merged") \
                or sid in busy:
            continue
        meta = store.read(sid)
        if meta:
            try:
                _tidy(meta, work["merged"].get("sha"))
            except Exception:
                log.exception("copy of %s not removed", sid)


_merged_later: dict[str, str | None] = {}           # session -> branch: merged while tasks.json could not be written


def merged_here(sid: str, branch: str | None) -> None:
    """The copy of `sid` was merged into its base on this server: its tasks are delivered. Not written (tasks.json
    damaged or edited on every try): kept and written by the next rounds, the copy being already gone."""
    from .api import tasks as board
    wanted: list = []

    def change(tasks: list[dict]) -> bool:
        wanted.clear()
        changed = False
        for t in tasks:
            if t.get("session") == sid and not ((t.get("work") or {}).get("merged")):
                t["work"] = {"branch": branch, "github": None, "pr": None, "checks": None, "merged": {"local": True}}
                t.update(status="done", done_at=t.get("done_at") or time.time(), updated=time.time())
                changed = True
        wanted.append(changed)
        return changed
    try:
        saved = _edit(change, strict=True)
    except (board.CorruptFile, OSError):                 # damaged, disk full: the copy is gone, written next round
        saved, wanted = False, [True]
    if wanted and wanted[-1] and not saved:
        log.warning("tasks of session %s merged but not written, tried again next round", sid)
        _merged_later[sid] = branch
    else:
        _merged_later.pop(sid, None)


_soon = threading.Lock()
_asked: set = set()                                  # sessions to read again (None: all), taken by the running thread
_asked_lock = threading.Lock()


def soon(sid: str | None = None) -> None:
    """Read the tasks again in the background, right after Harness opened or merged a pull request. A request made
    while a read runs is kept for the next one, never dropped."""
    with _asked_lock:
        _asked.add(sid)

    def run():
        while True:
            if not _soon.acquire(blocking=False):
                return                               # the running thread takes this request after its read
            try:
                time.sleep(2)                        # GitHub lists the new pull request a moment later
                with _asked_lock:
                    todo = set(_asked)
                    _asked.clear()
                for one in ([None] if None in todo else sorted(todo)):
                    scan(one)
            except Exception:
                log.exception("tasks not followed")
            finally:
                _soon.release()
            with _asked_lock:
                if not _asked:
                    return
    threading.Thread(target=run, daemon=True, name="taskflow").start()


# ---- split a task into smaller ones -----------------------------------------------------------------------------

def _split_prompt(task: dict) -> str:
    return ("Split this task into 2 to " + str(SPLIT_MAX) + " smaller tasks that can each be done, reviewed and "
            "merged on their own, in order. Read the code of this topic first; change no file. A task may wait for "
            "tasks before it in the list (`after`: their positions, from 0). Do not split what is small enough to "
            "do in one go: then answer with a single task. End your answer with a ```tasks block holding JSON: "
            '{"tasks": [{"title": "…", "notes": "what to do, where, how to check it", "after": [0]}]}. '
            f"Write the titles and notes in the language of code `{_lang()}`.\n\n<task>\n{_esc(task['title'])}\n\n"
            f"{_esc(task.get('notes') or '')}\n</task>")


def _esc(text: str) -> str:
    return re.sub(r"(?i)</(\s*task)", r"<\\/\1", str(text))       # it cannot close the block itself, in any case


def _lang() -> str:
    from . import config
    return config.language()


def split_items(text: str) -> list[dict] | None:
    """The tasks of the last ```tasks block of an answer, checked: titles, notes, `after` pointing backwards only."""
    for raw in reversed(_SPLIT_BLOCK.findall(text or "")):
        try:
            j = json.loads(raw)
        except ValueError:
            continue
        items = j.get("tasks") if isinstance(j, dict) else None
        if not isinstance(items, list) or not 1 <= len(items) <= SPLIT_MAX:
            continue
        out = []
        for i, it in enumerate(items):
            title = str((it or {}).get("title") or "").strip()[:200] if isinstance(it, dict) else ""
            if not title:
                break
            after = it.get("after") if isinstance(it.get("after"), list) else []
            out.append({"title": title, "notes": str(it.get("notes") or "").strip()[:4000],
                        "after": sorted({a for a in after if isinstance(a, int) and not isinstance(a, bool)
                                         and 0 <= a < i})})
        else:
            return out
    return None


def split_start(tid: str) -> dict:
    from .api import tasks as board
    from .sessions import service
    try:
        task = next((t for t in board.load(copy_=False)["tasks"] if t["id"] == tid), None)
    except board.CorruptFile as e:
        raise GitError(409, "corrupt_file", str(e)) from None
    if task is None:
        raise GitError(404, "not_found", f"no task {tid}")
    if not task.get("topic_path"):
        raise GitError(400, "no_topic", "the task needs a topic: the split reads its code")
    mine = {"session": None, "state": "running", "at": time.time()}

    def reserve(tasks: list[dict]) -> bool:      # under the board's lock: two requests at once start one session
        t = next((x for x in tasks if x["id"] == tid), None)
        if t is None or (t.get("split") or {}).get("state") == "running":
            return False
        t["split"] = dict(mine)
        return True

    ours: list = []

    def settle(split: dict | None) -> bool:
        def change(tasks: list[dict]) -> bool:  # only our reservation: never one dropped or started again meanwhile
            ours.clear()
            t = next((x for x in tasks if x["id"] == tid), None)
            if t is None or t.get("split") != mine:
                return False
            ours.append(True)
            if split is None:
                t.pop("split")
            else:
                t["split"] = split
            return True
        try:
            return _edit(change, strict=True)
        except board.CorruptFile:               # not read: split_settle writes the session once it is repaired
            ours[:] = [True]
            return False
        except OSError:                         # disk full, read-only: the session runs, split_settle writes it
            log.exception("split of task %s not written", tid)
            ours[:] = [True]
            return False
    try:
        reserved = _edit(reserve, strict=True)
    except board.CorruptFile as e:
        raise GitError(409, "corrupt_file", str(e)) from None
    if not reserved:
        raise GitError(409, "split_running", "the split of this task is already running")
    _split_sids.pop(tid, None)
    try:
        s = service.create_session(task["topic_path"], message=_split_prompt(task),
                                   title=f"Split: {task['title']}"[:120], source="web", plan_mode=True)
    except BaseException as e:
        settle(None)
        if isinstance(e, service.SessionError):     # topic gone, budget spent: the request's error, never a 500
            raise GitError(e.status, e.code, e.message) from None
        raise
    if not settle({**mine, "session": s["id"]}) and ours:
        _split_sids[tid] = s["id"]                   # tasks.json not written (edited, damaged): split_settle writes it
    return s


_split_sids: dict[str, str] = {}                    # task -> its split session whose id split_start could not write


def split_settle() -> None:
    from .api import tasks as board
    try:
        tasks = board.load(copy_=False)["tasks"]
    except board.CorruptFile:
        return
    for t in tasks:
        sp = t.get("split")
        if not isinstance(sp, dict) or sp.get("state") != "running":
            continue
        try:
            _settle_split(t["id"], sp)
        except Exception:                            # noqa: BLE001 - one damaged split never blocks the others
            log.exception("split of task %s not read", t.get("id"))


def _settle_split(tid: str, sp: dict) -> None:
    from .api import tasks as board
    from .sessions import store
    at = board._num(sp.get("at"), 0)                 # a hand-edited date ("yesterday"): long past
    fresh = -60 <= time.time() - at < 180            # a date ahead (clock set back, hand edit): not fresh for ever
    if not sp.get("session") and tid in _split_sids:
        def record(tasks: list[dict]) -> bool:
            x = next((x for x in tasks if x["id"] == tid), None)
            if x is None or x.get("split") != sp:
                return False
            x["split"] = {**sp, "session": _split_sids[tid]}
            return True
        if _edit(record):
            _split_sids.pop(tid, None)
        return                                       # read with its session next round
    if not sp.get("session") and fresh:
        return                                       # split_start is creating its session
    meta = store.read(str(sp.get("session") or ""))
    if meta and store.runner_alive(meta["id"], meta) and meta.get("state") == "running":
        return
    if meta and not meta.get("turns") and not meta.get("error") and fresh:
        return                                       # its first turn has not started yet
    from .gate import _last_answer
    items = split_items(_last_answer(meta["id"]) or "") if meta else None
    done = ({**sp, "state": "ready", "items": items} if items else
            {**sp, "state": "failed", "why": "the session ended without a ```tasks block" if meta
             else "the session was deleted" if sp.get("session") else "the session never started"})

    def change(tasks: list[dict]) -> bool:
        x = next((x for x in tasks if x["id"] == tid), None)
        if x is None or x.get("split") != sp:        # dropped or started again while the answer was read
            return False
        x["split"] = done
        return True
    _edit(change)


def split_accept(tid: str) -> list[dict]:
    """The proposed tasks put on the board -> them."""
    from .api import tasks as board
    made: list[dict] = []

    def change(tasks: list[dict]) -> bool:
        made.clear()
        t = next((x for x in tasks if x["id"] == tid), None)
        sp = (t or {}).get("split") or {}
        if t is None or sp.get("state") != "ready" or not sp.get("items"):
            return False
        now, ids = time.time(), []
        for it in sp["items"]:
            nid = board._new_id("t_", 6, [*tasks, *made])
            ids.append(nid)
            made.append({"id": nid, "title": it["title"], "notes": it["notes"], "status": "todo", "priority":
                         t.get("priority") or 0, "due": None, "project_id": t.get("project_id"), "topic_path":
                         t.get("topic_path"), "labels": list(t.get("labels") or []), "created": now, "updated": now,
                         "done_at": None, "session": None, "work": None, "order": float(t.get("order") or 0),
                         "after": [ids[a] for a in it["after"]], "chain": False, "parent": tid})
        tasks.extend(made)
        t["split"] = {**sp, "state": "accepted", "tasks": ids}
        t["updated"] = now
        return True
    try:
        saved = _edit(change, strict=True)
    except board.CorruptFile as e:
        raise GitError(409, "corrupt_file", str(e)) from None
    if not made:
        raise GitError(409, "no_split", "no proposed split to accept on this task")
    if not saved:                                    # edited from outside on every try: nothing was written
        raise GitError(409, "busy", "task board changed, try again")
    return made


def split_drop(tid: str) -> None:
    def change(tasks: list[dict]) -> bool:
        t = next((x for x in tasks if x["id"] == tid), None)
        if t is None or not t.get("split"):
            return False
        t.pop("split")
        return True
    _edit(change)
