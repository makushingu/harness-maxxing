"""Customizations of the product code - recorded, so updates carry them over.

The install directory (config.CODE) is a git clone of the product. A *customization* is a local
commit on top of the upstream branch, made with `maxxing custom save "<title>" --why "<reason>"`:

    upstream (origin/main) --- A --- B --- C          <- product commits
                                            \\
                                             X --- Y  <- customizations (HEAD)

Git is the source of truth. After every change the workspace gets a readable copy, so Claude (and
the memory backup) always knows what was customized and why:

    <workspace>/CUSTOMIZATIONS.md             one section per customization (title, why, files)
    <workspace>/customizations/NNNN-*.patch   `git format-patch` export (restore on a new server)

`maxxing update` rebases the customizations onto the new version (see cmd_core.cmd_update): no
conflict -> done; conflict -> nothing changes and the topic system/harness lets Claude adapt them.
"""
from __future__ import annotations

import datetime as dt
import fcntl
import functools
import json
import os
import re
import secrets as _secrets
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any

from . import config

IDENT = ["-c", "user.name=Harness Maxxing", "-c", "user.email=customizations@localhost"]
PREFIX = "custom: "
REGISTRY = "CUSTOMIZATIONS.md"
PATCH_DIR = "customizations"
PENDING = "update/pending.json"
PRE_UPDATE_REF = "refs/maxxing/pre-update"


class CustomError(Exception):
    pass


# ---- git -----------------------------------------------------------------------------------
def git(*args: str, timeout: float = 120, check: bool = False, cwd: Path | None = None) -> tuple[int, str]:
    """git in the code directory (or `cwd`) -> (exit code, stdout + stderr)."""
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0", "GIT_EDITOR": "true", "GIT_PAGER": "cat"}
    try:
        r = subprocess.run(["git", *IDENT, "-C", str(cwd or config.CODE), *args], capture_output=True, text=True,
                           errors="surrogateescape", timeout=timeout, env=env)   # a file name that is not UTF-8
    except (OSError, subprocess.TimeoutExpired) as e:
        if check:
            raise CustomError(f"git {args[0]}: {e}") from None
        return 1, str(e)
    out = (r.stdout or "") + (r.stderr or "")
    if check and r.returncode != 0:
        raise CustomError(f"git {' '.join(args[:2])} failed: {out.strip()[-400:]}")
    return r.returncode, out


def ensure_identity() -> None:
    """Commits (customizations, rebases finished by hand) need an identity and, without a terminal, an
    editor that keeps the message as is (`git rebase --continue`): set both in this clone."""
    for key, val in (("user.name", "Harness Maxxing"), ("user.email", "customizations@localhost"),
                     ("core.editor", "true")):
        code, out = git("config", "--local", "--get", key)
        if code != 0 or not out.strip():
            git("config", "--local", key, val)


def is_git() -> bool:
    return (config.CODE / ".git").exists()


def upstream(branch: str | None = None) -> str:
    """The remote branch customizations sit on (origin/<current branch>)."""
    if branch is None:
        code, out = git("rev-parse", "--abbrev-ref", "HEAD")
        branch = out.strip() if code == 0 and out.strip() not in ("", "HEAD") else "main"
    return f"origin/{branch}"


def _base(branch: str | None = None) -> str | None:
    code, out = git("merge-base", "HEAD", upstream(branch))
    return out.strip() if code == 0 and out.strip() else None


def dirty_files(strict: bool = False) -> list[str]:
    """Uncommitted changes in the code directory (tracked or new, ignored files excluded). `strict`: a git status
    that fails (timeout, damaged index) raises CustomError instead of passing for a clean tree (before a reset --hard).

    `-z` keeps paths raw: without it git quotes a path with a space or an accent ("web/caf\\303\\251.js"), which
    no longer starts with web/. A rename or copy lists both paths."""
    code, out = git("status", "--porcelain", "-z", "--untracked-files=all")
    if code != 0:
        if strict:
            raise CustomError(f"git status failed: {out.strip()[-300:]}")
        return []
    files, parts = [], out.split("\0")[:-1]           # what follows the last NUL is git's stderr, if any
    i = 0
    while i < len(parts):
        entry = parts[i]
        i += 1
        if len(entry) < 4:
            continue
        files.append(entry[3:])
        if entry[0] in "RC" and i < len(parts):            # the original path follows in its own field
            files.append(parts[i])
            i += 1
    return files


def _trailers(body: str) -> dict[str, str]:
    out = {}
    for ln in body.splitlines():
        m = re.match(r"^(Custom-Id|Why|Saved|Check):\s*(.*)$", ln.strip())
        if m:
            out[m.group(1).lower().replace("-", "_")] = m.group(2).strip()
    return out


def _local_range(branch: str | None = None, head: str = "HEAD") -> list[str]:
    """git arguments selecting the commits `head` has and upstream has not, compared by content (patch id), merges
    left out: when the history of the repository was rewritten upstream (same code, new commits), the old commits
    are not taken for customizations, even without a common ancestor."""
    return ["--right-only", "--cherry-pick", "--no-merges", f"{upstream(branch)}...{head}"]


def web_leftovers() -> list[dict[str, str]]:
    """Edits of the web UI kept from before it could be customized (2.0.0a132): the git stashes older updates set them
    aside in, and local commits that changed the shipped build (web/dist). -> [{kind, ref, title}]."""
    out: list[dict[str, str]] = []
    code, lst = git("stash", "list", "--format=%gd%x1f%gs")
    for ln in (lst.splitlines() if code == 0 else []):
        ref, _, subject = ln.partition("\x1f")
        if "edits of the web UI" in subject:
            out.append({"kind": "stash", "ref": ref, "title": subject.strip()})
    for c in list_customs():
        if any(f.startswith("web/dist/") for f in c["files"]):
            out.append({"kind": "commit", "ref": c["commit"][:12], "title": c["title"]})
    return out


def same_code_upstream(branch: str | None = None) -> bool:
    """The code that runs is exactly a version of upstream (its tree is the tree of an upstream commit): nothing
    local to keep, the code directory may follow upstream even when the histories differ."""
    code, tree = git("rev-parse", "HEAD^{tree}")
    if code != 0 or not tree.strip():
        return False
    code, out = git("log", "--format=%T", upstream(branch))
    return code == 0 and tree.strip() in out.split()


def list_customs(branch: str | None = None, head: str = "HEAD", strict: bool = False) -> list[dict[str, Any]]:
    """Local commits on top of upstream, oldest first -> [{id, title, why, saved, commit, files}] (those of `head`,
    another local branch for instance). `strict`: a git failure raises CustomError instead of reading as "none"."""
    if not is_git():
        return []
    code, out = git("rev-parse", "-q", "--verify", upstream(branch))
    if code != 0:
        if strict and (code != 1 or out.strip()):    # -q: a missing ref says nothing and exits 1
            raise CustomError(f"git rev-parse failed: {out.strip()[-300:]}")
        return []
    # one git call for all of them (the files of each commit follow its \x1d)
    code, out = git("log", "--reverse", "--name-only", "--format=%x1e%H%x1f%s%x1f%b%x1d", *_local_range(branch, head))
    if code != 0:
        if strict:
            raise CustomError(f"git log failed: {out.strip()[-300:]}")
        return []
    overrides = check_overrides()
    items = []
    for rec in out.split("\x1e"):
        rec = rec.strip("\n")
        if not rec.strip():
            continue
        meta, _, files = rec.partition("\x1d")
        sha, subject, body = (meta.split("\x1f") + ["", ""])[:3]
        t = _trailers(body)
        cid = t.get("custom_id") or sha[:8]
        items.append({"id": cid, "title": subject.removeprefix(PREFIX).strip(),
                      "why": t.get("why", ""), "saved": t.get("saved", ""), "commit": sha,
                      "check": overrides.get(cid, t.get("check", "")),
                      "files": [f for f in files.splitlines() if f.strip()]})
    return items


# ---- checks: a command proving a customization still works (run by `maxxing update --verify`) --------
CHECKS = "checks.json"


def _checks_path() -> Path:
    return _workspace() / PATCH_DIR / CHECKS


def check_overrides() -> dict[str, str]:
    """Checks set after saving (`maxxing custom check`): <workspace>/customizations/checks.json wins over the
    commit's Check trailer."""
    try:
        d = json.loads(_checks_path().read_text())
    except (OSError, ValueError, KeyError, RecursionError):          # RecursionError: deeply nested JSON
        return {}
    return {str(k): str(v) for k, v in d.items()} if isinstance(d, dict) else {}


def _plain(*texts: str) -> None:
    """No NUL, valid UTF-8: else git (or the JSON file) fails with a traceback instead of a message."""
    for text in texts:
        if "\0" in text or text.encode("utf-8", "replace").decode() != text:
            raise CustomError("the title, reason and check must be plain text (no NUL or invalid character)")


def set_check(cid: str, command: str) -> dict[str, Any]:
    _plain(command or "")
    cid = _find(cid)["id"]                               # a sha prefix: stored under the customization's own id
    d = check_overrides()
    command = " ".join((command or "").split())
    d[cid] = command                                    # "" = no check, over the commit's Check trailer too
    p = _checks_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    config.write_json(p, d)
    return export()


# ---- registry (workspace copy) -------------------------------------------------------------
def _workspace() -> Path:
    return Path(config.load_config()["workspace"])


def export(branch: str | None = None) -> dict[str, Any]:
    """Rewrite CUSTOMIZATIONS.md and customizations/*.patch from git. Returns the list. A git failure leaves the
    files as they were (a backup in between still has the patches) and returns {error}."""
    ws = _workspace()
    try:
        items = list_customs(branch, strict=True)
    except CustomError as e:
        return {"customs": [], "registry": None, "error": str(e)}
    if not ws.is_dir():                                  # no workspace yet: git keeps everything anyway
        return {"customs": items, "registry": None}
    pdir = ws / PATCH_DIR
    if items:
        pdir.mkdir(parents=True, exist_ok=True)
        tmp = Path(tempfile.mkdtemp(prefix=".new-", dir=pdir))   # made apart, then put in place of the old ones
        try:
            for i, it in enumerate(items, 1):        # one by one: only the customizations, never upstream's commits
                code, out = git("format-patch", "-q", "--zero-commit", "--no-signature", "--start-number", str(i),
                                "-o", str(tmp), "-1", it["commit"])
                if code != 0:
                    return {"customs": [], "registry": None, "error": f"git format-patch failed: {out.strip()[-300:]}"}
            for p in pdir.glob("*.patch"):
                p.unlink()
            for p in sorted(tmp.glob("*.patch")):
                p.replace(pdir / p.name)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
    elif pdir.is_dir():
        for p in pdir.glob("*.patch"):
            p.unlink()
        if not any(pdir.iterdir()):
            pdir.rmdir()
    reg = ws / REGISTRY
    if items:
        reg.write_text(render_registry(items))
    elif reg.exists():
        reg.unlink()
    return {"customs": items, "registry": str(reg) if items else None}


def render_registry(items: list[dict[str, Any]]) -> str:
    lines = [
        "# Customizations of Harness Maxxing",
        "",
        "Changes made to the product code on this server, kept as local commits in the code directory",
        f"({config.CODE}) and carried over by `maxxing update`. Generated by `maxxing custom` - do not",
        "edit by hand (the commit messages are the source). Patches: `customizations/` next to this file.",
        "",
    ]
    for it in items:
        lines += [f"## {it['title']}", "",
                  f"- id: `{it['id']}`" + (f" · saved {it['saved']}" if it["saved"] else ""),
                  f"- why: {it['why'] or '(not given)'}",
                  f"- check: `{it['check']}`" if it.get("check") else "- check: (none - `maxxing custom check <id> \"<command>\"`)",
                  "- files: " + ", ".join(f"`{f}`" for f in it["files"]), ""]
    return "\n".join(lines)


# ---- save / drop / restore -----------------------------------------------------------------
def _one_at_a_time(fn):
    """save / drop / restore share git's index and HEAD: two sessions at once would mix their files under one title.
    An update moves HEAD too (reset, rebase): refused while one runs, except from the update itself (in_update)."""
    @functools.wraps(fn)
    def run(*a, in_update: bool = False, **kw):
        with open(config.state_dir() / "customs.lock", "a") as f:
            fcntl.flock(f, fcntl.LOCK_EX)
            if in_update:
                return fn(*a, **kw)
            from .cmd_core import update_lock
            held = update_lock()
            if held is None:
                raise CustomError("an update is running - nothing changed: run it again once the update has ended")
            with held:
                return fn(*a, **kw)
    return run


@_one_at_a_time
def save(title: str, why: str = "", files: list[str] | None = None, check: str = "") -> dict[str, Any]:
    """Commit the uncommitted changes of the code directory as one customization."""
    if not is_git():
        raise CustomError(f"{config.CODE} is not a git clone")
    title = " ".join((title or "").split())[:120]
    if not title:
        raise CustomError("give the customization a title: maxxing custom save \"what it does\" --why \"...\"")
    _plain(title, why or "", check or "")             # they go to git commit -m
    changed = dirty_files()
    if not changed:
        raise CustomError("nothing to save: no uncommitted change in " + str(config.CODE))
    ensure_identity()
    if files:
        git("reset", "-q")                                # only these files, never a change staged by something else
        git("add", "--", *files, check=True)
    else:
        git("add", "-A", check=True)
    # what is staged now (a pathspec such as `.` included) - never the shipped UI build
    _, staged = git("diff", "--cached", "--name-only", "-z")
    built = [f for f in staged.split("\0") if f.startswith("web/dist/")]
    if built:
        git("reset", "-q")                                # nothing left staged for the next save to carry away
        raise CustomError("web/dist is the shipped build of the UI, never a customization: save the sources under "
                          "web/ and build them with `maxxing custom build`; put the shipped build back first: "
                          f"git -C {config.CODE} checkout -- web/dist && git -C {config.CODE} clean -fdq web/dist"
                          " (" + ", ".join(built[:3]) + ")")
    cid = f"c-{dt.datetime.now():%Y%m%d}-{_secrets.token_hex(2)}"
    msg = f"{PREFIX}{title}\n\nCustom-Id: {cid}\nWhy: {' '.join((why or '').split()) or '-'}\n" \
          f"Saved: {dt.datetime.now():%Y-%m-%d %H:%M}\n" + \
          (f"Check: {' '.join(check.split())}\n" if (check or "").strip() else "")
    git("commit", "-q", "-m", msg, check=True)
    return {"id": cid, **export()}


def pick(sha: str) -> tuple[str, str]:
    """Replay one customization on HEAD (cherry-pick) -> ("ok" | "included" | "conflict", git's output).
    "included": HEAD already has its change (merged upstream as another commit), nothing is committed. A conflict
    is aborted: HEAD stays as it was."""
    code, out = git("cherry-pick", "--allow-empty", sha)
    if code == 0:
        return "ok", out
    if (git("rev-parse", "-q", "--verify", "CHERRY_PICK_HEAD")[0] == 0 and not conflicts()
            and git("diff", "--cached", "--quiet")[0] == 0):
        git("cherry-pick", "--skip")                  # "now empty" (git < 2.45 has no --empty=drop)
        return "included", out
    git("cherry-pick", "--abort")
    return "conflict", out


def _find(cid: str) -> dict[str, Any]:
    items = list_customs()
    found = next((it for it in items if cid and it["id"] == cid), None)
    if found:
        return found
    hits = [it for it in items if len(cid) >= 4 and it["commit"].startswith(cid)]   # "" or "a" would pick the first one
    if len(hits) > 1:
        raise CustomError(f"{cid!r} matches several customizations: give a longer id (see: maxxing custom list)")
    if hits:
        return hits[0]
    raise CustomError(f"no customization {cid!r} (see: maxxing custom list)")


@_one_at_a_time
def drop(cid: str) -> dict[str, Any]:
    """Remove one customization (the later ones are replayed on top)."""
    if dirty_files():
        raise CustomError("uncommitted changes in the code directory: save or discard them first")
    it = _find(cid)
    code, out = git("rebase", "-q", "--onto", f"{it['commit']}^", it["commit"])
    if code != 0:
        git("rebase", "--abort")
        raise CustomError("a later customization depends on this one - nothing changed: " + out.strip()[-300:])
    return {"dropped": it, **export()}


@_one_at_a_time
def restore(from_dir: Path | None = None) -> dict[str, Any]:
    """Apply the exported patches (e.g. after restoring the memory backup on a new server)."""
    pdir = from_dir or (_workspace() / PATCH_DIR)
    patches = sorted(pdir.glob("*.patch")) if pdir.is_dir() else []
    have = {it["id"] for it in list_customs()} if patches else set()
    todo = [p for p in patches if _patch_id(p) not in have]
    if not todo:
        return {"applied": 0, **export()}
    code, out = git("am", "-q", "-3", *map(str, todo))
    if code != 0:
        git("am", "--abort")
        from .cmd_core import update_topic
        raise CustomError("the saved customizations do not apply to this version - ask Claude in the topic "
                          f"{update_topic()} to adapt them: " + out.strip()[-300:])
    return {"applied": len(todo), **export()}


def preview(from_dir: Path | None = None) -> list[dict[str, Any]]:
    """The saved patches `restore()` would apply, without applying them -> [{file, id, title, stat}]
    (the installer shows them after a memory restore and asks before re-applying)."""
    pdir = from_dir or (_workspace() / PATCH_DIR)
    patches = sorted(pdir.glob("*.patch")) if pdir.is_dir() else []
    have = {it["id"] for it in list_customs()} if patches and is_git() else set()
    out = []
    for p in patches:
        if _patch_id(p) in have:
            continue
        try:
            m = re.search(r"^Subject:\s*(?:\[PATCH[^\]]*\]\s*)?(.+)$", p.read_text(errors="replace"), re.M)
        except OSError:
            m = None
        code, stat = git("apply", "--stat", "--", str(p))
        out.append({"file": p.name, "id": _patch_id(p), "title": (m.group(1).strip() if m else p.stem),
                    "stat": stat.strip() if code == 0 else "(cannot be read as a patch)"})
    return out


def _patch_id(p: Path) -> str:
    try:
        m = re.search(r"^Custom-Id:\s*(\S+)", p.read_text(errors="replace"), re.M)
    except OSError:
        return ""
    return m.group(1) if m else ""


# ---- pending update (conflict / failed health check) ---------------------------------------
def pending_path() -> Path:
    return config.STATE / PENDING


def pending() -> dict[str, Any] | None:
    try:
        d = json.loads(pending_path().read_text())
    except (OSError, ValueError, RecursionError):
        return None
    return d if isinstance(d, dict) else None


def set_pending(**info: Any) -> dict[str, Any]:
    d = {"at": dt.datetime.now().timestamp(), **info}
    config.write_json(pending_path(), d)
    return d


def clear_pending() -> None:
    pending_path().unlink(missing_ok=True)


def conflicts() -> list[str]:
    code, out = git("diff", "--name-only", "--diff-filter=U")
    return [f for f in out.splitlines() if f.strip()] if code == 0 else []


def rebase_in_progress() -> bool:
    g = config.CODE / ".git"
    return (g / "rebase-merge").exists() or (g / "rebase-apply").exists()


def summary(branch: str | None = None) -> dict[str, Any]:
    """For doctor, status and the UI."""
    if not is_git():
        return {"git": False, "customs": [], "dirty": [], "pending": None, "rebase": False}
    return {"git": True, "customs": list_customs(branch), "dirty": dirty_files(), "pending": pending(),
            "rebase": rebase_in_progress()}
