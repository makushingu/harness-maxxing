"""License: the optional Enterprise key of this server, and the move of old installs to git.

Harness Maxxing is fair source (2.0.0a87): every install gets its code from the public git repository (`stable`).
An Enterprise key is only recorded (`activate`: the license server checks it and counts this server, one key = one
server); it never changes how the server runs nor where its code comes from.

Installs from before 2.0.0a87 got their code from signed archives (`license_token` in secrets.json, `enabled()`).
Their old code still downloads the newest archive; as soon as this code runs there, `move_to_git()` turns the code
directory into a clone of the public repository on `stable` (same version, customizations kept), triggered at
start, every few hours and by `maxxing update` (see api/system.py and cmd_core.cmd_update). Downloading,
verifying and importing archives is gone from this code: those servers never need it again.
"""
from __future__ import annotations

import hashlib
import http.client
import json
import math
import os
import platform
import socket
import subprocess
import tempfile
import threading
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path

from . import __version__, config

API = os.environ.get("MAXXING_LICENSE_API", "https://api.harness-maxxing.com").rstrip("/")
KEY = "license_key"          # secrets.json
TOKEN = "license_token"      # secrets.json: set only on a server still on signed archives (before a87)
SEAT = "license_seat"        # secrets.json (activation token of a key: only to free the seat, `release`)
USER_AGENT = f"harness-maxxing/{__version__}"


class LicenseError(RuntimeError):
    def __init__(self, message: str, code: str = "error", data: dict | None = None):
        super().__init__(message)
        self.code = code
        self.data = data or {}


def enabled() -> bool:
    """This install still runs the code of a signed archive (before 2.0.0a87): it moves to git soon."""
    return bool(config.get_secret(TOKEN))


_id_lock = config.ProcessLock("machine-id")    # first write of state/machine-id (threads and processes)
SYSTEM_IDS = ("/etc/machine-id", "/var/lib/dbus/machine-id")


def machine_id() -> str:
    """One-way fingerprint of this machine (the raw id never leaves the server)."""
    for p in SYSTEM_IDS:
        try:
            raw = Path(p).read_text().strip()
            if raw:
                break
        except (OSError, ValueError):                   # ValueError: not UTF-8, not an id
            continue
    else:
        raw = _state_machine_id()
    return hashlib.sha256(f"harness-maxxing:{raw}".encode()).hexdigest()


def _state_machine_id() -> str:
    """The id kept in the state folder of a machine without a system one (containers). Written atomically: an
    empty file left by a cut write is made again, else every such server would share the same fingerprint."""
    f = config.state_dir() / "machine-id"
    with _id_lock:                      # two first calls at once: one id, never one each (the seat would leak)
        try:
            raw = f.read_text().strip()
        except FileNotFoundError:
            raw = ""
        except ValueError:                              # damaged (not UTF-8): no id, made again
            raw = ""
        if not raw:
            raw = uuid.uuid4().hex
            fd, tmp = tempfile.mkstemp(prefix=".machine-id.", suffix=".tmp", dir=f.parent)
            try:
                with os.fdopen(fd, "w") as h:
                    h.write(raw)
                    h.flush()
                    os.fsync(h.fileno())
                os.replace(tmp, f)
            except BaseException:
                Path(tmp).unlink(missing_ok=True)
                raise
    return raw


def os_name() -> str:
    try:
        for line in Path("/etc/os-release").read_text().splitlines():
            if line.startswith("PRETTY_NAME="):
                return line.split("=", 1)[1].strip().strip('"')
    except OSError:
        pass
    return platform.platform()


ANSWER_MAX = 1 << 20                                   # bytes of a cloud answer: more is not an answer
TOKEN_MAX = 512                                        # chars of an activation token: kept in secrets.json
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


def _post(path: str, body: dict, timeout: float = 25) -> dict:
    req = urllib.request.Request(API + path, data=json.dumps(body).encode(), method="POST",
                                 headers={"content-type": "application/json", "user-agent": USER_AGENT})
    deadline = time.monotonic() + ANSWER_DEADLINE
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = read_answer(r, deadline)
            out = json.loads(raw or b"{}") if raw is not None else None
    except urllib.error.HTTPError as e:
        try:
            raw = read_answer(e, deadline)
            j = json.loads(raw or b"{}") if raw is not None else {}
        except (ValueError, RecursionError, OSError, http.client.HTTPException):
            j = {}
        j = j if isinstance(j, dict) else {}
        msg = j.get("message")
        msg = msg[:300] if isinstance(msg, str) and msg else f"license server answered HTTP {e.code}"
        raise LicenseError(msg, j.get("error") or f"http_{e.code}", j) from None
    except RecursionError:                              # JSON nested too deep: not an answer
        raise LicenseError("the license server sent an answer this version does not read", "bad_answer") from None
    except (urllib.error.URLError, http.client.HTTPException, OSError, ValueError) as e:
        raise LicenseError(f"cannot reach the license server ({API}): {e}", "network") from None
    if not isinstance(out, dict):
        raise LicenseError("the license server sent an answer this version does not read", "bad_answer")
    return out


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


def _save_info(lic: dict | None = None, **extra) -> dict:
    with config._lock:                  # read and written at once: a remove_key in between would come back
        cur = dict(_section(config.load_config()))
        if lic:
            cur.update({k: _field(lic.get(k)) for k in ("email", "kind", "status", "max_servers", "updates_until",
                                                        "expires_at", "channel")})
        cur.update(extra)
        config.update_config(license=cur)
    return cur


def status() -> dict:
    """What the UI / doctor show (no secret). `enabled` = still on signed archives; `has_key` = an Enterprise key
    is recorded (fair source: the key is a right of use, it changes nothing in how the server runs)."""
    info = {k: _field(v) for k, v in _section(config.load_config()).items()}   # stored before _field
    key = config.get_secret(KEY)
    key = key if isinstance(key, str) else ""            # a secrets.json edited by hand: a number is no key
    info.update(enabled=enabled(), has_key=bool(key), key_hint=("HM-…" + key[-4:]) if key else "", api=API)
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


def activate(key: str, version: str | None = None) -> dict:
    """Record an Enterprise key on this server: the license server checks it and counts this server (one key =
    one server) -> its answer. Since 2.0.0a88 the code keeps coming from git: the activation token only frees
    the seat later (SEAT), it no longer switches the server to signed archives (TOKEN)."""
    r = _post("/v1/activate", {"key": key.strip(), "machine_id": machine_id(), "hostname": socket.gethostname(),
                               "os": os_name(), "version": version or disk_version()})
    from . import vault
    if (not isinstance(r.get("token"), str) or not r["token"] or len(r["token"]) > TOKEN_MAX
            or not vault._is_text(r["token"])):                       # UTF-8 only, a token and not a file
        raise LicenseError("the license server sent no activation token", "bad_answer", r)
    if not isinstance(r.get("license", {}), dict):                      # checked before anything is written
        raise LicenseError("the license server sent an answer this version does not read", "bad_answer")
    # still on archives (a pre-a87 install): TOKEN, it moves to git soon
    config.set_secrets({KEY: key.strip().upper(), TOKEN if enabled() else SEAT: r["token"]})
    _save_info(r.get("license"), activation_id=_field(r.get("activation_id")), activated_at=time.time(), message="")
    return r


def remove_key() -> dict:
    """Forget the Enterprise key; frees its seat on the license server when it can (offline: forgotten anyway)."""
    freed = False
    if config.get_secret(SEAT) and not enabled():
        try:
            release()
            freed = True
        except LicenseError:
            pass
    config.set_secrets({KEY: None, SEAT: None})
    with config._lock:                     # replaced, not merged: update_config would keep the old info
        cfg = config.load_config()
        cfg["license"] = {k: v for k, v in _section(cfg).items() if k in ("moved_to_git",)}
        config.save_config(cfg)
    return {"ok": True, "freed": freed}


def release() -> dict:
    """Free this server's place on the license (moving to another server)."""
    tok = config.get_secret(TOKEN) or config.get_secret(SEAT)
    if not tok:
        raise LicenseError("this server has no license", "no_license")
    r = _post("/v1/release", {"token": tok, "machine_id": machine_id()})
    config.set_secret(SEAT, None)       # TOKEN stays on a server still on archives: it marks the move to git to do
    _save_info(released_at=time.time())
    return r


def _git(code: Path, *args: str, env: dict | None = None, timeout: float = 120) -> str:
    p = subprocess.run(["git", "-C", str(code), *args], capture_output=True, text=True, timeout=timeout,
                       env={**os.environ, **(env or {})})
    if p.returncode != 0:
        raise LicenseError(f"git {args[0]} failed: {(p.stderr or p.stdout).strip()[-300:]}", "git")
    return p.stdout.strip()


# ---- move to git (fair source) -----------------------------------------------------------------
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
    """Harness Maxxing is fair source: a licensed install leaves the signed archives for the public repository.
    The code directory gets `origin` = GIT_URL, its branch becomes `stable` at the same version (the GitHub commit
    with the same files, else the same version number) with the customizations rebased on top, and the activation
    token is forgotten (the key stays: Settings -> About). Then `maxxing update` works as on any git install.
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
    config.set_secrets({SEAT: config.get_secret(TOKEN), TOKEN: None})  # the key keeps its seat (freed by `remove_key`)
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
