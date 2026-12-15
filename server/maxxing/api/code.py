"""Changes view: what a session changed in git repositories, file diffs, and the git actions the user clicks
(restore, commit, push, branch, pull request). Engine: maxxing/codediff.py. See docs/dev/API.md#code."""
from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import re
from pathlib import Path
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from .. import codediff, config, gitview
from ..gitsafe import GitError
from ..security import require_auth
from ..sessions import journal, store

router = APIRouter(tags=["code"], dependencies=[Depends(require_auth)])
log = logging.getLogger("maxxing.code")

REV_RE = re.compile(r"\A(?:[0-9a-f]{7,40}|now|HEAD)\Z")
SCOPES = ("turn", "session", "uncommitted", "branch")
MESSAGE_MODEL = "haiku"
MESSAGE_DIFF_CHARS = 40_000


async def _call(fn, *args, **kw):
    try:
        return await asyncio.to_thread(fn, *args, **kw)
    except GitError as e:
        raise HTTPException(e.status, detail={"error": e.code, "message": e.message}) from None


def _rev(repo: Path, rev: str) -> str:
    if not REV_RE.match(rev or ""):
        raise GitError(400, "bad_rev", "bad revision")
    return codediff.snapshot(repo) if rev == "now" else rev


def _meta(sid: str) -> dict:
    m = store.read(sid) if store.is_valid_id(sid) else None
    if m is None:
        raise HTTPException(404, detail={"error": "not_found", "message": "no such session"})
    return m


def _turn_entries(sid: str) -> list[dict]:
    out = []
    try:
        with open(store.log_path(sid), errors="replace") as f:
            for ln in f:
                if '"mx_changes"' not in ln:
                    continue
                try:
                    ev = json.loads(ln)
                except ValueError:
                    continue
                if ev.get("type") == "mx_changes":
                    out.append(ev)
    except OSError:
        pass
    return out


def _changes(sid: str, scope: str, n: Optional[int], base: Optional[str]) -> dict:
    meta = _meta(sid)
    if scope not in SCOPES:
        raise GitError(400, "bad_scope", "scope: turn | session | uncommitted | branch")
    if scope == "turn":
        entries = _turn_entries(sid)
        if n is not None:
            entries = [e for e in entries if e.get("n") == n]
        if not entries:
            return {"scope": scope, "n": n, "repos": []}
        e = entries[-1]
        repos = []
        for r in e.get("repos") or []:
            root = Path(r.get("root") or "")
            head = codediff.repo_head(root) if root.is_dir() else {}
            repos.append({**r, **{k: head[k] for k in ("branch", "upstream", "ahead", "behind", "remote") if k in head}})
        return {"scope": scope, "n": e.get("n"), "repos": repos}
    repos = []
    for root in meta.get("code_repos") or []:
        p = Path(root)
        if not p.is_dir():
            continue
        try:
            v = codediff.view(p, scope, (meta.get("code_base") or {}).get(root), base)
        except GitError as e:
            repos.append({"root": root, "name": p.name, "error": e.message, "files": [], "add": 0, "del": 0})
            continue
        if v["files"] or scope == "branch":
            repos.append(v)
    return {"scope": scope, "n": None, "repos": repos}


@router.get("/api/sessions/{sid}/changes")
async def changes(sid: str, scope: str = "turn", n: Optional[int] = None, base: Optional[str] = None):
    return await _call(_changes, sid, scope, n, base)


@router.get("/api/code/diff")
async def diff(repo: str, a: str, b: str, path: str, old: Optional[str] = None, full: bool = False):
    def run():
        r = codediff.checked_repo(repo)
        return codediff.diff(r, _rev(r, a), _rev(r, b), path, old, full)
    return await _call(run)


@router.get("/api/code/commits")
async def commits(repo: str, base: Optional[str] = None):
    return await _call(lambda: codediff.commits(codediff.checked_repo(repo), base))


@router.get("/api/code/status")
async def status(repo: str):
    """Branch, upstream, ahead / behind, and on GitHub the open pull request of the branch and its checks."""
    def run():
        r = codediff.checked_repo(repo)
        head = codediff.repo_head(r)
        full = _github(head)
        out = {**head, "dirty": codediff.dirty(r), "github": full, "pr": None, "merged_pr": None,
               "checks": None}
        if full and head.get("branch"):
            try:
                sha = codediff.head_sha(r)
                out.update(gitview.branch_status(full, head["branch"], sha))
            except GitError as e:
                out["github_error"] = e.message
        return out
    return await _call(run)


class RestoreIn(BaseModel):
    repo: str
    source: str
    paths: Optional[list[str]] = None


@router.post("/api/code/restore")
async def restore(body: RestoreIn):
    """Put files back as in `source` (a turn's photo, HEAD...). The answer's `undo` restores what was there."""
    def run():
        r = codediff.checked_repo(body.repo)
        return codediff.restore(r, _rev(r, body.source), body.paths or None)
    return await _call(run)


class CommitIn(BaseModel):
    repo: str
    message: str
    paths: Optional[list[str]] = None
    push: bool = False


@router.post("/api/code/commit")
async def commit(body: CommitIn):
    def run():
        r = codediff.checked_repo(body.repo)
        out = codediff.commit(r, body.message, body.paths or None)
        if body.push:
            out = {**out, **codediff.push(r), "pushed": True}
        return out
    return await _call(run)


class RepoIn(BaseModel):
    repo: str


@router.post("/api/code/push")
async def push(body: RepoIn):
    return await _call(lambda: codediff.push(codediff.checked_repo(body.repo)))


class BranchIn(BaseModel):
    repo: str
    name: str


@router.post("/api/code/branch")
async def branch(body: BranchIn):
    return await _call(lambda: codediff.new_branch(codediff.checked_repo(body.repo), body.name))


class PullIn(BaseModel):
    repo: str
    title: Optional[str] = None
    body: Optional[str] = None
    base: Optional[str] = None
    draft: bool = False


def _github(head: dict) -> str | None:
    return gitview.github_name(head["remote"]) if head.get("remote") else None


def _recent(r: Path) -> list[str]:
    """The subjects of the 10 newest commits of the repository (the style Claude follows)."""
    return [c["subject"] for c in codediff.commits(r, None, 10, everything=True)] if codediff.head_sha(r) else []


def _no_coauthor(text: str) -> list[str]:
    return [ln for ln in text.splitlines() if not re.match(r"(?i)\s*co-authored-by:", ln)]


def _pull(body: PullIn) -> dict:
    r = codediff.checked_repo(body.repo)
    head = codediff.repo_head(r)
    full = _github(head)
    if not full:
        raise GitError(400, "not_github", "this repository has no GitHub remote named origin")
    if not head.get("branch"):
        raise GitError(400, "detached", "not on a branch: create a branch first")
    base = (body.base or codediff.default_base(r) or "main").removeprefix("origin/")
    if base == head["branch"]:                       # checked before pushing: never a push to the base itself
        raise GitError(400, "same_branch", "create a branch first: a pull request needs another branch than "
                                           f"{base}")
    if not head.get("upstream") or head.get("ahead"):
        head = codediff.push(r)
    subjects = [c["subject"] for c in codediff.commits(r, f"origin/{base}")]
    title = (body.title or (subjects[-1] if len(subjects) == 1 else (subjects[0] if subjects else head["branch"])))
    text = body.body if body.body is not None else _pr_text(r, subjects)
    out = gitview.open_pull(full, head["branch"], base, title.strip(), text, body.draft)
    from .. import gate
    if out.get("number") and gate.active(r):
        gate.opened(full, out["number"])             # its merge waits for a review: started now
    return out


PR_TEMPLATES = (".github/pull_request_template.md", ".github/PULL_REQUEST_TEMPLATE.md", "pull_request_template.md",
                "PULL_REQUEST_TEMPLATE.md", "docs/pull_request_template.md", "docs/PULL_REQUEST_TEMPLATE.md")


def _pr_text(r, subjects: list[str]) -> str:
    """The pull request's description: its commits, then the repository's pull request template when it has one
    (the user fills it in on the PR, as on GitHub)."""
    text = "\n".join(f"- {s}" for s in reversed(subjects))
    for name in PR_TEMPLATES:
        try:
            root = Path(r).resolve()
            f = (root / name).resolve()            # a linked folder (.github -> elsewhere) leaves the repository
            if (not (root / name).is_symlink() and f.is_relative_to(root) and f.is_file()
                    and f.stat().st_size < 20000):
                tpl = f.read_text(errors="replace").strip()
                if tpl:
                    return f"{text}\n\n{tpl}" if text else tpl
        except OSError:
            continue
    return text


@router.post("/api/code/pr")
async def pull(body: PullIn):
    from .. import taskflow
    out = await _call(_pull, body)
    taskflow.soon()                                  # the task this session does shows its pull request
    return out


class MessageIn(BaseModel):
    repo: str
    a: str = "HEAD"
    b: str = "now"


MESSAGE_PROMPT = (
    "You write git commit messages. Reply with the message only: a subject line of at most 72 characters in the "
    "imperative mood, then (only when useful) a blank line and a short body. Follow the style of the recent "
    "subjects shown. Never mention an AI, an assistant or a co-author.")


def _message(body: MessageIn) -> dict:
    r = codediff.checked_repo(body.repo)
    a, b = _rev(r, body.a), _rev(r, body.b)
    d = codediff.raw_diff(r, a, b, MESSAGE_DIFF_CHARS)
    if not d.strip():
        raise GitError(400, "nothing", "nothing to commit")
    prompt = "Recent subjects:\n" + "\n".join(_recent(r)) + "\n\nDiff:\n" + d
    text = _ask_claude(MESSAGE_PROMPT, prompt, "Claude could not write a message - type one")
    return {"message": "\n".join(_no_coauthor(text)).strip()}


@router.post("/api/code/message")
async def message(body: MessageIn):
    return await _call(_message, body)


def _ask_claude(system: str, prompt: str, failed: str) -> str:
    """One short answer of the active engine (MESSAGE_MODEL = its small model, no tools, no session): commit
    messages, PR descriptions."""
    from .. import engines
    r = engines.quick(prompt, system=system, model=MESSAGE_MODEL, timeout=90, cwd=str(config.state_dir("claude-titles")))
    text = r["text"].strip().strip("`").strip()
    if not r["ok"] or not text:
        log.info("short call failed: %s", r["error"])
        raise GitError(502, "no_message", failed)
    return text


CONVERSATION_CHARS = 24_000
PR_PROMPT = (
    "You write the title and the description of a GitHub pull request, from the conversation in which the change "
    "was made, its commits and its diff. Reply with the title on the first line (at most 72 characters, no "
    "prefix such as 'Title:'), a blank line, then the description in Markdown: why the change is needed, what it "
    "does, how it was tested when the conversation says so - short, concrete, for a reviewer who did not read the "
    "conversation. When a pull request template is given, fill in its sections instead. Never mention an AI, an "
    "assistant, a conversation or a co-author. Write in the language of the recent commit subjects.")


def _conversation(sid: str, limit: int = CONVERSATION_CHARS) -> str:
    """What the user asked and what Claude answered at the end of each turn (no tool calls), the newest kept."""
    parts: list[str] = []
    for ev in journal.read(sid, ("mx_user", "result")):
        if ev.get("type") == "mx_user" and (ev.get("text") or "").strip():
            parts.append("User: " + ev["text"].strip()[:4000])
        elif ev.get("type") == "result" and isinstance(ev.get("final_text"), str) and ev["final_text"].strip():
            parts.append("Claude: " + ev["final_text"].strip()[:4000])
    return "\n\n".join(parts)[-limit:]


class PrTextIn(BaseModel):
    repo: str
    session: Optional[str] = None          # the session the change was made in: its conversation explains why
    base: Optional[str] = None


def _pr_draft(body: PrTextIn) -> dict:
    r = codediff.checked_repo(body.repo)
    base = (body.base or codediff.default_base(r) or "main").removeprefix("origin/")
    subjects = [c["subject"] for c in codediff.commits(r, f"origin/{base}")]
    d = codediff.raw_diff(r, f"origin/{base}", _rev(r, "now") if codediff.dirty(r) else "HEAD", MESSAGE_DIFF_CHARS)
    template = _pr_text(r, []).strip()
    talk = _conversation(body.session) if body.session and store.is_valid_id(body.session) else ""
    prompt = (("Conversation:\n" + talk + "\n\n" if talk else "") + "Commits of the branch:\n"
              + "\n".join(f"- {s}" for s in reversed(subjects)) + "\n\nRecent subjects of the repository:\n"
              + "\n".join(_recent(r)) + ("\n\nPull request template:\n" + template if template else "")
              + "\n\nDiff:\n" + d[:MESSAGE_DIFF_CHARS])
    lines = _no_coauthor(_ask_claude(PR_PROMPT, prompt, "Claude could not write the description - type one"))
    title = re.sub(r"^(?i:title:)\s*|^#+\s*", "", (lines[0] if lines else "").strip()).strip()[:120]
    return {"title": title, "body": "\n".join(lines[1:]).strip()}


@router.post("/api/code/pr-text")
async def pr_text(body: PrTextIn):
    return await _call(_pr_draft, body)


class RevertIn(BaseModel):
    n: int


def _revert(sid: str, n: int) -> dict:
    """Every repository turn `n` changed goes back to its photo from before that turn. Files only: commits made
    since stay (the answer lists them). `undo` per repository puts the current state back."""
    _idle(sid, "before going back")
    every = _turn_entries(sid)
    entries = [e for e in every if e.get("n") == n]
    if not entries:
        raise GitError(404, "no_photo", "this message changed no repository")
    later = [e for e in every if isinstance(e.get("n"), int) and e["n"] > n]
    out = []
    roots: dict[str, str] = {}
    for e in entries + later:                          # a later turn that changed another repository: back too
        for r in e.get("repos") or []:
            roots.setdefault(r["root"], r["pre"])
    found, missing = [], []
    for root, pre in roots.items():                    # all checked first: a repository deleted since is skipped,
        try:                                           # never a 404 after others were already put back
            found.append((root, pre, codediff.checked_repo(root)))
        except GitError:
            missing.append(root)
    if not found:
        raise GitError(404, "repo_not_found", "the repositories this message changed are gone")
    failed: list[dict] = []
    for root, pre, repo in found:
        try:                                           # one failing (photo pruned, git timeout): the others put
            res = codediff.restore(repo, pre)          # back keep their undo
        except GitError as e:
            if not out and len(failed) == len(found) - 1:
                raise                                  # nothing was changed anywhere: the error itself
            failed.append({"root": root, "error": e.code, "message": e.message})
            continue
        head = codediff.head_sha(repo)
        moved = head and _commit_of(repo, pre) and head != _commit_of(repo, pre)
        out.append({"root": root, "name": repo.name, **res, "commits_kept": bool(moved)})
    return {"n": n, "repos": out, "missing": missing, "failed": failed}


def _commit_of(repo: Path, photo: str) -> str | None:
    """The HEAD a photo was taken on (its parent)."""
    try:
        return codediff._git(repo, "rev-parse", "-q", "--verify", f"{photo}^1").strip() or None
    except GitError:
        return None


@router.post("/api/sessions/{sid}/revert")
async def revert(sid: str, body: RevertIn):
    return await _call(_revert, sid, body.n)


class UndoRepo(BaseModel):
    root: str = ""
    undo: str = ""
    paths: Optional[list[str]] = None


UNDO_MAX = 20


class UndoIn(BaseModel):
    repos: list[UndoRepo]


@router.post("/api/code/undo")
async def undo(body: UndoIn):
    """Put back what a restore or a revert replaced: [{root, undo, paths?}]. With `paths` (the files a restore put
    back), only those: a file changed since the restore keeps its new version."""
    def run():
        if len(body.repos) > UNDO_MAX:                 # never some of them silently: the client sends batches
            raise GitError(400, "too_many", f"at most {UNDO_MAX} repositories at once")
        found, missing = [], []
        for r in body.repos:                           # all checked first: a repository deleted since is skipped,
            try:                                       # never a 404 after others were already put back
                found.append((r, codediff.checked_repo(r.root)))
            except GitError:
                missing.append(r.root)
        if not found:
            raise GitError(404, "repo_not_found", "the repositories to put back are gone")
        done, failed = [], []
        for r, repo in found:
            paths = [p for p in r.paths or [] if p] or None
            try:
                res = codediff.restore(repo, _rev(repo, r.undo), paths)
            except GitError as e:
                if not done and len(failed) == len(found) - 1:
                    raise                              # nothing was changed anywhere: the error itself
                failed.append({"root": r.root, "error": e.code, "message": e.message})
                continue
            done.append({"root": str(repo), **res})
        return {"repos": done, "missing": missing, "failed": failed}
    return await _call(run)


# ---- separate copies (worktrees.py) ---------------------------------------------------------------------------

@router.get("/api/code/copy-repos")
async def copy_repos(path: str = ""):
    """The repositories a new session of topic `path` can work on a separate copy of ([] without Code mode)."""
    from .. import worktrees
    if not worktrees.enabled():
        return {"enabled": False, "repos": []}
    return {"enabled": True, "repos": await _call(worktrees.repos_for, path.strip("/"))}


class CopyPrefsIn(BaseModel):
    repo: str
    prefix: Optional[str] = None
    prepare: Optional[str] = None
    copy_env: Optional[bool] = None


@router.put("/api/code/copy-prefs")
async def copy_prefs(body: CopyPrefsIn):
    from .. import worktrees

    def run():
        worktrees._need_enabled()
        repo = worktrees.main_clone(codediff.checked_repo(body.repo))
        prefix = worktrees.check_prefix(body.prefix, repo) if body.prefix is not None else None
        return worktrees.set_prefs(repo, prefix=prefix, prepare=(body.prepare or "")[:500] if body.prepare is not None
                                   else None, copy_env=body.copy_env)
    return await _call(run)


@router.get("/api/sessions/{sid}/copy")
async def copy_status(sid: str):
    from .. import worktrees
    return await _call(lambda: worktrees.status(_meta(sid)))


def _idle(sid: str, when: str = "first") -> dict:
    meta = _meta(sid)
    if store.runner_alive(sid, meta) and meta.get("state") == "running":
        raise GitError(409, "running", f"wait for the end of the turn (or stop it) {when}")
    return meta


class CopyEndIn(BaseModel):
    message: Optional[str] = None          # commit what is not committed first, with this message
    anyway: bool = False                   # merge although the repository's gate is closed (gate.py)


@router.post("/api/sessions/{sid}/copy/merge")
async def copy_merge(sid: str, body: CopyEndIn):
    from .. import bus, gate, taskflow, worktrees

    def run():
        meta = _idle(sid)
        wt = worktrees.live(meta)
        if wt and body.message and codediff.dirty(Path(wt["path"])):
            codediff.commit(Path(wt["path"]), body.message)
        if not body.anyway:
            gate.check(gate.copy_target(meta))
        out = worktrees.merge(meta)
        taskflow.merged_here(sid, (wt or {}).get("branch"))
        bus.invalidate("sessions")
        return out
    return await _call(run)


class CopyRemoveIn(BaseModel):
    force: bool = False                    # discard: uncommitted changes and the branch's own commits go too
    merged_pr: bool = False                # its pull request was merged on GitHub: the branch goes too


@router.post("/api/sessions/{sid}/copy/remove")
async def copy_remove(sid: str, body: CopyRemoveIn):
    from .. import bus, worktrees

    def run():
        meta = _idle(sid)
        sha = None
        if body.merged_pr:
            st = worktrees.status(meta)
            got = gitview.merged_pull(st["github"], st["branch"]) if st.get("github") and st.get("branch") else None
            if not got:
                raise GitError(409, "not_merged", "no merged pull request was found for this branch on GitHub")
            sha = got["head_sha"]
        out = worktrees.remove(meta, force=body.force, merged_sha=sha)
        bus.invalidate("sessions")
        return out
    return await _call(run)


@router.get("/api/code/copies")
async def copies():
    from .. import worktrees
    return await _call(worktrees.listing)


@router.get("/api/sessions/{sid}/copy/prepare-log")
async def copy_prepare_log(sid: str):
    from .. import worktrees
    _meta(sid)
    p = worktrees.prepare_log(sid)
    try:
        text = p.read_text(errors="replace")[-20_000:]
    except OSError:
        text = ""
    return {"log": text}


# ---- a session on a pull request: work on it, or have Claude review it -----------------------------------------

TOPIC_RE = re.compile(r"\A(projects/[^/]+(?:/topics/[^/]+)?)(?:/|\Z)")


def _topic_of(clone: Path) -> str | None:
    """The topic (or project) folder holding a clone, as a workspace path."""
    from .. import workspace
    try:
        rel = clone.resolve().relative_to(workspace.root().resolve()).as_posix()
    except ValueError:
        return None
    m = TOPIC_RE.match(rel)
    return m.group(1) if m else None


class PrSessionIn(BaseModel):
    repo: str                              # github:owner/name
    number: int = Field(strict=True, ge=1)  # true is not pull request #1
    review: bool = False                   # Claude reviews (plan mode) instead of working on it
    message: Optional[str] = None          # the first message (written by the UI in the user's language)
    clone: Optional[str] = None            # which local clone, when there are several


def _pr_session(body: PrSessionIn) -> dict:
    from .. import worktrees
    from ..sessions import service
    if not body.repo.startswith("github:"):
        raise GitError(400, "not_github", "pull requests need github:owner/name")
    worktrees._need_enabled()
    full = gitview._full(body.repo[7:])
    p = gitview._gh_repo(full, f"/repos/{full}/pulls/{gitview._number(body.number)}")
    head = p.get("head") or {}
    head_repo = (head.get("repo") or {}).get("full_name") or ""
    clones = [Path(r["path"]) for r in gitview.local_repos() if (r.get("github") or "").lower() == full.lower()]
    if body.clone:
        clones = [c for c in clones if str(c) == body.clone]
    placed = [(c, t) for c in clones if (t := _topic_of(c)) is not None]
    if not placed:
        raise GitError(400, "no_clone", f"clone {full} into a topic first: the session works in that topic")
    clone, topic = placed[0]
    outside = (p.get("author_association") or "") not in gitview.OWN_ROLES
    pr = {"number": p.get("number"), "ref": head.get("ref"), "base": (p.get("base") or {}).get("ref"),
          "fork": bool(head_repo) and head_repo.lower() != full.lower(), "outside": outside, "full": full,
          "url": p.get("html_url")}
    title = f"PR #{p.get('number')} {p.get('title') or ''}".strip()[:120]
    return service.create_session(topic, message=(body.message or "").strip() or None, title=title, source="web",
                                  plan_mode=body.review or outside, worktree={"repo": str(clone), "pr": pr})


@router.post("/api/code/pr-session")
async def pr_session(body: PrSessionIn):
    from ..sessions.service import SessionError

    def run():
        try:
            return _pr_session(body)
        except SessionError as e:
            raise GitError(e.status, e.code, e.message) from None
    return await _call(run)


class FixChecksIn(BaseModel):
    repo: str                              # github:owner/name
    number: int = Field(strict=True, ge=1)  # true is not pull request #1


def _fix_checks(body: FixChecksIn) -> dict:
    """Send the failed checks of a pull request, with the end of their logs, to the session that works on its
    branch; without one, a session is started on the pull request ("Work on this pull request")."""
    from .. import prwatch, worktrees
    from ..sessions import service
    if not body.repo.startswith("github:"):
        raise GitError(400, "not_github", "pull requests need github:owner/name")
    full, n = gitview._full(body.repo[7:]), gitview._number(body.number)
    p = gitview._gh_repo(full, f"/repos/{full}/pulls/{n}")
    head = p.get("head") or {}
    brief = gitview.failed_brief(full, head.get("sha") or "")
    if not brief:
        raise GitError(409, "no_failed_check", "no check of this pull request has failed")
    text = prwatch.message(full, n, [(f"checks:{head.get('sha')}", brief)])
    for m in prwatch._targets():                                     # the session whose copy is on that branch
        wt = m["worktree"]
        try:
            here = codediff.repo_head(Path(wt["path"]))
        except GitError:
            continue
        if here.get("branch") == head.get("ref") and (gitview.github_name(here.get("remote") or "") or "").lower() == full.lower():
            service.send_message(m["id"], text, source="github")
            return {"session": m["id"], "path": m.get("path"), "started": False}
    worktrees._need_enabled()
    s = _pr_session(PrSessionIn(repo=body.repo, number=n, message=text))
    return {"session": s["id"], "path": s.get("path"), "started": True}


@router.post("/api/code/fix-checks")
async def fix_checks(body: FixChecksIn):
    from ..sessions.service import SessionError

    def run():
        try:
            return _fix_checks(body)
        except SessionError as e:
            raise GitError(e.status, e.code, e.message) from None
    return await _call(run)


# ---- the verification command of a repository (maxxing/verify.py) ---------------------------------------------

class VerifyIn(BaseModel):
    repo: str
    command: Optional[str] = None
    gate: Optional[bool] = None            # hold the merges of this repository (gate.py)
    automerge: Optional[bool] = None       # ...and merge by itself once verified and reviewed (gate.auto_merge)


class VerifyFixIn(BaseModel):
    repo: str
    session: str


@router.get("/api/code/verify")
async def verify_status(repo: str):
    """The repository's verification command, what the repository proposes when it has none, and its last run."""
    from .. import verify
    return await _call(lambda: verify.status(codediff.checked_repo(repo)))


@router.put("/api/code/verify")
async def verify_set(body: VerifyIn):
    from .. import gate, verify, worktrees

    def run():
        r = codediff.checked_repo(body.repo)
        if body.command is not None:
            worktrees._need_enabled()             # a shell command, like the terminal: Code mode only
            verify.set_command(r, body.command)
        if body.gate is not None:
            gate.set_active(r, body.gate)
        if body.automerge is not None:
            worktrees.set_prefs(worktrees.main_clone(r), automerge=bool(body.automerge))
        return verify.status(r)
    return await _call(run)


@router.post("/api/code/verify")
async def verify_run(body: VerifyIn):
    from .. import verify, worktrees

    def run():
        worktrees._need_enabled()
        r = codediff.checked_repo(body.repo)
        verify.start(r)
        return verify.status(r)
    return await _call(run)


@router.post("/api/code/verify/stop")
async def verify_stop(body: VerifyIn):
    from .. import verify

    def run():
        r = codediff.checked_repo(body.repo)
        verify.stop(r)
        return verify.status(r)
    return await _call(run)


@router.post("/api/code/verify/fix")
async def verify_fix(body: VerifyFixIn):
    """Send the output of the failed verification to the session that works in this folder."""
    from .. import verify
    from ..sessions import service
    from ..sessions.service import SessionError

    def run():
        _meta(body.session)
        text = verify.failure_message(codediff.checked_repo(body.repo))
        try:
            service.send_message(body.session, text, source="system")
        except SessionError as e:
            raise GitError(e.status, e.code, e.message) from None
        return {"session": body.session}
    return await _call(run)


# ---- the merge gate of a repository (maxxing/gate.py) ---------------------------------------------------------

class GateIn(BaseModel):
    repo: Optional[str] = None             # github:owner/name + number: a pull request
    number: Optional[int] = None
    session: Optional[str] = None          # or the separate copy of a session, merged here


def _gate_target(repo: str | None, number: int | None, session: str | None, fresh: bool = False):
    from .. import gate
    if session:
        return gate.copy_target(_meta(session))
    if not (repo or "").startswith("github:") or number is None:
        raise GitError(400, "bad_target", "a pull request (github:owner/name, number) or a session")
    return gate.pr_target(repo[7:], number, fresh)


@router.get("/api/code/gate")
async def gate_status(repo: Optional[str] = None, number: Optional[int] = None, session: Optional[str] = None):
    """What the merge of this pull request (or of this session's copy) waits for; `{active: false}` when its
    repository does not hold its merges."""
    from .. import gate
    return await _call(lambda: gate.status(_gate_target(repo, number, session)))


@router.post("/api/code/gate/review")
async def gate_review(body: GateIn):
    from .. import gate

    def run():
        t = _gate_target(body.repo, body.number, body.session, fresh=True)
        if t is None:
            raise GitError(409, "gate_off", "this repository does not hold its merges")
        s = gate.start_review(t)
        return {**gate.status(t), "started": s["id"]}
    return await _call(run)


@router.post("/api/code/gate/verify")
async def gate_verify(body: GateIn):
    from .. import gate

    def run():
        t = _gate_target(body.repo, body.number, body.session, fresh=True)   # just pushed: the new head
        if t is None:
            raise GitError(409, "gate_off", "this repository does not hold its merges")
        gate.run_verify(t)
        return gate.status(t)
    return await _call(run)


# ---- Claude watches the pull request of its copy (maxxing/prwatch.py) ------------------------------------------

class WatchIn(BaseModel):
    on: bool


@router.put("/api/sessions/{sid}/copy/watch")
async def copy_watch(sid: str, body: WatchIn):
    from .. import bus, prwatch
    _meta(sid)

    def run():
        out = prwatch.set_watch(sid, body.on)
        bus.invalidate("sessions")
        return out
    return await _call(run)


_watch_task: Optional[asyncio.Task] = None


async def _watch_loop() -> None:
    from .. import gate, prwatch, taskflow
    while True:
        await asyncio.sleep(prwatch.INTERVAL)
        # the tasks follow the pull request of their session; a commit that answers a review is reviewed again
        for scan in (prwatch.scan, taskflow.scan, gate.scan):
            try:
                await asyncio.to_thread(scan)
            except Exception:
                log.exception("pull request watch failed")


async def startup() -> None:
    """MAXXING_PRWATCH_LOOP=0 turns the watch off (tests call prwatch.scan themselves)."""
    global _watch_task
    import os
    if os.environ.get("MAXXING_PRWATCH_LOOP", "1") != "0":
        _watch_task = asyncio.create_task(_watch_loop())


async def shutdown() -> None:
    if _watch_task:
        _watch_task.cancel()
        with contextlib.suppress(asyncio.CancelledError, Exception):
            await _watch_task
