"""What a session changed in git repositories, and the git actions behind the Changes view.

Before and after every turn, each repository the session knows is photographed: the working tree (tracked and
untracked files, `.gitignore` respected) is written into a throwaway index, then a commit object kept under
`refs/maxxing/<sid8>/<n>/{pre,post}`. The user's index, HEAD, branch and files are never touched by a photo.
Every view is then a tree-to-tree diff: one turn (pre..post), the whole session (first pre..now), what is not
committed (HEAD..now) or the whole branch (merge-base..now). The same photos give "revert to before this message".

Reads run with the same neutralised config as the Git page (`gitsafe.SAFE_GIT`: no hooks, no fsmonitor, no
filters). Writes the user asks for (commit, push) keep the repository's own hooks and filters: they are the
user's repository and the user clicked, exactly as if they had typed the command.
"""
from __future__ import annotations

import os
import re
import secrets
import shutil
import stat
import subprocess
import tempfile
import threading
import time
from pathlib import Path

from . import config
from .gitsafe import SAFE_GIT, EMPTY_TREE, GitError, _filter_overrides

GIT_TIMEOUT = 20
WRITE_TIMEOUT = 120
REF_ROOT = "refs/maxxing"
MAX_FILES = 400                     # files listed per repository and view
MAX_DIFF_LINES = 2000               # lines of one file's diff sent at once ("show everything" lifts it)
MAX_LINE_CHARS = 2000               # characters of one line (a minified file is one line of megabytes): idem
MAX_FULL_LINES = 100_000            # "show everything" still stops there (a file of hundreds of MB)
MAX_FULL_CHARS = 32 * 1024 * 1024
KEEP_DAYS = 30                      # photos older than this are deleted by `prune`
MAX_PHOTO_BYTES = 50 * 1024 * 1024  # an untracked file bigger than this is left out of the photos
PHOTO_INDEX = "maxxing-photo-index" # the photos' own index, in the git directory

# writes keep the repository's hooks (a commit-msg or pre-push hook is the owner's own rule)
_SAFE_W = tuple(a for k, v in zip(SAFE_GIT[::2], SAFE_GIT[1::2])
                if not v.startswith(("core.hooksPath", "core.attributesFile")) for a in (k, v))


# a path chosen in the view is a file name, never a pattern: app/[id]/page.tsx must not match app/d/page.tsx
# (only on the commands given such paths: some, check-ignore for one, refuse it)
_LITERAL = {"GIT_LITERAL_PATHSPECS": "1"}


def _env(extra: dict | None = None) -> dict:
    return {**os.environ, "GIT_TERMINAL_PROMPT": "0", "LC_ALL": "C", "GIT_PAGER": "cat", "GIT_EXTERNAL_DIFF": "",
            "GIT_CONFIG_NOSYSTEM": "1", "GIT_ATTR_SOURCE": EMPTY_TREE, **(extra or {})}


def _run(repo: Path, *args: str, env: dict | None = None, timeout: int = GIT_TIMEOUT, write: bool = False,
         check: bool = True, raw: bool = False) -> subprocess.CompletedProcess:
    """`raw`: stdout and stderr as bytes (a file name that is not UTF-8 stays itself, verify.py hashes them)."""
    pre = ["git", *(_SAFE_W if write else SAFE_GIT), "-C", str(repo)]
    text = {} if raw else {"text": True, "errors": "replace"}
    run_env = ({**os.environ, "GIT_TERMINAL_PROMPT": "0", **(env or {})} if write
               else _env({**(env or {}), **_filter_overrides(repo)}))
    try:
        r = subprocess.run([*pre, *args], capture_output=True, timeout=timeout, **text, env=run_env)
    except FileNotFoundError:
        raise GitError(500, "no_git", "git is not installed on this server") from None
    except ValueError:
        raise GitError(400, "bad_argument", "a git argument contains a NUL byte") from None
    except subprocess.TimeoutExpired:
        raise GitError(504, "git_timeout", f"git {args[0]} took more than {timeout} s") from None
    if check and r.returncode != 0:
        err, out = (os.fsdecode(r.stderr), os.fsdecode(r.stdout)) if raw else (r.stderr, r.stdout)
        msg = (err.strip() or out.strip() or "git failed").splitlines()
        raise GitError(400, "git_failed", "\n".join(msg[-6:])[:800])
    return r


def _git(repo: Path, *args: str, **kw) -> str:
    return _run(repo, *args, **kw).stdout


def _git_capped(repo: Path, *args: str, chars: int, lines: int | None = None, env: dict | None = None,
                timeout: int = GIT_TIMEOUT) -> tuple[str, bool]:
    """A read-only git command's output, stopped (git killed) after `chars` characters or `lines` lines:
    (text, cut). A file of hundreds of MB is never read whole for the few thousand lines that are shown."""
    pre = ["git", *SAFE_GIT, "-C", str(repo)]
    neutral = _filter_overrides(repo)
    deadline = time.monotonic() + timeout
    with tempfile.TemporaryFile() as err:
        try:
            p = subprocess.Popen([*pre, *args], stdout=subprocess.PIPE, stderr=err, env=_env({**(env or {}), **neutral}))
        except FileNotFoundError:
            raise GitError(500, "no_git", "git is not installed on this server") from None
        except ValueError:
            raise GitError(400, "bad_argument", "a git argument contains a NUL byte") from None
        buf, n, cut = bytearray(), 0, False
        # read1() blocks while git writes nothing: the timer kills a silent git, then the read returns
        timer = threading.Timer(timeout, p.kill)
        timer.daemon = True
        timer.start()
        try:
            while True:
                if time.monotonic() > deadline:
                    raise GitError(504, "git_timeout", f"git {args[0]} took more than {timeout} s")
                chunk = p.stdout.read1(256 * 1024)
                if not chunk:
                    if time.monotonic() > deadline:
                        raise GitError(504, "git_timeout", f"git {args[0]} took more than {timeout} s")
                    break
                buf += chunk
                n += chunk.count(b"\n")
                if len(buf) > chars * 4 or (lines is not None and n > lines):     # 4: UTF-8 bytes per character
                    cut = True
                    break
        finally:
            timer.cancel()
            if p.poll() is None:
                p.kill()
            p.stdout.close()
            code = p.wait()
        if not cut and code != 0:
            err.seek(0)
            msg = (err.read().decode(errors="replace").strip() or "git failed").splitlines()
            raise GitError(400, "git_failed", "\n".join(msg[-6:])[:800])
    text = buf.decode(errors="replace")
    if lines is not None and text.count("\n") > lines:
        text, cut = "\n".join(text.split("\n", lines + 1)[:lines]), True
    if len(text) > chars:
        text, cut = text[:chars], True
    return text, cut


# ---- repositories ---------------------------------------------------------------------------------------------

def _inside_root(p: Path) -> bool:
    root = config.files_root().resolve()
    p = p.resolve()
    return p == root or root in p.parents


def repo_of(path: str | Path) -> Path | None:
    """The repository holding `path` (a file that may not exist yet, or a folder), inside the files root."""
    p = Path(path)
    d = p if p.is_dir() else p.parent
    while not d.exists() and d != d.parent:
        d = d.parent
    try:
        top = subprocess.run(["git", *SAFE_GIT, "-C", str(d), "rev-parse", "--path-format=absolute", "--show-toplevel",
                              "--absolute-git-dir", "--git-common-dir"], capture_output=True,
                             text=True, timeout=GIT_TIMEOUT, env=_env(), errors="replace")
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return None
    dirs = top.stdout.splitlines()
    if top.returncode != 0 or len(dirs) != 3 or not all(x.strip() for x in dirs):
        return None
    root = Path(dirs[0].strip())
    # a .git file ("gitdir: /elsewhere") points git at another folder: it must be inside the root too (gitview.resolve)
    try:
        inside = all(_inside_root(Path(x.strip())) for x in dirs)
    except (OSError, RuntimeError):
        return None
    return root if inside else None


def checked_repo(path: str) -> Path:
    """A repository root given by the client: must be a repository's top folder inside the files root."""
    try:
        p = Path(path or "").expanduser()
        ok = p.is_absolute() and p.is_dir() and _inside_root(p)
    except (OSError, ValueError, RuntimeError):      # ~user that does not exist, a NUL byte, a symlink loop
        ok = False
    if not ok:
        raise GitError(404, "repo_not_found", "this folder is not a repository Harness can open")
    root = repo_of(p)
    if root is None or root.resolve() != p.resolve():
        raise GitError(404, "repo_not_found", "this folder is not a repository Harness can open")
    return root


def head_sha(repo: Path) -> str | None:
    r = _run(repo, "rev-parse", "--verify", "-q", "HEAD^{commit}", check=False)
    return r.stdout.strip() or None


# ---- photos ---------------------------------------------------------------------------------------------------

SNAP_TTL = 3.0                      # seconds a photo taken for a view is reused by the next view / file diff
_snaps: dict[str, tuple[tuple, float, str]] = {}
_snaps_lock = threading.Lock()


def _index_stamp(index: Path) -> tuple | None:
    try:
        st = index.stat()
    except OSError:
        return None
    return st.st_mtime_ns, st.st_size, st.st_ino


def snapshot(repo: Path, ref: str | None = None) -> str:
    """Photograph the working tree; returns a commit sha (kept under `ref` when given). Without `ref` (a view, a
    file's diff), a photo taken less than SNAP_TTL seconds ago with the same HEAD and index is reused: opening the
    Changes view and its files does not hash the whole tree again each time."""
    real_index = Path(_git(repo, "rev-parse", "--git-path", "index").strip())
    if not real_index.is_absolute():
        real_index = repo / real_index
    key = (head_sha(repo), _index_stamp(real_index))
    if ref is None:
        with _snaps_lock:
            got = _snaps.get(str(repo))
        if got and got[0] == key and time.monotonic() - got[1] < SNAP_TTL:
            return got[2]
    sha = _photo(repo, real_index, key[0], ref)
    with _snaps_lock:
        _snaps[str(repo)] = (key, time.monotonic(), sha)
    return sha


def _big_untracked(repo: Path) -> list[str]:
    """Untracked, not ignored files over MAX_PHOTO_BYTES: left out of the photos (a dump or a database rewritten
    each turn would otherwise be copied into .git at every turn, and hashed before it)."""
    out = []
    for name in _git(repo, "ls-files", "-o", "--exclude-standard", "-z", timeout=WRITE_TIMEOUT).split("\0"):
        if not name or name.endswith("/"):
            continue
        try:
            st = os.lstat(repo / name)
        except OSError:
            continue
        if stat.S_ISREG(st.st_mode) and st.st_size > MAX_PHOTO_BYTES:
            out.append(name)
    return out


def _drop_ignored(repo: Path, env: dict) -> None:
    """Take out of the kept photo index the files ignored since they were photographed (and absent from the real
    index): `add -A` would keep them as tracked and copy them into every photo, even past MAX_PHOTO_BYTES."""
    listed = ("ls-files", "-c", "-i", "--exclude-standard", "-z")
    ignored = set(_git(repo, *listed, env=env, timeout=WRITE_TIMEOUT).split("\0")) - {""}
    if not ignored:
        return
    ignored -= set(_git(repo, *listed, timeout=WRITE_TIMEOUT).split("\0"))
    if not ignored:
        return
    spec = Path(env["GIT_INDEX_FILE"] + ".drop")
    spec.write_bytes(b"\0".join(os.fsencode(":(literal)" + f) for f in sorted(ignored)))
    try:
        _git(repo, "rm", "--cached", "-f", "-q", "--ignore-unmatch", f"--pathspec-from-file={spec}",
             "--pathspec-file-nul", env=env, timeout=WRITE_TIMEOUT)
    finally:
        spec.unlink(missing_ok=True)


def _photo(repo: Path, real_index: Path, head: str | None, ref: str | None) -> str:
    # the photo index is kept in the git directory between two photos: its stat cache spares hashing again the
    # untracked files that did not change (a copy of the real index knows none of them)
    cache = Path(_git(repo, "rev-parse", "--git-path", PHOTO_INDEX).strip())
    if not cache.is_absolute():
        cache = repo / cache
    big = _big_untracked(repo)
    fd, tmp = tempfile.mkstemp(prefix=PHOTO_INDEX + ".", dir=cache.parent)
    os.close(fd)
    idx = Path(tmp)
    try:
        start = cache if cache.exists() else real_index
        if start.exists():
            shutil.copy2(start, idx)               # copy2: the index keeps its time (git's racy-file check)
        else:
            idx.unlink()
        env = {"GIT_INDEX_FILE": str(idx)}
        _drop_ignored(repo, env)
        if big:
            spec = idx.with_name(idx.name + ".spec")
            spec.write_bytes(b"\0".join([b".", *(os.fsencode(":(exclude,literal)" + f) for f in big)]))
            try:
                _git(repo, "add", "-A", f"--pathspec-from-file={spec}", "--pathspec-file-nul", env=env,
                     timeout=WRITE_TIMEOUT)
                spec.write_bytes(b"\0".join(os.fsencode(":(literal)" + f) for f in big))
                _git(repo, "rm", "--cached", "-f", "-q", "--ignore-unmatch", f"--pathspec-from-file={spec}",
                     "--pathspec-file-nul", env=env, timeout=WRITE_TIMEOUT)
            finally:
                spec.unlink(missing_ok=True)
        else:
            _git(repo, "add", "-A", "--", ".", env=env, timeout=WRITE_TIMEOUT)
        tree = _git(repo, "write-tree", env=env).strip()
        os.replace(idx, cache)
    finally:
        idx.unlink(missing_ok=True)
    ident = {"GIT_AUTHOR_NAME": "Harness", "GIT_AUTHOR_EMAIL": "harness@localhost",
             "GIT_COMMITTER_NAME": "Harness", "GIT_COMMITTER_EMAIL": "harness@localhost"}
    sha = _git(repo, "commit-tree", tree, *(["-p", head] if head else []), "-m", "Harness photo", env=ident).strip()
    if ref:
        _git(repo, "update-ref", ref, sha)
    return sha


def _ref(sid: str, n: int, side: str) -> str:
    return f"{REF_ROOT}/{sid[:8]}/{n}/{side}"


def turn_start(sid: str, n: int, repos: list[str]) -> dict[str, str]:
    """Photos before turn `n` of every known repository: {root: sha}. A repository that fails is skipped."""
    out: dict[str, str] = {}
    for r in dict.fromkeys(repos):
        try:
            out[r] = snapshot(Path(r), _ref(sid, n, "pre"))
        except (GitError, OSError):
            continue
    return out


def turn_end(sid: str, n: int, pre: dict[str, str], touched: set[str], cwd: str | None) -> dict | None:
    """Photos after turn `n`, and what the turn changed: `{"n", "repos": [...]}`, or None when nothing changed.
    Repositories first touched during the turn have no photo from before: compared with HEAD (`approx`)."""
    roots = dict.fromkeys(pre)
    for p in touched:
        r = repo_of(p if os.path.isabs(p) or not cwd else os.path.join(cwd, p))
        if r is not None:
            roots.setdefault(str(r), None)
    repos = []
    for root in roots:
        repo = Path(root)
        try:
            post = snapshot(repo, _ref(sid, n, "post"))
            base = pre.get(root)
            approx = base is None
            base = base or head_sha(repo) or EMPTY_TREE
            files = numstat(repo, base, post)
        except (GitError, OSError):
            continue
        if not files:
            continue
        repos.append(_summary(repo, base, post, approx, files))
    return {"n": n, "repos": repos} if repos else None


def _summary(repo: Path, pre: str, post: str, approx: bool, files: list[dict]) -> dict:
    return {**repo_head(repo), "pre": pre, "post": post, "approx": approx, "files": files[:MAX_FILES],
            "more": max(0, len(files) - MAX_FILES), "add": sum(f["add"] for f in files),
            "del": sum(f["del"] for f in files)}


# ---- reading --------------------------------------------------------------------------------------------------

_numstats: dict[tuple[str, str, str], list[dict]] = {}
_SHA = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")


def numstat(repo: Path, a: str, b: str, paths: list[str] | None = None) -> list[dict]:
    """Files changed between two tree-ish: [{path, old, status, add, del, binary}]. Between two commit ids (they
    never change) the answer is kept: a view opened again on the same photo does not diff the trees again."""
    if paths or not (_SHA.fullmatch(a) and _SHA.fullmatch(b)):
        return _numstat(repo, a, b, paths)
    k = (str(repo), a, b)
    with _snaps_lock:
        got = _numstats.get(k)
    if got is None:
        got = _numstat(repo, a, b, None)
        with _snaps_lock:
            if len(_numstats) >= 64:
                _numstats.pop(next(iter(_numstats)))
            _numstats[k] = got
    return [dict(f) for f in got]


def _numstat(repo: Path, a: str, b: str, paths: list[str] | None = None) -> list[dict]:
    st = _git(repo, "diff", "--no-color", "--no-ext-diff", "-M", "--name-status", "-z", a, b, "--", *(paths or []),
                env=_LITERAL)
    ns = _git(repo, "diff", "--no-color", "--no-ext-diff", "-M", "--numstat", "-z", a, b, "--", *(paths or []),
              env=_LITERAL)
    counts: dict[str, tuple[int, int, bool]] = {}
    parts = ns.split("\0")
    i = 0
    while i < len(parts) - 1:
        head = parts[i]
        if not head:
            i += 1
            continue
        fields = head.split("\t", 2)                  # "add\tdel\tpath": a path may hold a tab itself
        if len(fields) == 3 and fields[2] == "":        # rename: the two paths follow
            path = parts[i + 2] if i + 2 < len(parts) else ""
            i += 3
        else:
            path = fields[2] if len(fields) > 2 else ""
            i += 1
        binary = fields[0] == "-"
        counts[path] = (0 if binary else int(fields[0] or 0), 0 if binary else int(fields[1] or 0), binary)
    out: list[dict] = []
    parts = st.split("\0")
    i = 0
    while i < len(parts) - 1:
        code = parts[i]
        if not code:
            i += 1
            continue
        if code[0] in "RC":
            old, path = parts[i + 1], parts[i + 2]
            i += 3
        else:
            old, path = None, parts[i + 1]
            i += 2
        add, dele, binary = counts.get(path, (0, 0, False))
        out.append({"path": path, "old": old, "status": code[0], "add": add, "del": dele, "binary": binary})
    return out


def raw_diff(repo: Path, a: str, b: str, limit: int | None = None) -> str:
    """The stat and patch of a..b; `limit`: its first characters only (git is stopped there, never read whole)."""
    args = ("diff", "--no-color", "--no-ext-diff", "--no-textconv", "-M", "--stat", "-p", a, b)
    return _git(repo, *args) if limit is None else _git_capped(repo, *args, chars=limit)[0]


_HUNK = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@(.*)$")


def diff(repo: Path, a: str, b: str, path: str, old: str | None = None, full: bool = False) -> dict:
    """One file's diff between two tree-ish, as hunks of lines [{t: ' '|'+'|'-', o, n, s}]. git is stopped once
    the lines shown are read: MAX_DIFF_LINES, or MAX_FULL_LINES / MAX_FULL_CHARS with "show everything"."""
    lines, chars = (MAX_FULL_LINES, MAX_FULL_CHARS) if full else (MAX_DIFF_LINES + 200, MAX_DIFF_LINES * MAX_LINE_CHARS)
    raw, stopped = _git_capped(repo, "diff", "--no-color", "--no-ext-diff", "--no-textconv", "-M", "-U3", a, b, "--",
                               *([old] if old and old != path else []), path, chars=chars, lines=lines, env=_LITERAL)
    out = parse_patch(raw, full)
    if stopped:
        out["cut"] = True
    return {"path": path, **out}


def parse_patch(raw: str, full: bool = False) -> dict:
    """A unified diff (git's, or a GitHub pull request file's `patch`) -> {hunks, binary, cut, lines}."""
    hunks: list[dict] = []
    total = 0
    cut = False
    binary = False
    o = n = 0
    for ln in raw.split("\n"):
        if ln.startswith("Binary files"):
            binary = True
            continue
        m = _HUNK.match(ln)
        if m:
            o, n = int(m.group(1)), int(m.group(3))
            hunks.append({"head": ln, "o": o, "n": n, "lines": []})
            continue
        if not hunks or not ln or ln[0] not in " +-":      # "\ No newline at end of file" too
            continue
        if not full and total >= MAX_DIFF_LINES:
            cut = True
            break
        t, s = ln[0], ln[1:]
        if len(s) > MAX_LINE_CHARS:                    # even when showing everything: a minified file is one line of MB
            s, cut = s[:MAX_LINE_CHARS] + " …", cut or not full     # shown whole: no "Show all" that does nothing
        hunks[-1]["lines"].append({"t": t, "o": o if t != "+" else None, "n": n if t != "-" else None, "s": s})
        total += 1
        if t != "+":
            o += 1
        if t != "-":
            n += 1
    return {"hunks": hunks, "binary": binary, "cut": cut, "lines": total}


def repo_head(repo: Path, counts: bool = True) -> dict:
    """Branch, upstream, ahead / behind and remote of a clone (`counts=False`: branch and remote only, 2 git calls)."""
    branch = _run(repo, "symbolic-ref", "--short", "-q", "HEAD", check=False).stdout.strip()
    up = _run(repo, "rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{u}", check=False).stdout.strip() \
        if counts else ""
    ahead = behind = 0
    if up:
        lr = _run(repo, "rev-list", "--left-right", "--count", f"{up}...HEAD", check=False).stdout.split()
        if len(lr) == 2:
            behind, ahead = int(lr[0]), int(lr[1])
    remote = _run(repo, "config", "--get", "remote.origin.url", check=False).stdout.strip()
    remote = re.sub(r"//[^/]*@", "//", remote)       # never the credentials embedded in a remote URL (as gitview)
    return {"root": str(repo), "name": repo.name, "branch": branch or None, "upstream": up or None,
            "ahead": ahead, "behind": behind, "remote": remote or None}


def dirty(repo: Path) -> int:
    """How many files differ from HEAD (staged, unstaged or untracked): what a commit would take."""
    out = _run(repo, "status", "--porcelain", "-z", "--untracked-files=all", check=False).stdout
    n, entries = 0, iter(out.split("\0"))
    for e in entries:
        if len(e) > 3 and e[2] == " ":
            n += 1
            if "R" in e[:2] or "C" in e[:2]:                    # a rename or copy: its old name follows, not a file
                next(entries, None)
    return n


def default_base(repo: Path) -> str | None:
    """The branch a feature branch is compared with: origin's HEAD, else main / master / beta that exists."""
    r = _run(repo, "symbolic-ref", "-q", "--short", "refs/remotes/origin/HEAD", check=False).stdout.strip()
    for c in ([r] if r else []) + ["origin/main", "origin/master", "main", "master"]:
        if _run(repo, "rev-parse", "--verify", "-q", f"{c}^{{commit}}", check=False).returncode == 0:
            return c
    return None


def _base(b: str | None) -> str | None:
    """A branch to compare with, as the caller gave it: never an option (`--output=...` would write a file)."""
    if b and b.startswith("-"):
        raise GitError(400, "bad_base", f"not a branch: {b[:80]}")
    return b


def view(repo: Path, scope: str, base_sha: str | None = None, base_branch: str | None = None) -> dict:
    """One repository in a view other than a single turn. `scope`: session (from `base_sha`, the session's first
    photo) | uncommitted (HEAD) | branch (merge-base with `base_branch` or the default base)."""
    now = snapshot(repo)
    if scope == "session" and base_sha:
        a = base_sha
    elif scope == "branch":
        b = _base(base_branch) or default_base(repo)
        if not b:
            raise GitError(400, "no_base", "no main branch to compare with")
        a = _git(repo, "merge-base", b, "HEAD").strip()
    else:
        a = head_sha(repo) or EMPTY_TREE
    return _summary(repo, a, now, False, numstat(repo, a, now))


def commits(repo: Path, base_branch: str | None = None, limit: int = 100, everything: bool = False) -> list[dict]:
    """Commits of HEAD not in `base_branch` (the default base when None); `everything`: the last ones of HEAD."""
    b = None if everything else (_base(base_branch) or default_base(repo))
    rng = [f"{b}..HEAD"] if b else ["HEAD"]
    out = _git(repo, "log", f"-n{limit}", "--format=%H%x1f%h%x1f%s%x1f%an%x1f%at", *rng, check=False) \
        if head_sha(repo) else ""
    return [{"sha": f[0], "short": f[1], "subject": f[2], "author": f[3], "at": int(f[4] or 0)}
            for f in (ln.split("\x1f") for ln in out.splitlines()) if len(f) == 5]


# ---- writing --------------------------------------------------------------------------------------------------

def _safe_paths(repo: Path, paths: list[str]) -> list[str]:
    out = []
    root = repo.resolve()
    for p in paths:
        # the folders resolved, not the name itself: a link of the repository pointing outside it is still its file
        q = (repo / p).parent.resolve() / (repo / p).name
        if p.startswith("/") or ".." in Path(p).parts or (q != root and root not in q.parents):
            raise GitError(400, "bad_path", f"not a file of this repository: {p}")
        out.append(p)
    return out


def _disk_names(repo: Path, a: str, b: str, paths: list[str] | None) -> list[tuple[str, str | None]] | None:
    """The entries of `numstat(repo, a, b, paths)`, in the same order, as names on disk: (path, old). git gives
    U+FFFD for bytes that are not UTF-8 (two names can read the same), os.fsdecode keeps those bytes, so unlink
    and git arguments find the file. Each entry is matched by its position, never by its decoded text."""
    try:
        r = subprocess.run(["git", *SAFE_GIT, "-C", str(repo), "diff", "--no-color",
                            "--no-ext-diff", "-M", "--name-status", "-z", a, b, "--", *(paths or [])],
                           capture_output=True, timeout=GIT_TIMEOUT, env=_env({**_LITERAL, **_filter_overrides(repo)}))
    except (OSError, ValueError, subprocess.TimeoutExpired, GitError):
        return None
    out: list[tuple[str, str | None]] = []
    parts = r.stdout.split(b"\0")
    i = 0
    while i < len(parts) - 1:
        code = parts[i]
        if not code:
            i += 1
            continue
        if code[:1] in (b"R", b"C"):
            if i + 2 >= len(parts):
                return None
            out.append((os.fsdecode(parts[i + 2]), os.fsdecode(parts[i + 1])))
            i += 3
        else:
            out.append((os.fsdecode(parts[i + 1]), None))
            i += 2
    return out


def _no_ignored_inside(repo: Path, name: str) -> None:
    """A file of the source that is now a folder: git restore deletes the whole folder, and the ignored files in it
    are in no photo (gone for good, even after an undo). Such a path is refused, nothing is changed."""
    p = repo / name
    if p.is_symlink() or not p.is_dir():
        return
    if _git(repo, "ls-files", "-o", "-i", "--exclude-standard", "-z", "--", name, env=_LITERAL).strip("\0"):
        raise GitError(409, "ignored_files", f"{name} is now a folder holding ignored files that a restore would "
                                             "delete for good: move them out first")


_restore_locks: dict[str, threading.Lock] = {}  # one restore at a time per repository (a double click, an undo
#                                                 during a revert): both would delete the same files


def restore(repo: Path, source: str, paths: list[str] | None = None) -> dict:
    """Put files back as they are in `source` (a photo or commit): the given paths, or every file that differs.
    A photo of the current state is taken first, so `restore(repo, undo)` puts everything back."""
    with _restore_locks.setdefault(str(Path(repo).resolve()), threading.Lock()):
        return _restore(repo, source, paths)


def _restore(repo: Path, source: str, paths: list[str] | None) -> dict:
    safe = _safe_paths(repo, paths) if paths else None   # before the photo: a refused path leaves no undo ref
    # two restores in the same millisecond keep their own photo
    undo = snapshot(repo, f"{REF_ROOT}/undo/{int(time.time() * 1000)}-{secrets.token_hex(3)}")
    shown = safe if safe and any("\ufffd" in p for p in safe) else None
    if shown:                                       # a name shown with U+FFFD matches no file as a pathspec: every
        safe = None                                 # change is listed, then kept by the names the view showed
    changed = numstat(repo, source, undo, safe)
    names = _disk_names(repo, source, undo, safe) if any("\ufffd" in f["path"] + (f.get("old") or "")
                                                          for f in changed) else None
    if names is None or len(names) != len(changed):
        names = [(f["path"], f.get("old")) for f in changed]
    if shown:
        def asked(n: str | None) -> bool:
            return n is not None and any(n == p or n.startswith(p.rstrip("/") + "/") for p in shown)
        kept = [(f, n) for f, n in zip(changed, names) if asked(f["path"]) or asked(f.get("old"))]
        changed, names = [f for f, _ in kept], [n for _, n in kept]
    for f, (path, old) in zip(changed, names):      # checked before anything is deleted
        if f["status"] != "A":
            _no_ignored_inside(repo, (old or f["old"]) if f["status"] == "R" and f.get("old") else path)
    restored, removed, back = [], [], []            # back: the names on disk of `restored`
    for f, (path, old) in zip(changed, names):
        if f["status"] == "A":                       # absent from the source: the file goes away
            target = repo / path
            if target.is_file() or target.is_symlink():
                target.unlink(missing_ok=True)
                removed.append(f["path"])
        elif f["status"] == "R" and f.get("old"):   # the new name goes away, the old one comes back
            target = repo / path
            if target.is_symlink() or target.is_file():   # a dangling link too; a folder is left to git restore
                target.unlink(missing_ok=True)
                removed.append(f["path"])           # deleted: a failing git restore must still answer the undo
            restored.append(f["old"])
            back.append(old or f["old"])
        else:
            restored.append(f["path"])
            back.append(path)
    if back:
        try:
            _git(repo, "restore", f"--source={source}", "--worktree", "--", *back, env=_LITERAL,
                 timeout=WRITE_TIMEOUT)
        except GitError as e:                       # files already deleted: the undo must still be answered
            if not removed:
                raise
            return {"undo": undo, "restored": [], "removed": removed, "error": e.message}
    return {"undo": undo, "restored": restored, "removed": removed}


def commit(repo: Path, message: str, paths: list[str] | None = None) -> dict:
    message = (message or "").strip()
    if not message:
        raise GitError(400, "no_message", "a commit message is needed")
    if paths:
        safe = _safe_paths(repo, paths)
        _git(repo, "add", "-A", "--", *safe, write=True, env=_LITERAL, timeout=WRITE_TIMEOUT)
        _git(repo, "commit", "-m", message, "--only", "--", *safe, write=True, env=_LITERAL,
             timeout=WRITE_TIMEOUT)   # not what else is staged
    else:
        _git(repo, "add", "-A", write=True, timeout=WRITE_TIMEOUT)
        _git(repo, "commit", "-m", message, write=True, timeout=WRITE_TIMEOUT)
    return {"sha": _git(repo, "rev-parse", "HEAD").strip(), **repo_head(repo)}


_AUTH_FAILED = re.compile(r"Authentication failed|could not read (Username|Password)|terminal prompts disabled|"
                          r"Permission to .* denied|Invalid username or password|returned error: 40[13]", re.I)


def _push_tokens(repo: Path) -> list[str]:
    """GitHub tokens of Settings -> Keys to push with when the repository's own credentials fail: only for an https
    remote `origin` on github.com (an SSH remote has its own key, a token would not reach it)."""
    from . import gitview
    url = _run(repo, "remote", "get-url", "origin", check=False).stdout.strip()
    full = gitview.github_name(url) if url.lower().startswith("https://") else None
    try:
        return gitview._repo_tokens(full) if full else []
    except Exception:                                   # the vault unreadable: the first error is the answer
        return []


def push(repo: Path) -> dict:
    """The repository's own credentials first, else each GitHub token of Settings -> Keys (passed as an http header
    in the environment, never on the command line nor written into the repository's config)."""
    head = repo_head(repo)
    if not head["branch"]:
        raise GitError(400, "detached", "not on a branch: create a branch first")
    args = ("push",) if head["upstream"] else ("push", "-u", "origin", f"HEAD:refs/heads/{head['branch']}")
    try:
        _git(repo, *args, write=True, timeout=WRITE_TIMEOUT)
    except GitError as first:
        if not _AUTH_FAILED.search(first.message):
            raise                                       # refused (hook, not fast-forward): a token changes nothing
        from .cmd_core import auth_header
        for tok in _push_tokens(repo):
            env = {"GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "http.https://github.com/.extraHeader",
                   "GIT_CONFIG_VALUE_0": auth_header(tok), "GIT_ASKPASS": "true"}
            try:
                _git(repo, *args, env=env, write=True, timeout=WRITE_TIMEOUT)
                break
            except GitError:
                continue
        else:
            raise first
    return repo_head(repo)


def new_branch(repo: Path, name: str) -> dict:
    name = (name or "").strip()
    if _run(repo, "check-ref-format", "--branch", name, check=False).returncode != 0:
        raise GitError(400, "bad_branch", "this is not a valid branch name")
    _git(repo, "switch", "-c", name, write=True)
    return repo_head(repo)


def prune(keep_days: int = KEEP_DAYS, live: set[str] | None = None) -> int:
    """Delete photos older than `keep_days`, or of sessions no longer in `live` (8-char prefixes)."""
    from .gitview import local_repos
    cutoff = time.time() - keep_days * 86400
    gone = 0
    for r in local_repos():
        repo = Path(r.get("path") or r.get("root") or "")
        if not repo.is_dir():
            continue
        out = _run(repo, "for-each-ref", "--format=%(refname) %(creatordate:unix)", REF_ROOT, check=False).stdout
        for ln in out.splitlines():
            ref, _, when = ln.rpartition(" ")
            parts = ref.split("/")
            old = int(when or 0) < cutoff
            dead = live is not None and len(parts) > 2 and parts[2] != "undo" and parts[2] not in live
            if old or dead:
                _run(repo, "update-ref", "-d", ref, check=False)
                gone += 1
    return gone
