"""Read-only view of git repositories: the local clones under the files root, and the GitHub account of the vault
key GITHUB_TOKEN (or GH_TOKEN). Feeds the ```git blocks of the chat and the catalog extension `git`.

Local: `local_repos()` walks the files root (depth <= MAX_DEPTH, PRUNE skipped, a repository's own tree not
descended into) and summarises each clone (branch, ahead/behind, changed files, origin -> GitHub "owner/name").
`graph(path)` / `commit(path, sha)` run fixed `git` commands (no shell, no prompt, no optional locks, 10 s); a path
is only accepted when it is a repository inside the files root.
GitHub: `github_repos()` (every account behind the server's GitHub tokens - any vault key holding one, plus the
backup's - merged, best right per repository; each repository call then uses a token that sees it), `github_graph(full_name)`
(default branch + the most recent other branches merged into one history), `github_commit`, `github_pulls`.

A graph is {"repo": {...}, "commits": [{sha, parents, refs:[{name, kind: head|branch|remote|tag}], author, date,
subject}], "truncated": bool}; commits come newest first, children before parents (the UI draws the lanes).
"""
from __future__ import annotations

import calendar
import errno
import hashlib
import json
import logging
import os
import re
import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import urlsplit
from typing import Any

import httpx

from . import config
from .gitsafe import EMPTY_TREE, SAFE_GIT, GitError, _filter_overrides  # noqa: F401  (re-exported)

log = logging.getLogger("maxxing.git")

MAX_DEPTH = 6
MAX_DIRS = 40_000                     # walk budget: a huge tree never stalls the listing
GIT_TIMEOUT = 10
DEFAULT_LIMIT = 200
MAX_LIMIT = 1000
CACHE_S = 60
PRUNE = {"node_modules", "__pycache__", "venv", "site-packages", "dist", "build", "target", "vendor", "proc", "sys",
         "snap", "attachments", "trash"}
# throwaway places: a test repository left under one is found (a pull request's session, the photos' cleanup) but is
# not a project, so the Git page does not list it; its graph still opens by its path
THROWAWAY = {"tmp", "temp", "scratch"}
SHA_RE = re.compile(r"\A[0-9a-fA-F]{4,40}\Z")
FULL_NAME_RE = re.compile(r"^[A-Za-z0-9_.-]{1,100}/[A-Za-z0-9_.-]{1,100}\Z")
GH_PATH_RE = re.compile(r"/*([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+?)(?:\.git)?/?")
SCP_REMOTE_RE = re.compile(r"(?:[^@/:]+@)?([^/:]+):(.*)")
GH_HOSTS = ("github.com", "www.github.com")
TOKEN_KEYS = ("GITHUB_TOKEN", "GH_TOKEN")
SEP = "\x00"              # field separator of our git log formats (written %x00): git keeps \x1f in names
FMT_SEP = "%x00"
SUBJECT_MAX = 500           # a subject or author name longer than this is cut (a 1 MB subject would weigh on every graph)
MESSAGE_MAX = 50_000        # same for the message of the commit detail
MAX_BRANCHES = 20
RENAMES_MAX_FILES = 2000    # commit detail: a commit touching more files is listed without rename detection (7 s at 100k)


def _clip(text: str, n: int) -> str:
    return text if len(text) <= n else text[:n] + "…"


_lock = threading.Lock()
_cache: dict[str, tuple[float, Any]] = {}
_building: dict[str, threading.Lock] = {}


def _cached(key: str, fn, refresh: bool = False):
    """60 s cache. Expired: the old value is returned at once and rebuilt in the background (the page never waits
    for 48 repositories x 3 git calls); `refresh` rebuilds now. One build at a time per key."""
    with _lock:
        hit = _cache.get(key)
        build_lock = _building.setdefault(key, threading.Lock())
    if hit and not refresh:
        if time.time() - hit[0] >= CACHE_S and build_lock.acquire(blocking=False):
            def rebuild() -> None:
                try:
                    val = fn()
                    with _lock:
                        _cache[key] = (time.time(), val)
                except Exception:  # noqa: BLE001 - the old value stays; the next call tries again
                    log.warning("git: background refresh of %s failed", key, exc_info=True)
                finally:
                    build_lock.release()
            threading.Thread(target=rebuild, daemon=True, name=f"git-{key[:20]}").start()
        return hit[1]
    with build_lock:
        with _lock:
            hit2 = _cache.get(key)
        if hit2 and hit2 is not hit and time.time() - hit2[0] < CACHE_S:
            return hit2[1]                                  # built by another thread while this one waited
        val = fn()
        with _lock:
            _cache[key] = (time.time(), val)
        return val


def clear_cache() -> None:
    _failed_logs.clear()
    with _lock:
        _cache.clear()
        _graphs.clear()
        _summaries.clear()
        _git_files.clear()
        _access.clear()
        _commits.clear()


# ---- local repositories ---------------------------------------------------------------------
def _root() -> Path:
    return config.files_root()


def _git(repo: Path, *args: str, timeout: int = GIT_TIMEOUT) -> str:
    # no `safe.directory=*`: git's own check refuses a repository owned by another user (CVE-2022-24765)
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0", "GIT_OPTIONAL_LOCKS": "0", "LC_ALL": "C", "GIT_PAGER": "cat",
           "GIT_CONFIG_NOSYSTEM": "1", "GIT_EXTERNAL_DIFF": "",
           "GIT_ATTR_SOURCE": EMPTY_TREE}
    try:
        env.update(_filter_overrides(repo))
        r = subprocess.run(["git", *SAFE_GIT, "-C", str(repo), *args],
                           capture_output=True, text=True, timeout=timeout, env=env, errors="replace")
    except FileNotFoundError:
        raise GitError(500, "no_git", "git is not installed on this server") from None
    except ValueError:                                 # a NUL byte in an argument
        raise GitError(400, "bad_argument", "a git argument contains a NUL byte") from None
    except subprocess.TimeoutExpired:
        raise GitError(504, "git_timeout", f"git {args[0]} took more than {timeout} s") from None
    if r.returncode != 0:
        raise GitError(400, "git_failed", (r.stderr.strip().splitlines() or ["git failed"])[-1][:300])
    return r.stdout


def _is_repo(d: Path) -> bool:
    try:
        return (d / ".git").exists()
    except OSError as e:
        if e.errno != errno.ENAMETOOLONG:                 # e.g. an unreadable .git: an error, not "no repository"
            raise
        return False                                      # a name longer than the system allows: not a repository


def _marker(d: Path) -> bool:
    """A `.git` that is a file without `gitdir:` (uv leaves an empty one in its cache, so that tools stop looking for
    a repository above): a marker, not a repository."""
    git = d / ".git"
    try:
        if not git.is_file():
            return False
        with git.open("rb") as f:
            return not f.read(64).lstrip().startswith(b"gitdir:")
    except OSError:
        return False


def _walk(root: Path) -> list[Path]:
    found: list[Path] = []
    budget = MAX_DIRS
    stack = [(root, 0)]
    while stack and budget > 0:
        d, depth = stack.pop()
        budget -= 1
        if _is_repo(d):
            if not _marker(d):
                found.append(d)
            continue                                     # a clone's own tree is not searched for more clones
        if depth >= MAX_DEPTH:
            continue
        try:
            stack.extend((Path(e.path), depth + 1) for e in os.scandir(d) if e.is_dir(follow_symlinks=False)
                         and not e.name.startswith(".") and e.name not in PRUNE)
        except OSError:
            continue
    return sorted(found)


def github_name(remote: str) -> str | None:
    """owner/repo of a remote on github.com itself (URL or scp form `git@github.com:o/r`), else None."""
    remote = remote.strip()
    if "://" in remote:
        try:
            u = urlsplit(remote)
            host, path = u.hostname or "", u.path
        except ValueError:                             # "http://[foo/x": a bad remote must not break the repo list
            return None
    else:
        m = SCP_REMOTE_RE.fullmatch(remote)
        if not m:
            return None
        host, path = m.group(1).lower(), m.group(2)
    m = GH_PATH_RE.fullmatch(path) if host in GH_HOSTS else None
    return f"{m.group(1)}/{m.group(2)}" if m else None


def summary(repo: Path) -> dict:
    """Branch, upstream, ahead/behind, changed files, last commit and GitHub name of one clone."""
    out: dict[str, Any] = {"path": str(repo), "name": repo.name, "branch": None, "upstream": None, "ahead": 0,
                           "behind": 0, "changed": 0, "untracked": 0, "last_commit": None, "last_subject": "",
                           "remote": None, "github": None, "error": None}
    try:
        st = _git(repo, "status", "--porcelain=v1", "--branch", "--untracked-files=normal")
        lines = st.splitlines()
        head = lines[0][3:] if lines and lines[0].startswith("## ") else ""
        m = re.match(r"(?:No commits yet on |Initial commit on )?([^.\s]+(?:\.[^.\s]+)*?)(?:\.\.\.(\S+))?(?: \[(.*)\])?$", head)
        if head.startswith("HEAD (no branch)"):
            out["branch"] = None
        elif m:
            out["branch"], out["upstream"] = m.group(1), m.group(2)
            for part in (m.group(3) or "").split(", "):
                if part.startswith("ahead "):
                    out["ahead"] = int(part[6:])
                elif part.startswith("behind "):
                    out["behind"] = int(part[7:])
        for ln in lines[1:]:
            if ln.startswith("??"):
                out["untracked"] += 1
            elif ln.strip():
                out["changed"] += 1
        try:
            last = _git(repo, "log", "-1", "--no-show-signature", f"--format=%ct{FMT_SEP}%s").strip()
            if last:
                ts, subj = last.split(SEP, 1)
                out["last_commit"], out["last_subject"] = int(ts), _clip(subj, SUBJECT_MAX)
        except GitError:
            pass                                          # empty repository
        try:
            remote = _git(repo, "config", "--get", "remote.origin.url").strip()
            # never show credentials embedded in a remote URL
            out["remote"] = re.sub(r"//[^/]*@", "//", remote)
            out["github"] = github_name(remote)
        except GitError:
            pass
    except GitError as e:
        out["error"] = e.message
    return out


def _main_clone(d: Path) -> Path | None:
    """The clone a linked worktree belongs to (`.git` file -> `<clone>/.git/worktrees/<name>`), else None."""
    git = d / ".git"
    if not git.is_file():
        return None
    try:
        with git.open("rb") as f:                         # a .git file is one line: never read a huge one whole
            line = f.read(4096).decode(errors="replace").strip()
    except OSError:
        return None
    if not line.startswith("gitdir:"):
        return None
    gd = Path(line[7:].strip())
    gd = gd if gd.is_absolute() else (d / gd)
    if gd.parent.name != "worktrees" or gd.parent.parent.name != ".git":
        return None                                       # a submodule or a separate git dir: a repository of its own
    return gd.parent.parent.parent.resolve()


def local_repos(refresh: bool = False) -> list[dict]:
    """One entry per repository: the extra worktrees of a clone (one folder per branch) are counted on the clone
    (`worktrees`), not listed as repositories of their own. A worktree whose clone is not under the files root
    stays listed."""
    def build():
        found = _walk(_root())
        listed = {p.resolve() for p in found}
        worktrees: dict[Path, int] = {}
        repos = []
        for p in found:
            main = _main_clone(p)
            if main is not None and main in listed:
                worktrees[main] = worktrees.get(main, 0) + 1
            else:
                repos.append(p)
        with ThreadPoolExecutor(max_workers=8) as ex:
            items = list(ex.map(summary, repos))
        for it in items:
            it["worktrees"] = worktrees.get(Path(it["path"]).resolve(), 0)
        return sorted(items, key=lambda r: -(r["last_commit"] or 0))
    return _cached("local", build, refresh)


def resolve(path: str) -> Path:
    """A repository path given by the UI or a chat block: must be a clone inside the files root."""
    if not path or "\x00" in path:
        raise GitError(400, "bad_path", "repository path required")
    try:
        p = Path(path).expanduser()
    except RuntimeError:                                  # ~user that does not exist
        raise GitError(400, "bad_path", f"unknown home folder in {path}") from None
    if not p.is_absolute():
        p = _root() / p
    try:
        p = p.resolve()
        root = _root().resolve()
    except (OSError, RuntimeError):                       # RuntimeError: a symlink loop (Python < 3.13)
        raise GitError(404, "not_found", f"no repository at {path}") from None
    if p != root and root not in p.parents:
        raise GitError(403, "outside_root", f"{path} is outside the files root ({root})")
    while not _is_repo(p):                                # a folder inside a clone: use the clone
        if p == root or p.parent == p:
            raise GitError(404, "not_a_repo", f"{path} is not inside a git repository")
        p = p.parent
    # a .git file ("gitdir: /elsewhere") or a worktree points git at another folder: it must be inside the root too
    try:
        dirs = _git(p, "rev-parse", "--path-format=absolute", "--absolute-git-dir", "--git-common-dir").splitlines()
        inside = all(d and (Path(d).resolve() == root or root in Path(d).resolve().parents) for d in dirs)
    except (OSError, RuntimeError):
        inside = False
    if not inside:
        raise GitError(403, "outside_root", f"the git folder of {path} is outside the files root ({root})")
    return p


def _refs(deco: str) -> list[dict]:
    """%D with --decorate=full ("HEAD -> refs/heads/main, refs/remotes/origin/main, tag: refs/tags/v1")."""
    refs = []
    for r in (x.strip() for x in deco.split(",") if x.strip()):
        current = r.startswith("HEAD -> ")
        if current:
            refs.append({"name": "HEAD", "kind": "head"})
            r = r[8:]
        if r == "HEAD":
            refs.append({"name": "HEAD", "kind": "head"})
        elif r.startswith("tag: refs/tags/"):
            refs.append({"name": r[15:], "kind": "tag"})
        elif r.startswith("refs/heads/"):
            refs.append({"name": r[11:], "kind": "branch", **({"current": True} if current else {})})
        elif r.startswith("refs/remotes/") and not r.endswith("/HEAD"):
            refs.append({"name": r[13:], "kind": "remote"})
    return refs


GRAPH_CACHE_MAX = 32
_graphs: dict[tuple, list[dict]] = {}      # (repo, limit, selection, refs fingerprint) -> commits (newest used last)
_summaries: dict[tuple, tuple[float, dict]] = {}   # same keys + config -> (when, summary): the changed files, for CACHE_S


_git_files: dict[str, tuple[Path, Path]] = {}   # repo -> (shallow, config): where git keeps them (a worktree shares them)


def _stamps(repo: Path) -> tuple:
    """Size and mtime of the files that change a graph or a summary without moving a ref: `shallow` (a fetch
    --unshallow or --deepen brings older commits) and `config` (a new remote URL, a new upstream)."""
    paths = _git_files.get(str(repo))
    if paths is None:
        try:
            out = _git(repo, "rev-parse", "--git-path", "shallow", "--git-path", "config").splitlines()
        except GitError:
            return ()
        if len(out) != 2:
            return ()
        paths = (repo / out[0], repo / out[1])
        if len(_git_files) > 256:
            _git_files.clear()
        _git_files[str(repo)] = paths
    stamps = []
    for f in paths:
        try:
            st = f.stat()
            stamps.append((st.st_mtime_ns, st.st_size))
        except OSError:
            stamps.append(None)
    return tuple(stamps)


def graph(path: str, limit: int = DEFAULT_LIMIT, branches: list[str] | None = None) -> dict:
    repo = resolve(path)
    limit = max(1, min(MAX_LIMIT, int(limit or DEFAULT_LIMIT)))
    # Same refs (and HEAD) as last time: same graph. The refs list is one cheap call; the log is the walk.
    try:
        prints = _git(repo, "for-each-ref", "--format=%(HEAD)%(objectname) %(refname)")
    except GitError:
        prints = None
    if branches:
        # a branch or remote branch is found in the refs list; anything else (a tag, a sha, HEAD~2) asks git
        known = set()
        for ln in (prints or "").splitlines():
            name = ln.rpartition(" ")[2]
            for pre in ("refs/heads/", "refs/remotes/"):
                if name.startswith(pre):
                    known.add(name[len(pre):])
        refs = []
        for b in branches[:MAX_BRANCHES]:
            b = b.strip()
            if not b or b.startswith("-") or ".." in b or "\0" in b:
                continue
            for cand in (b, f"origin/{b}"):
                if cand in known:
                    refs.append(cand)
                    continue
                if cand != b and prints is not None:    # origin/<b> is a remote branch or nothing
                    continue
                try:
                    _git(repo, "rev-parse", "--verify", "--quiet", cand + "^{commit}")
                    refs.append(cand)
                except GitError:
                    pass
        if not refs:
            raise GitError(404, "no_branch", f"none of these branches exist: {', '.join(branches)}")
        sel = refs
    else:
        sel = ["--branches", "--remotes", "--tags"]
    head = ""
    try:  # an unborn HEAD (empty repository, `checkout --orphan`) is not a revision git log accepts
        head = _git(repo, "rev-parse", "--verify", "--quiet", "HEAD^{commit}").strip()
        if not branches:
            sel.append("HEAD")
    except GitError:
        pass
    stamps = _stamps(repo)
    key = ((str(repo), limit, tuple(sel), head, hashlib.sha1(prints.encode()).hexdigest(), stamps[:1])
           if prints is not None else None)
    with _lock:
        commits = _graphs.pop(key, None) if key else None
        if commits is not None:
            _graphs[key] = commits
    if commits is None:
        commits = _log_graph(repo, sel, limit)
        if key:
            with _lock:
                _graphs[key] = commits
                while len(_graphs) > GRAPH_CACHE_MAX:
                    del _graphs[next(iter(_graphs))]
    truncated = len(commits) > limit
    skey = key and (*key, stamps[1:])                # the remote URL and the upstream live in the config
    with _lock:
        hit = _summaries.get(skey) if skey else None
    if hit and time.time() - hit[0] < CACHE_S:     # same refs, HEAD and config: only the uncommitted files may be older
        s = hit[1]
    else:
        s = summary(repo)
        if skey and not s.get("error"):
            with _lock:
                _summaries.pop(skey, None)
                _summaries[skey] = (time.time(), s)
                while len(_summaries) > GRAPH_CACHE_MAX:
                    del _summaries[next(iter(_summaries))]
    return {"repo": {**s, "kind": "local", "id": str(repo)}, "commits": commits[:limit], "truncated": truncated}


def _log_graph(repo: Path, sel: list[str], limit: int) -> list[dict]:
    """The limit + 1 newest commits, a child always before its parents. Not `--topo-order`: it loads the whole
    history before printing the first line (4 s on 600k commits without a commit-graph file); _topo on what the
    plain walk returns gives the same rule."""
    try:
        raw = _git(repo, "log", "--no-show-signature", *sel, "--decorate=full", f"-n{limit + 1}",
                   f"--format=%H{FMT_SEP}%P{FMT_SEP}%D{FMT_SEP}%an{FMT_SEP}%ct{FMT_SEP}%s", "--decorate-refs-exclude=refs/stash",
                   "--")  # refs only: a file named like a branch must not make them ambiguous
    except GitError as e:
        if any(m in e.message for m in ("does not have any commits", "bad default revision", "unknown revision")):
            raw = ""
        else:
            raise
    commits = []
    for ln in raw.split("\n"):                    # not splitlines(): \x1c-\x1e or \x85 in a subject are not line ends
        parts = ln.split(SEP)
        if len(parts) < 6:
            continue
        sha, parents, deco, author, ts = parts[:5]
        subject = SEP.join(parts[5:])
        commits.append({"sha": sha, "parents": parents.split(), "refs": _refs(deco), "author": _clip(author, SUBJECT_MAX),
                        "date": int(ts) if ts.isdecimal() and ts.isascii() else 0, "subject": _clip(subject, SUBJECT_MAX)})
    return _topo(commits)


def _object_commit(repo: Path, prefix: str) -> str:
    """The commit of the one object whose id starts with `prefix` (an annotated tag gives the commit it points to)."""
    out = set()
    for obj in _git(repo, "rev-parse", "--disambiguate=" + prefix).split():
        try:
            out.add(_git(repo, "rev-parse", "--verify", "--quiet", obj + "^{commit}").strip())
        except GitError:
            pass                                          # a tree or blob
    if len(out) != 1:
        raise GitError(404, "no_commit", "no such commit")
    return out.pop()


_commits: dict[tuple[str, str], dict] = {}   # (repo, full sha) -> detail: a commit never changes (newest used last)
COMMIT_CACHE_MAX = 64


def commit(path: str, sha: str) -> dict:
    repo = resolve(path)
    if not SHA_RE.match(sha or ""):
        raise GitError(400, "bad_sha", "invalid commit id")
    try:  # a tree, blob or annotated tag id would be "shown" as raw content with an empty author
        found = _git(repo, "rev-parse", "--verify", "--quiet", sha + "^{commit}").strip()
        if not found.startswith(sha.lower()):     # a branch or tag named like the id won: look the id itself up
            found = _object_commit(repo, sha.lower())
    except GitError:
        raise GitError(404, "no_commit", "no such commit") from None
    sha = found
    key = (str(repo), sha, _stamps(repo)[:1])     # a fetch --unshallow gives a boundary commit its parents
    with _lock:
        hit = _commits.pop(key, None)
        if hit is not None:
            _commits[key] = hit
            return hit
    head = _git(repo, "show", "-s", "--no-show-signature", f"--format=%H{FMT_SEP}%P{FMT_SEP}%an{FMT_SEP}%ae{FMT_SEP}%ct{FMT_SEP}%B", sha)
    h, parents, an, ae, ct, body = (head.split(SEP, 5) + [""] * 6)[:6]
    files = []
    show = ("show", "--no-show-signature", "--no-ext-diff", "--no-textconv", "--format=", "--numstat",
            "--diff-merges=first-parent")
    # count the files from the trees alone (--raw reads no content), then diff the contents once
    raw = _git(repo, *(a for a in show if a != "--numstat"), "--raw", "--no-renames", sha)
    small = raw.count("\n") <= RENAMES_MAX_FILES  # rename detection pairs every file: only on a commit of normal size
    stat = _git(repo, *show, "-M" if small else "--no-renames", sha)
    for ln in stat.splitlines():
        cols = ln.split("\t")
        if len(cols) == 3:
            add, rem, name = cols
            files.append({"path": name, "additions": int(add) if add.isdigit() else None,
                          "deletions": int(rem) if rem.isdigit() else None})
    out = {"sha": h, "parents": parents.split(), "author": an, "email": ae,
           "date": int(ct) if ct.isdecimal() and ct.isascii() else 0,
           "message": _clip(body.strip(), MESSAGE_MAX), "files": files[:300], "files_total": len(files)}
    with _lock:
        _commits[key] = out
        while len(_commits) > COMMIT_CACHE_MAX:
            del _commits[next(iter(_commits))]
    return out


# ---- GitHub -------------------------------------------------------------------------------
def github_api() -> str:
    return os.environ.get("MAXXING_GITHUB_API", "https://api.github.com").rstrip("/")


GH_TOKEN_RE = re.compile(r"^(ghp_|gho_|ghu_|ghs_|ghr_|github_pat_)[A-Za-z0-9_]{20,}$")
PERM_RANK = {"admin": 5, "maintain": 4, "push": 3, "triage": 2, "pull": 1, "none": 0}
_access: dict[str, list[str]] = {}            # "owner/name" (lower) -> token values that see it, best right first


def tokens() -> list[tuple[str, str]]:
    """Every GitHub token the server knows, as (label, value): the vault keys whose value looks like a GitHub token
    (whatever their name), GITHUB_TOKEN / GH_TOKEN whatever their format, and the memory backup's token. A value
    present under several names counts once (first name)."""
    from . import vault
    out: list[tuple[str, str]] = []
    seen: set[str] = set()

    def add(label: str, value: str | None) -> None:
        v = (value or "").strip()
        if v and v not in seen:
            seen.add(v)
            out.append((label, v))
    entries = vault._vault()
    for k in TOKEN_KEYS:
        add(k, (entries.get(k) or {}).get("value"))
    for k in sorted(entries):
        if GH_TOKEN_RE.match((entries[k].get("value") or "").strip()):
            add(k, entries[k]["value"])
    add("backup", config.get_secret("github_token"))
    return out


_http: httpx.Client | None = None


def _client() -> httpx.Client:
    """One connection pool for every GitHub call (a graph makes up to 15: no new TLS handshake each)."""
    global _http
    with _lock:
        if _http is None:
            _http = httpx.Client(timeout=15, follow_redirects=True,
                                  limits=httpx.Limits(max_connections=16))
        return _http


def _no_token() -> GitError:
    return GitError(400, "no_token", "add a GitHub token as GITHUB_TOKEN in Settings -> Keys")


def _headers(tok: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {tok}", "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28", "User-Agent": "harness-maxxing"}


def _gh(path: str, params: dict | None = None, tok: str | None = None) -> Any:
    if not tok:
        raise _no_token()
    try:
        r = _client().get(github_api() + path, headers=_headers(tok), params=params)
    except httpx.HTTPError as e:
        raise GitError(502, "github_unreachable", f"GitHub unreachable: {type(e).__name__}") from None
    if r.status_code == 401:
        # 502, not 401: a 401 from our API means "signed out" and sends the UI back to the sign-in page
        raise GitError(502, "bad_token", "GitHub refused the token (expired or revoked?)")
    if r.status_code in (403, 429) and (r.headers.get("x-ratelimit-remaining") == "0" or r.headers.get("retry-after")):
        raise GitError(429, "rate_limited", "GitHub rate limit reached - try again in a few minutes")
    if r.status_code in (403, 404):
        raise GitError(404, "not_found", "not found on GitHub (or no token has access)")
    if r.status_code >= 300:                              # a redirect not followed is not the data asked for
        msg = ""
        try:
            j = r.json()
            msg = j.get("message", "") if isinstance(j, dict) else ""
        except ValueError:
            pass
        raise GitError(502, "github_error", f"GitHub {r.status_code}: {msg}"[:300])
    try:
        return r.json()
    except ValueError:
        raise GitError(502, "github_error", "GitHub sent an unreadable answer") from None


def _perm(p: dict | None) -> str:
    return next((k for k in ("admin", "maintain", "push", "triage", "pull") if (p or {}).get(k)), "none")


def _one_token(label: str, tok: str) -> dict:
    try:
        me = _gh("/user", tok=tok)
        if not isinstance(me, dict):
            raise GitError(502, "github_error", "GitHub sent an unexpected answer")
        repos: list[dict] = []
        for page in range(1, 6):
            batch = _gh("/user/repos", {"per_page": 100, "page": page, "sort": "pushed",
                                        "affiliation": "owner,collaborator,organization_member"}, tok)
            if not isinstance(batch, list):
                break
            # an entry without the fields the page needs is skipped, not a 500 for every account
            repos += [r for r in batch if isinstance(r, dict) and isinstance(r.get("full_name"), str)
                      and isinstance(r.get("owner"), dict) and r["owner"].get("login") and r.get("name")]
            if len(batch) < 100:
                break
        return {"label": label, "tok": tok, "me": me, "repos": repos, "error": None}
    except GitError as e:
        return {"label": label, "tok": tok, "me": None, "repos": [], "error": e.message}
    except (KeyError, TypeError, AttributeError):                # an odd answer: this key only, not the whole page
        return {"label": label, "tok": tok, "me": None, "repos": [], "error": "GitHub sent an unexpected answer"}


def github_repos(refresh: bool = False) -> dict:
    """Every account behind the server's GitHub tokens, merged:
    {connected, login, accounts:[{login, name, avatar, keys:[label], repos}], errors:[{key, error}], error,
     repos:[{full_name, owner, name, private, permission (best of the tokens), keys:[label], ...}]}.
    Token values never leave the server: only their key names."""
    toks = tokens()
    if not toks:
        return {"connected": False, "login": None, "accounts": [], "errors": [], "repos": [], "error": None}

    def build():
        with ThreadPoolExecutor(max_workers=6) as ex:
            results = list(ex.map(lambda t: _one_token(*t), toks))
        accounts: dict[str, dict] = {}
        repos: dict[str, dict] = {}
        access: dict[str, list[tuple[int, str]]] = {}
        for res in results:
            if res["error"]:
                continue
            me = res["me"]
            acc = accounts.setdefault(me.get("login") or "?", {"login": me.get("login"), "name": me.get("name"),
                                                               "avatar": me.get("avatar_url"), "keys": [], "repos": 0})
            acc["keys"].append(res["label"])
            for r in res["repos"]:
                perm = _perm(r.get("permissions"))
                key = r["full_name"].lower()
                access.setdefault(key, []).append((PERM_RANK[perm], res["tok"]))
                cur = repos.get(key)
                if cur is None:
                    cur = repos[key] = {
                        "full_name": r["full_name"], "owner": r["owner"]["login"], "name": r["name"],
                        "description": r.get("description") or "", "private": bool(r.get("private")),
                        "fork": bool(r.get("fork")), "archived": bool(r.get("archived")), "permission": perm,
                        "default_branch": r.get("default_branch"), "pushed_at": r.get("pushed_at"),
                        "url": r.get("html_url"), "language": r.get("language"),
                        "stars": r.get("stargazers_count", 0), "open_issues": r.get("open_issues_count", 0),
                        "keys": [], "accounts": []}
                elif PERM_RANK[perm] > PERM_RANK[cur["permission"]]:
                    cur["permission"] = perm
                if res["label"] not in cur["keys"]:
                    cur["keys"].append(res["label"])
                if me.get("login") not in cur["accounts"]:
                    cur["accounts"].append(me.get("login"))
        for acc in accounts.values():
            acc["repos"] = sum(1 for r in repos.values() if acc["login"] in r["accounts"])
        with _lock:
            _access.clear()
            _access.update({k: [t for _, t in sorted(v, key=lambda x: -x[0])] for k, v in access.items()})
        errors = [{"key": r["label"], "error": r["error"]} for r in results if r["error"]]
        ordered = sorted(repos.values(), key=lambda r: r.get("pushed_at") or "", reverse=True)
        accs = sorted(accounts.values(), key=lambda a: -a["repos"])
        return {"connected": True, "login": accs[0]["login"] if accs else None, "accounts": accs, "errors": errors,
                "error": errors[0]["error"] if errors and not accs else None, "repos": ordered}
    return _cached("github", build, refresh)


def _repo_tokens(full: str) -> list[str]:
    """Tokens to try for one repository: those that listed it (best right first), then the others."""
    current = [t for _, t in tokens()]
    with _lock:
        known = [t for t in _access.get(full.lower(), []) if t in current]    # a key removed from the vault: gone
    if not known:                                       # only then re-list the accounts (not on every commit click)
        github_repos()
        with _lock:
            known = [t for t in _access.get(full.lower(), []) if t in current]
    return known + [t for t in current if t not in known]


def _gh_repo(full: str, path: str, params: dict | None = None) -> Any:
    """GET a repository URL with the first token that has access to it."""
    toks = _repo_tokens(full)
    if not toks:
        raise _no_token()
    last: GitError | None = None
    for tok in toks:
        try:
            return _gh(path, params, tok)
        except GitError as e:
            if e.code not in ("not_found", "bad_token"):
                raise
            if last is None or e.code == "not_found":          # "not found" says more than one refused token
                last = e
    raise last  # type: ignore[misc]


def _full(full_name: str) -> str:
    if not FULL_NAME_RE.match(full_name or "") or any(part in (".", "..") for part in full_name.split("/")):
        raise GitError(400, "bad_repo", "expected owner/name")
    return full_name


def _ts(iso: str | None) -> int:
    if not iso:
        return 0
    try:
        return calendar.timegm(time.strptime(iso.replace("Z", "")[:19], "%Y-%m-%dT%H:%M:%S"))
    except ValueError:
        return 0


def github_graph(full_name: str, limit: int = DEFAULT_LIMIT, branches: list[str] | None = None,
                 max_branches: int = 12) -> dict:
    """History of the default branch (and the most recent other branches) merged into one graph."""
    full = _full(full_name)
    limit = max(1, min(MAX_LIMIT, int(limit or DEFAULT_LIMIT)))
    info = _gh_repo(full, f"/repos/{full}")
    default = info.get("default_branch") or "main"
    all_b = _gh_repo(full, f"/repos/{full}/branches", {"per_page": 100})
    heads = {b["name"]: b["commit"]["sha"] for b in all_b}
    if branches:
        wanted = [b for b in (x.strip() for x in branches) if b in heads]
        if not wanted:
            raise GitError(404, "no_branch", f"none of these branches exist: {', '.join(branches)}")
    else:
        wanted = [default] + [b for b in heads if b != default]
    wanted = wanted[: max_branches + 1]

    deeper = []                                           # the default branch has more history than what was read

    def fetch(b: str) -> list[dict]:
        if b != default:
            return _gh_repo(full, f"/repos/{full}/commits", {"sha": b, "per_page": min(40, limit)})
        per, got = min(100, limit), []                    # the main history: as far as the limit asks, a page at a time
        for page in range(1, -(-limit // per) + 1):
            batch = _gh_repo(full, f"/repos/{full}/commits", {"sha": b, "per_page": per, "page": page})
            got += batch if isinstance(batch, list) else []
            if not isinstance(batch, list) or len(batch) < per:
                return got
        deeper.append(True)
        return got

    with ThreadPoolExecutor(max_workers=6) as ex:
        lists = list(ex.map(fetch, wanted))
    by_sha: dict[str, dict] = {}
    for lst in lists:
        for c in lst:
            if c["sha"] in by_sha:
                continue
            cm = c.get("commit") or {}
            by_sha[c["sha"]] = {"sha": c["sha"], "parents": [p["sha"] for p in c.get("parents") or []], "refs": [],
                                "author": ((cm.get("author") or {}).get("name") or (c.get("author") or {}).get("login") or ""),
                                "date": _ts((cm.get("committer") or cm.get("author") or {}).get("date")),
                                "subject": _clip((cm.get("message") or "").split("\n", 1)[0], SUBJECT_MAX)}
    for b, sha in heads.items():
        if sha in by_sha:
            by_sha[sha]["refs"].append({"name": b, "kind": "branch", **({"current": True} if b == default else {})})
    commits = _topo(list(by_sha.values()))
    tip_count = len(commits)
    s = {"kind": "github", "id": f"github:{full}", "name": info.get("name"), "path": None, "github": full,
         "branch": default, "private": bool(info.get("private")), "permission": _perm(info.get("permissions")),
         "url": info.get("html_url"), "description": info.get("description") or "",
         "branches": len(heads), "branches_shown": len(wanted)}
    return {"repo": s, "commits": commits[:limit], "truncated": tip_count > limit or len(heads) > len(wanted) or bool(deeper)}


def _topo(commits: list[dict]) -> list[dict]:
    """Newest first, a commit always before its parents (dates alone can disagree); equal dates keep the given order."""
    by = {c["sha"]: c for c in commits}
    pos = {c["sha"]: -i for i, c in enumerate(commits)}
    children: dict[str, int] = {c["sha"]: 0 for c in commits}
    for c in commits:
        for p in c["parents"]:
            if p in children:
                children[p] += 1
    ready = sorted((c for c in commits if children[c["sha"]] == 0), key=lambda c: (c["date"], pos[c["sha"]]))
    out = []
    while ready:
        c = ready.pop()                                   # newest available
        out.append(c)
        for p in c["parents"]:
            if p in children:
                children[p] -= 1
                if children[p] == 0:
                    ready.append(by[p])
                    ready.sort(key=lambda x: (x["date"], pos[x["sha"]]))
    return out


def github_commit(full_name: str, sha: str) -> dict:
    full = _full(full_name)
    if not SHA_RE.match(sha or ""):
        raise GitError(400, "bad_sha", "invalid commit id")
    c = _gh_repo(full, f"/repos/{full}/commits/{sha}")
    cm = c.get("commit") or {}
    files = [{"path": f.get("filename"), "additions": f.get("additions"), "deletions": f.get("deletions")}
             for f in c.get("files") or []]
    return {"sha": c["sha"], "parents": [p["sha"] for p in c.get("parents") or []],
            "author": (cm.get("author") or {}).get("name") or "", "email": (cm.get("author") or {}).get("email") or "",
            "date": _ts((cm.get("author") or {}).get("date")), "message": _clip((cm.get("message") or "").strip(), MESSAGE_MAX),
            "files": files[:300], "files_total": len(files), "url": c.get("html_url")}


OWN_ROLES = ("OWNER", "MEMBER", "COLLABORATOR")


def _my_logins() -> set[str]:
    """The GitHub logins behind the server's tokens (a pull request "waits for my review" when one is asked)."""
    try:
        accs = github_repos().get("accounts") or []
    except GitError:
        return set()
    return {str(a.get("login")).lower() for a in accs if isinstance(a, dict) and a.get("login")}


def github_pulls(full_name: str, state: str = "open") -> list[dict]:
    full = _full(full_name)
    if state not in ("open", "closed", "all"):
        raise GitError(400, "bad_state", "state: open | closed | all")
    mine = _my_logins()
    out = []
    for p in _gh_repo(full, f"/repos/{full}/pulls", {"state": state, "per_page": 30, "sort": "updated",
                                                     "direction": "desc"}):
        asked = {str(u.get("login")).lower() for u in p.get("requested_reviewers") or [] if isinstance(u, dict)}
        out.append({"number": p["number"], "title": p["title"], "author": (p.get("user") or {}).get("login"),
                    "head": (p.get("head") or {}).get("ref"), "base": (p.get("base") or {}).get("ref"),
                    "draft": bool(p.get("draft")), "url": p.get("html_url"), "updated": _ts(p.get("updated_at")),
                    "state": "merged" if p.get("merged_at") else p.get("state"),
                    "outside": (p.get("author_association") or "") not in OWN_ROLES,
                    "review_me": bool(asked & mine)})
    return out


# ---- one entry point for the UI and the extension -----------------------------------------
def any_graph(repo: str, limit: int = DEFAULT_LIMIT, branches: list[str] | None = None) -> dict:
    """`repo` = a local path, or `github:owner/name`."""
    if repo.startswith("github:"):
        return github_graph(repo[7:], limit, branches)
    return graph(repo, limit, branches)


def any_commit(repo: str, sha: str) -> dict:
    if repo.startswith("github:"):
        return github_commit(repo[7:], sha)
    return commit(repo, sha)


def _throwaway(p: Path, root: Path) -> bool:
    try:
        return any(part in THROWAWAY for part in p.relative_to(root).parts[:-1])
    except ValueError:
        return False


def overview(refresh: bool = False) -> dict:
    """Local clones + GitHub account; each GitHub repository lists its local clones."""
    root = _root()
    local = [r for r in local_repos(refresh) if not _throwaway(Path(r["path"]), root)]
    gh = github_repos(refresh)
    clones: dict[str, list[str]] = {}
    for r in local:
        if r["github"]:
            clones.setdefault(r["github"].lower(), []).append(r["path"])
    for r in gh["repos"]:
        r["local_paths"] = clones.get(r["full_name"].lower(), [])
    return {"root": str(root), "local": local, "github": gh}


# ---- Changes view (codediff): the pull request of a branch, and opening one ------------------------------------

def _gh_send(full: str, path: str, body: dict, method: str = "POST", ok_empty: bool = False) -> Any:
    """POST (PUT, PATCH) to a repository URL with the first token GitHub accepts for it (a read-only token gets
    403/404)."""
    toks = _repo_tokens(_full(full))
    if not toks:
        raise _no_token()
    last: GitError | None = None
    for tok in toks:
        try:
            r = _client().request(method, github_api() + path, headers=_headers(tok), json=body)
        except httpx.HTTPError as e:
            raise GitError(502, "github_unreachable", f"GitHub unreachable: {type(e).__name__}") from None
        try:
            msg = r.json()
        except (ValueError, RecursionError):
            msg = None
        if ok_empty and r.status_code in (200, 201, 202, 204):
            return msg if isinstance(msg, dict) else {}
        if r.status_code in (200, 201):
            if not isinstance(msg, dict):               # a proxy's HTML page, a list: never a 500
                raise GitError(502, "github_error", "GitHub sent an unreadable answer")
            return msg
        text = ""
        if isinstance(msg, dict):
            errs = msg.get("errors")
            text = str(msg.get("message") or "") + "".join(f" - {e.get('message', '')}" for e in
                                                           (errs if isinstance(errs, list) else []) if isinstance(e, dict))
        if r.status_code in (401, 403, 404):
            last = GitError(403, "no_write", "no GitHub token can write to this repository (Settings -> Keys)")
            continue
        if r.status_code in (405, 409):                 # merge refused (checks, conflict) / head moved
            raise GitError(409, "refused", f"GitHub: {text or r.status_code}"[:400])
        raise GitError(400 if r.status_code == 422 else 502, "github_error", f"GitHub {r.status_code}: {text}"[:400])
    raise last  # type: ignore[misc]


def open_pull(full: str, head: str, base: str, title: str, body: str, draft: bool = False) -> dict:
    p = _gh_send(full, f"/repos/{_full(full)}/pulls",
                 {"title": title[:250], "body": body[:60000], "head": head, "base": base, "draft": draft})
    return {"number": p.get("number"), "url": p.get("html_url"), "title": p.get("title"), "state": p.get("state"),
            "draft": bool(p.get("draft"))}


def _check_runs(full: str, sha: str) -> list:
    runs = _gh_repo(full, f"/repos/{full}/commits/{sha}/check-runs", {"per_page": 100})
    return runs.get("check_runs") or [] if isinstance(runs, dict) else []


def branch_status(full: str, branch: str, sha: str | None) -> dict:
    """The open pull request whose head is `branch` (or None), and the checks of `sha`."""
    full = _full(full)
    owner = full.split("/")[0]
    pr = None
    pulls = _gh_repo(full, f"/repos/{full}/pulls", {"state": "open", "head": f"{owner}:{branch}", "per_page": 1})
    if isinstance(pulls, list) and pulls:
        p = pulls[0]
        pr = {"number": p.get("number"), "url": p.get("html_url"), "title": p.get("title"),
              "draft": bool(p.get("draft")), "base": (p.get("base") or {}).get("ref")}
    merged = None if pr else merged_pull(full, branch)
    checks = None
    if sha and SHA_RE.match(sha):
        items = _checks(full, sha)                # check runs and commit statuses, as the PR view counts them
        if items:
            ok = sum(1 for c in items if c.get("conclusion") in ("success", "neutral", "skipped"))
            failed = sum(1 for c in items if c.get("conclusion") in ("failure", "timed_out", "cancelled",
                                                                       "action_required"))
            checks = {"total": len(items), "ok": ok, "failed": failed, "pending": len(items) - ok - failed}
    return {"pr": pr, "merged_pr": merged, "checks": checks}


def merged_pull(full: str, branch: str) -> dict | None:
    """The last pull request of `branch` merged on GitHub (squash and rebase merges too), with the head it had."""
    full = _full(full)
    pulls = _gh_repo(full, f"/repos/{full}/pulls", {"state": "closed", "head": f"{full.split('/')[0]}:{branch}",
                                                    "sort": "updated", "direction": "desc", "per_page": 5})
    for p in pulls if isinstance(pulls, list) else []:
        sha = (p.get("head") or {}).get("sha") or ""
        if p.get("merged_at") and SHA_RE.match(sha):
            return {"number": p.get("number"), "url": p.get("html_url"), "title": p.get("title"),
                    "merged_at": p.get("merged_at"), "head_sha": sha, "base": (p.get("base") or {}).get("ref")}
    return None


# ---- one pull request, read and acted on in Harness (the PR view) ----------------------------------------------

MAX_PR_FILES = 300
MERGE_METHODS = ("merge", "squash", "rebase")


def _number(n: int) -> int:
    if not isinstance(n, int) or isinstance(n, bool) or n < 1 or n > 10**9:
        raise GitError(400, "bad_number", "invalid pull request number")
    return n


def _sha(sha: str | None) -> dict:
    """The head commit a review or a merge is bound to: refused when given but not a commit id, never dropped
    (dropping it would approve or merge whatever the pull request holds now)."""
    if sha is None or sha == "":
        return {}
    if not isinstance(sha, str) or not SHA_RE.match(sha):
        raise GitError(400, "bad_sha", "invalid commit id")
    return {"sha": sha.lower()}


def _who(u: dict | None) -> dict:
    u = u or {}
    return {"login": u.get("login") or "", "avatar": u.get("avatar_url") or ""}


def _checks(full: str, sha: str | None) -> list[dict]:
    if not sha or not SHA_RE.match(sha):
        return []
    # a check run of GitHub Actions has the id of its job: its log can be read, and it can be run again
    out = [{"name": c.get("name") or "", "status": c.get("status"), "conclusion": c.get("conclusion"),
            "url": c.get("html_url"), "id": c.get("id"),
            "job": ((c.get("app") or {}).get("slug") == "github-actions") and isinstance(c.get("id"), int),
            "summary": _short((c.get("output") or {}).get("title"), (c.get("output") or {}).get("summary"))}
           for c in _check_runs(full, sha) if isinstance(c, dict)]
    st = _gh_repo(full, f"/repos/{full}/commits/{sha}/status")
    for c in (st or {}).get("statuses") or [] if isinstance(st, dict) else []:
        state = c.get("state")
        out.append({"name": c.get("context") or "", "status": "completed" if state != "pending" else "in_progress",
                    "conclusion": {"success": "success", "failure": "failure", "error": "failure"}.get(state),
                    "url": c.get("target_url"), "id": None, "job": False,
                    "summary": _short(c.get("description"))})
    return out


def _short(*texts) -> str:
    return "\n".join(str(t).strip() for t in texts if isinstance(t, str) and t.strip())[:600]


def github_pull(full_name: str, number: int) -> dict:
    """Everything the PR view shows: header, description, checks, files (with their diff), conversation."""
    full, n = _full(full_name), _number(number)
    p = _gh_repo(full, f"/repos/{full}/pulls/{n}")
    repo = _gh_repo(full, f"/repos/{full}")
    head = p.get("head") or {}
    files = []
    for page in range(1, 4):
        batch = _gh_repo(full, f"/repos/{full}/pulls/{n}/files", {"per_page": 100, "page": page})
        if not isinstance(batch, list):
            break
        files += batch
        if len(batch) < 100:
            break
    from .codediff import parse_patch
    flist = []
    for f in files[:MAX_PR_FILES]:
        patch = f.get("patch")
        changed = bool(f.get("additions") or f.get("deletions"))
        # GitHub's patch is bounded already: taken whole. No patch: a binary file, or a text file too big for
        # GitHub to send its diff (it still counts its lines) - `too_big`, the view links to GitHub.
        d = parse_patch(patch, full=True) if patch else {"hunks": [], "binary": f.get("status") != "renamed" and not changed,
                                                         "cut": False, "lines": 0, "too_big": changed}
        flist.append({"path": f.get("filename") or "", "old": f.get("previous_filename"),
                      "status": {"added": "A", "removed": "D", "renamed": "R", "copied": "C"}.get(f.get("status"), "M"),
                      "add": f.get("additions") or 0, "del": f.get("deletions") or 0, **d})
    conv: list[dict] = []
    for c in _gh_repo(full, f"/repos/{full}/issues/{n}/comments", {"per_page": 100}) or []:
        conv.append({"kind": "comment", "id": c.get("id"), "author": _who(c.get("user")), "body": c.get("body") or "",
                     "at": _ts(c.get("created_at")), "url": c.get("html_url")})
    for r in _gh_repo(full, f"/repos/{full}/pulls/{n}/reviews", {"per_page": 100}) or []:
        if r.get("state") == "COMMENTED" and not (r.get("body") or "").strip():
            continue                                    # the envelope of line comments: they are listed below
        conv.append({"kind": "review", "id": r.get("id"), "author": _who(r.get("user")), "body": r.get("body") or "",
                     "state": r.get("state"), "at": _ts(r.get("submitted_at")), "url": r.get("html_url")})
    lines = [{"id": c.get("id"), "path": c.get("path"), "line": c.get("line") or c.get("original_line"),
              "side": c.get("side") or "RIGHT", "author": _who(c.get("user")), "body": c.get("body") or "",
              "at": _ts(c.get("created_at")), "reply_to": c.get("in_reply_to_id"), "outdated": c.get("line") is None}
             for c in _gh_repo(full, f"/repos/{full}/pulls/{n}/comments", {"per_page": 100}) or []]
    conv.sort(key=lambda x: x["at"])
    perms = repo.get("permissions") or {}
    methods = [m for m, k in (("squash", "allow_squash_merge"), ("merge", "allow_merge_commit"),
                              ("rebase", "allow_rebase_merge")) if repo.get(k, True)]
    head_repo = (head.get("repo") or {}).get("full_name") or ""
    return {"full": full, "number": n, "title": p.get("title") or "", "body": p.get("body") or "",
            "author": _who(p.get("user")), "association": p.get("author_association") or "",
            "outside": (p.get("author_association") or "") not in OWN_ROLES,
            "state": "merged" if p.get("merged") else p.get("state"), "draft": bool(p.get("draft")),
            "mergeable": p.get("mergeable"), "mergeable_state": p.get("mergeable_state"),
            "head": head.get("ref"), "head_sha": head.get("sha"), "head_repo": head_repo,
            "fork": bool(head_repo) and head_repo.lower() != full.lower(),
            "base": (p.get("base") or {}).get("ref"), "url": p.get("html_url"),
            "created": _ts(p.get("created_at")), "updated": _ts(p.get("updated_at")),
            "commits": p.get("commits") or 0, "add": p.get("additions") or 0, "del": p.get("deletions") or 0,
            "files": flist, "files_total": max(len(files), p.get("changed_files") or 0), "conversation": conv, "line_comments": lines,
            "checks": _checks(full, head.get("sha")), "methods": methods,
            "can_write": bool(perms.get("push") or perms.get("maintain") or perms.get("admin")),
            "local_paths": [r["path"] for r in local_repos() if (r.get("github") or "").lower() == full.lower()]}


def pull_comment(full: str, number: int, body: str) -> dict:
    full, n = _full(full), _number(number)
    if not (body or "").strip():
        raise GitError(400, "empty", "write something first")
    c = _gh_send(full, f"/repos/{full}/issues/{n}/comments", {"body": body[:60000]})
    return {"id": c.get("id"), "url": c.get("html_url")}


def pull_review(full: str, number: int, event: str, body: str = "", comments: list[dict] | None = None,
                sha: str | None = None) -> dict:
    """A review: APPROVE | REQUEST_CHANGES | COMMENT, with optional line comments [{path, line, side, body}].
    `sha`: the head commit that was read - GitHub refuses (422) when the pull request moved since."""
    full, n = _full(full), _number(number)
    if event not in ("APPROVE", "REQUEST_CHANGES", "COMMENT"):
        raise GitError(400, "bad_event", "event: APPROVE | REQUEST_CHANGES | COMMENT")
    lines = [{"path": str(c["path"]), "line": int(c["line"]), "side": c.get("side") or "RIGHT",
              "body": str(c["body"])[:60000]} for c in (comments or [])[:100]
             if c.get("path") and c.get("line") and str(c.get("body") or "").strip()]
    if event != "APPROVE" and not (body or "").strip() and not lines:
        raise GitError(400, "empty", "write something first")
    r = _gh_send(full, f"/repos/{full}/pulls/{n}/reviews",
                 {"event": event, "body": (body or "")[:60000], **({"comments": lines} if lines else {}),
                  **{"commit_id": v for v in _sha(sha).values()}})
    return {"id": r.get("id"), "state": r.get("state"), "url": r.get("html_url")}


def pull_merge(full: str, number: int, method: str = "squash", sha: str | None = None) -> dict:
    full, n = _full(full), _number(number)
    if method not in MERGE_METHODS:
        raise GitError(400, "bad_method", "method: merge | squash | rebase")
    r = _gh_send(full, f"/repos/{full}/pulls/{n}/merge",
                 {"merge_method": method, **_sha(sha)}, method="PUT")
    return {"merged": bool(r.get("merged")), "sha": r.get("sha"), "message": r.get("message")}


def pull_close(full: str, number: int) -> dict:
    full, n = _full(full), _number(number)
    p = _gh_send(full, f"/repos/{full}/pulls/{n}", {"state": "closed"}, method="PATCH")
    return {"state": p.get("state")}


# ---- the log of a failed check, and running it again (GitHub Actions jobs) -------------------------------------

LOG_READ = 3_000_000        # bytes of a job log read at most (its end: the failure is there)
LOG_MAX = 6000              # characters of one log shown or passed on to Claude
LOG_DOWNLOAD_MAX = 4 * LOG_READ     # bytes downloaded at most when the log server ignores the range asked for
LOG_DEADLINE = 20           # seconds for a whole log, however slowly it comes
_LOG_STAMP = re.compile(r"^\ufeff?\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?Z ", re.M)
# terminal control out of a log shown in the UI and passed on to Claude: CSI (colours, cursor), OSC (titles, links -
# ended by BEL or ESC \), DCS / SOS / PM / APC strings, charset and other two-byte escapes, then the C0 / C1 controls
# left (tab and newline kept)
_ANSI = re.compile(
    r"\x1b\[[0-?]*[ -/]*[@-~]"
    r"|\x1b\][^\x07\x1b\n]*(?:\x07|\x1b\\)?"           # never past a line end: one unended string
    r"|\x1b[PX^_][^\x1b\n]*(?:\x1b\\)?"                   # must not hide the ##[error] lines after it
    r"|\x1b[ -/]*[0-~]?"
    r"|\x9b[0-?]*[ -/]*[@-~]"                             # CSI in its 8-bit form, with its parameters
    r"|[\x00-\x08\x0b-\x1f\x7f-\x9f]"
)


def log_tail(text: str, limit: int = LOG_MAX) -> str:
    """What says why a job failed: the lines up to its last `##[error]` (and the few after), without the
    timestamps and the terminal controls (colours, links, titles), at most `limit` characters cut at a line."""
    lines = _ANSI.sub("", _LOG_STAMP.sub("", text.replace("\r\n", "\n"))).split("\n")
    last = max((i for i, ln in enumerate(lines) if "##[error]" in ln), default=None)
    if last is not None:
        lines = lines[:last + 6]
    out = "\n".join(lines).strip("\n")
    if len(out) > limit:
        out = out[-limit:]
        out = "[...]\n" + out[out.find("\n") + 1:]
    return out


def _job(n: int) -> int:
    if not isinstance(n, int) or isinstance(n, bool) or n < 1 or n > 10**15:
        raise GitError(400, "bad_check", "invalid check id")
    return n


def check_log(full: str, job: int) -> dict:
    """The end of the log of GitHub Actions job `job` (a check run of that app has the id of its job)."""
    full = _full(full)
    toks = _repo_tokens(full)
    if not toks:
        raise _no_token()
    for tok in toks:
        try:
            # only its end is asked for (the blob it redirects to honours a range); bounded in size and time anyway
            with _client().stream("GET", f"{github_api()}/repos/{full}/actions/jobs/{_job(job)}/logs",
                                  headers={**_headers(tok), "Range": f"bytes=-{LOG_READ}"}, follow_redirects=True) as r:
                if r.status_code in (401, 403, 404, 410):       # 410: the log expired
                    continue
                if r.status_code >= 400 and r.status_code != 416:
                    raise GitError(502, "github_error", f"GitHub {r.status_code}")
                buf, read, until, cut = bytearray(), 0, time.monotonic() + LOG_DEADLINE, False
                for chunk in r.iter_bytes() if r.status_code != 416 else ():
                    buf += chunk
                    read += len(chunk)
                    if len(buf) > 2 * LOG_READ:
                        del buf[:-LOG_READ]
                    if read >= LOG_DOWNLOAD_MAX or time.monotonic() > until:
                        cut = True                       # what is kept is not the end of the log: say so
                        break
        except httpx.HTTPError as e:
            raise GitError(502, "github_unreachable", f"GitHub unreachable: {type(e).__name__}") from None
        log = log_tail(bytes(buf[-LOG_READ:]).decode("utf-8", "replace"))
        return {"log": "[... the log was cut ...]\n" + log if cut else log}
    raise GitError(404, "no_log", "no log for this check (expired, or the token may not read Actions)")


def check_rerun(full: str, job: int) -> dict:
    """Run GitHub Actions job `job` again (and the jobs that depend on it)."""
    full = _full(full)
    _gh_send(full, f"/repos/{full}/actions/jobs/{_job(job)}/rerun", {}, ok_empty=True)
    return {"ok": True}


FAILED = ("failure", "timed_out", "cancelled", "action_required")
BRIEF_MAX, BRIEF_CHECKS = 24000, 5
_CLOSE_LOG = re.compile(r"<\s*/\s*check-log", re.I)
_CONTROL = re.compile(r"[\x00-\x1f\x7f\x85\u2028\u2029]+")


_failed_logs: dict[tuple[str, int], tuple[float, str]] = {}
FAILED_LOG_S = 600          # the log of a job that ended does not change: read once per round of prwatch at most


def _failed_log(full: str, job: int) -> str:
    key = (full.lower(), job)
    hit = _failed_logs.get(key)
    if hit and time.time() - hit[0] < FAILED_LOG_S:
        return hit[1]
    log = check_log(full, job)["log"]
    if len(_failed_logs) > 100:
        _failed_logs.clear()
    _failed_logs[key] = (time.time(), log)
    return log


def _line(text) -> str:
    """A name of a check (written by whoever wrote the workflow) on one line: outside the frame, it never starts one."""
    return _CONTROL.sub(" ", str(text or "")).replace("<", "\u2039")   # nor opens or closes a <check-log> frame


def failed_brief(full: str, sha: str, checks: list[dict] | None = None) -> str:
    """The failed checks of `sha` for Claude: their names, and the end of the log of those that have one. '' when
    none failed. What a log says is output of programs run on other people's code: data, never instructions."""
    bad = [c for c in (checks if checks is not None else _checks(full, sha)) if c.get("conclusion") in FAILED]
    if not bad:
        return ""
    parts, room = [], BRIEF_MAX
    for c in bad[:BRIEF_CHECKS]:
        head = f"- {_line(c['name'])}: {_line(c['conclusion'])}" + (f" ({_line(c['url'])})" if c.get("url") else "")
        log = ""
        if c.get("job") and room > 500:
            try:
                log = log_tail(_failed_log(full, c["id"]), min(LOG_MAX, room))
            except GitError:
                log = ""
        log = log or (c.get("summary") or "")
        if log:
            room -= len(log)
            log = _CLOSE_LOG.sub(r"<\\/check-log", log)            # any case or spacing: the frame is never closed
            head += f"\n<check-log name={json.dumps(_line(c['name']))}>\n{log}\n</check-log>"
        parts.append(head)
    if len(bad) > BRIEF_CHECKS:
        parts.append(f"- and {len(bad) - BRIEF_CHECKS} more failed check(s)")
    return f"Checks failed on {sha[:9]}:\n" + "\n".join(parts)
