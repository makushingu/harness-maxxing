"""Review requests: an agent shows the owner a deliverable (a video, a post, a mail draft...) before it goes on.

`maxxing agents ask <agent> "question" [--file PATH ...] [--option LABEL ...]` (the agent on itself, or the owner's
scripts) writes a request: a card in the agent's thread, a Notifications event with one button per option (Telegram
shows it too, in the agent's thread when it has one) and the files with a preview on the agent page. The run that
asked does not wait: it ends, and the owner's answer (an option + a comment) starts a NEW run of the agent through
agents.fire (trigger "review": budget, limits and approvals apply) with the question, the choice and the comment.

Stored in <state>/agents/<key>.reviews (moved with the agent's other state files when its topic is renamed).
At most MAX_PENDING waiting per agent; a request not answered in TTL_S expires (a line in the thread).
"""
from __future__ import annotations

import fnmatch
import logging
import math
import os
import re
import secrets as _secrets
import stat
import time

from . import agents, config
from .agents import AgentError

log = logging.getLogger("maxxing.agent_reviews")

EXT = "reviews"
MAX_PENDING = 10
TTL_S = 7 * 86400
KEEP_S = 30 * 86400                 # answered / cancelled / expired requests kept this long (their cards)
QUESTION_MAX = 4000
COMMENT_MAX = 4000
OPTION_MAX = 40
MAX_OPTIONS = 4                     # the buttons of a Notifications event (feed._clean_actions)
DEFAULT_OPTIONS = ("Approve", "Redo")
EXCERPT_MAX = 600                   # characters of a text file shown on the card
TEXT_EXT = {".txt", ".md", ".markdown", ".csv", ".json", ".html", ".htm", ".xml", ".yaml", ".yml", ".eml", ".srt"}
ID_RE = re.compile(r"\A[0-9a-f]{12}\Z")
TRIGGER = "review"
SOURCE = "review"
DONE = {"answered": "Answered", "cancelled": "Cancelled", "expired": "Expired (no answer in 7 days)"}

_lock = config.ProcessLock("agent-reviews")


# ---- storage ---------------------------------------------------------------------------------------
def _file(path: str):
    return agents._state_file(path, EXT)


def _load(path: str) -> list[dict]:
    d = config.read_json(_file(path), {}) or {}
    items = d.get("reviews") if isinstance(d, dict) else None
    return [r for r in items if isinstance(r, dict) and ID_RE.match(str(r.get("id") or "")) and _times_ok(r)
            and _types_ok(r)] if isinstance(items, list) else []


def _times_ok(r: dict) -> bool:
    """Its dates are numbers (a damaged or hand-edited file must not break every read): a bad one drops the entry."""
    for k in ("at", "expires", "done_at"):
        v = r.get(k)
        if v is None:
            continue
        if isinstance(v, bool) or not isinstance(v, (int, float)):
            return False
        try:
            if not math.isfinite(float(v)):         # an int too large for a float raises OverflowError
                return False
        except (OverflowError, ValueError):
            return False
    return True


def _types_ok(r: dict) -> bool:
    """Its question is a text, its options and files lists of texts: else answer and cancel would raise half-way."""
    return isinstance(r.get("question"), str) and all(
        r.get(k) is None or (isinstance(r[k], list) and all(isinstance(x, str) for x in r[k]))
        for k in ("options", "files"))


def _save(path: str, items: list[dict]) -> None:
    now = time.time()
    kept = [r for r in items if r.get("status") == "pending" or now - float(r.get("done_at") or now) < KEEP_S]
    config.write_json(_file(path), {"reviews": kept[-200:]}, mode=0o600)


def public(r: dict) -> dict:
    return {k: r.get(k) for k in ("id", "at", "expires", "question", "files", "excerpts", "options", "status",
                                  "choice", "comment", "done_at", "by", "session")}


# ---- files --------------------------------------------------------------------------------------------
def _inside(p: str, root: str) -> bool:
    root = root.rstrip("/") or "/"
    return p == root or p.startswith(root + "/") or root == "/"


def check_files(path: str, files: list[str] | None, agent_turn: bool = False) -> list[str]:
    """The files of a request -> their absolute paths. Each one a regular file inside the agent's topic or the files
    root (config.files_root), its real path too (a symbolic link never leads out), never in a secret path of the
    server (agent_guard.secret_paths: state, SSH keys, other tools' logins). agent_turn: asked by a turn of the agent
    (this command runs outside its sandbox): never in what its sandbox hides either (agent_guard.private_paths: the
    other projects, topics and agents; agent_guard.home_wall: the rest of the home folder), or the card would show it
    what it may not read."""
    if not files:
        return []
    if len(files) > agents.ATTACH_MAX:
        raise AgentError(400, "too_many_files", f"At most {agents.ATTACH_MAX} files a request")
    from . import agent_guard
    roots = [str(agents.folder(agents.topic_of(path))), str(config.files_root())]
    roots = [(os.path.normpath(r), os.path.realpath(r)) for r in roots]
    banned: list[str] = []
    globs: list[str] = []
    hidden = [str(s) for s in agent_guard.secret_paths()]
    if agent_turn:                                  # and the home folder its sandbox hides (agent_guard.home_wall)
        hidden += [str(s) for s in agent_guard.private_paths(path)] + agent_guard.home_wall()
    for s in hidden:
        if "*" in s:
            globs.append(os.path.normpath(s))
        else:
            banned += [os.path.normpath(s), os.path.realpath(s)]
    out: list[str] = []
    for f in files:
        p = str(f or "")
        name = os.path.basename(p) or p
        if not p or "\0" in p or not os.path.isabs(p):
            raise AgentError(400, "bad_file", f"Give the file's absolute path: {name}")
        try:
            os.fsencode(p)
        except UnicodeEncodeError:
            raise AgentError(400, "bad_file", "File not found") from None
        norm = os.path.normpath(p)
        real = os.path.realpath(norm)
        if not any(_inside(norm, n) and _inside(real, r) for n, r in roots):
            raise AgentError(400, "bad_file", f"File outside the agent's topic and the files root: {name}")
        if any(_inside(norm, b) or _inside(real, b) for b in banned) or any(
                fnmatch.fnmatch(norm, g) or fnmatch.fnmatch(real, g) for g in globs):
            raise AgentError(400, "bad_file", f"File in a private folder of the server: {name}")
        try:
            st = os.stat(real)
        except OSError:
            raise AgentError(400, "bad_file", f"File not found: {name}") from None
        if not stat.S_ISREG(st.st_mode):
            raise AgentError(400, "bad_file", f"Not a file: {name}")
        if norm not in out:
            out.append(norm)
    return out


def _excerpts(files: list[str]) -> dict[str, str]:
    out: dict[str, str] = {}
    for f in files:
        if os.path.splitext(f)[1].lower() not in TEXT_EXT:
            continue
        try:
            with open(os.path.realpath(f), "rb") as fh:
                raw = fh.read(EXCERPT_MAX * 4)
        except OSError:
            continue
        text = raw.decode("utf-8", errors="replace").strip()
        if text:
            out[f] = text[:EXCERPT_MAX] + ("…" if len(text) > EXCERPT_MAX else "")
    return out


def _options(options: list[str] | None) -> list[str]:
    out: list[str] = []
    for o in options or []:
        label = agents.one_line(o, OPTION_MAX).strip()
        if not label:
            raise AgentError(400, "bad_option", "An option needs a label")
        if label.lower() in (x.lower() for x in out):
            raise AgentError(400, "bad_option", f"Two options named {label!r}")
        out.append(label)
    if len(out) > MAX_OPTIONS:
        raise AgentError(400, "bad_option", f"At most {MAX_OPTIONS} options")
    return out or list(DEFAULT_OPTIONS)


# ---- requests ---------------------------------------------------------------------------------------------
def _expire(path: str, items: list[dict], now: float) -> list[dict]:
    """Pending requests past their date -> expired (in `items`); returns the ones that just expired."""
    gone = []
    for r in items:
        if r.get("status") == "pending" and now > float(r.get("expires") or 0):
            r.update(status="expired", done_at=now)
            gone.append(r)
    return gone


def _ended(path: str, r: dict, note: str = "") -> None:
    """A request ended (answered, cancelled, expired): its thread card and its Notifications event say so."""
    try:
        agents._set_msg(path, str(r.get("msg") or ""), status=r["status"], choice=r.get("choice"),
                        comment=r.get("comment") or None)
        if note:
            agents.post(path, "note", note, review=r["id"], status=r["status"])
    except Exception:  # noqa: BLE001 - the thread is a nicety
        log.exception("agent %s: review %s thread", path, r.get("id"))
    try:
        from . import feed
        how = DONE.get(r["status"], r["status"])
        if r["status"] == "answered":
            how = f"{r.get('choice')}" + (" (on Telegram)" if r.get("by") == "telegram" else "")
        feed.resolve(f"review:{r['id']}", how, read=True if r["status"] != "expired" else None)
    except Exception:  # noqa: BLE001
        log.exception("agent %s: review %s feed", path, r.get("id"))


def _short(q: str, n: int = 80) -> str:
    q = " ".join(q.split())
    return q if len(q) <= n else q[:n - 1] + "…"


def sweep_one(path: str) -> int:
    """Expire the agent's overdue requests -> how many."""
    with _lock:
        items = _load(path)
        gone = _expire(path, items, time.time())
        if gone:
            _save(path, items)
    for r in gone:
        _ended(path, r, f"Review expired: {_short(str(r.get('question') or ''))}")
    return len(gone)


def sweep() -> int:
    """Server pass (api/feed.py _alerts_pass): every agent's overdue requests."""
    n = 0
    for f in config.state_dir("agents").glob(f"*.{EXT}"):
        parts = f.name[:-len(EXT) - 1].split("__")
        if len(parts) != 3:
            continue
        try:
            path = agents.agent_path(*parts)
            if agents.is_agent_path(path):
                n += sweep_one(path)
        except Exception:  # noqa: BLE001 - one bad file never stops the others
            log.exception("reviews %s", f.name)
    return n


def list_reviews(path: str, pending_only: bool = False) -> list[dict]:
    agents._must_exist(path)
    sweep_one(path)
    items = _load(path)
    return [public(r) for r in items if not pending_only or r.get("status") == "pending"]


def pending_count(path: str) -> int:
    """Waiting requests (the agent's `waiting` count, like its approvals)."""
    try:
        now = time.time()
        return sum(1 for r in _load(path) if r.get("status") == "pending" and now <= float(r.get("expires") or 0))
    except Exception:  # noqa: BLE001
        return 0


def ask(path: str, question: str, files: list[str] | None = None, options: list[str] | None = None,
        session: str = "", agent_turn: bool = False) -> dict:
    """A new review request -> its public record."""
    agents._must_exist(path)
    q = agents._utf8(str(question or "")).strip()
    if not q:
        raise AgentError(400, "no_question", "Say what the owner should look at")
    if len(q) > QUESTION_MAX:
        raise AgentError(400, "too_long", f"A question is at most {QUESTION_MAX} characters")
    opts = _options(options)
    fs = check_files(path, files, agent_turn)
    now = time.time()
    with _lock:
        items = _load(path)
        gone = _expire(path, items, now)
        if sum(1 for r in items if r.get("status") == "pending") >= MAX_PENDING:
            if gone:
                _save(path, items)
            raise AgentError(429, "too_many_reviews",
                             f"{MAX_PENDING} review requests already wait for the owner: wait for an answer "
                             "or cancel one (`maxxing agents ask <agent> --cancel ID`)")
        r = {"id": _secrets.token_hex(6), "at": now, "expires": now + TTL_S, "question": q, "files": fs,
             "excerpts": _excerpts(fs), "options": opts, "status": "pending", "session": session or ""}
        items.append(r)
        _save(path, items)
    for g in gone:
        _ended(path, g, f"Review expired: {_short(str(g.get('question') or ''))}")
    try:
        msg = agents.post(path, "review", q, cap=QUESTION_MAX, review=r["id"], files=fs, excerpts=r["excerpts"],
                          options=opts, status="pending", expires=r["expires"],
                          **({"session": session} if session else {}))
        r["msg"] = msg["id"]
    except Exception:  # noqa: BLE001
        log.exception("agent %s: review thread message", path)
    r["event"] = _feed_new(path, r)
    with _lock:
        items = _load(path)
        for x in items:
            if x["id"] == r["id"]:
                x.update(msg=r.get("msg") or "", event=r.get("event"))
        _save(path, items)
    from . import bus
    bus.invalidate("agents", "feed")
    return public(r)


def _feed_new(path: str, r: dict) -> int | None:
    try:
        from . import feed
        names = ", ".join(os.path.basename(f) for f in r["files"])
        body = r["question"][:1200] + (f"\nFiles: {names}" if names else "")
        acts = [{"id": f"o{i}", "label": o, "style": "primary" if i == 0 else "default"}
                for i, o in enumerate(r["options"])]
        ev = feed.post(f"{agents._display(path)} asks for your review", body, "warning", agents.ALERT_SOURCE,
                       agents._page(path), ref=f"review:{r['id']}", agent=path, actions=acts)
        return ev["id"] if ev else None
    except Exception:  # noqa: BLE001 - the feed is a nicety here
        log.exception("agent %s: review feed event", path)
        return None


def cancel(path: str, rid: str) -> dict:
    agents._must_exist(path)
    with _lock:
        items = _load(path)
        r = next((x for x in items if x["id"] == rid), None)
        if not r:
            raise AgentError(404, "not_found", "No such review request")
        if r.get("status") != "pending":
            raise AgentError(409, "already_done", f"This review request is already {r.get('status')}")
        r.update(status="cancelled", done_at=time.time())
        _save(path, items)
    _ended(path, r, f"Review cancelled: {_short(r['question'])}")
    return public(r)


def answer_text(r: dict) -> str:
    files = "".join(f"\n- {f}" for f in r.get("files") or [])
    return (f"Your owner answered your review request.\nYour question: {r['question']}"
            + (f"\nFiles:{files}" if files else "")
            + f"\nOwner's choice: {r.get('choice')}"
            + f"\nOwner's comment: {r.get('comment') or '(none)'}"
            + "\nCarry on with your work from this answer.")


def answer(path: str, rid: str, option: str | int | None = None, comment: str = "", by: str = "web") -> dict:
    """The owner's answer: the request is closed (once: a second answer is refused) and a new run of the agent starts
    with the question, the choice and the comment -> {review, run}."""
    agents._must_exist(path)
    comment = agents._utf8(str(comment or "")).strip()
    if len(comment) > COMMENT_MAX:
        raise AgentError(400, "too_long", f"A comment is at most {COMMENT_MAX} characters")
    refused = None
    with _lock:
        items = _load(path)
        r = next((x for x in items if x["id"] == rid), None)
        if not r:
            raise AgentError(404, "not_found", "No such review request")
        gone = _expire(path, items, time.time())
        opts = r.get("options") or list(DEFAULT_OPTIONS)
        if isinstance(option, int) and not isinstance(option, bool):
            choice = opts[option] if 0 <= option < len(opts) else None
        else:
            choice = next((o for o in opts if o.lower() == str(option or "").strip().lower()), None)
        st = r.get("status")
        if st != "pending":
            refused = AgentError(409, "already_done", "This review request was already answered"
                                 if st == "answered" else f"This review request is {st}")
        elif choice is None:
            refused = AgentError(400, "bad_option", "Pick one of: " + ", ".join(opts))
        else:
            r.update(status="answered", choice=choice, comment=comment, by=by, done_at=time.time())
        if gone or not refused:
            _save(path, items)                          # closed first: a second answer never starts a second run
    for g in gone:
        _ended(path, g, f"Review expired: {_short(str(g.get('question') or ''))}")
    if refused:
        raise refused
    _ended(path, r)
    try:
        run = agents.fire(path, trigger=TRIGGER, prompt=answer_text(r), source=SOURCE)
    except Exception as e:  # noqa: BLE001 - a session that cannot start: the answer stays given, the thread says why
        log.exception("agent %s: review %s run", path, rid)
        agents.post(path, "note", f"The run after your review answer could not start: {e}", review=rid,
                    status="error")
        run = {"started": False, "reason": "error"}
    if run.get("session"):
        sid = run["session"].get("id") if isinstance(run["session"], dict) else run["session"]
        run = {**run, "session": {"id": sid}}
    from . import bus
    bus.invalidate("agents", "feed")
    return {"review": public(r), "run": {k: run.get(k) for k in ("started", "reason", "waiting", "session") if k in run}}


def feed_action(rid: str, action: str, by: str, ev: dict) -> None:
    """A button of the request's Notifications event (web or Telegram): option `o<n>`, without a comment."""
    m = re.fullmatch(r"o(\d)", action or "")
    path = str(ev.get("agent") or "")
    if not m or not agents.is_agent_path(path):
        return
    try:
        answer(path, rid, int(m.group(1)), "", by=by)
    except AgentError as e:
        if e.status not in (404, 409):
            raise
        from . import feed
        feed.update(ev["id"], resolve=True, resolution=e.message)
