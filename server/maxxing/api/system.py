"""System page: health, services, logs, version/update and the experimental usage probe.
See docs/dev/API.md#system and maxxing/health.py."""
from __future__ import annotations

import asyncio
import logging
import os
import re
import subprocess
import sys
import threading
import time
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel

from .. import __version__, bus, config, health, logsearch, mac
from ..security import require_auth

log = logging.getLogger("maxxing.license")
router = APIRouter(prefix="/api", tags=["system"], dependencies=[Depends(require_auth)])

_SESSION_ID = re.compile(r"^[A-Za-z0-9_-]{8,80}\Z")
_TRANSIENT_UNIT = re.compile(r"^maxxing-[a-z0-9-]{1,64}\Z")     # session turns, cron runs, update


def _err(status: int, code: str, msg: str) -> HTTPException:
    return HTTPException(status, detail={"error": code, "message": msg})


@router.get("/system/health")
async def get_health(force: bool = False):
    return await asyncio.to_thread(health.collect, force)


@router.get("/system/security")
async def get_security():
    from .. import cmd_core
    return {"checks": await asyncio.to_thread(cmd_core.security_report)}


class SeenBody(BaseModel):
    id: str
    seen: bool = True


@router.get("/system/cpu")
async def get_cpu(force: bool = False):
    """CPU pressure and the units that use the processor most (the "Who takes the processor" window)."""
    from .. import cpu
    return await asyncio.to_thread(cpu.snapshot, force)


@router.post("/system/health/seen")
async def health_seen(body: SeenBody):
    """Mark a health issue as seen: it stops counting in the sidebar until it changes or for 24 h."""
    if not await asyncio.to_thread(health.mark_seen, body.id, body.seen):
        raise _err(404, "not_found", "No current issue has this id")
    bus.invalidate("health")
    return await asyncio.to_thread(health.collect)


@router.get("/system/services")
async def get_services():
    return await asyncio.to_thread(health.services)


def _service_action(name: str, action: str) -> None:
    if name == health.SELF_UNIT:
        if action == "stop":
            raise _err(400, "refused", "Stopping Harness Maxxing from its own UI would lock you out")
        # restart (or start) ourselves: deferred so this response can be sent first
        if mac.is_mac():
            mac.restart_later()
            return
        r = subprocess.run([*config.sd("systemd-run"), "--collect", "--quiet", "--on-active=2",
                            "--timer-property=AccuracySec=100ms", *config.sd(), "restart", health.SELF_UNIT],
                           capture_output=True, text=True, timeout=15)
    else:
        r = subprocess.run(["systemctl", action, name], capture_output=True, text=True, timeout=60)
    if r.returncode != 0:
        raise _err(502, "systemctl_failed", (r.stderr or r.stdout).strip()[:300] or f"exit code {r.returncode}")


@router.post("/system/services/{name}/{action}")
async def service_action(name: str, action: Literal["start", "stop", "restart"]):
    if name not in health.service_names():
        raise _err(404, "unknown_service", f"{name} is not a managed service")
    try:
        await asyncio.to_thread(_service_action, name, action)
    except (OSError, subprocess.TimeoutExpired) as e:
        raise _err(502, "systemctl_failed", str(e)) from None
    health.invalidate_cache()
    health.invalidate_services()
    bus.invalidate("health")
    return {"ok": True}


class CleanupBody(BaseModel):
    parts: list[str]


@router.get("/system/cleanup")
async def cleanup_scan(force: bool = False):
    """Disk space Harness can free by itself (Settings -> System -> Disk space): measured, nothing deleted."""
    from .. import cleanup
    return {"parts": await asyncio.to_thread(cleanup.scan, force), "disk": health.disk()}


@router.post("/system/cleanup")
async def cleanup_run(body: CleanupBody):
    from .. import cleanup
    if not body.parts:
        raise _err(400, "nothing_chosen", "Choose at least one part to clean")
    try:
        r = await asyncio.to_thread(cleanup.run, body.parts)
    except ValueError as e:
        raise _err(400, "unknown_part", str(e)) from None
    health.invalidate_cache()
    bus.invalidate("health")
    return {**r, "disk": health.disk()}


def _logs(unit: str, lines: int) -> list[str]:
    if mac.is_mac():                                   # no journal: the file launchd writes the server's output to
        from .. import logs as logs_mod
        return [logs_mod.redact(ln) for ln in mac.log_tail(lines) if ln.strip()] if unit == health.SELF_UNIT else []
    r = subprocess.run([*(config.sd("journalctl") if unit == health.SELF_UNIT else ["journalctl"]), "-u", unit, "-n", str(lines), "--no-pager", "-o", "short-iso"],
                       capture_output=True, text=True, timeout=20)
    from .. import logs as logs_mod
    return [logs_mod.redact(ln) for ln in r.stdout.splitlines() if ln.strip()]   # turn units print raw tool output


@router.get("/system/logs")
async def logs(unit: str = health.SELF_UNIT, lines: int = Query(200, ge=1, le=5000), since: str = "", level: str = "",
               q: str = Query("", max_length=logsearch.Q_MAX), session: str = Query("", max_length=80)):
    """The last lines of a unit's journal. With `since`, `level`, `q` or `session`: a search (logsearch.py) - a
    period, a minimum level, a text, or the journal of one session (its turn unit + what the server says about it)."""
    if unit not in health.service_names() and not _TRANSIENT_UNIT.match(unit):
        raise _err(400, "unit_not_allowed", f"logs of {unit} are not available here")
    if level and level not in logsearch.LEVELS:
        raise _err(400, "bad_level", "level is one of " + ", ".join(logsearch.LEVELS))
    if since and since not in logsearch.SINCE:
        raise _err(400, "bad_since", "since is one of " + ", ".join(logsearch.SINCE))
    units, mention = [unit], None
    if session:
        from ..sessions import spawn, store
        if not _SESSION_ID.match(session) or store.read_cached(session) is None:
            raise _err(404, "not_found", "Session not found")
        units, mention = [health.SELF_UNIT, spawn.unit_name(session)], {health.SELF_UNIT: session[:8]}
    try:
        if not (since or level or q or session):
            return {"lines": await asyncio.to_thread(_logs, unit, lines)}
        r = await asyncio.to_thread(lambda: logsearch.search(units, lines=lines, since=since, level=level, q=q, mention=mention))
        return {k: r[k] for k in ("lines", "matched", "scanned", "truncated")}
    except (OSError, subprocess.TimeoutExpired) as e:
        raise _err(502, "journalctl_failed", str(e)) from None


# ---- version / update -----------------------------------------------------------------------
REMOTE_TTL = 600
_ver: dict[str, Any] = {"at": 0.0, "latest": None, "behind": None, "busy": False}
_ver_lock = threading.Lock()


def _git(*args: str, timeout: float = 10, auth: bool = False) -> str | None:
    from ..cmd_core import git_auth_env
    tok = config.get_secret("github_update_token") if auth else None   # private repository: same token as `maxxing update`
    env = git_auth_env(tok, {**os.environ, "GIT_ASKPASS": "true"})
    try:
        r = subprocess.run(["git", "-C", str(config.CODE), *args], capture_output=True, text=True,
                           timeout=timeout, env=env)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return r.stdout.strip() if r.returncode == 0 else None


def _refresh_remote() -> None:
    """Fetch origin (thread) -> latest commit and how many commits we are behind."""
    try:
        latest = behind = None
        from .. import license
        if license.enabled():                          # pre-a87 install still on archives: nothing to fetch until
            with _ver_lock:                            # it has moved to git (a few minutes after the start)
                _ver.update(latest=None, behind=None)
            return
        from ..cmd_core import _current_branch, valid_branch
        branch = _current_branch()                     # the installed branch, as `maxxing update --check` compares
        if not valid_branch(branch):
            branch = "main"
        if _git("fetch", "--quiet", "origin", "--", branch, timeout=30, auth=True) is not None:
            latest = _git("rev-parse", "--short", f"origin/{branch}")
            b = _git("rev-list", "--count", f"HEAD..origin/{branch}")
            behind = int(b) if b and b.isdigit() else None
        else:
            line = _git("ls-remote", "origin", "HEAD", timeout=20, auth=True)
            latest = line.split()[0][:7] if line else None
        with _ver_lock:
            _ver.update(latest=latest, behind=behind)
    finally:
        with _ver_lock:
            _ver.update(at=time.time(), busy=False)


LOCAL_TTL = 30
_local: dict[str, Any] = {"at": 0.0, "sig": None, "commit": None, "custom": None}


def _git_sig() -> tuple:
    """Cheap fingerprint of the code clone: HEAD, the branch ref, packed refs, the index. A commit,
    checkout, rebase or `maxxing custom save` (another process) changes it."""
    g = config.CODE / ".git"
    paths = [g / "HEAD", g / "packed-refs", g / "index"]
    try:
        head = (g / "HEAD").read_text().strip()
        if head.startswith("ref: "):
            paths.append(g / head[5:])
    except OSError:
        pass
    def stamp(p) -> tuple | None:
        try:
            st = p.stat()
        except OSError:
            return None
        return st.st_mtime_ns, st.st_size
    return (str(config.CODE), *map(stamp, paths))


def invalidate_version() -> None:
    """Drop the cached commit / customizations (after an update or a customization saved here)."""
    with _ver_lock:
        _local.update(at=0.0, sig=None)


def _local_info(refresh: bool) -> tuple[str | None, dict]:
    """(HEAD commit, customizations card) - cached LOCAL_TTL s and while the clone is unchanged
    (uncommitted edits are seen within LOCAL_TTL)."""
    sig = _git_sig()
    with _ver_lock:
        if not refresh and _local["sig"] == sig and time.time() - _local["at"] < LOCAL_TTL:
            return _local["commit"], dict(_local["custom"])
    commit = _git("rev-parse", "--short", "HEAD", timeout=5)
    from .. import customs
    try:
        cs = customs.list_customs() if customs.is_git() else []
        dirty = customs.dirty_files() if customs.is_git() else []
        custom = {"count": len(cs), "titles": [c["title"] for c in cs][:20], "dirty": len(dirty)}
    except Exception:  # noqa: BLE001 - never break the version card
        custom = {"count": 0, "titles": [], "dirty": 0}
    with _ver_lock:
        _local.update(at=time.time(), sig=_git_sig(), commit=commit, custom=custom)   # after git status refreshed the index
    return commit, dict(custom)


def version_info(refresh: bool = False) -> dict:
    """refresh=True: check the remote now (waits for it) instead of every REMOTE_TTL seconds."""
    run_now = False
    with _ver_lock:
        stale = refresh or time.time() - _ver["at"] > REMOTE_TTL
        if stale and not _ver["busy"]:
            _ver["busy"] = True
            run_now = refresh
            if not refresh:
                threading.Thread(target=_refresh_remote, daemon=True, name="maxxing-version").start()
    if run_now:
        _refresh_remote()
    commit, custom = _local_info(refresh)
    from .. import customs
    try:
        custom["rebase"] = customs.rebase_in_progress() if customs.is_git() else False
        pend = customs.pending() if customs.is_git() else None
    except Exception:  # noqa: BLE001
        custom["rebase"], pend = False, None
    with _ver_lock:
        from .. import license
        lic = license.status()
        lic = {k: lic.get(k) for k in ("enabled", "moved_to_git", "move_error")}
        out = {"version": __version__, "commit": commit, "latest_commit": _ver["latest"], "behind": _ver["behind"], "license": lic,
               "checking": _ver["busy"], "checked_at": _ver["at"] or None, "custom": custom, "pending": pend}
    from .. import smartupdate
    rep = smartupdate.last_report()
    out["report"] = {k: rep.get(k) for k in ("at", "version", "ok", "problems")} if rep else None
    out["after"] = smartupdate.after_info()
    from .. import auto_update
    out["auto_update"] = auto_update.public()
    from .. import managed
    out["managed"] = managed.active()              # an account of a Hub: its organization updates it
    return out


@router.get("/system/version")
async def version(refresh: bool = False):
    return await asyncio.to_thread(version_info, refresh)


def _spawn_update(smart: bool = True) -> None:
    """Start `maxxing update` apart from the server (it restarts it). `smart`: the Update button also opens the
    Harness session that applies the upgrade notes; the automatic update does not (nobody is there: `--auto`, the
    notes are announced in the notifications)."""
    from ..cmd_core import update_lock
    from ..crons import maxxing_bin
    lock = update_lock()                               # one started from a terminal is not a systemd unit
    if lock is None:
        raise _err(409, "update_running", "An update is already running")
    lock.close()
    extra = ["--smart"] if smart else ["--auto"]
    if os.environ.get("MAXXING_SPAWN") == "direct":
        subprocess.Popen([sys.executable, "-m", "maxxing", "update", *extra], stdin=subprocess.DEVNULL,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
        return
    r = subprocess.run(["systemd-run", "--collect", "--quiet", "--unit", "maxxing-update", maxxing_bin(), "update", *extra],
                       capture_output=True, text=True, timeout=15)
    invalidate_version()
    if r.returncode != 0:
        if "already" in r.stderr.lower() or "exists" in r.stderr.lower():
            raise _err(409, "update_running", "An update is already running")
        raise _err(502, "spawn_failed", r.stderr.strip()[:300])


def _not_managed() -> None:
    from .. import managed
    if managed.active():
        raise _err(403, "managed", "Your organization updates this account")


class AutoUpdateIn(BaseModel):
    enabled: bool


@router.put("/system/auto-update")
async def set_auto_update(body: AutoUpdateIn):
    """Settings -> Updates: update by itself while nobody is on the interface and nothing runs."""
    _not_managed()
    config.update_config(auto_update=body.enabled)
    return {"ok": True, "enabled": body.enabled}


@router.post("/system/update")
async def update():
    _not_managed()
    try:
        await asyncio.to_thread(_spawn_update)
    except (OSError, subprocess.TimeoutExpired) as e:
        raise _err(502, "spawn_failed", str(e)) from None
    return {"ok": True}


# ---- smart update: preflight before, Harness during, verification after ----------------------------
@router.get("/system/update/preflight")
async def update_preflight(refresh: bool = False):
    """What the next update does to this server (simulated on a throw-away copy). Cached until the code, the
    target or the unsaved changes change; refresh=True fetches the latest version first."""
    _not_managed()
    from .. import smartupdate
    rep = None if refresh else await asyncio.to_thread(smartupdate.cached_preflight)
    if not rep:
        # the build of a customized web UI is never run inside the request: in the background, the report is
        # replaced when it is done (ui_build "pending" meanwhile, the page asks again)
        rep = await asyncio.to_thread(smartupdate.preflight, None, refresh, False)
        if not rep.get("ok"):
            raise _err(502, "preflight_failed", rep.get("error") or "preflight failed")
    if (rep.get("ui_build") or {}).get("status") == "pending":
        smartupdate.check_ui_later()           # also after a restart left a pending report in the cache
    return rep


@router.post("/system/update/assist")
async def update_assist():
    """Open the Harness session that adapts this server's changes, then updates -> {session}."""
    _not_managed()
    from .. import smartupdate
    from ..sessions.service import SessionError
    try:
        s = await asyncio.to_thread(smartupdate.start_assist)
    except SessionError as e:
        raise _err(e.status, e.code, e.message) from None
    return {"session": s}


@router.get("/system/update/report")
async def update_report():
    from .. import smartupdate
    return {"report": await asyncio.to_thread(smartupdate.last_report)}


@router.post("/system/update/verify")
async def update_verify():
    from .. import smartupdate
    return {"report": await asyncio.to_thread(smartupdate.verify)}


@router.post("/system/update/fix")
async def update_fix():
    """Open a Harness session that fixes what the last verification found broken -> {session}."""
    _not_managed()
    from .. import smartupdate
    from ..sessions import service
    rep = await asyncio.to_thread(smartupdate.last_report)
    if not rep or rep.get("ok"):
        raise _err(409, "nothing_to_fix", "The last verification found nothing broken")
    try:
        s = await asyncio.to_thread(service.create_session, smartupdate.update_topic_path(),
                                    smartupdate.fix_prompt(rep), f"Fix after the update to {rep.get('version')}")
    except service.SessionError as e:
        raise _err(e.status, e.code, e.message) from None
    return {"session": s}


@router.get("/system/changelog")
def changelog(limit: int = Query(10, ge=1, le=500)):
    from .. import changelog as cl
    return cl.entries(limit)


@router.get("/usage")
async def usage(force: bool = False, engine: str = "", model: str = ""):
    def run() -> dict:                                 # + the active engine and what pays it (the sidebar's quota)
        return {**health.usage(force), "engine": health.engine_usage(engine, model)}
    return await asyncio.to_thread(run)


# ---- hourly: move an install still on archives to git, optional registration heartbeat -------------
_ping_task: asyncio.Task | None = None


_STARTED = time.time()
MOVE_QUIET_S = float(os.environ.get("MAXXING_MOVE_QUIET_S", "300"))


async def _move_to_git() -> None:
    """Licensed install -> git, never while an update may still be finishing (it restarted this server and checks
    its health): 5 min after the start and no `maxxing-update` unit running."""
    from .. import license
    from ..auto_update import _update_running
    try:
        await asyncio.sleep(max(0.0, _STARTED + MOVE_QUIET_S - time.time()))
        if await asyncio.to_thread(_update_running):
            return
        r = await asyncio.to_thread(license.try_move_to_git)
        if r.get("moved"):
            log.info("licensed install moved to git (%s at %s)", r.get("branch"), (r.get("commit") or "")[:8])
        elif r.get("error"):
            log.info("move to git: %s", r["error"])
    except Exception as e:  # noqa: BLE001 - tried again later
        log.warning("move to git failed: %s", e)


async def _ping_loop() -> None:
    from .. import license
    await asyncio.sleep(60)
    while True:
        try:                                        # one bad pass never stops the loop (heartbeat, move to git)
            if license.enabled() and license.move_due():
                await _move_to_git()
        except Exception as e:  # noqa: BLE001 - tried again next hour
            log.warning("move to git check failed: %s", e)
        try:
            from .. import register
            if register.heartbeat_due():
                await asyncio.to_thread(register.heartbeat)
        except Exception as e:  # noqa: BLE001 - offline or server down: try again later
            log.info("register signal failed: %s", e)
        await asyncio.sleep(3600)


_after_task: asyncio.Task | None = None


async def _after_update() -> None:
    """Just updated (marker written by `maxxing update`): verify extensions and customizations, and for the
    Update button open the upgrade-notes session. Waits a little so the server is fully up."""
    from .. import smartupdate
    await asyncio.sleep(float(os.environ.get("MAXXING_AFTER_UPDATE_DELAY", "15")))
    try:
        await asyncio.to_thread(smartupdate.after_update)
    except Exception as e:  # noqa: BLE001
        log.warning("after-update checks failed: %s", e)
    from .. import license
    try:
        await asyncio.to_thread(license.forget_old_key)   # a former Enterprise key left by an older version
    except Exception as e:  # noqa: BLE001 - tried again at the next start
        log.warning("removing the old license key failed: %s", e)
    if license.enabled():                              # open source: leave the signed archives for git (a87)
        await _move_to_git()


async def startup() -> None:
    global _ping_task, _after_task
    if os.environ.get("MAXXING_LICENSE_PING", "1") != "0":
        _ping_task = asyncio.create_task(_ping_loop())
    _after_task = asyncio.create_task(_after_update())
    from .. import auto_update
    auto_update.start(lambda: _spawn_update(smart=False))


async def shutdown() -> None:
    from .. import auto_update
    auto_update.stop()
    if _ping_task:
        _ping_task.cancel()

