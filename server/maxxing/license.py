"""License: the move of old installs to git.

Every install gets its code from the public git repository (`stable`, since 2.0.0a87).

Installs from before 2.0.0a87 got their code from signed archives (`license_token` in secrets.json, `enabled()`).
Their old code still downloads the newest archive; as soon as this code runs there, `move_to_git()` turns the code
directory into a clone of the public repository on `stable` (same version, customizations kept), triggered at
start, every few hours and by `maxxing update` (see api/system.py and cmd_core.cmd_update). Downloading,
verifying and importing archives is gone from this code: those servers never need it again.

`API`, `USER_AGENT` and `read_answer` are shared with register.py (the optional hello to the authors).
"""
from __future__ import annotations

import math
import os
import subprocess
import threading
import time
from pathlib import Path

from . import __version__, config

API = os.environ.get("MAXXING_LICENSE_API", "https://api.harness-maxxing.com").rstrip("/")
TOKEN = "license_token"      # secrets.json: set only on a server still on signed archives (before a87)
USER_AGENT = f"harness-maxxing/{__version__}"


class LicenseError(RuntimeError):
    def __init__(self, message: str, code: str = "error", data: dict | None = None):
        super().__init__(message)
        self.code = code
        self.data = data or {}


def enabled() -> bool:
    """This install still runs the code of a signed archive (before 2.0.0a87): it moves to git soon."""
    return bool(config.get_secret(TOKEN))


ANSWER_MAX = 1 << 20                                   # bytes of a cloud answer: more is not an answer
ANSWER_DEADLINE = 30                                   # seconds for a whole answer


def read_answer(r, deadline: float | None = None) -> bytes | None:
    """The body of a cloud answer, None past ANSWER_MAX bytes (a broken server could send hundreds of MB).
    Read by blocks: urlopen's timeout counts per socket read, so a server sending one byte every 20 s never ends;
    TimeoutError past `deadline` (time.monotonic(), default ANSWER_DEADLINE from now)."""
    deadline = time.monotonic() + ANSWER_DEADLINE if deadline is None else deadline
    read = getattr(r, "read1", None) or r.read
    out = bytearray()
    while True:
        if time.monotonic() > deadline:
            raise TimeoutError("the answer took too long")
        b = read(1 << 16)
        if not b:
            return bytes(out)
        out += b
        if len(out) > ANSWER_MAX:
            return None


def _field(v):
    """A license field as the UI can show it: a short text, a finite number or None (1e999, [..], {..} -> None)."""
    if isinstance(v, str):
        return v[:200].encode("utf-8", "replace").decode()
    if isinstance(v, bool) or (isinstance(v, int) and abs(v) < 10 ** 15) or (isinstance(v, float) and math.isfinite(v)):
        return v
    return None


def _section(cfg: dict) -> dict:
    """The `license` section of config.json; {} when a hand edit made it something else than an object."""
    v = cfg.get("license")
    return v if isinstance(v, dict) else {}


STATUS_FIELDS = ("moved_to_git", "move_error", "move_tried_at")
OLD_SECRETS = ("license_key", "license_seat")   # secrets.json: a former Enterprise key and its seat (no use any more)


def _save_info(**extra) -> dict:
    """The `license` section = the move's fields only: what an older version stored there (a former key's details)
    goes (replace, not a merge)."""
    with config._lock:                  # read and written at once
        sec = _section(config.load_config())
        cur = {k: sec[k] for k in STATUS_FIELDS if k in sec}
        cur.update({k: v for k, v in extra.items() if k in STATUS_FIELDS})
        config.replace_config(license=cur)
    return cur


def forget_old_key() -> bool:
    """A former Enterprise key, its seat and its details, left by an older version: removed (at each start, nothing
    to do once gone). The archive token (`license_token`) stays until the move to git. True when something went."""
    gone = False
    s = config.load_secrets()
    if any(s.get(k) for k in OLD_SECRETS):
        config.set_secrets({k: None for k in OLD_SECRETS})
        gone = True
    sec = config.load_config().get("license")
    if sec is not None and (not isinstance(sec, dict) or set(sec) - set(STATUS_FIELDS)):
        _save_info()
        gone = True
    return gone


def status() -> dict:
    """What the UI / doctor show: `enabled` = still on signed archives, and how its move to git went. Only these
    fields: what an older version stored there (the details of a former license key) is never shown."""
    sec = _section(config.load_config())
    info = {k: _field(sec.get(k)) for k in STATUS_FIELDS}
    info["enabled"] = enabled()
    return info


def _version_in(src: str) -> str | None:
    """The __version__ of a maxxing/__init__.py source."""
    return next((line.split("=", 1)[1].strip().strip("\"'") for line in src.splitlines()
                 if line.startswith("__version__")), None)


def disk_version(code: Path | None = None) -> str:
    try:
        return _version_in(((code or config.CODE) / "server" / "maxxing" / "__init__.py").read_text()) or __version__
    except OSError:
        return __version__


def _git(code: Path, *args: str, env: dict | None = None, timeout: float = 120) -> str:
    p = subprocess.run(["git", "-C", str(code), *args], capture_output=True, text=True, timeout=timeout,
                       env={**os.environ, **(env or {})})
    if p.returncode != 0:
        raise LicenseError(f"git {args[0]} failed: {(p.stderr or p.stdout).strip()[-300:]}", "git")
    return p.stdout.strip()


# ---- move to git (public repo) -----------------------------------------------------------------
GIT_URL = os.environ.get("MAXXING_GIT_URL", "https://github.com/makushingu/harness-maxxing.git")
GIT_BRANCH = "stable"
PRE_GIT_REF = "refs/maxxing/pre-git"          # HEAD before the move (to inspect or go back by hand)


def _version_at(code: Path, rev: str) -> str | None:
    try:
        return _version_in(_git(code, "show", f"{rev}:server/maxxing/__init__.py"))
    except LicenseError:
        return None


_move_lock = threading.Lock()


def move_to_git(code: Path | None = None) -> dict:
    """Harness Maxxing is open source (AGPL-3.0): a licensed install leaves the signed archives for the public repository.
    The code directory gets `origin` = GIT_URL, its branch becomes `stable` at the same version (the GitHub commit
    with the same files, else the same version number) with the customizations rebased on top, and the activation
    token is forgotten. Then `maxxing update` works as on any git install.
    Never raises: {ok, moved?, skipped?, error?}. Nothing changes until the very end; a failure is retried later."""
    if not _move_lock.acquire(blocking=False):
        return {"ok": False, "error": "already moving"}
    try:
        return _move_to_git(code)
    finally:
        _move_lock.release()


def _move_to_git(code: Path | None) -> dict:
    from . import customs
    code = code or config.CODE
    if not enabled():
        return {"ok": True, "moved": False, "skipped": "not a licensed install"}
    if not (code / ".git").exists():
        return {"ok": False, "error": "no git directory in the code folder"}
    if customs.rebase_in_progress() or customs.pending():
        return {"ok": False, "error": "an update is being finished (customizations being adapted): later"}
    if customs.dirty_files():
        return {"ok": False, "error": "uncommitted changes in the code folder: `maxxing update` saves them first "
                                      "(edits of web/ cannot be kept: undo them)"}
    try:
        cur = _git(code, "rev-parse", "--abbrev-ref", "HEAD")
        if cur == "HEAD":
            return {"ok": False, "error": "detached HEAD (a version under test): later"}
        head = _git(code, "rev-parse", "HEAD")
        # the licensed version that runs (a newer archive may be fetched but not installed): customizations = base..HEAD
        base = _git(code, "merge-base", head, f"refs/remotes/origin/{cur}")
        try:
            _git(code, "remote", "get-url", "origin")
            _git(code, "remote", "set-url", "origin", GIT_URL)
        except LicenseError:
            _git(code, "remote", "add", "origin", GIT_URL)
        _git(code, "fetch", "-q", "origin", "--", f"+refs/heads/{GIT_BRANCH}:refs/remotes/origin/{GIT_BRANCH}",
             env={"GIT_TERMINAL_PROMPT": "0"}, timeout=300)
        tree, version = _git(code, "rev-parse", f"{base}^{{tree}}"), _version_at(code, base)
        target = None
        for rec in _git(code, "log", "--format=%H %T", "-n", "500", f"refs/remotes/origin/{GIT_BRANCH}").splitlines():
            sha, t = rec.split()
            if t == tree:
                target = sha
                break
            if target is None and version and _version_at(code, sha) == version:
                target = sha                                   # same version, keep looking for the same files
        if not target:
            return {"ok": False, "error": f"{version or 'this version'} is not on {GIT_BRANCH} yet: later"}
        _git(code, "update-ref", PRE_GIT_REF, head)
        if _git(code, "branch", "--list", GIT_BRANCH):
            _git(code, "branch", "-m", GIT_BRANCH, f"{GIT_BRANCH}-before-git-{int(time.time())}")
        _git(code, "checkout", "-q", "-b", GIT_BRANCH)
        customs.ensure_identity()
        p = subprocess.run(["git", "-C", str(code), "rebase", "-q", "--onto", target, base, GIT_BRANCH],
                           capture_output=True, text=True, timeout=300)
        if p.returncode != 0:
            subprocess.run(["git", "-C", str(code), "rebase", "--abort"], capture_output=True, timeout=60)
            _git(code, "checkout", "-q", "-f", cur)
            _git(code, "branch", "-D", GIT_BRANCH)
            return {"ok": False, "error": "a customization does not apply on the git version: "
                                          + (p.stderr or p.stdout).strip()[-300:]}
        _git(code, "branch", "--set-upstream-to", f"origin/{GIT_BRANCH}", GIT_BRANCH)
        _git(code, "branch", "-D", cur)
        _git(code, "update-ref", "-d", f"refs/remotes/origin/{cur}")
    except (LicenseError, OSError, subprocess.TimeoutExpired) as e:
        return {"ok": False, "error": str(e)[-300:]}
    config.set_secrets({TOKEN: None, **{k: None for k in OLD_SECRETS}})   # the old keys: no use any more
    _save_info(moved_to_git=time.time(), move_error="")
    return {"ok": True, "moved": True, "branch": GIT_BRANCH, "commit": target, "version": version}


def try_move_to_git() -> dict:
    """move_to_git() + the outcome kept in config.json "license" (move_error), for doctor and the UI."""
    r = move_to_git()
    if not r.get("ok") and r.get("error") != "already moving":   # the other trigger is on it
        _save_info(move_error=r.get("error") or "?", move_tried_at=time.time())
    return r


def move_due() -> bool:
    try:                                            # a hand-edited or damaged value: as if never tried
        last = float(_section(config.load_config()).get("move_tried_at") or 0)
    except (TypeError, ValueError):
        last = 0.0
    now = time.time()
    if not math.isfinite(last) or last > now:       # a future date (1e300, a clock set back) would wait forever
        last = 0.0
    return now - last > 6 * 3600
