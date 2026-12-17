"""Core CLI sub-commands: init, doctor, update, status, uninstall.

  maxxing init        create/refresh state dir, config, workspace, shipped skills, default jobs
  maxxing doctor      check the installation (human or --json output, exit code 0/1)
  maxxing update      git pull (ff-only) + uv sync + init + service restart + changelog
  maxxing status      one-screen summary
  maxxing uninstall   remove service, Caddy site, crontab block, CLI link (+ --purge)

Every call to the system (systemctl, caddy, crontab, git, uv) goes through `run()` so tests can
monkeypatch it; system paths are module constants for the same reason.
"""
from __future__ import annotations

import argparse
import base64
import contextlib
import ipaddress
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Callable
from zoneinfo import ZoneInfo

from . import __version__, cli, config, mac, pkg

SERVICE = "claude-maxxing"
UNIT_PATH = Path("/etc/systemd/system/claude-maxxing.service")
JOBS_SLICE_PATH = Path("/etc/systemd/system/maxxing-jobs.slice")
SYSTEMD_DIR = Path("/run/systemd/system")          # present when systemd is PID 1
CADDYFILE = Path("/etc/caddy/Caddyfile")
BIN_LINK = Path("/usr/local/bin/maxxing")
USER_MODE = config.user_mode()
if USER_MODE:                                       # installed without root: the user's own unit and command
    UNIT_PATH = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "systemd" / "user" / "claude-maxxing.service"
    BIN_LINK = Path.home() / ".local" / "bin" / "maxxing"
SYSTEMCTL = " ".join(config.sd())                   # as typed in the hints: "systemctl" or "systemctl --user"
JOURNALCTL = " ".join(config.sd("journalctl"))
RESTART_CMD = f"{SYSTEMCTL} restart {SERVICE}"       # as typed in the hints
STATUS_CMD = f"{SYSTEMCTL} status {SERVICE}"
LOGS_CMD = f"{JOURNALCTL} -u {SERVICE} -n 50 --no-pager"
if mac.is_mac():                                    # macOS: a launchd agent of the user, its output in a file
    UNIT_PATH = mac.plist_path()
    RESTART_CMD = f"launchctl kickstart -k gui/$(id -u)/{mac.LABEL}"
    STATUS_CMD = f"launchctl print gui/$(id -u)/{mac.LABEL}"
    LOGS_CMD = f"tail -n 50 {mac.log_path()}"
PRODUCT_SKILLS_EXTRA = ("memory", "memory-compaction", "video-motion-design", "pdf-document", "image-edit",
                        "seo-audit", "web-scraping")                     # + every skill named maxxing-*
FM_SKILL = "frame-maxxing"         # shipped from the Frame Maxxing clone (deps.py), so it follows the pinned commit
UPDATE_TOKEN = "github_update_token"
STDIN_SECRETS = (UPDATE_TOKEN, "claude_oauth_token", "anthropic_api_key")
COMPACTION_JOB = {
    "name": "Memory compaction",
    "schedule": "0 5 * * *",
    "kind": "claude",
    "topic_path": "",
    "prompt": ("Use the memory-compaction skill: review every memory.md of the workspace and compact "
               "only the files that need it. End with a one-line report per file changed "
               "(or 'nothing to compact')."),
    "model": "",
    "reuse_session": False,
    "enabled": False,               # turned on at the end of the onboarding, once Claude is signed in
    "notify": "failure",
    "timeout_s": 1800,
    "permission_mode": "bypass",    # it rewrites the memory files of every project, whatever the server's default
}
ENABLE_AFTER_ONBOARDING = ("memory-compaction",)   # default jobs created off until Claude is signed in

# systemd sandboxing of the server process (drop-in next to the unit; install.sh writes the same text).
# Only options that cannot break the product: the server runs as root, starts turns and updates with
# systemd-run (PID 1 creates those units, outside this sandbox), edits root's crontab, runs git/uv/ffmpeg/
# pdftoppm/claude, writes the workspace, /tmp and /etc/caddy. Hence NO ProtectSystem/ProtectHome/PrivateTmp
# (writes, shared /tmp), NO RestrictNamespaces (Claude Code's sandbox), NO MemoryDenyWriteExecute (Node JIT),
# NO UMask=0077 (files created for Caddy or other web servers must stay readable).
HARDENING_NAME = "10-hardening.conf"
HARDENING = """# Harness Maxxing - sandboxing of the server process (`maxxing harden --undo` removes it)
[Service]
NoNewPrivileges=yes
ProtectKernelTunables=yes
ProtectKernelModules=yes
ProtectKernelLogs=yes
ProtectControlGroups=yes
RestrictSUIDSGID=yes
RestrictRealtime=yes
LockPersonality=yes
SystemCallArchitectures=native
TasksMax=2048
"""

OK, WARN, FAIL, INFO = "ok", "warn", "fail", "info"
_SYM = {OK: "✔", WARN: "!", FAIL: "✘", INFO: "–"}
_COL = {OK: "32", WARN: "33", FAIL: "31", INFO: "2"}


# ---- system helpers (monkeypatched in tests) -----------------------------------------------
def run(cmd: list[str], timeout: float = 60, cwd: str | Path | None = None,
        input: str | None = None, env: dict | None = None) -> tuple[int, str]:
    """Run a command -> (exit code, stdout+stderr). 127 = not found, 124 = timeout."""
    try:
        p = subprocess.run(cmd, cwd=cwd, input=input, env=env, capture_output=True, text=True,
                           timeout=timeout)
        return p.returncode, (p.stdout or "") + (p.stderr or "")
    except FileNotFoundError:
        return 127, f"{cmd[0]}: not found"
    except subprocess.TimeoutExpired:
        return 124, f"{cmd[0]}: timed out after {timeout:.0f}s"


def systemctl(*args: str, timeout: float = 60) -> tuple[int, str]:
    if mac.is_mac():                                # launchd: our own agent only
        if args and (args[-1] == SERVICE or args[0] == "daemon-reload"):
            return mac.service(args[0])
        return 127, "no systemd on macOS"
    if not Path("/run/systemd/system").is_dir():
        return 127, "systemd is not running"
    return run([*config.sd(), *args], timeout=timeout)


def http_get(url: str, timeout: float = 6) -> tuple[int, str]:
    """-> (status, body[:500]); status 0 = connection error (body = reason)."""
    import urllib.error
    import urllib.request
    try:
        req = urllib.request.Request(url, headers={"User-Agent": f"maxxing-doctor/{__version__}"})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, r.read(500).decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, ""
    except Exception as e:  # noqa: BLE001 - any network failure is a diagnosis, not a crash
        return 0, str(getattr(e, "reason", e))


def http_headers(url: str, timeout: float = 6) -> dict[str, str]:
    """Response headers of GET url (lower-case names), {} on any failure."""
    import urllib.error
    import urllib.request
    try:
        req = urllib.request.Request(url, headers={"User-Agent": f"maxxing-doctor/{__version__}"})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return {k.lower(): v for k, v in r.headers.items()}
    except urllib.error.HTTPError as e:
        return {k.lower(): v for k, v in (e.headers or {}).items()}
    except Exception:  # noqa: BLE001
        return {}


def home() -> Path:
    return Path(os.environ.get("HOME") or Path.home())


def _tty() -> bool:
    return sys.stdout.isatty() and not os.environ.get("NO_COLOR")


def line(level: str, text: str, hint: str = "") -> None:
    sym = _SYM[level]
    if _tty():
        sym = f"\033[{_COL[level]}m{sym}\033[0m"
    print(f"  {sym} {text}")
    if hint:
        print(f"      -> {hint}")


def _optional(module: str):
    """Import a sibling module owned by another domain; None if it does not exist (yet)."""
    import importlib
    try:
        return importlib.import_module(f"maxxing.{module}")
    except ModuleNotFoundError as e:
        if e.name and e.name.startswith("maxxing"):
            return None
        raise
    except Exception:   # noqa: BLE001 - a broken optional module must not break the CLI
        return None


def _install_file() -> Path:
    return config.STATE / "install.json"


def _install_state() -> dict:
    return config.read_json(_install_file(), {}) or {}


def _save_install_state(**kw: Any) -> None:
    st = _install_state()
    st.update(kw)
    config.write_json(_install_file(), st)


# ---- product skills ------------------------------------------------------------------------
def product_skill_names() -> list[str]:
    d = config.SKILLS_DIR
    if not d.is_dir():
        return []
    names = [p.name for p in d.iterdir() if (p / "SKILL.md").is_file()
             and (p.name.startswith("maxxing-") or p.name in PRODUCT_SKILLS_EXTRA)]
    fm = _fm_skill_dir()
    return sorted(names + ([FM_SKILL] if fm and FM_SKILL not in names else []))


def _fm_skill_dir() -> Path | None:
    """The skill folder of the Frame Maxxing clone (no clone yet: no skill, silently)."""
    from . import deps
    d = deps.fm_dir() / "skill"
    return d if (d / "SKILL.md").is_file() else None


# Remotion is the default video tool: the skill of the Frame Maxxing clone says "any video", Harness narrows it
FM_DESCRIPTION = ("description: Make a video with Frame Maxxing (`fm`): one HTML page rendered to MP4 with music, "
                  "sound effects, voice and captions, or an edit of footage (`fm cut`). Use ONLY when the user asks "
                  "for Frame Maxxing / fm or works in an existing Frame Maxxing project (index.html made by `fm new`); "
                  "every other video is made with Remotion (skill video-motion-design).")


def _skill_text(name: str, text: str) -> str:
    if name != FM_SKILL:
        return text
    # the whole value: a folded or multi-line one goes on with indented lines
    return re.sub(r"(?m)^description:.*(?:\n[ \t]+.*)*$", lambda _m: FM_DESCRIPTION, text, count=1)


def skill_source(name: str) -> Path:
    return (_fm_skill_dir() or config.SKILLS_DIR / name) if name == FM_SKILL else config.SKILLS_DIR / name


def skills_target() -> Path:
    return config.claude_dir() / "skills"


def _skill_vars() -> dict[str, str]:
    return template_vars(config.workspace())


def _render_skill_tree(dst: Path, variables: dict[str, str]) -> None:
    """Render the text files of an installed skill copy like the workspace templates ({{CODE_DIR}}, {{WORKSPACE}},
    {{STATE_DIR}}, {{VERSION}}): Claude reads the paths of this install, not the defaults."""
    for f in dst.rglob("*"):
        if f.is_file() and not f.is_symlink() and f.suffix in RENDERED_SUFFIXES:
            text = f.read_text(encoding="utf-8")
            rendered = render_template(text, variables)
            if rendered != text:
                f.write_text(rendered, encoding="utf-8")


def install_skills() -> dict:
    """Copy product skills to ~/.claude/skills (overwrite them only, text files rendered), drop obsolete ones."""
    dst_root = skills_target()
    dst_root.mkdir(parents=True, exist_ok=True)
    names = product_skill_names()
    previous = set(_install_state().get("skills", []))
    installed, removed, backed_up = [], [], []
    variables = _skill_vars()
    for n in names:
        dst = dst_root / n
        if dst.exists() and n not in previous:
            # a skill with the same name that we did not install: keep a copy, never lose user work
            bak = config.state_dir("trash", "skills") / f"{n}-{int(time.time())}"
            shutil.move(str(dst), str(bak))
            backed_up.append(str(bak))
        if dst.is_symlink() or dst.is_file():
            dst.unlink()
        elif dst.exists():
            shutil.rmtree(dst)
        shutil.copytree(skill_source(n), dst, ignore=shutil.ignore_patterns(".git"))
        _render_skill_tree(dst, variables)
        if n == FM_SKILL and (dst / "SKILL.md").is_file():
            (dst / "SKILL.md").write_text(_skill_text(n, (dst / "SKILL.md").read_text(encoding="utf-8")), encoding="utf-8")
        installed.append(n)
    for n in sorted(previous - set(names)):
        dst = dst_root / n
        if (n.startswith("maxxing-") or n in PRODUCT_SKILLS_EXTRA) and dst.is_dir() and not dst.is_symlink():
            shutil.rmtree(dst, ignore_errors=True)
            removed.append(n)
    _save_install_state(skills=installed)
    return {"installed": installed, "removed": removed, "backed_up": backed_up}


def skills_status() -> list[dict]:
    out = []
    variables = _skill_vars()
    for n in product_skill_names():
        src, dst = skill_source(n) / "SKILL.md", skills_target() / n / "SKILL.md"
        state = "missing" if not dst.is_file() else (
            "ok" if dst.read_text(encoding="utf-8", errors="replace")
            == _skill_text(n, render_template(src.read_text(encoding="utf-8", errors="replace"), variables))
            else "outdated")
        out.append({"name": n, "state": state})
    return out


# ---- workspace -----------------------------------------------------------------------------
RENDERED_SUFFIXES = (".md", ".json", ".txt")


def template_vars(ws: Path) -> dict[str, str]:
    return {"{{CODE_DIR}}": str(config.CODE), "{{WORKSPACE}}": str(ws), "{{STATE_DIR}}": str(config.STATE),
            "{{VERSION}}": __version__}


def render_template(text: str, variables: dict[str, str]) -> str:
    for k, v in variables.items():
        text = text.replace(k, v)
    return text


def _seed_unit(rel: Path) -> str | None:
    """'projects/<p>', 'projects/<p>/topics/<t>' or 'extensions/<id>' owning a template path (None = workspace level)."""
    parts = rel.parts
    if len(parts) >= 4 and parts[0] == "projects" and parts[2] == "topics":
        return "/".join(parts[:4])
    if len(parts) >= 2 and parts[0] in ("projects", "extensions") and not (len(parts) == 2 and "." in parts[1]):
        return "/".join(parts[:2])          # a project, or a default extension (extensions/README.md is not one)
    return None


def copy_templates(ws: Path) -> list[str]:
    """Copy templates/workspace into ws - only files that do not exist yet.

    Text files are rendered ({{CODE_DIR}}, {{WORKSPACE}}, {{STATE_DIR}}, {{VERSION}}). Default projects and topics
    are seeded once: one the user deleted or renamed (folder gone after it was seeded) is never
    re-created by a later init / update. Seeded units are recorded in install.json (`seeded`)."""
    src_root = config.TEMPLATES_DIR / "workspace"
    created: list[str] = []
    ws.mkdir(parents=True, exist_ok=True)
    if not src_root.is_dir():
        return created
    state = _install_state()
    seeded = set(state.get("seeded", []))
    if "seeded" not in state and state.get("initialized"):
        seeded |= {"projects/general", "projects/general/topics/inbox"}   # installed before 2.0.0a2
    variables = template_vars(ws)
    # Workspaces made before 2.0.0a33 keep their layout (system/update, server, tasks... and the tutorial project):
    # the 2.0.0a33 system topics are not added next to them (Settings -> Templates adds the starter packs).
    if (ws / "projects/system/topics/update").is_dir() or (ws / "projects/tutorial").is_dir():
        seeded |= {"projects/system/topics/tutorial", "projects/system/topics/harness"}
        skip_new = {"projects/system/topics/tutorial", "projects/system/topics/harness"}
    else:
        skip_new = set()
    units: set[str] = set()
    for src in sorted(src_root.rglob("*")):
        rel = src.relative_to(src_root)
        unit = _seed_unit(rel)
        if unit:
            parent = _seed_unit(Path(unit).parent.parent) if "/topics/" in unit else None
            if unit in skip_new and not (ws / unit).is_dir():
                continue
            if (unit in seeded and not (ws / unit).is_dir()) or \
               (parent and parent in seeded and not (ws / parent).is_dir()):
                continue                                  # removed by the user: leave it gone
            units.add(unit)
        dst = ws / rel
        if src.is_dir():
            dst.mkdir(parents=True, exist_ok=True)
        elif not dst.exists():
            dst.parent.mkdir(parents=True, exist_ok=True)
            if src.suffix in RENDERED_SUFFIXES:
                dst.write_text(render_template(src.read_text(encoding="utf-8"), variables), encoding="utf-8")
                shutil.copymode(src, dst)
            else:
                shutil.copy2(src, dst)
            created.append(str(rel))
    if units - seeded:
        _save_install_state(seeded=sorted(seeded | units))
    return created


def claude_settings_defaults() -> bool:
    """~/.claude/settings.json defaults, each set only when the user has not chosen:
    - keep transcripts ~10 years (sessions are resumed for months);
    - no AI credit in the commits and pull requests Claude makes (no Co-Authored-By trailer, no "Generated with"
      line): the work is the user's. `attribution` (or the older `includeCoAuthoredBy`) already set = left as is."""
    p = config.claude_dir() / "settings.json"
    data = config.read_json(p, {})
    if not isinstance(data, dict):
        return False
    changed = False
    if "cleanupPeriodDays" not in data:
        data["cleanupPeriodDays"] = 3650
        changed = True
    if "attribution" not in data and "includeCoAuthoredBy" not in data:
        data["attribution"] = {"commit": "", "pr": ""}
        changed = True
    if changed:
        config.write_json(p, data)
    return changed


def detect_timezone() -> str:
    """System time zone (the one the cron daemon uses): timedatectl, /etc/timezone, else UTC."""
    code, out = run(["timedatectl", "show", "-p", "Timezone", "--value"], timeout=5)
    tz = out.strip().splitlines()[0].strip() if code == 0 and out.strip() else ""
    if not tz:
        try:
            tz = Path("/etc/timezone").read_text().strip()
        except OSError:
            tz = ""
    return tz or "UTC"


def _is_public_bind(ip: str) -> bool:
    if ip in ("0.0.0.0", "::", "", "*"):
        return True
    try:
        a = ipaddress.ip_address(ip)
    except ValueError:
        return False        # host name: cannot judge here
    if a.is_loopback or a.is_link_local or a.is_private:
        return False
    if a.version == 4 and a in ipaddress.ip_network("100.64.0.0/10"):   # Tailscale / CGNAT
        return False
    return True


def update_topic() -> str:
    """The topic that handles updates: `system/harness` since 2.0.0a33, `system/update` on older workspaces."""
    with contextlib.suppress(Exception):
        ws = config.workspace()
        if (ws / "projects/system/topics/update").is_dir() and not (ws / "projects/system/topics/harness").is_dir():
            return "system/update"
    return "system/harness"


# ---- default managed jobs ------------------------------------------------------------------
def default_jobs() -> list[tuple[str, dict]]:
    """(key, job) created once by init. Shell commands use the absolute `maxxing` path."""
    crons = _optional("crons")
    mx = crons.maxxing_bin() if crons is not None else "maxxing"
    can_update = update_source() is not None       # no git remote (and no license): the weekly check could only fail
    return [
        ("memory-compaction", dict(COMPACTION_JOB)),
        ("check-updates", {
            "name": "Check for updates", "schedule": "0 9 * * 1", "kind": "shell",
            "command": f"{mx} update --check --notify", "enabled": can_update, "notify": "failure",
            "timeout_s": 300}),
        ("morning-tasks", {
            "name": "Morning tasks", "schedule": "0 8 * * *", "kind": "claude",
            "topic_path": "projects/general/topics/inbox",
            "prompt": ("Use the maxxing-tasks skill to read tasks.json. Reply with a short morning brief: "
                       "overdue tasks, then tasks due today, one line each (title, due date, priority), "
                       "most urgent first, then the number of tasks in progress. If nothing is due, say "
                       "so in one line. Do not change any task."),
            "model": "", "reuse_session": False, "enabled": False, "notify": "always", "timeout_s": 600}),
    ] + _deps_jobs(mx)


def _deps_jobs(mx: str) -> list[tuple[str, dict]]:
    deps = _optional("deps")
    return deps.default_jobs(mx) if deps is not None else []


OFF_ON_EXISTING_INSTALLS = {"deps-clean", "deps-check"}   # 2.0.0a70 weekly jobs: on for new installs only


def ensure_default_crons() -> str:
    """Create the default jobs once each (never re-created after the user deleted them)."""
    crons = _optional("crons")
    if crons is None:
        return "crons module not available - skipped"
    done = set(_install_state().get("default_crons", []))
    existing_install = bool(done)                  # jobs added by a later version arrive off there (no silent change)
    todo = [(k, j) for k, j in default_jobs() if k not in done]
    if not todo:
        return "default jobs already created"
    made, problems = [], []
    try:
        names = {j.get("name") for j in crons.list_jobs()}
    except Exception as e:  # noqa: BLE001
        return f"could not create the default jobs: {e}"
    pending = list(_install_state().get("enable_after_onboarding", []))
    for key, job in todo:
        try:
            if job["name"] not in names:
                if existing_install and key in OFF_ON_EXISTING_INSTALLS:
                    job = {**job, "enabled": False}
                created = crons.create_job(dict(job))
                made.append(job["name"] + ("" if job.get("enabled", True) else " (disabled)"))
                if key in ENABLE_AFTER_ONBOARDING and isinstance(created, dict) and created.get("id"):
                    pending.append(created["id"])
            done.add(key)
        except Exception as e:  # noqa: BLE001
            if getattr(e, "code", "") == "invalid_topic":
                done.add(key)                  # its topic was deleted by the user: do not insist
            problems.append(f"{job['name']}: {e}")
    _save_install_state(default_crons=sorted(done), enable_after_onboarding=pending)
    msg = ("created " + ", ".join(made)) if made else "default jobs ready"
    return msg + (f" - problems: {'; '.join(problems)}" if problems else "")


def enable_pending_jobs() -> list[str]:
    """End of the onboarding with Claude signed in: turn on the default jobs created off for that reason (Memory
    compaction), once. A job the user changed meanwhile is left as it is; existing installs have no pending job."""
    pending = _install_state().get("enable_after_onboarding") or []
    if not pending:
        return []
    crons = _optional("crons")
    if crons is None:
        return []
    turned_on = []
    for cid in pending:
        try:
            job = crons.get_job(cid)
            if job and not job.get("enabled") and job.get("created") == job.get("updated"):
                crons.update_job(cid, {"enabled": True})
                turned_on.append(cid)
        except Exception:  # noqa: BLE001 - never break the onboarding
            pass
    _save_install_state(enable_after_onboarding=[])
    return turned_on


def _no_systemd() -> bool:
    """No systemd to write units for, or tests/dev (MAXXING_SPAWN=direct)."""
    return os.environ.get("MAXXING_SPAWN") == "direct" or not SYSTEMD_DIR.is_dir()


# ---- jobs slice ----------------------------------------------------------------------------
_SLICE_MEMORY_RE = re.compile(r"^\d+(\.\d+)?[%KMGT]?$")


def jobs_slice_text(cfg: dict | None = None) -> str:
    """The jobs slice: the memory budget of the jobs running at once and the background CPU weight (`maxxing heavy`
    runs there too; maxxing/cpu.py)."""
    from . import cpu
    cfg = cfg if cfg is not None else config.load_config()
    cap = str(cfg.get("jobs_memory_max") or "").strip()
    limit = f"MemoryMax={cap}\n" if cap and cap.lower() != "infinity" and _SLICE_MEMORY_RE.match(cap) else ""
    return cpu.slice_text(cpu.BACKGROUND, cfg, extra=limit)


def ensure_jobs_slice() -> str:
    """Write /etc/systemd/system/maxxing-jobs.slice (the memory budget shared by the jobs running at once) when it
    changed, then daemon-reload. Skipped without systemd and in tests/dev (MAXXING_SPAWN=direct)."""
    if _no_systemd():
        return "skipped (no systemd)"
    try:
        if not _write_if_changed(JOBS_SLICE_PATH, jobs_slice_text()):
            return "unchanged"
    except OSError as e:
        return f"not written: {e}"
    systemctl("daemon-reload")
    return "written"


# ---- CPU priorities (maxxing/cpu.py) -------------------------------------------------------
SERVICE_CPU_NAME = "30-cpu-priority.conf"


def service_cpu_path() -> Path:
    return UNIT_PATH.with_name(UNIT_PATH.name + ".d") / SERVICE_CPU_NAME


def service_cpu_text() -> str:
    from . import cpu
    return ("# Harness Maxxing - CPU priorities: the web server (the UI) goes first when the processor is full\n"
            "# (weight of the slice: config `cpu_priorities`, Settings -> System; taken at the next restart)\n"
            f"[Service]\nSlice={cpu.SLICES[cpu.LIVE]}\n")


def cpu_files(cfg: dict | None = None) -> dict[Path, str]:
    """Every file of the CPU priorities and its text: the live and turns slices, the server's drop-in (the jobs slice
    is written by ensure_jobs_slice). Setting off = the same files with weight 100 (nothing deleted)."""
    from . import cpu
    cfg = cfg if cfg is not None else config.load_config()
    return {cpu.SLICE_DIR / cpu.SLICES[cpu.LIVE]: cpu.slice_text(cpu.LIVE, cfg),
            cpu.SLICE_DIR / cpu.SLICES[cpu.NORMAL]: cpu.slice_text(cpu.NORMAL, cfg),
            service_cpu_path(): service_cpu_text()}


def _write_if_changed(path: Path, text: str) -> bool:
    if path.is_file() and path.read_text() == text:
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text)
    os.chmod(tmp, 0o644)
    os.replace(tmp, path)
    return True


def ensure_cpu_slices(jobs: str | None = None, apply_now: bool = True) -> str:
    """Write the slices of the CPU priorities (+ the jobs slice) when they changed, then daemon-reload and give the
    running slices their new weight at once (`set-property --runtime`). The server moves into the live slice at its
    next restart (never restarted here). Skipped without systemd and in tests/dev (MAXXING_SPAWN=direct)."""
    if _no_systemd():
        return "skipped (no systemd)"
    from . import cpu
    cfg = config.load_config()
    jobs = ensure_jobs_slice() if jobs is None else jobs     # `maxxing init` wrote it just before
    try:
        changed = [p for p, text in cpu_files(cfg).items() if _write_if_changed(p, text)]
    except OSError as e:
        return f"not written: {e}"
    if changed:
        systemctl("daemon-reload")
    if (changed or jobs == "written") and apply_now:
        for level, name in cpu.SLICES.items():
            if (cpu.CGROUP_ROOT / "maxxing.slice" / name).is_dir():      # running: its weight now, not after a reboot
                w = cpu.weight(level, cfg)
                systemctl("set-property", "--runtime", name, f"CPUWeight={w}", f"IOWeight={w}", timeout=15)
    if not changed and jobs != "written":
        return "unchanged"
    return "written (" + ("on" if cpu.enabled(cfg) else "off: equal weights") + ")"


def check_cpu_priorities() -> Check | None:
    """The slice files match the setting (a restored config, an install older than the feature)."""
    if _no_systemd():
        return None
    from . import cpu
    cfg = config.load_config()
    files = {JOBS_SLICE_PATH: jobs_slice_text(cfg), **cpu_files(cfg)}
    wrong = [p.name for p, text in files.items() if not p.is_file() or p.read_text(errors="replace") != text]
    state = "on" if cpu.enabled(cfg) else "off"
    if wrong:
        return _c("cpu_priorities", WARN, f"CPU priorities ({state}): {len(wrong)} file(s) missing or out of date",
                  ", ".join(wrong), "maxxing init")
    if cpu.enabled(cfg) and UNIT_PATH.is_file():
        code, out = systemctl("show", "-p", "Slice", "--value", SERVICE, timeout=10)
        if code == 0 and out.strip() and out.strip() != cpu.SLICES[cpu.LIVE]:
            return _c("cpu_priorities", INFO, "CPU priorities on, the server joins its slice at its next restart",
                      f"now in {out.strip()}", f"{RESTART_CMD}  (a few seconds without the UI)")
    return _c("cpu_priorities", OK, f"CPU priorities {state}" + ("" if state == "on" else " (equal weights)"))


# ---- init ----------------------------------------------------------------------------------
def _cfg_raw() -> dict:
    raw = config.read_json(config.config_path(), {})
    return raw if isinstance(raw, dict) else {}


def do_init(a: argparse.Namespace) -> dict:
    report: dict[str, Any] = {}
    st = config.STATE
    st.mkdir(parents=True, exist_ok=True)
    os.chmod(st, 0o700)

    raw = _cfg_raw()
    flags = {"workspace": a.workspace, "files_root": a.files_root, "port": a.port, "bind": a.bind,
             "public_url": a.public_url, "timezone": a.timezone, "language": a.language,
             "system_clock": a.system_clock, "claude_dir": getattr(a, "claude_dir", None)}
    if a.bind is not None and _is_public_bind(a.bind) and not _is_hostname(a.bind):
        raise SystemExit(f"Refusing to bind {a.bind!r}: use 127.0.0.1 (behind Caddy) or the Tailscale IP.")
    if a.timezone is not None:                    # same zone check as PUT /api/settings, before anything is written
        a.timezone = flags["timezone"] = config.LEGACY_ZONES.get(a.timezone, a.timezone)
        try:
            if a.timezone in config.PSEUDO_ZONES:
                raise ValueError
            ZoneInfo(a.timezone)
        except Exception:
            raise SystemExit(f"Unknown time zone {a.timezone!r}: use an IANA name such as Europe/Paris.") from None
    url = a.public_url.strip().rstrip("/") if a.public_url is not None else None   # normalised once, as PUT /api/settings
    if url and not config.PUBLIC_URL_RE.match(url):
        raise SystemExit(f"Invalid --public-url {a.public_url!r}: it must look like https://ui.example.com")
    for k, v in flags.items():
        if v is not None:
            raw[k] = str(Path(v).expanduser().resolve()) if k in ("workspace", "files_root", "claude_dir") and v else v
    if url is not None:
        raw["public_url"] = url
    raw.setdefault("workspace", config.DEFAULT_CONFIG["workspace"])
    if "files_root" not in raw:
        ws = Path(raw["workspace"])
        h = home()
        raw["files_root"] = str(h) if h == ws or h in ws.parents else str(ws)
    for k in ("bind", "port", "language"):
        raw.setdefault(k, config.DEFAULT_CONFIG[k])
    raw.setdefault("timezone", detect_timezone())
    raw.setdefault("public_url", "")
    old = _install_state()
    before_a70 = bool(old.get("default_crons"))   # an install that already had its default jobs
    older = bool(old.get("version") or old.get("initialized") or old.get("default_crons"))
    # each written once: installed before 2.0.0a70 = background programs of jobs keep living, as they did, and the
    # turn / job unit protections (new there) are off; health problems in the feed: new installs only (they may
    # reach Telegram; an older install turns it on itself); Tasks became optional, off for new installs, older ones
    # keep the page they had; 2.0.0a132: Agents and the plan usage widget on for new installs, older ones keep what
    # they had (off unless switched on)
    for k, v in (("cron_keep_background", before_a70), ("unit_hardening", not before_a70),
                 ("health_feed", not older), ("tasks_page", older), ("agents_page", not older),
                 ("usage_widget", not older)):
        raw.setdefault(k, v)
    if not older and "permission_mode" not in raw:
        if _sandbox_ready():
            # a new install: sessions work inside their topic folder (mode sandbox), the `system` project keeps full
            # access (it repairs and changes Harness itself); an older install keeps the mode it had
            raw["permission_mode"] = "sandbox"
            raw["sandbox_default"] = True
        else:
            # the sandbox cannot start here: full access stays, said at the install and by doctor until a mode is chosen
            raw["sandbox_fallback"] = _sandbox_missing()
            report["permission_warning"] = (
                f"permissions full access: the sandbox cannot start on this server ({', '.join(raw['sandbox_fallback'])})"
                " - `maxxing agents sandbox-setup` (as root), then Settings -> Claude -> Permissions -> Sandbox")
    if getattr(a, "count", None):                 # answered in the installer: never turned on by itself after that
        reg = raw.get("register") if isinstance(raw.get("register"), dict) else {}
        raw["register"] = {**reg, "count": a.count == "yes", "asked": True}
    from . import register                        # once (2.0.0a94): anonymous counter on unless the user was asked
    register.migrate(raw)
    config.write_json(config.config_path(), raw)
    for sub in ("sessions", "crons", "telegram", "backup", "trash", "logs"):
        config.state_dir(sub)
    report["config"] = {k: raw[k] for k in ("workspace", "files_root", "bind", "port", "public_url",
                                             "timezone", "language")}

    if a.secret_from_stdin:
        if a.secret_from_stdin not in STDIN_SECRETS:
            raise SystemExit(f"--secret-from-stdin accepts: {', '.join(STDIN_SECRETS)}")
        val = sys.stdin.read().strip()
        config.set_secret(a.secret_from_stdin, val or None)
        report["secret"] = f"{a.secret_from_stdin} {'stored' if val else 'removed'}"
    if config.secrets_path().exists():
        os.chmod(config.secrets_path(), 0o600)
    if (st / "secret-files").is_dir():
        os.chmod(st / "secret-files", 0o700)

    ws = Path(raw["workspace"])
    report["workspace_created"] = copy_templates(ws)
    if raw.pop("sandbox_default", None):
        report["permission_mode"] = "sandbox (project system: full access)"
        _system_full_access(ws)
        config.write_json(config.config_path(), raw)
    report["skills"] = install_skills()
    report["claude_settings"] = "defaults set (transcripts kept, no AI credit in commits)" if claude_settings_defaults() else "unchanged"
    report["crons"] = "skipped (--no-crons)" if a.no_crons else ensure_default_crons()
    report["jobs_slice"] = ensure_jobs_slice()
    report["cpu_priorities"] = ensure_cpu_slices(report["jobs_slice"])
    report["service_memory"] = ensure_service_memory()
    cr = _optional("crons")
    # lines are guarded or not depending on the clock mode; older lines get `--detach` (job units)
    with contextlib.suppress(Exception):
        cr and cr.sync_crontab()
    _save_install_state(version=__version__, code_dir=str(config.CODE), initialized=time.time())
    from . import security
    if not security.password_is_set():
        report["setup_link"] = f"{cli._base(config.load_config())}/setup?token={security.ensure_setup_token()}"
    return report


def _sandbox_ready() -> bool:
    """What the mode `sandbox` needs is on this server (the AppArmor profile over bubblewrap is loaded when missing)."""
    from . import agent_guard
    try:
        agent_guard.ensure_profile()
        return bool(agent_guard.available(fresh=True)["ok"])
    except Exception:  # noqa: BLE001 - never a reason to fail an install
        return False


def _system_full_access(ws: Path) -> None:
    """The topics of the `system` project in mode bypass, where the server's default is the sandbox."""
    from . import workspace
    topics = ws / "projects/system/topics"
    for d in sorted(topics.iterdir()) if topics.is_dir() else []:
        if d.is_dir() and not workspace._folder_meta(d).get("permission_mode"):
            workspace._set_folder_meta(d, "permission_mode", "bypass")


def _is_hostname(s: str) -> bool:
    try:
        ipaddress.ip_address(s)
        return False
    except ValueError:
        return s not in ("", "*")


def cmd_init(a) -> int:
    r = do_init(a)
    if a.json:
        print(json.dumps(r, indent=2))
        return 0
    if a.quiet:
        return 0
    c = r["config"]
    print(f"Harness Maxxing {__version__} - init")
    line(OK, f"state      {config.STATE}")
    line(OK, f"config     bind {c['bind']}:{c['port']}  tz {c['timezone']}  lang {c['language']}"
             + (f"  url {c['public_url']}" if c["public_url"] else ""))
    n = len(r["workspace_created"])
    line(OK, f"workspace  {c['workspace']}" + (f" ({n} file(s) created)" if n else " (unchanged)"))
    sk = r["skills"]
    line(OK, f"skills     {len(sk['installed'])} installed in {skills_target()}"
             + (f", removed {', '.join(sk['removed'])}" if sk["removed"] else ""))
    for b in sk["backed_up"]:
        line(WARN, f"an existing skill was replaced; previous copy kept in {b}")
    line(OK, f"claude     {r['claude_settings']}")
    line(INFO if "skipped" in r["crons"] or "not" in r["crons"] else OK, f"jobs       {r['crons']}")
    if r.get("permission_warning"):
        line(WARN, r["permission_warning"])
    if r.get("secret"):
        line(OK, f"secret     {r['secret']}")
    if r.get("setup_link"):
        print(f"\nFirst sign-in (one-time link, valid 1 h - `maxxing setup-link` for a fresh one):\n  {r['setup_link']}")
    return 0


def _cfg_init(p: argparse.ArgumentParser) -> None:
    p.add_argument("--workspace", help="workspace folder (default /root/maxxing)")
    p.add_argument("--files-root", help="root folder shown in the Files page (default: home)")
    p.add_argument("--port", type=int, help="HTTP port (default 8787)")
    p.add_argument("--bind", help="listen address: 127.0.0.1 or the Tailscale IP (never 0.0.0.0)")
    p.add_argument("--public-url", help="public URL, e.g. https://ui.example.com ('' to clear)")
    p.add_argument("--timezone", help="IANA time zone, e.g. Europe/Paris (default: system)")
    p.add_argument("--language", choices=list(config.LANGUAGES), help="UI language")
    p.add_argument("--count", choices=["yes", "no"],
                   help="the anonymous daily count of installations, as answered at the installation")
    p.add_argument("--system-clock", choices=["follow", "keep"],
                   help="follow: the system zone follows the configured one; keep: never touch it (shared server)")
    p.add_argument("--claude-dir", help="Claude Code folder for Harness Maxxing (default ~/.claude): another one keeps "
                                        "it apart from a Claude Code already used here ('' = ~/.claude)")
    p.add_argument("--secret-from-stdin", metavar="NAME",
                   help=f"store a secret read from stdin ({', '.join(STDIN_SECRETS)})")
    p.add_argument("--no-crons", action="store_true", help="do not create the default jobs")
    p.add_argument("--quiet", action="store_true", help="no output")
    p.add_argument("--json", action="store_true", help="JSON report")


# ---- doctor --------------------------------------------------------------------------------
Check = dict


def _c(cid: str, level: str, title: str, detail: str = "", fix: str = "") -> Check:
    return {"id": cid, "level": level, "title": title, "detail": detail, "fix": fix}



def uv_bin() -> str | None:
    if USER_MODE and (home() / ".local" / "bin" / "uv").exists():     # the user's own, not the system's
        return str(home() / ".local" / "bin" / "uv")
    if Path("/usr/local/bin/uv").exists():            # the pinned one (deps.toml) before any other on PATH
        return "/usr/local/bin/uv"
    p = home() / ".local" / "bin" / "uv"
    return shutil.which("uv") or (str(p) if p.exists() else None)



def _listen_addrs(port: int) -> list[str]:
    """Addresses listening on TCP `port` (from /proc/net/tcp*)."""
    if mac.is_mac():
        return mac.listen_addrs(port)
    out = []
    for fn, v6 in (("/proc/net/tcp", False), ("/proc/net/tcp6", True)):
        try:
            rows = Path(fn).read_text().splitlines()[1:]
        except OSError:
            continue
        for r in rows:
            f = r.split()
            if len(f) < 4 or f[3] != "0A":
                continue
            addr, prt = f[1].split(":")
            if int(prt, 16) != port:
                continue
            raw = bytes.fromhex(addr)
            if v6:
                raw = b"".join(raw[i:i + 4][::-1] for i in range(0, 16, 4))
                out.append(str(ipaddress.IPv6Address(raw)))
            else:
                out.append(str(ipaddress.IPv4Address(raw[::-1])))
    return out


def _crontab_text() -> str | None:
    f = os.environ.get("MAXXING_CRONTAB_FILE")
    if f:
        try:
            return Path(f).read_text()
        except OSError:
            return ""
    code, out = run(["crontab", "-l"], timeout=10)
    if code == 127:
        return None
    return out if code == 0 else ""


def git_auth_env(token: str | None, env: dict | None = None) -> dict:
    """Git environment with the update token passed through GIT_CONFIG_* variables - never in the
    command line, where `ps` would show it to every user of the server (same as backup.py)."""
    out = dict(os.environ if env is None else env)
    out["GIT_TERMINAL_PROMPT"] = "0"
    if token:
        out.update(GIT_CONFIG_COUNT="1", GIT_CONFIG_KEY_0="http.extraHeader", GIT_CONFIG_VALUE_0=auth_header(token))
    return out


def _git(*args: str, timeout: float = 30, token: str | None = None) -> tuple[int, str]:
    return run(["git", "-C", str(config.CODE), *args], timeout=timeout, env=git_auth_env(token))


def auth_header(token: str) -> str:
    b = base64.b64encode(f"x-access-token:{token}".encode()).decode()
    return f"Authorization: Basic {b}"


def _current_branch() -> str:
    code, out = _git("rev-parse", "--abbrev-ref", "HEAD")
    return out.strip() if code == 0 else "main"


PYTHON_MIN = (3, 11)        # tomllib (depcheck, claude_update); same floor as requires-python in pyproject.toml


def check_python() -> Check:
    v = sys.version_info
    lvl = OK if v >= PYTHON_MIN else FAIL
    return _c("python", lvl, f"Python {v.major}.{v.minor}.{v.micro}", sys.executable,
              "" if lvl == OK else "re-run install.sh (uv installs a recent Python)")


def check_uv() -> Check:
    b = uv_bin()
    if not b:
        return _c("uv", WARN, "uv not found", "needed by `maxxing update`",
                  f"bash {config.CODE}/install.sh (installs a pinned, checksum-verified uv)")
    code, out = run([b, "--version"], timeout=10)
    return _c("uv", OK if code == 0 else WARN, out.strip() or "uv", b)



def check_skill_listing(cfg: dict) -> Check | None:
    """Every skill's name + description is in every prompt, within Claude Code's budget (1% of the context window, raised
    to 3% for Harness's turns, engines/claude_code.py skill_listing_fraction): what the newest sessions really got, else the size."""
    from . import depcheck
    roots = [Path(str(cfg.get("workspace") or "/root/maxxing")) / ".claude" / "skills", skills_target()]
    st = depcheck.skill_listing(roots)
    live = depcheck.last_listing(config.claude_dir() / "projects")
    if live and live["count"]:
        title = (f"{live['count']} skills listed in the last session ({live['chars']:,} characters, "
                 f"~{live['chars'] // 4:,} tokens)")
    elif st["count"]:
        title = f"{st['count']} skills listed in every prompt ({st['chars']:,} characters, ~{st['chars'] // 4:,} tokens)"
    else:
        return None
    if not live or not live["dropped"]:
        return _c("skill_listing", OK, title)
    names = ", ".join(live["dropped"][:8]) + (" ..." if len(live["dropped"]) > 8 else "")
    return _c("skill_listing", INFO, f"{title}: {len(live['dropped'])} without their description",
              f"over Claude Code's budget, these are listed by name only and Claude picks them less reliably: {names}",
              "raise the share of the context given to the list (config skill_listing_fraction, 0.03 by default; "
              "\"skillListingBudgetFraction\" in ~/.claude/settings.json for the terminal), or move project-specific "
              "skills into projects/<p>/.claude/skills")


def check_deps() -> Check:
    """`maxxing doctor --deps`: known vulnerabilities (OSV) in the installed lockfiles."""
    from . import depcheck
    try:
        r = depcheck.osv_scan()
    except Exception as e:  # noqa: BLE001 - offline / OSV down
        return _c("deps", INFO, "dependency check skipped (OSV not reachable)", str(e)[:120])
    if not r["vulnerable"]:
        return _c("deps", OK, f"no known vulnerability in {r['checked']} installed packages", "osv.dev")
    lines = [f"{v['where']}: {v['name']} {v['version']} ({', '.join(v['ids'])})" for v in r["vulnerable"]]
    return _c("deps", WARN, f"{len(lines)} installed package(s) with a known vulnerability", "; ".join(lines),
              "maxxing update --check (a newer release may fix it), else tell the maintainers")



def check_service() -> Check:
    code, out = systemctl("is-active", SERVICE, timeout=10)
    state = out.strip() or "unknown"
    if code == 127:
        return _c("service", WARN, "systemd not available", "the service cannot be checked")
    if not UNIT_PATH.exists() and state != "active":
        return _c("service", WARN, f"service {SERVICE} not installed", "",
                  "run install.sh (or start manually: maxxing serve)")
    if state == "active":
        return _c("service", OK, f"service {SERVICE} active")
    return _c("service", FAIL, f"service {SERVICE} {state}", "",
              f"{LOGS_CMD} ; {RESTART_CMD}")


def is_wsl(osrelease: str = "/proc/sys/kernel/osrelease") -> bool:
    """Inside Windows Subsystem for Linux (its kernel says so)."""
    try:
        return "microsoft" in Path(osrelease).read_text().lower()
    except OSError:
        return False


def check_wsl(osrelease: str = "/proc/sys/kernel/osrelease", systemd_dir: str = "/run/systemd/system") -> Check | None:
    """Windows (WSL 2): systemd must run in the distribution, and Windows stops a distribution nobody uses - the
    scheduled task of install.ps1 keeps it running (it cannot be seen from here, so it is only a reminder)."""
    if not is_wsl(osrelease):
        return None
    if not Path(systemd_dir).is_dir():
        return _c("wsl", WARN, "WSL: systemd is off in this distribution", "the service cannot run without it",
                  "printf '[boot]\\nsystemd=true\\n' >> /etc/wsl.conf ; then in Windows: wsl --shutdown")
    return _c("wsl", INFO, "WSL: systemd runs",
              "Windows stops this distribution when nothing uses it, and Harness Maxxing with it; the task "
              "'Harness Maxxing (WSL)' (Windows Task Scheduler, made by install.ps1) keeps it running",
              "if Harness Maxxing stops when you close your terminals: run install.ps1 again, or in PowerShell: "
              "Start-ScheduledTask -TaskName 'Harness Maxxing (WSL)'")


def hardening_path() -> Path:
    return UNIT_PATH.with_name(UNIT_PATH.name + ".d") / HARDENING_NAME


SERVICE_MEMORY_NAME = "20-memory.conf"
SERVICE_MEMORY = ("# Harness Maxxing - memory cap of the web server (audit F01; sessions and jobs run in their own units)\n"
                  "[Service]\nMemoryMax=60%\n")


def service_memory_path() -> Path:
    return UNIT_PATH.with_name(UNIT_PATH.name + ".d") / SERVICE_MEMORY_NAME


def ensure_service_memory() -> str:
    """A web service unit written before 2.0.0a70 has no MemoryMax: a drop-in adds one (every `maxxing init`, so
    every update; install.sh now writes it in the unit itself, sized from the RAM)."""
    if _no_systemd() or not UNIT_PATH.is_file():
        return "skipped"
    try:
        if "MemoryMax=" in UNIT_PATH.read_text():
            return "in the unit"
        if not _write_if_changed(service_memory_path(), SERVICE_MEMORY):
            return "unchanged"
    except OSError as e:
        return f"not written: {e}"
    systemctl("daemon-reload")
    return "written"


def check_hardening() -> Check | None:
    if USER_MODE or not UNIT_PATH.exists():       # a user's unit cannot take these settings
        return None
    p = hardening_path()
    if not p.is_file():
        return _c("hardening", INFO, "service sandboxing not applied", "installed before 2.0.0a32",
                  "maxxing harden  (restarts the service)")
    if p.read_text(errors="replace") != HARDENING:
        return _c("hardening", INFO, "service sandboxing differs from this version", str(p),
                  "maxxing harden  (restarts the service)")
    return _c("hardening", OK, "service sandboxing applied", str(p))


CADDY_SITE = Path(os.environ.get("MAXXING_CADDY_SITE") or "/etc/caddy/claude-maxxing.caddy")
CADDY_BODY_MB = 2100                     # install.sh: request_body max_size (uploads up to 2 GB + multipart overhead)


def _caddy_max_mb(text: str) -> float | None:
    m = re.search(r"max_size\s+(\d+(?:\.\d+)?)\s*([KMG]i?B)?", text, re.I)
    if not m:
        return None
    unit = (m.group(2) or "B").upper().replace("I", "")
    return float(m.group(1)) * {"B": 1 / 1e6, "KB": 1 / 1e3, "MB": 1, "GB": 1e3}[unit]


def check_caddy_site(cfg: dict) -> Check | None:
    """The Caddy site written by an older installer: X-Frame-Options DENY (replaces the app's SAMEORIGIN, so the
    PDF viewer in Files stays blank) or a body limit below upload_max_mb."""
    try:
        text = CADDY_SITE.read_text(errors="replace")
    except OSError:
        return None
    problems, fixes = [], []
    if re.search(r'X-Frame-Options\s+"?DENY', text, re.I):
        problems.append("X-Frame-Options DENY: PDF previews in Files stay blank")
        fixes.append(f"sed -i 's/X-Frame-Options \"DENY\"/X-Frame-Options \"SAMEORIGIN\"/' {CADDY_SITE}")
    # upload_max_mb 0 = no cap in the app: Caddy's own limit is then the only one (compare with what install.sh writes)
    limit, want = _caddy_max_mb(text), int(cfg.get("upload_max_mb") or 0)
    if limit is not None and limit < (want or CADDY_BODY_MB):
        allows = f"the app allows {want} MB" if want else "the app has no limit"
        problems.append(f"uploads above {limit:g} MB are refused by Caddy ({allows})")
        # a bare byte count (`max_size 524288000`) too, like _caddy_max_mb reads it
        fixes.append(f"sed -i -E 's/max_size [0-9.]+ *([KMG]i?)?B?/max_size {CADDY_BODY_MB}MB/' {CADDY_SITE}")
    if not problems:
        return _c("caddy_site", OK, "Caddy site settings match this version", str(CADDY_SITE))
    # a copy first, and a reload only once the edited config is valid; an invalid edit puts the copy back (an
    # invalid site would stop the next restart)
    backup = f"cp -p {CADDY_SITE} {CADDY_SITE}.bak"
    check = (f"{{ caddy validate --config {CADDYFILE} --adapter caddyfile"
             f" || {{ cp -p {CADDY_SITE}.bak {CADDY_SITE}; false; }}; }}")
    return _c("caddy_site", WARN, "Caddy site from an older installer", "; ".join(problems),
              " && ".join([backup, *fixes, check, "systemctl reload caddy"]))


def check_infra_paths() -> Check | None:
    """Path sites (`maxxing infra site add`) named like a route of this version of the UI would hide that page."""
    try:
        from .infra import caddy
        sites = [x for x in caddy.list_sites() if x["mode"] == "path"]
    except Exception:  # noqa: BLE001
        return None
    if not sites:
        return None
    taken = [x["name"] for x in sites if x["name"] in caddy.reserved()]
    if not taken:
        return _c("infra_paths", OK, f"{len(sites)} site(s) under the Harness address", str(caddy.paths_dir()))
    return _c("infra_paths", WARN, "a site hides a page of Harness",
              ", ".join(f"/{n}/" for n in taken) + " is now used by the app",
              "; ".join(f"move it: maxxing infra site remove {n} && maxxing infra site add <new name> ..." for n in taken))


MEMINFO = Path("/proc/meminfo")
SMALL_RAM_MB = 4096                      # under 4 GiB (a "4 GB" VPS reports ~3.8): no swap = OOM risk (audit 2.2)


def check_memory() -> Check | None:
    """A small server without swap: every running Claude turn takes 200-300 MB, so a few at once (plus the
    service, a build...) can make the kernel kill one."""
    if mac.is_mac():                                # macOS grows its swap by itself: only the amount of RAM is told
        ram = mac.meminfo()["total"] // (1024 * 1024)
        return _c("memory", OK, f"{ram / 1024:.1f} GB of RAM") if ram else None
    try:
        info = {k: int(v.split()[0]) for k, v in (l.split(":", 1) for l in MEMINFO.read_text().splitlines() if ":" in l)}
    except (OSError, ValueError):
        return None
    ram, swap = info.get("MemTotal", 0) // 1024, info.get("SwapTotal", 0) // 1024
    if not ram:
        return None
    title = f"{ram / 1024:.1f} GB of RAM, {swap / 1024:.1f} GB of swap" if swap else f"{ram / 1024:.1f} GB of RAM, no swap"
    if ram >= SMALL_RAM_MB or swap >= 512:
        return _c("memory", OK, title)
    return _c("memory", WARN, title, "under 4 GB without swap: each running Claude turn uses 200-300 MB, local voice "
              "(Whisper), the browsers and video renders more - several at once can run out of memory",
              "fallocate -l 2G /swapfile && chmod 600 /swapfile && mkswap /swapfile && swapon /swapfile && "
              "echo '/swapfile none swap sw 0 0' >> /etc/fstab")


STALE_UNIT_DAYS = 7


def stale_units(show: str, now: float, days: int = STALE_UNIT_DAYS) -> list[tuple[str, int]]:
    """Programs started by hand (`systemd-run`: transient services) still running after `days` days, from the
    output of `systemctl show --timestamp=unix -p Id -p Transient -p ActiveEnterTimestamp <units>`. Turns
    (`maxxing-<id>`) and the services of the product are not listed: they end by themselves."""
    out = []
    for block in show.strip().split("\n\n"):
        f = dict(l.split("=", 1) for l in block.splitlines() if "=" in l)
        unit, ts = f.get("Id", ""), f.get("ActiveEnterTimestamp", "").lstrip("@")
        if f.get("Transient") != "yes" or not ts.isdigit() or re.match(r"maxxing-[0-9a-f]{8}\.service$", unit):
            continue
        age = int((now - int(ts)) // 86400)
        if age >= days:
            out.append((unit, age))
    return sorted(out, key=lambda x: -x[1])


def check_stale_units() -> Check | None:
    """Terminals, previews, test servers started by hand and forgotten: they keep memory and ports."""
    if not shutil.which("systemctl"):
        return None
    try:
        units = subprocess.run(["systemctl", "list-units", "--type=service", "--state=running", "--no-legend",
                                "--plain"], capture_output=True, text=True, timeout=10).stdout.split()
        units = [u for u in units if u.endswith(".service")]
        if not units:
            return None
        show = subprocess.run(["systemctl", "show", "--timestamp=unix", "-p", "Id", "-p", "Transient", "-p",
                               "ActiveEnterTimestamp", *units], capture_output=True, text=True, timeout=10).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    old = stale_units(show, time.time())
    if not old:
        return _c("stale_units", OK, "no program started by hand left running for a week")
    names = ", ".join(f"{u} ({d} d)" for u, d in old[:6])
    return _c("stale_units", WARN, f"{len(old)} program(s) started by hand running for more than "
              f"{STALE_UNIT_DAYS} days", names, f"if not needed any more: systemctl stop {old[0][0]}")


def check_bind(cfg: dict) -> Check:
    bind, port = str(cfg.get("bind")), int(cfg.get("port") or 8787)
    if _is_public_bind(bind) and not _is_hostname(bind):
        return _c("bind", FAIL, f"configured to listen on {bind}:{port} (reachable from the internet)", "",
                  "maxxing init --bind 127.0.0.1 && systemctl restart claude-maxxing (put Caddy or Tailscale in front)")
    live = _listen_addrs(port)
    public = [a for a in live if _is_public_bind(a)]
    if public:
        return _c("bind", FAIL, f"port {port} is listening on {', '.join(public)}",
                  "something listens on a public interface", f"ss -ltnp 'sport = :{port}'")
    return _c("bind", OK, f"listens on {bind}:{port} (not public)",
              ", ".join(live) if live else "nothing listening right now")


def check_http(cfg: dict) -> Check:
    bind = str(cfg.get("bind") or "127.0.0.1")
    host = "127.0.0.1" if bind in ("0.0.0.0", "::", "") else bind
    if ":" in host:
        host = f"[{host}]"
    url = f"http://{host}:{cfg.get('port') or 8787}/api/auth/state"
    status, body = http_get(url, timeout=5)
    if status == 200:
        try:
            v = json.loads(body).get("version", "?")
        except ValueError:
            v = "?"
        return _c("http", OK, f"server answers on {url} (version {v})")
    return _c("http", FAIL, "server does not answer", f"{url}: {status or body}",
              f"{STATUS_CMD} ; {LOGS_CMD}")


def check_public_url(cfg: dict) -> Check:
    url = (cfg.get("public_url") or "").rstrip("/")
    if not url:
        return _c("public_url", INFO, "no public URL (local / SSH tunnel access)", "",
                  "domain access: re-run install.sh with ACCESS=domain DOMAIN=ui.example.com")
    status, body = http_get(url + "/api/auth/state", timeout=10)
    if status == 200:
        h = http_headers(url + "/api/auth/state", timeout=10)
        if "cf-ray" in h or h.get("server", "").lower() == "cloudflare":
            return _c("public_url", WARN, f"{url} reachable, but through the Cloudflare proxy",
                      "the server sees Cloudflare's addresses: sign-in alerts and login throttling cannot see the "
                      "real visitor IP",
                      "Cloudflare -> DNS -> this record -> Proxy status: DNS only (grey cloud)")
        return _c("public_url", OK, f"{url} reachable")
    hint = ("check the DNS A record points to this server, ports 80/443 are open, then "
            "journalctl -u caddy -n 50" if url.startswith("https") else "check Tailscale: tailscale status")
    return _c("public_url", WARN if url.startswith("http://") else FAIL, f"{url} not reachable",
              str(status or body), hint)


def check_caddy(cfg: dict) -> Check | None:
    if USER_MODE:                                 # the system's Caddy is not ours to check
        return None
    if not CADDY_SITE.exists() and (config.STATE / "reverse-proxy.conf").exists():
        return _c("caddy", OK, "served by your own web server (no Caddy)", str(config.STATE / "reverse-proxy.conf"))
    if not CADDY_SITE.exists():
        if (cfg.get("public_url") or "").startswith("https://"):
            return _c("caddy", WARN, "public URL is https but no Caddy site for Harness Maxxing",
                      str(CADDY_SITE), "re-run install.sh with ACCESS=domain (or configure your own proxy)")
        return None
    code, out = run(["caddy", "validate", "--config", str(CADDYFILE), "--adapter", "caddyfile"], timeout=30)
    if code == 127:
        return _c("caddy", FAIL, "Caddy site file present but caddy is not installed", "", "re-run install.sh")
    if code != 0:
        return _c("caddy", FAIL, "Caddy configuration invalid", out.strip()[-300:],
                  f"caddy validate --config {CADDYFILE} --adapter caddyfile")
    imported = CADDYFILE.exists() and str(CADDY_SITE) in CADDYFILE.read_text()
    if not imported:
        return _c("caddy", WARN, "Caddy site not imported", f"{CADDYFILE} has no 'import {CADDY_SITE}'",
                  f"echo 'import {CADDY_SITE}' >> {CADDYFILE} && systemctl reload caddy")
    code, out = systemctl("is-active", "caddy", timeout=10)
    if out.strip() != "active":
        return _c("caddy", FAIL, f"Caddy {out.strip() or 'inactive'}", "", "systemctl enable --now caddy")
    return _c("caddy", OK, "Caddy configuration valid and active")


def check_crontab() -> Check | None:
    crons = _optional("crons")
    if crons is None:
        return None
    try:
        jobs = crons.list_jobs()
    except Exception as e:  # noqa: BLE001
        return _c("crontab", WARN, "cannot list scheduled jobs", str(e))
    enabled = [j for j in jobs if j.get("enabled")]
    text = _crontab_text()
    if text is None:
        if mac.is_mac():
            fix = "crontab is part of macOS (/usr/bin/crontab): check that /usr/bin is in your PATH"
        elif config.user_mode():
            fix = f"ask an administrator of this machine: sudo {pkg.hint('cron')} && sudo systemctl enable --now {pkg.cron_service()}"
        else:
            fix = f"{pkg.hint('cron')} && systemctl enable --now {pkg.cron_service()}"
        return _c("crontab", FAIL, "cron is not installed", "", fix)
    missing = [j.get("name") or j.get("id") for j in enabled if str(j.get("id", "\0")) not in text]
    if missing:
        return _c("crontab", WARN, f"{len(missing)} enabled job(s) missing from the crontab",
                  ", ".join(map(str, missing)), "maxxing cron sync")
    return _c("crontab", OK, f"crontab in sync ({len(enabled)} enabled job(s))")


def check_timezone(cfg: dict) -> Check:
    """cron fires in the SYSTEM zone while next runs are computed in config timezone."""
    want, sys_tz = cfg.get("timezone") or "UTC", detect_timezone()
    if want == sys_tz:
        return _c("timezone", OK, f"time zone {want} (config = system)")
    if cfg.get("system_clock") == "keep":
        return _c("timezone", OK, f"time zone {want}, server clock kept at {sys_tz}",
                  "jobs check their schedule in the configured zone (system_clock = keep)")
    if mac.is_mac():
        change = f"sudo systemsetup -settimezone {want}"
    elif config.user_mode():
        change = f"ask an administrator: sudo timedatectl set-timezone {want} && sudo systemctl restart {pkg.cron_service()}"
    else:
        change = f"timedatectl set-timezone {want} && systemctl restart {pkg.cron_service()}"
    return _c("timezone", WARN, f"config time zone {want} differs from the system zone {sys_tz}",
              "scheduled jobs fire in the system zone, the UI shows times in the config zone",
              f"{change} (or: maxxing init --timezone {sys_tz})")


def check_messaging(cfg: dict) -> Check:
    """The messaging apps besides Telegram (Settings -> Messaging): on, linked, connected."""
    mx = _optional("messaging")
    if mx is None:
        return _c("messaging", INFO, "Messaging apps not available in this version", "")
    from .messaging import notify, store
    on = [cid for cid in mx.CHANNELS if store.settings(cid)["enabled"]]
    if not on:
        return _c("messaging", INFO, "No messaging app besides Telegram (optional)", "", "Settings -> Messaging")
    live = (notify.ask("health", "", timeout=5) or {})
    apps = live.get("apps")
    problems = []
    for cid in on:
        name = mx.CHANNELS[cid][0]
        if not store.settings(cid)["owners"]:
            problems.append(f"{name}: not linked")
        elif apps is not None and cid not in apps:
            problems.append(f"{name}: not running")
        elif apps is not None and (apps.get(cid) or {}).get("error"):
            problems.append(f"{name}: {apps[cid]['error']}")
    names = ", ".join(mx.CHANNELS[c][0] for c in on)
    if problems:
        return _c("messaging", WARN, f"Messaging apps: {len(problems)} of {len(on)} need attention", "; ".join(problems),
                  "Settings -> Messaging ; maxxing messaging status")
    if apps is None:
        return _c("messaging", INFO, f"Messaging apps on: {names} (server not reached)", str(live.get("error") or ""))
    return _c("messaging", OK, f"Messaging apps connected: {names}", "")


def check_telegram(cfg: dict) -> Check:
    st = None
    gw = _optional("telegram.gateway")
    if gw is not None:
        try:
            st = gw.status()
        except Exception:  # noqa: BLE001
            st = None
    tg = cfg.get("telegram") or {}
    configured = (st or {}).get("configured", bool(config.get_secret("telegram_token")))
    chat = (st or {}).get("chat") or ({"id": tg.get("chat_id")} if tg.get("chat_id") else None)
    if not configured:
        return _c("telegram", INFO, "Telegram not configured (optional)", "", "Settings -> Telegram")
    st = st or {}
    if st.get("poll_error_code") == "token_rejected":
        return _c("telegram", WARN, "Telegram rejected the bot token: the bot is offline", str(st.get("poll_error") or ""),
                  "Settings -> Telegram -> enter the new token from @BotFather")
    if not chat:
        link = st.get("link") or {}
        if link and not link.get("expired"):
            return _c("telegram", INFO, "Telegram bot set, link waiting for /start in Telegram", "",
                      "open the link shown in Settings -> Telegram")
        return _c("telegram", WARN, "Telegram bot set but no chat linked", "", "Settings -> Telegram -> Link")
    if not tg.get("user_ids"):
        return _c("telegram", WARN, "Telegram chat linked without its owner: the bot answers nobody",
                  "linked by hand or by a very old version", "Settings -> Telegram -> Link again")
    two = " · two-step sign-in on" if tg.get("two_factor") else ""
    age = st.get("last_poll_age")
    seen = "never" if age is None else f"{int(age)} s ago" if age < 120 else f"{int(age // 60)} min ago"
    if st and not st.get("running", True):
        return _c("telegram", WARN, "Telegram linked but the server is not reading its messages" + two,
                  f"poller stopped; last answer from Telegram {seen}"
                  + (f"; {st['poll_error']}" if st.get("poll_error") else ""),
                  f"{RESTART_CMD} ; maxxing telegram status")
    if st.get("poll_error"):
        return _c("telegram", WARN, "Telegram linked, the poller reports an error" + two, str(st["poll_error"]),
                  "maxxing telegram test")
    if age is not None and age > 300:
        return _c("telegram", WARN, f"Telegram linked but no answer from Telegram for {int(age // 60)} min" + two,
                  "the poller runs but getUpdates has not succeeded lately", "maxxing telegram test")
    err = st.get("sync_error") if ("sync_error" in st or "poll_error" in st) else st.get("last_error")
    if err:
        return _c("telegram", WARN, "Telegram linked, last thread sync failed" + two, str(err),
                  "maxxing telegram test" + (" (sign-in blocked? maxxing 2fa off)" if two else ""))
    note = " · threads off (Threaded Mode in @BotFather)" if st.get("topics_notice") else ""
    return _c("telegram", OK, f"Telegram linked (chat {chat.get('title') or chat.get('id')}){two}{note}",
              f"last answer from Telegram {seen}" if age is not None else "")


def backup_info(cfg: dict) -> dict:
    """{repo, age_h (last success), last_ok} - from the backup module, else its history file."""
    repo = (cfg.get("backup") or {}).get("repo") or ""
    last = None
    mod = _optional("backup")
    if mod is not None:
        try:
            s = mod.status() or {}
            repo, last = s.get("repo") or repo, s.get("last")
        except Exception:  # noqa: BLE001
            last = None
    if last is None:
        h = _optional("health")
        if h is not None:
            last = h.last_backup()
    age = (time.time() - float(last["at"])) / 3600 if last and last.get("at") else None
    return {"repo": repo, "age_h": age, "last_ok": (last or {}).get("ok")}


def check_backup(cfg: dict) -> Check:
    b = backup_info(cfg)
    if not b["repo"]:
        return _c("backup", INFO, "memory backup not configured (recommended)", "", "Settings -> Backup")
    if b["age_h"] is None:
        return _c("backup", WARN, f"backup to {b['repo']}: never ran", "", "maxxing backup run")
    if b["last_ok"] is False:
        return _c("backup", WARN, f"backup to {b['repo']}: last run failed ({b['age_h']:.0f} h ago)", "",
                  "maxxing backup run ; see Settings -> Backup for the error")
    lvl = OK if b["age_h"] < 48 else WARN
    return _c("backup", lvl, f"backup to {b['repo']}, last run {b['age_h']:.0f} h ago", "",
              "" if lvl == OK else "maxxing backup run ; check the job in Crons")


def check_voice() -> Check:
    from . import voice
    lvl, title, detail, fix = voice.doctor()
    return _c("voice", lvl, title, detail, fix)


def _sandbox_missing() -> list[str]:
    """What keeps the sandbox from starting (the result of the check `_sandbox_ready` just ran)."""
    from . import agent_guard
    try:
        return [str(m) for m in agent_guard.available()["missing"]] or ["unknown"]
    except Exception:  # noqa: BLE001
        return ["unknown"]


def check_permissions() -> Check | None:
    """The server's default permission mode: full access is said (not a problem: the owner's choice), a sandbox
    default that cannot start is one."""
    from . import agent_guard
    mode = config.load_config().get("permission_mode") or "bypass"
    if mode == "bypass":
        raw = _cfg_raw()
        fallback = raw.get("sandbox_fallback") if "permission_mode" not in raw else None
        if isinstance(fallback, list) and fallback:
            return _c("permissions", WARN, "sessions run with full access to the server: the sandbox could not start "
                      f"at the installation ({', '.join(map(str, fallback))})",
                      "full access was not chosen: pick a mode in Settings -> Claude -> Permissions to keep it or change it",
                      "maxxing agents sandbox-setup   (as root), then Settings -> Claude -> Permissions -> Sandbox")
        return _c("permissions", INFO, "sessions run with full access to the server (permission mode: bypass)",
                  "a topic in mode Sandbox works inside its folder, without the server's keys, and asks before leaving it",
                  "Settings -> Claude -> Permissions -> Sandbox (or a topic's menu -> Permissions)")
    if mode != "sandbox":
        return None
    st = agent_guard.available(fresh=True)
    if st["ok"]:
        return _c("permissions", OK, "sessions work in a sandbox by default (full access: per topic)", "")
    return _c("permissions", FAIL, f"the sandbox cannot start: {', '.join(st['missing'])} - sessions stop",
              "", "maxxing agents sandbox-setup   (as root)")


def check_agent_sandbox() -> Check | None:
    """Only when a sandboxed agent exists: bubblewrap, socat and (Ubuntu 24.04+) the AppArmor profile."""
    from . import agent_guard, agents
    try:
        boxed = [a["path"] for a in agents.list_agents() if a.get("sandbox") and a.get("enabled")]
    except Exception:  # noqa: BLE001 - no workspace yet
        return None
    if not boxed:
        return None
    st = agent_guard.available(fresh=True)
    if st["ok"]:
        return _c("agent-sandbox", OK, f"agents' sandbox ready ({len(boxed)} sandboxed)", "")
    return _c("agent-sandbox", FAIL, f"agents' sandbox missing: {', '.join(st['missing'])} - their runs stop",
              ", ".join(boxed[:5]), "maxxing agents sandbox-setup   (as root)")


def _version_tuple(v: str) -> tuple[int, ...]:
    out = []
    for part in re.split(r"[.+-]", str(v or "").lstrip("v")):
        if not part.isdigit():
            break
        out.append(int(part))
    return tuple(out)


def check_devices() -> Check | None:
    """Only when Devices is on (Settings -> Features): devices waiting for the user's OK, apps older than the one
    this server hands out."""
    from . import devices
    if not devices.feature_on():
        return None
    from .devices import dist, store
    devs = store.devices()
    waiting = [d["name"] for d in devs if not d.get("confirmed")]
    if waiting:
        return _c("devices", WARN, f"device waiting for your OK: {', '.join(waiting)}", "",
                  "Settings -> Devices, or maxxing devices confirm <id>")
    latest = _version_tuple(dist.latest_version())
    old = [d["name"] for d in devs if latest and d.get("version") and _version_tuple(d["version"]) < latest]
    if old:
        return _c("devices", WARN, f"Harness Link is out of date on: {', '.join(old)}",
                  f"latest: {dist.latest_version()}", "Settings -> Devices -> Add a device on that device again")
    return _c("devices", OK, f"Devices: {len(devs)} added" if devs else "Devices on, none added yet", "")


def check_browser() -> Check | None:
    """Only when the Harness Browser is on (Settings -> Features): what Chromium needs on this server."""
    from . import browser
    if not browser.feature_on():
        return None
    from .browser import unit
    st = unit.available(fresh=True)
    if st["ok"] and unit._direct():
        return _c("browser", WARN, "Harness Browser runs without its sandbox and Chromium policy (installed without root)",
                  "file:, chrome: and devtools: pages are refused by the relay only; Chromium can read this user's files",
                  "install Harness Maxxing as root for the sandboxed browser")
    if st["ok"]:
        return _c("browser", OK, "Harness Browser ready", "")
    return _c("browser", FAIL, f"Harness Browser not set up: {', '.join(st['missing'])} - its tools fail", "",
              "maxxing browser setup   (as root)")


def check_tools() -> Check:
    """Node.js + Frame Maxxing and Remotion (videos) + headless browser (PDF) + Scrapling: optional, never a failure."""
    from . import cmd_video
    st = cmd_video.status()
    fm = st["fm"]
    if fm["doctor"] and st["remotion"] and st["browser"] and st["scrapling"]:
        return _c("tools", OK, f"tools ready (Node.js {st['node']}, Frame Maxxing {fm['commit'][:9]}, Remotion, Scrapling)",
                  st["tools_dir"])
    missing = ", ".join(x for x, ok in (("Node.js", st["node"]), ("Frame Maxxing", fm["doctor"]), ("Remotion", st["remotion"]),
                                         ("headless browser", st["browser"]), ("Scrapling", st["scrapling"])) if not ok)
    return _c("tools", WARN, f"tools not ready ({missing})", "fm: " + cmd_video.fm_line(fm) if not fm["doctor"] else "",
              "maxxing deps update  (or: bash " + str(config.CODE) + "/install.sh --tools)")


NODE_PARTS = ("bin/node", "bin/npm", "bin/npx", "bin/corepack", "include/node", "lib/node_modules/npm",
              "lib/node_modules/corepack", "share/doc/node")


def node_prefixes() -> list[Path]:
    """Where the installer put Node.js: /usr/local, or <state>/tools/node next to an older system Node."""
    out = [config.STATE / "tools" / "node"]
    with contextlib.suppress(OSError):
        out += [Path(ln[5:].strip()) for ln in (config.STATE / "install-manifest").read_text().splitlines()
                if ln.startswith("node ")]
    return [p for p in dict.fromkeys(out) if (p / "bin" / "node").exists()]


def foreign_owned(prefix: Path, limit: int = 20) -> list[str]:
    """Files of the Node.js install not owned by root (a release tarball extracted with its owner: that user could
    replace the node binary root runs)."""
    bad: list[str] = []
    for part in NODE_PARTS:
        top = prefix / part
        if not os.path.lexists(top):
            continue
        todo = [top]
        while todo and len(bad) < limit:
            p = todo.pop()
            try:
                st = p.lstat()
            except OSError:
                continue
            if st.st_uid != os.geteuid() or (not USER_MODE and st.st_gid != 0):
                bad.append(str(p))
            if p.is_dir() and not p.is_symlink():
                with contextlib.suppress(OSError):
                    todo.extend(p.iterdir())
    return bad


def check_node_owner() -> Check | None:
    bad = [f for pre in node_prefixes() for f in foreign_owned(pre)]
    if not bad:
        return None
    return _c("node_owner", FAIL, "Node.js files are not owned by root (another user could replace them)",
              ", ".join(bad[:3]) + (" ..." if len(bad) > 3 else ""), f"bash {config.CODE}/install.sh --tools  (or chown -R root:root on them)")


def check_managed_deps() -> Check | None:
    """deps.toml: components missing / not at the pinned version, and files another user could replace (FAIL)."""
    deps = _optional("deps")
    if deps is None:
        return check_node_owner()
    rows = deps.status()                                # each component's version is asked once (subprocesses)
    bad = [r for r in deps.verify(versions={r["name"]: r["installed"] for r in rows}) if r["level"] == "fail"]
    if bad:
        return _c("deps_files", FAIL, "external components failed verification",
                  "; ".join(f"{r['name']}: {r['text']}" for r in bad)[:400],
                  "maxxing deps update (re-installs the pinned, checked versions) - or chown -R root:root on them")
    late = [r for r in rows if r["state"] in ("missing", "outdated")]
    if late:
        return _c("deps_files", WARN, f"{len(late)} external component(s) not at the version of this release",
                  ", ".join(f"{r['name']} {r['installed'] or 'missing'} (expected {r['expected'] or '-'})" for r in late),
                  "maxxing deps update")
    return _c("deps_files", OK, f"{sum(r['state'] == 'ok' for r in rows)} external components verified",
              "maxxing deps list")


def _run_ok(cmd: list[str]) -> tuple[bool, str]:
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=10)
        return r.returncode == 0, (r.stdout or "") + (r.stderr or "")
    except (OSError, subprocess.TimeoutExpired):
        return False, ""


def check_security() -> Check:
    """Firewall (ufw), fail2ban, automatic security updates: set by the installer; warning only."""
    if USER_MODE:
        return _c("security", INFO, "installed without root: the firewall and the security updates of this machine "
                  "are its administrator's", "the server listens on this machine only unless you chose Tailscale")
    missing = []
    in_container = _run_ok(["systemd-detect-virt", "-cq"])[0]
    if not in_container:
        ok, out = _run_ok(["ufw", "status"])
        if (not ok or "Status: active" not in out) and not _run_ok(["firewall-cmd", "--state"])[0]:   # Fedora's own
            missing.append("firewall")
    if not _run_ok(["systemctl", "is-active", "--quiet", "fail2ban"])[0]:
        missing.append("fail2ban")
    updates = {"apt": ["unattended-upgrades"], "dnf": ["dnf5-automatic.timer", "dnf-automatic-install.timer", "dnf-automatic.timer"]}
    units = updates.get(pkg.manager() or "apt")       # Arch (pacman) has no automatic updates: nothing to ask for
    if units and not any(_run_ok(["systemctl", "is-enabled", "--quiet", u])[0] for u in units):
        missing.append("security updates")
    if not missing:
        what = "fail2ban and security updates" if units else "fail2ban"
        return _c("security", OK, f"firewall, {what} active" if not in_container
                  else f"{what} active (firewall: the container's host)")
    return _c("security", WARN, f"server hardening incomplete ({', '.join(missing)})", "",
              f"bash {config.CODE}/install.sh --secure")


def check_state_files() -> Check | None:
    """config.json / secrets.json / signins.json found damaged: a copy was kept before they were rewritten."""
    from . import security
    copies = [c for c in (config.damaged_copy_of(config.config_path()), config.damaged_copy_of(config.secrets_path()),
                          config.damaged_copy_of(security.signins_path())) if c]
    if not copies:
        return None
    return _c("state_files", WARN, "a damaged settings file was replaced - its copy is kept",
              ", ".join(str(c) for c in copies),
              "compare with the current file, restore what is missing (keys: Settings -> Keys), then delete the copy")


def check_sign_in() -> Check:
    """The second step of the sign-in: Telegram, an authenticator app, or the password alone."""
    from . import twofactor
    ways = [n for n, on in (("Telegram", twofactor.enabled()), ("authenticator app", twofactor.totp_on())) if on]
    if ways:
        return _c("sign_in", OK, f"two-step sign-in on ({' and '.join(ways)})",
                  f"{twofactor.recovery_left()} recovery code(s) left")
    return _c("sign_in", WARN, "two-step sign-in off: the password alone opens this server", "",
              "Settings -> Security -> Two-step sign-in")


def security_report() -> list[Check]:
    """What protects this installation, one line each (Settings -> Security): the doctor checks about security,
    read together. A check that fails to run is skipped, never an error for the page."""
    cfg = config.load_config()
    out: list[Check] = []
    for fn in (check_sign_in, check_permissions, check_secrets_store, check_security,
               lambda: check_update_signature(always=True)):
        try:
            c = fn()
        except Exception:  # noqa: BLE001
            continue
        if c:
            out.append(c)
    bind = str(cfg.get("bind") or "")
    out.append(_c("listen", OK, "the interface listens on this machine only (reached through the reverse proxy)")
               if bind in ("127.0.0.1", "::1", "localhost") else
               _c("listen", INFO, f"the interface listens on {bind}", "reachable without the reverse proxy on that address"))
    return out


def check_secrets_store() -> Check:
    """How the server's secrets are kept on disk: clear (mode 600), or sealed by `maxxing keys encrypt`."""
    st = config.secrets_status()
    if not st["sealed"]:
        return _c("secrets_store", INFO, "secrets stored in clear (0600)",
                  "sealing them makes a copy of the file useless on another machine", "maxxing keys encrypt")
    if not st["ok"]:
        return _c("secrets_store", FAIL, "the sealed secrets cannot be decrypted - sign-in, keys and tokens are unreadable",
                  st["error"], "check systemd-creds and /var/lib/systemd/credential.secret (a state folder copied "
                               "from another server cannot be opened here: run `maxxing keys decrypt` there first)")
    if st["both"]:
        return _c("secrets_store", WARN, "secrets sealed, but a clear secrets.json is still there",
                  str(config.secrets_path()), "maxxing keys encrypt   (removes it when it holds the same content)")
    return _c("secrets_store", OK, "secrets sealed on disk (systemd-creds)", str(config.sealed_path()))


def check_disk(cfg: dict) -> Check:
    p = Path(cfg.get("workspace") or "/")
    while not p.exists() and p != p.parent:
        p = p.parent
    du = shutil.disk_usage(p)
    free_gb, pct = du.free / 1e9, 100 * (du.total - du.free) / du.total
    lvl = FAIL if free_gb < 1 else WARN if (free_gb < 5 or pct > 90) else OK
    return _c("disk", lvl, f"disk {pct:.0f}% used, {free_gb:.1f} GB free", str(p),
              "" if lvl == OK else "free space: " + ("" if mac.is_mac() else "journalctl --vacuum-size=200M ; ")
              + f"{' '.join(pkg.clean_cmd())} ; check ~/.claude/projects")


def check_workspace(cfg: dict) -> Check:
    ws = Path(cfg.get("workspace") or "")
    if not ws.is_dir():
        return _c("workspace", FAIL, f"workspace {ws} missing", "", "maxxing init")
    if not os.access(ws, os.W_OK):
        return _c("workspace", FAIL, f"workspace {ws} not writable", "", f"chown -R root: {ws}")
    if not (ws / "CLAUDE.md").is_file():
        return _c("workspace", WARN, f"workspace {ws} has no CLAUDE.md", "", "maxxing init")
    return _c("workspace", OK, f"workspace {ws}")


def check_skills() -> Check:
    st = skills_status()
    bad = [s["name"] + " (" + s["state"] + ")" for s in st if s["state"] != "ok"]
    if not st:
        return _c("skills", WARN, "no product skills found in the code", str(config.SKILLS_DIR))
    if bad:
        return _c("skills", WARN, f"{len(bad)} skill(s) not up to date", ", ".join(bad), "maxxing init")
    return _c("skills", OK, f"{len(st)} skills installed", str(skills_target()))


def check_web() -> Check:
    if not (config.WEB_DIST / "index.html").is_file():
        return _c("web", FAIL, "web UI build missing", str(config.WEB_DIST),
                  "maxxing update (web/dist is shipped in the repo)")
    from . import webbuild
    try:
        st = webbuild.status()
    except Exception as e:  # noqa: BLE001 - doctor never fails on a check
        return _c("web", WARN, "web UI build present, customizations not checked", str(e)[:200])
    if st["customized"] and not st["built"]:
        return _c("web", WARN, "your web UI customizations are not built - the standard interface is shown",
                  ", ".join(st["customized"][:4]), "maxxing custom build")
    if st["customized"] and not st["current"]:
        return _c("web", WARN, "your web UI sources changed since the last build - your previous build is shown",
                  ", ".join(st["customized"][:4]), "maxxing custom build")
    if st["customized"]:
        return _c("web", OK, f"customized web UI built ({len(st['customized'])} file(s) changed)", st["served"])
    return _c("web", OK, "web UI build present")


def check_git(fetch: bool = True) -> Check:
    if not (config.CODE / ".git").exists():
        return _c("git", INFO, "install is not a git clone", str(config.CODE))
    branch = _current_branch()
    if fetch:
        _fetch_quiet(branch)
    code, out = _git("rev-list", "--count", f"HEAD..origin/{branch}")
    behind = int(out.strip()) if code == 0 and out.strip().isdigit() else None
    from . import customs
    st = customs.summary(branch)
    n = len(st["customs"])
    detail = f"{config.CODE} ({branch})" + (f", {n} customization(s): see CUSTOMIZATIONS.md" if n else "")
    if st["rebase"]:
        return _c("git", WARN, "customizations are being adapted (rebase in progress)", detail,
                  "finish the rebase then: maxxing update --resume  (or: maxxing update --rollback)")
    p = st["pending"]
    if p:
        what = {"conflict": "customizations conflict with the new version",
                "health": "the last update did not start and was rolled back",
                "dependencies": "the last update failed (dependencies) and was rolled back"}.get(p.get("reason"), "update pending")
        return _c("git", WARN, f"update pending: {what}", detail,
                  f"open the topic {update_topic()} and say: update  (skill maxxing-customize)")
    if st["dirty"]:
        return _c("git", WARN, f"{len(st['dirty'])} unsaved change(s) in the code directory", detail,
                  'maxxing custom save "what it does" --why "why"  (skill maxxing-customize)')
    if behind:
        return _c("git", WARN, f"{behind} update(s) available", detail, "maxxing update")
    return _c("git", OK, ("up to date" if behind == 0 else "version check unavailable")
              + (f" ({n} customization(s))" if n else ""), detail)


def _fetch_quiet(branch: str) -> None:
    from . import license
    if license.enabled() or not valid_branch(branch):  # still on archives: nothing to fetch before the move to git
        return
    _git("fetch", "-q", "origin", "--", branch, timeout=20, token=config.get_secret(UPDATE_TOKEN) or None)


def check_update_signature(always: bool = False) -> Check | None:
    """`always`: also a line when nothing is checked (Settings -> Security); doctor stays silent then."""
    if not (config.CODE / ".git").exists():
        return None
    from . import license
    if license.enabled():
        return None                                    # still on archives: checked once it has moved to git
    branch = _current_branch()
    mode = signature_mode(branch)
    if mode == "off":
        if not always:
            return None
        if config.load_config().get("update_verify_signature", False) == "stable":
            return _c("update_signature", INFO, f"updates of the branch {branch} are not signed",
                      "only published versions (branch stable) carry a signature")
        return _c("update_signature", INFO, "update signatures are not checked (update_verify_signature is off)",
                  "", 'set "update_verify_signature": "stable" in config.json')
    cannot = signature_unavailable()
    if cannot and mode == "auto":
        return _c("update_signature", WARN, "update signatures cannot be checked on this server", cannot)
    ref = f"origin/{branch}"
    target = _rev(ref) or _rev("HEAD")
    if mode == "auto" and target and target == _rev("HEAD"):
        return _c("update_signature", OK, "a new version is installed only when signed by its publishers")
    ok, detail = verify_target(target) if target else (False, "no commit")
    if ok:
        return _c("update_signature", OK, f"update signatures checked ({detail})")
    if cannot:                                       # it may well be signed: this server cannot tell
        return _c("update_signature", WARN, f"maxxing update is stopped: the signature of {ref} cannot be checked "
                  "on this server", f"{cannot} | {detail}", _CANNOT_FIX)
    return _c("update_signature", WARN, f"{ref} is not signed by a trusted key",
              detail, f"maxxing update waits until the publishers sign it: nothing to do on your side, your version "
                      f"keeps running. Trusted keys: the SSH keys of {SIGNERS} (to add one of your own: git config "
                      "gpg.ssh.allowedSignersFile). To turn the check off: update_verify_signature false in config.json")


def check_license() -> Check:
    from . import license
    st = license.status()
    if not st["enabled"]:                              # no license needed (fair source): git or a local copy
        if update_source() == "git":
            return _c("license", INFO, "updates from the git repository (no license needed)")
        return _c("license", INFO, "no license needed (local copy: updates come from a newer copy)")
    # an install from before 2.0.0a87 (code of a signed archive): moves to the public git repository by itself
    if st.get("move_error"):
        return _c("license", INFO, f"moving to the public git repository: not yet - {st['move_error']}",
                  "tried again by itself every few hours", "maxxing update  (moves it first)")
    return _c("license", INFO, "moving to the public git repository (by itself, a few minutes after the start)",
              "", "maxxing update  (moves it now)")


def _password_set() -> bool:
    """= security.password_is_set(), without importing FastAPI (security does): keeps the CLI fast."""
    return bool(config.get_secret("password_hash"))


def check_setup() -> Check:
    if _password_set():
        return _c("setup", OK, "UI password set")
    return _c("setup", WARN, "first sign-in not done yet", "", "maxxing setup-link  (open the printed link)")


def collect_checks(live: bool = False, fetch: bool = True, deps: bool = False) -> list[Check]:
    cfg = config.load_config()
    steps: list[Callable[[], Check | None]] = [
        check_python, check_uv,
        lambda: check_skill_listing(cfg), check_setup,
        check_service, check_wsl, check_hardening, lambda: check_caddy_site(cfg), check_infra_paths, lambda: check_bind(cfg), lambda: check_http(cfg), lambda: check_public_url(cfg),
        lambda: check_caddy(cfg), check_crontab, lambda: check_timezone(cfg), lambda: check_telegram(cfg), lambda: check_messaging(cfg), lambda: check_backup(cfg), check_voice, check_tools, check_stale_units, check_cpu_priorities, check_agent_sandbox, check_permissions, check_browser, check_devices, check_managed_deps, check_security, check_state_files, check_secrets_store,
        lambda: check_disk(cfg), check_memory, lambda: check_workspace(cfg), check_skills, check_web,
        check_license, lambda: check_git(fetch), check_update_signature,
    ] + ([check_deps] if deps else [])
    out = []
    for fn in steps:
        try:
            c = fn()
        except Exception as e:  # noqa: BLE001 - a crashing check is reported, never fatal
            c = _c(getattr(fn, "__name__", "check"), WARN, "check failed to run", repr(e))
        if c:
            out.append(c)
    try:
        out[2:2] = engine_checks(live, fetch)             # after Python and uv: the engine that runs the turns
    except Exception as e:  # noqa: BLE001
        out.insert(2, _c("engine", WARN, "check failed to run", repr(e)))
    return out


def engine_checks(live: bool = False, fetch: bool = True) -> list[Check]:
    """The active engine's own checks (its driver's `doctor`: installed, signed in or its key selected, a live call),
    and every engine module that could not be loaded, with the reason."""
    from . import engines
    out = [_c(f"engine_module_{name}", WARN, f"The engine module `{name}` cannot be used", why,
              "fix it or remove it (docs/dev/ENGINES.md, Adding another engine)")
           for name, why in engines.problems().items()]
    act = engines.active(config.load_config())
    for c in engines.driver(act).doctor(live=live, fetch=fetch):
        out.append(_c(str(c.get("id") or "engine"), str(c.get("level") or WARN), str(c.get("title") or ""),
                      str(c.get("detail") or ""), str(c.get("fix") or "")))
    return out


def cmd_doctor(a) -> int:
    checks = collect_checks(live=a.live, fetch=not a.offline, deps=getattr(a, "deps", False))
    ok = not any(c["level"] == FAIL for c in checks)
    if a.json:
        print(json.dumps({"ok": ok, "version": __version__, "state": str(config.STATE),
                          "checks": checks}, indent=2))
        return 0 if ok else 1
    print(f"Harness Maxxing {__version__} - doctor")
    for c in checks:
        line(c["level"], c["title"] + (f"  ({c['detail']})" if c["detail"] and c["level"] == OK else ""),
             "" if c["level"] == OK else "; ".join(x for x in (c["detail"], c["fix"]) if x))
    n_fail = sum(c["level"] == FAIL for c in checks)
    n_warn = sum(c["level"] == WARN for c in checks)
    print(f"\n{'All good.' if ok and not n_warn else f'{n_fail} problem(s), {n_warn} warning(s).'}")
    return 0 if ok else 1


def _cfg_doctor(p: argparse.ArgumentParser) -> None:
    p.add_argument("--json", action="store_true", help="machine-readable output")
    p.add_argument("--live", action="store_true", help="also make a real one-line Claude call")
    p.add_argument("--offline", action="store_true", help="do not contact GitHub / npm for updates")
    p.add_argument("--deps", action="store_true", help="also look up known vulnerabilities of the installed "
                                                       "packages (osv.dev)")


# ---- update --------------------------------------------------------------------------------
UPGRADE_DIR = "docs/upgrade"
_VER_RE = re.compile(r"^(\d+)\.(\d+)\.(\d+)(?:[-.]?(a|alpha|b|beta|rc)\.?(\d+))?$")


def version_key(v: str) -> tuple | None:
    """Sortable key of '2.0.0', '2.0.0a2', '2.0.0-alpha.2', '2.0.0rc1' (None if not a version)."""
    m = _VER_RE.match(v.strip())
    if not m:
        return None
    pre = {"a": 0, "alpha": 0, "b": 1, "beta": 1, "rc": 2}.get(m.group(4) or "", 3)
    return (int(m.group(1)), int(m.group(2)), int(m.group(3)), pre, int(m.group(5) or 0))


def upgrade_notes(old: str, new: str, root: Path | None = None) -> list[Path]:
    """docs/upgrade/<version>.md with old < version <= new, in version order."""
    d = (root or config.CODE) / UPGRADE_DIR
    lo, hi = version_key(old), version_key(new)
    if not d.is_dir() or hi is None:
        return []
    keyed = [(k, f) for f in d.glob("*.md")
             if (k := version_key(f.stem)) is not None and (lo is None or k > lo) and k <= hi]
    return [f for _, f in sorted(keyed)]


def _version_in(text: str) -> str | None:
    m = re.search(r"__version__\s*=\s*[\"']([^\"']+)[\"']", text or "")
    return m.group(1) if m else None


def _disk_version() -> str | None:
    """The version of the code on disk (not the HEAD commit, nor this process)."""
    try:
        return _version_in((config.CODE / "server" / "maxxing" / "__init__.py").read_text())
    except OSError:
        return None


def changelog_since(old: str, new: str) -> list[str]:
    code, out = _git("diff", "--unified=0", f"{old}..{new}", "--", "CHANGELOG.md")
    if code != 0:
        return []
    from .changelog import strip_show
    return [strip_show(ln[1:]) for ln in out.splitlines() if ln.startswith("+") and not ln.startswith("+++")]


_BRANCH_RE = re.compile(r"^[A-Za-z0-9._/-]+\Z")


def valid_branch(branch: str) -> bool:
    """The branch names install.sh accepts: never an option of git (`--upload-pack=…` runs a command)."""
    return (bool(_BRANCH_RE.match(branch)) and not branch.startswith(("-", "/")) and not branch.endswith("/")
            and ".." not in branch and "//" not in branch)


def _fetch(branch: str) -> tuple[bool, str]:
    from . import license
    if not valid_branch(branch):
        return False, f"invalid branch name: {branch[:80]!r}"
    if license.enabled():                              # pre-a87 install still on archives: git once it has moved
        err = (license.status().get("move_error") or "").strip()
        return False, ("this server still runs the code of a signed archive and has not moved to the public git "
                       "repository yet" + (f": {err}" if err else "") + " - `maxxing update` moves it first")
    token = config.get_secret(UPDATE_TOKEN) or None
    code, out = _git("fetch", "-q", "origin", "--", branch, timeout=120, token=token)
    if code != 0:
        return False, out.strip()[-300:] + (
            "" if token else " | private repo? store a read token: "
            "printf %s TOKEN | maxxing init --quiet --secret-from-stdin github_update_token")
    return True, ""


def update_source() -> str | None:
    """Where updates come from: "git" (a clone with an `origin` remote), "license" (an install from before 2.0.0a87,
    still on the code of a signed archive: it moves to git first) or None (no check can ever succeed)."""
    from . import license
    if license.enabled():
        return "license"
    if (config.CODE / ".git").exists() and _git("remote", "get-url", "origin")[0] == 0:
        return "git"
    return None


def check_update(branch: str | None = None) -> dict:
    """Fetch and compare without touching the code -> {ok, error?, current, latest, behind,
    available, commit, latest_commit, changelog:[lines], branch}."""
    if not (config.CODE / ".git").exists():
        return {"ok": True, "available": False, "git": False, "current": __version__, "latest": None,
                "behind": None, "changelog": [], "message": f"{config.CODE} is not a git clone"}
    if update_source() is None:
        return {"ok": True, "available": False, "git": False, "current": __version__, "latest": None,
                "behind": None, "changelog": [], "message": "no git remote",
                "hint": "git -C <code dir> remote add origin https://github.com/makushingu/harness-maxxing.git"}
    branch = branch or _current_branch()
    ok, err = _fetch(branch)
    if not ok:
        return {"ok": False, "error": err, "current": __version__}
    remote = f"origin/{branch}"
    _, head = _git("rev-parse", "HEAD")
    code, rhead = _git("rev-parse", remote)
    if code != 0:
        return {"ok": False, "error": f"branch {branch} not found on origin", "current": __version__}
    code, cnt = _git("rev-list", "--count", f"HEAD..{remote}")
    behind = int(cnt.strip()) if code == 0 and cnt.strip().isdigit() else 0
    code, remote_src = _git("show", f"{remote}:server/maxxing/__init__.py")
    current = _disk_version() or __version__
    latest = (_version_in(remote_src) if code == 0 else None) or current
    from . import customs
    return {"ok": True, "git": True, "branch": branch, "current": current, "latest": latest,
            "behind": behind, "available": behind > 0, "commit": head.strip()[:12],
            "latest_commit": rhead.strip()[:12],
            "changelog": changelog_since("HEAD", remote) if behind else [],
            "customs": [{"id": c["id"], "title": c["title"]} for c in customs.list_customs(branch)],
            "pending": customs.pending()}


def notify_update(info: dict) -> bool:
    """Telegram message ("Alerts" thread) about an available update; no-op when not configured."""
    from . import feed
    feed.system(f"Update available: {info['latest']}", f"Installed: {info['current']}. Open the topic {update_topic()} "
                "and say: update.", "info", "system", f"/sessions?path=projects/{update_topic().replace('/', '/topics/')}",
                dedupe=f"update-{info['latest']}")
    url = (config.load_config().get("public_url") or "").rstrip("/")
    text = (f"Harness Maxxing {info['latest']} is available (installed: {info['current']}, "
            f"{info['behind']} new commit(s)).\nOpen the topic {update_topic()}"
            + (f" ({url}/sessions)" if url else "") + " and say: update")
    try:
        from .telegram import gateway
        return gateway.system_alert(text, loud=False)
    except Exception:  # noqa: BLE001 - never fail the check because of Telegram
        return False


def cmd_update_check(a) -> int:
    info = check_update(a.branch)
    if a.notify and info.get("ok") and info.get("available"):
        info["notified"] = notify_update(info)
    if a.json:
        print(json.dumps(info, indent=2))
        return 0 if info.get("ok") else 1
    print(f"Harness Maxxing {__version__} - update check")
    if not info.get("ok"):
        line(FAIL, "cannot check for updates", info.get("error", ""))
        return 1
    if not info.get("git"):
        line(INFO, f"updates unavailable ({info['message']})", info.get("hint") or "re-run install.sh to get a git install")
        return 0
    line(OK, f"installed  {info['current']} ({info['commit'][:8]}, branch {info['branch']})")
    if not info["available"]:
        line(OK, "up to date")
        return 0
    line(WARN, f"available  {info['latest']} ({info['behind']} new commit(s), {info['latest_commit'][:8]})",
         f"maxxing update  (or open the topic {update_topic()} and say: update)")
    if info.get("customs"):
        line(INFO, f"{len(info['customs'])} customization(s) will be carried over: "
             + "; ".join(c["title"] for c in info["customs"]), "see CUSTOMIZATIONS.md in the workspace")
    if info["changelog"]:
        print("\nWhat's new:")
        for n in info["changelog"]:
            print("  " + n)
    if a.notify:
        line(OK if info.get("notified") else INFO,
             "Telegram notified" if info.get("notified") else "Telegram not notified")
    return 0


def _rev(ref: str) -> str:
    code, out = _git("rev-parse", "--verify", "-q", ref)
    return out.strip() if code == 0 else ""


def _sync_deps() -> tuple[bool, str]:
    uv = uv_bin()
    if not uv:
        return False, f"uv not found - bash {config.CODE}/install.sh installs it (pinned, checksum-verified)"
    from .voice import sync_extras                    # keep the optional voice dependencies once installed
    env = {**os.environ, "UV_PYTHON_INSTALL_DIR": str(config.STATE / "tools" / "python")}
    code, out = run([uv, "sync", "--frozen", "--no-dev", "--quiet", *sync_extras()], cwd=config.CODE / "server",
                    timeout=600, env=env)
    return code == 0, out.strip()[-500:]


def _healthy(version: str, wait: float = 45) -> bool:
    """The restarted service answers /api/auth/state with the expected version."""
    cfg = config.load_config()
    host = cfg.get("bind") or "127.0.0.1"
    url = f"http://{'127.0.0.1' if host in ('0.0.0.0', '') else host}:{cfg.get('port') or 8787}/api/auth/state"
    deadline = time.time() + wait
    while time.time() < deadline:
        status, body = http_get(url, timeout=3)
        if status == 200:
            try:
                if json.loads(body).get("version") == version:
                    return True
            except ValueError:
                pass
        time.sleep(1)
    return False


_UPDATE_CTX: dict = {}        # branch + web stash of the running `maxxing update` (put back on a rollback)
PRE_UPDATE_BRANCH = "update/pre-update-branch.json"   # branch that ran at refs/maxxing/pre-update ("" = detached)


def _start_branch() -> str:
    """The branch checked out now, "" on a detached HEAD (a branch under test)."""
    b = _current_branch()
    return "" if b == "HEAD" else b


def _record_start(old: str, start: str) -> None:
    config.write_json(config.STATE / PRE_UPDATE_BRANCH, {"commit": old, "branch": start})


def _recorded_start(old: str) -> str | None:
    """Branch recorded with the rollback point `old` ("" = detached), None when unknown (older version)."""
    d = config.read_json(config.STATE / PRE_UPDATE_BRANCH)
    if not isinstance(d, dict) or d.get("commit") != old or not isinstance(d.get("branch"), str):
        return None
    return d["branch"]


IN_PROGRESS = "update/in-progress.json"   # written before the code moves, removed when the update ends


def _mark_in_progress(old: str) -> None:
    """What ran before this update (commit, branch, version, the auto-save carried back): an update killed after
    the code moved (OOM, reboot) is resumed from it, so its rollback point and upgrade notes are not lost."""
    saved = _UPDATE_CTX.get("saved")
    config.write_json(config.STATE / IN_PROGRESS, {
        "commit": old, "branch": _UPDATE_CTX.get("branch", ""), "at": time.time(),
        "version": _UPDATE_CTX.get("from_version") or __version__, "saved": list(saved) if saved else None})


def _interrupted() -> dict | None:
    """The update killed before its end, if any (its rollback point still exists): this run takes over its rollback
    point, starting branch, version and auto-save."""
    d = config.read_json(config.STATE / IN_PROGRESS)
    if not isinstance(d, dict) or not isinstance(d.get("commit"), str) or not _rev(d["commit"]):
        return None
    _UPDATE_CTX.update(branch=d.get("branch") or "", from_version=str(d.get("version") or ""))
    if isinstance(d.get("saved"), list) and len(d["saved"]) == 2:
        _UPDATE_CTX["saved"] = tuple(d["saved"])
    return d


def _goto_start(start: str | None, old: str) -> bool:
    """Check out what ran before (`start` branch, or `old` detached) WITHOUT moving another branch: a reset --hard
    on the branch an update switched to would rewrite it (and a detached start would rewrite main). -> False when
    the checkout failed (the branch is checked out in another worktree...): no reset --hard then."""
    from . import customs
    if start == "":
        code, _ = customs.git("checkout", "-q", "-f", "--detach", old)
        return code == 0 and _current_branch() == "HEAD"
    if start and start != _current_branch():
        code, _ = customs.git("checkout", "-q", "-f", start)
        return code == 0 and _current_branch() == start
    return True


def _back_to(old: str) -> str | None:
    """The code directory as it was before the update: the branch it was on, its commit, the uncommitted changes
    (auto-saved on the new branch after a `--branch` switch: carried back as the same customization), the web/ edits
    set aside. -> the commit it ends on (the rollback point, moved when the auto-save was carried back); None (said)
    when what ran before cannot be checked out: the code directory still holds the new version then."""
    from . import customs
    if not _goto_start(_UPDATE_CTX.get("branch"), old):
        line(FAIL, f"cannot check out what ran before ({_UPDATE_CTX.get('branch') or old[:8]}): the code directory "
                   f"was left as it is", f"inspect: git -C {config.CODE} status")
        _unstash_web()
        return None
    customs.git("reset", "-q", "--hard", old)
    saved = _UPDATE_CTX.pop("saved", None)
    if saved:
        branch, sha = saved
        customs.ensure_identity()
        code, out = customs.git("cherry-pick", "--allow-empty", sha)
        if code == 0:
            old = _rev("HEAD")
            _git("update-ref", customs.PRE_UPDATE_REF, old)
            _record_start(old, _UPDATE_CTX["branch"])
        else:
            customs.git("cherry-pick", "--abort")
            line(WARN, f"the uncommitted changes saved by the update could not be put back - they stay on branch "
                       f"{branch}", f"git -C {config.CODE} show {sha[:8]}")
    _unstash_web()
    return old


def _unstash_web() -> None:
    """The edits of web/ set aside by this update go back in place (or the way to get them back is printed)."""
    from . import customs
    if _UPDATE_CTX.pop("stashed", False):
        code, out = customs.git("stash", "pop", "-q")
        if code != 0:
            line(WARN, "the edits of the web UI set aside could not be put back - they stay in the git stash",
                 f"git -C {config.CODE} stash list  (then: git stash pop)")


def _rollback(old: str, reason: str, restart: bool, **info) -> bool:
    """Back to the code that was running before the update (customizations included). -> False (said, notified)
    when the code cannot be put back: no restart then, the code directory still holds the new version."""
    from . import customs
    back = _back_to(old)
    if back is None:
        customs.set_pending(reason=reason, **{"from": old}, rollback_failed=True, **info)
        line(FAIL, f"could not roll back to {old[:8]} - the code directory still holds the new version",
             f"free the branch, then: maxxing update --rollback  (inspect: git -C {config.CODE} worktree list)")
        _notify(f"Harness Maxxing: the update failed ({reason}) and could not be rolled back - the code directory "
                f"still holds the new version. Open the topic {update_topic()} and say: update")
        return False
    old = back
    _sync_deps()
    if restart:
        systemctl("restart", SERVICE, timeout=60)
    customs.set_pending(reason=reason, **{"from": old}, **info)
    line(WARN, f"rolled back to {old[:8]} - the previous version keeps running")
    return True


def _notify(text: str) -> None:
    from . import feed
    feed.system("Update needs attention", text, "warning", "system", f"/sessions?path=projects/{update_topic().replace('/', '/topics/')}")
    with contextlib.suppress(Exception):               # Telegram is optional
        from .telegram import gateway
        gateway.system_alert(text)


def cmd_update(a) -> int:
    """Careful update: customizations (local commits) are rebased onto the new version; on a
    conflict nothing changes and Claude adapts them (topic system/harness); a release that does not
    start is rolled back."""
    if a.check:
        return cmd_update_check(a)
    from . import managed
    if managed.active():
        print("This Harness is an account of an organization: its Hub updates it (maxxing hub update, on the host).",
              file=sys.stderr)
        return 1
    if a.preflight:
        return cmd_update_preflight(a)
    if getattr(a, "with_harness", False):
        return cmd_update_with_harness(a)
    if a.verify:
        return cmd_update_verify(a)
    if a.notify or a.json:
        print("--notify and --json only apply to --check", file=sys.stderr)
        return 2
    print(f"Harness Maxxing {__version__} - update")
    if not (config.CODE / ".git").exists():
        line(FAIL, f"{config.CODE} is not a git clone - re-run install.sh")
        return 1
    lock = update_lock()
    if lock is None:
        line(FAIL, "another update is running - nothing changed", "wait for it to end, then run it again")
        return 1
    try:
        if a.rollback:
            return _update_rollback(a)
        rc = _update_code(a)
        if rc != 1 or _code_not_moved():               # done, or back on the old code: nothing left to resume
            (config.STATE / IN_PROGRESS).unlink(missing_ok=True)
        return rc
    finally:
        lock.close()


UPDATE_LOCK = "update/lock"


def update_lock():
    """The lock an update holds from start to end (an automatic one and a manual one never run at once), or None
    when another process holds it. Released when the file closes, or when the process dies."""
    import fcntl
    p = config.STATE / UPDATE_LOCK
    p.parent.mkdir(parents=True, exist_ok=True)
    f = p.open("a")
    try:
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        f.close()
        return None
    return f


def _code_not_moved() -> bool:
    """A failed update that stopped before the code moved (a merge that cannot run, an index.lock...): the next
    update starts afresh instead of "resuming" from this stale point."""
    d = config.read_json(config.STATE / IN_PROGRESS)
    return (isinstance(d, dict) and d.get("commit") == _rev("HEAD")
            and (d.get("branch") or _current_branch()) == _current_branch())


def _update_code(a) -> int:
    from . import customs
    if a.resume:
        if customs.rebase_in_progress() or customs.conflicts():
            line(FAIL, "the rebase is not finished", f"git -C {config.CODE} status  (then: git add <files> && "
                 f"git rebase --continue, or git rebase --abort)")
            return 1
        old = (customs.pending() or {}).get("from") or _rev(customs.PRE_UPDATE_REF) or _rev("HEAD")
        _UPDATE_CTX.clear()
        start = _recorded_start(old)
        if start is not None:                          # a failed resume goes back to the branch that ran
            _UPDATE_CTX["branch"] = start
        if not _interrupted():                         # (a resume killed itself: taken over as is)
            _UPDATE_CTX["from_version"] = str((customs.pending() or {}).get("from_version") or "")
            _mark_in_progress(old)
        line(OK, f"resuming the update from {old[:8]} ({len(customs.list_customs())} customization(s))")
        return _update_finish(a, old)
    if customs.rebase_in_progress():
        line(FAIL, "a rebase is in progress in the code directory (customizations being adapted)",
             "finish it then run: maxxing update --resume   (or abandon: git -C "
             f"{config.CODE} rebase --abort)")
        return 1
    from . import license
    if license.enabled():                              # fair source: an install still on archives moves to git first
        dirty = [f for f in customs.dirty_files() if not f.startswith("web/dist/")]
        if dirty and not _autosave(dirty):             # the move needs a clean tree: keep them as a customization
            return 1
        r = license.try_move_to_git()
        if r.get("moved"):
            line(OK, f"this server now updates from {license.GIT_URL} (branch {r['branch']}, "
                     f"{r.get('version') or '?'}), customizations kept")
        else:
            line(FAIL, "this server still runs the code of a signed archive and could not move to the public git "
                       f"repository yet: {r.get('error') or '?'}", "fix what is said, then: maxxing update")
            return 1
    branch = a.branch or _current_branch()
    old = _rev("HEAD")                                 # what runs now: a rollback goes back here, on this branch
    _UPDATE_CTX.clear()
    _UPDATE_CTX["branch"] = _start_branch()
    resumed = _interrupted()                           # killed after the code moved: same rollback point and notes
    if resumed:
        old = resumed["commit"]
        line(WARN, f"the last update was interrupted - resumed from {old[:8]} ({_UPDATE_CTX['from_version'] or '?'})")
    switched = branch != _current_branch()
    ok, err = _fetch(branch)
    if not ok:
        line(FAIL, "git fetch failed", err)
        return 1
    target = _rev(f"origin/{branch}")              # checked before any checkout: nothing unsigned on disk
    mode = signature_mode(branch)
    cannot = signature_unavailable() if mode != "off" else ""
    if cannot and mode == "auto" and target and target != old:   # the default never blocks a server that cannot check
        line(WARN, f"the signature of {target[:8]} was not checked: {cannot}")
    elif mode != "off" and target and target != old:
        _git("fetch", "-q", "origin", "--", "+refs/tags/v*:refs/tags/v*", timeout=120,
             token=config.get_secret(UPDATE_TOKEN) or None)        # the signature of a version is on its tag
        ok, detail = verify_target(target)
        if not ok and cannot:                      # nothing the publishers can do: the fix is on this server
            line(FAIL, f"update stopped: the signature of {target[:8]} cannot be checked on this server"
                 f" - nothing changed, {__version__} keeps running", f"{cannot} | {detail} | {_CANNOT_FIX}")
            _notify(f"Harness Maxxing update stopped: this server cannot check the signature of {target[:8]} "
                    f"({cannot}). Nothing changed.")
            return 1
        if not ok:
            line(FAIL, f"update stopped: {target[:8]} has no valid signature (update_verify_signature)"
                 f" - nothing changed, {__version__} keeps running",
                 f"{detail} | check: git -C {config.CODE} tag --points-at {target[:8]} ; the keys trusted are in "
                 f"{SIGNERS} (SSH keys; one of your own: git config gpg.ssh.allowedSignersFile) ; nothing to do on your "
                 "side, the update goes through once the publishers sign it ; to turn the check off: "
                 "update_verify_signature false in config.json")
            _notify(f"Harness Maxxing update stopped: the new version {target[:8]} is not signed by a trusted "
                    "key (update_verify_signature). Nothing changed.")
            return 1
        line(OK, detail)
    # what is installed is the commit that was checked, never the ref: another fetch (doctor, the update check) can
    # move origin/<branch> to a commit nobody verified before the merge below
    pinned = target or f"origin/{branch}"
    if not resumed:
        _mark_in_progress(old)
    if branch != _current_branch():
        carried = customs.list_customs() if switched else []     # the customizations live on the branch left
        # The target branch is rebuilt from upstream + the customizations that run now: a local copy left by an
        # earlier switch would bring back what was dropped or changed since (it is kept under a backup ref).
        stale = _rev(f"refs/heads/{branch}")
        left = []
        if stale and stale != target:
            ran = {c["id"] for c in carried}
            left = [c for c in customs.list_customs(branch, head=stale) if c["id"] not in ran]
            _git("update-ref", f"refs/maxxing/before-switch/{branch}", stale)
        code, out = _git("checkout", "-q", "-B", branch, pinned)
        if code == 0:
            _git("branch", "-q", f"--set-upstream-to=origin/{branch}", branch)
        if code != 0:
            line(FAIL, f"cannot switch to branch {branch}", out.strip()[-300:])
            return 1
        for c in left:
            line(WARN, f"customization \"{c['title']}\" of the old local branch {branch} is not carried (it no longer"
                       " runs)", f"to bring it back: git -C {config.CODE} cherry-pick {c['commit'][:12]}")
        todo = carried
        if todo:                                       # replayed here, then rebased like any customization below
            customs.ensure_identity()
            included = 0
            for c in todo:
                status, out = customs.pick(c["commit"])
                if status == "included":
                    included += 1
                    line(INFO, f"customization \"{c['title']}\" is now included in branch {branch}")
                elif status != "ok":
                    if _back_to(old) is None:
                        line(FAIL, f"customization \"{c['title']}\" cannot be carried to branch {branch}",
                             out.strip()[-300:])
                        return 1
                    line(FAIL, f"customization \"{c['title']}\" cannot be carried to branch {branch}"
                         f" - nothing changed, {__version__} keeps running", out.strip()[-300:])
                    print(f"\nFor Claude (topic {update_topic()}, skill maxxing-customize): adapt it on {branch}"
                          f"\n  cd {config.CODE} && git checkout {branch} && git cherry-pick {c['commit'][:12]}"
                          "\n  # resolve, git add, GIT_EDITOR=true git cherry-pick --continue, then: maxxing update")
                    return 3
            if len(todo) > included:
                line(OK, f"{len(todo) - included} customization(s) carried to branch {branch}")
    web = [f for f in customs.dirty_files() if f.startswith("web/dist/")]
    if web:                                            # the shipped build is never a customization: kept aside (the
        code, out = customs.git("stash", "push", "-u", "-q", "-m",  # sources under web/ are saved like the rest)
                                f"maxxing update {time.strftime('%Y-%m-%d %H:%M')}: edits of the web UI", "--", "web/dist")
        if code != 0:
            line(FAIL, "edits of the shipped web build cannot be set aside", out.strip()[-300:])
            return 1
        _UPDATE_CTX["stashed"] = True
        line(WARN, f"{len(web)} edit(s) of the shipped web build (web/dist) set aside (git stash) - a build is never "
                   "carried over", f"Claude: redo them in the sources under web/ (skill maxxing-customize; "
                   f"git -C {config.CODE} stash show -p stash@{{0}})")
    dirty = customs.dirty_files()
    if dirty:                                          # never lose a change made in the code directory
        if not _autosave(dirty):
            _unstash_web()
            return 1
        if not switched and not resumed:               # (after a branch switch the save sits on the new branch)
            old = _rev("HEAD")
        else:
            _UPDATE_CTX["saved"] = (branch, _rev("HEAD"))
        _mark_in_progress(old)
    _git("update-ref", customs.PRE_UPDATE_REF, old)
    _record_start(old, _UPDATE_CTX["branch"])
    mine = customs.list_customs(branch)
    if old == target or (not mine and _rev("HEAD") == target):
        line(OK, f"code already up to date ({old[:8]})")
    elif not mine:
        code, out = _git("merge", "--ff-only", "-q", pinned)
        if code != 0 and customs.same_code_upstream(branch):
            # The repository's history was rewritten upstream (same code, new commits): nothing local to keep, the
            # code directory follows the new history (the rollback point stays the old commit). --keep: a file edited
            # since the dirty check above is kept, or the reset refuses.
            code, out = _git("reset", "-q", "--keep", pinned)
            if code == 0:
                line(OK, "the history of the repository was rewritten upstream: this server now follows it")
        elif code != 0:
            # Local commits whose changes are all upstream already (a customization merged upstream as another
            # commit): a rebase drops them and the code follows upstream; a conflict leaves everything as it was.
            customs.ensure_identity()
            code, out = customs.git("rebase", "-q", pinned, timeout=300)
            if code != 0:
                customs.git("rebase", "--abort")
            else:
                line(OK, "local commits already included upstream were dropped: this server follows it")
        if code != 0:
            line(FAIL, "cannot fast-forward", out.strip()[-300:] + f" | inspect: git -C {config.CODE} status")
            return 1
    else:
        customs.ensure_identity()
        code, out = customs.git("rebase", "-q", pinned, timeout=300)
        if code != 0:
            files = customs.conflicts()
            customs.git("rebase", "--abort")
            web_back = bool(_UPDATE_CTX.get("stashed"))
            back = _back_to(old)
            if back is None:
                line(FAIL, "your customizations conflict with the new version",
                     "conflicting files: " + (", ".join(files) or "?"))
                return 1
            old = back
            _, remote_src = _git("show", f"{pinned}:server/maxxing/__init__.py")
            info = customs.set_pending(reason="conflict", **{"from": old}, from_version=_from_version(),
                                       target=target, target_version=_version_in(remote_src) or "",
                                       customs=[c["title"] for c in mine], conflicts=files)
            line(FAIL, f"your customizations conflict with the new version {info['target_version'] or target[:8]}"
                 f" - nothing changed, {__version__} keeps running",
                 "conflicting files: " + (", ".join(files) or "?"))
            print(f"\nFor Claude (topic {update_topic()}, skill maxxing-customize):"
                  f"\n  cd {config.CODE} && "
                  + ('git stash push -u -q -m "maxxing update: edits of the web UI" -- web/dist && ' if web_back else "")
                  + (f"git checkout {branch} && " if switched else "") + f"git rebase origin/{branch}"
                  "\n  # adapt each conflicting file so the customization still does what CUSTOMIZATIONS.md says"
                  "\n  git add <files> && GIT_EDITOR=true git rebase --continue      # repeat until done"
                  "\n  maxxing update --resume")
            _notify(f"Harness Maxxing {info['target_version'] or 'update'}: your customizations need to be adapted "
                    f"before updating (nothing changed). Open the topic {update_topic()} and say: update")
            return 3
        line(OK, f"{len(mine)} customization(s) carried over onto the new version")
    return _update_finish(a, old)


def _autosave(dirty: list[str]) -> bool:
    """Uncommitted changes of the code directory saved as a customization; False (said) when they cannot be."""
    from . import customs
    try:
        it = customs.save("Unsaved changes found by the update",
                          why=f"auto-saved by maxxing update ({', '.join(dirty[:5])}) - "
                              f"give it a real title and reason (topic {update_topic()})",
                          in_update=True)                   # this process holds update/lock
    except customs.CustomError as e:
        line(FAIL, "uncommitted changes in the code directory cannot be kept", str(e))
        return False
    line(WARN, f"{len(dirty)} uncommitted change(s) saved as customization {it['id']}",
         "Claude: rename it with the real purpose (skill maxxing-customize)")
    return True


SIGNERS = Path(__file__).with_name("release-signers")      # the publishers' keys, shipped with the installed version


def signature_mode(branch: str) -> str:
    """Config `update_verify_signature` -> "on" (true: every branch, stops when it cannot check), "auto"
    ("stable": the `stable` branch only moves to published versions, each tagged and signed) or "off" (false, the
    default until every publisher signs)."""
    v = config.load_config().get("update_verify_signature", False)
    if v is True:
        return "on"
    return "auto" if v == "stable" and branch == "stable" else "off"


_CANNOT_FIX = ("install openssh-client and git 2.34 or later, reinstall Harness Maxxing if release-signers is "
               "missing, or set update_verify_signature to false in config.json")


def signature_unavailable() -> str:
    """Why this server cannot check an SSH signature ("" = it can): git older than 2.34, no ssh-keygen, no key file."""
    if not SIGNERS.is_file():
        return f"{SIGNERS.name} is missing from the installed code"
    if not shutil.which("ssh-keygen"):
        return "ssh-keygen is not installed (package openssh-client)"
    code, out = run(["git", "--version"], timeout=10)
    m = re.search(r"(\d+)\.(\d+)", out or "")
    if code != 0 or not m or (int(m.group(1)), int(m.group(2))) < (2, 34):
        return f"git 2.34 or later is needed ({(out or '').strip() or 'git not found'})"
    return ""


def verify_target(target: str) -> tuple[bool, str]:
    """The commit to install must carry a valid signature (`git verify-commit`), or a tag pointing at it must
    (`git verify-tag`). Trust = the publishers' keys shipped with the installed version (`release-signers`, read
    before anything of the new version is on disk), then the keys git knows on this server (gpg keyring,
    gpg.ssh.allowedSignersFile). -> (ok, detail)."""
    _, tags = _git("tag", "--points-at", target)
    detail = ""
    for trust in ((["-c", f"gpg.ssh.allowedSignersFile={SIGNERS}"],) if SIGNERS.is_file() else ()) + ([],):
        code, out = _git(*trust, "verify-commit", target, timeout=30)
        if code == 0:
            return True, f"commit {target[:8]} signature verified"
        detail = detail or out.strip()[-300:]
        for tag in tags.split():
            tcode, tout = _git(*trust, "verify-tag", tag, timeout=30)
            if tcode == 0:
                return True, f"tag {tag} signature verified"
            detail = tout.strip()[-300:] or detail
    return False, detail or "no signature"


def _update_finish(a, old: str) -> int:
    from . import customs
    new = _rev("HEAD")
    line(OK, f"code {old[:8]} -> {new[:8]}" if old != new else f"code {new[:8]}")
    ok, err = _sync_deps()
    if not ok:
        line(FAIL, "dependency sync failed", err)
        _rollback(old, "dependencies", restart=False, target=new, error=err[-300:])
        return 4
    line(OK, "dependencies synced")
    # run the NEW code's init (this process still has the old modules loaded)
    code, out = run([sys.executable, "-m", "maxxing", "init", "--quiet"], cwd=config.CODE / "server", timeout=300)
    line(OK if code == 0 else WARN, "workspace templates and skills refreshed" if code == 0 else "init reported a problem",
         "" if code == 0 else out.strip()[-300:])
    _deps_core_update()
    new_version = _disk_version() or __version__
    if old != new:
        notes = changelog_since(old, new)
        if notes:
            print("\nWhat's new:")
            for n in notes:
                print("  " + n)
        ups = upgrade_notes(_from_version(), new_version)
        if ups:
            print(f"\nWorkspace upgrade notes {_from_version()} -> {new_version} (for Claude, topic {update_topic()}):")
            for f in ups:
                print(f"  {f}")
    if customs.export()["customs"]:      # always: the last customization included upstream leaves no stale registry
        line(OK, f"customizations recorded in {customs._workspace() / customs.REGISTRY}")
    no_unit = not a.no_restart and (systemctl("is-enabled", SERVICE, timeout=10)[0] == 127 or not UNIT_PATH.exists())
    if no_unit:
        line(INFO, "service not installed - restart `maxxing serve` yourself")
    if a.no_restart or no_unit:
        customs.clear_pending()
        _mark_updated(new_version, a)                  # checked when the server next starts
        _rebuild_web_ui()
        return 0
    code, out = systemctl("restart", SERVICE, timeout=60)
    if code != 0 or not _healthy(new_version):
        line(FAIL, "the new version does not start" if code == 0 else "restart failed", out.strip()[-300:])
        if _rollback(old, "health", restart=True, target=new, target_version=new_version):
            _notify(f"Harness Maxxing {new_version} did not start and was rolled back - nothing lost. "
                    f"Open the topic {update_topic()} and say: update")
        return 4
    line(OK, f"service {SERVICE} restarted ({new_version} answers)")
    customs.clear_pending()
    _mark_updated(new_version, a)
    _rebuild_web_ui()                                  # after the health check: the standard UI is served meanwhile
    _deps_background_update()
    return 0


def _rebuild_web_ui() -> None:
    """The customized web UI is built again on the new code (webbuild.py), once the new version runs (the standard
    interface is served during the build). A failure never undoes the update: the standard interface stays until
    Claude adapts the customization (`maxxing custom build`)."""
    from . import webbuild
    try:
        if not webbuild.customized_files():
            return
        r = webbuild.build()
    except Exception as e:                              # the update itself is done: never a trace at its end
        r = {"ok": False, "error": str(e)}
    if r["ok"]:
        line(OK, f"your customized web UI rebuilt on the new version ({r['seconds']} s)")
    else:
        line(WARN, "your web UI customizations do not build on the new version - the standard interface is shown "
                   "meanwhile", f"Claude (topic {update_topic()}, skill maxxing-customize): adapt them, then "
                   f"maxxing custom build | {r['error'].strip().splitlines()[-1][:200] if r['error'].strip() else ''}")


def _deps_core_update() -> None:
    """Before the restart, with the NEW code: uv and the managed Python of deps.toml (the venv moves onto it when it
    used ~/.local). Never fails the update: a problem is reported and the old ones stay."""
    if os.environ.get("MAXXING_SPAWN") == "direct" or not (config.CODE / "server" / "maxxing" / "deps.toml").exists():
        return
    code, out = run([sys.executable, "-m", "maxxing", "deps", "update", "uv", "python", "--auto", "--quiet"],
                    cwd=config.CODE / "server", timeout=1200)
    line(OK if code == 0 else WARN, "uv and Python at the pinned versions" if code == 0 else "uv / Python not updated",
         "" if code == 0 else out.strip()[-300:])


def _deps_background_update() -> None:
    """After a healthy restart: the other components of deps.toml move to this release's versions in a background
    unit (downloads can take minutes; each is checked, installed next to the old one, then switched)."""
    if _no_systemd():
        line(INFO, "external components: run `maxxing deps update` to move them to this release's versions")
        return
    log = config.STATE / "logs" / "deps-update.log"
    code, out = run(["systemd-run", "--quiet", "--collect", "--unit", f"maxxing-deps-update-{int(time.time())}",
                     "-p", "MemoryMax=2G", "-p", f"StandardOutput=append:{log}", "-p", f"StandardError=append:{log}",
                     "-E", f"MAXXING_STATE={config.STATE}", "-E", f"HOME={home()}",
                     str(BIN_LINK if BIN_LINK.exists() else sys.executable), *([] if BIN_LINK.exists() else ["-m", "maxxing"]),
                     "deps", "update", "--notify"], timeout=30)
    line(OK if code == 0 else WARN, "external components update in the background" if code == 0
         else "could not start the background update of the components", f"log: {log}" if code == 0 else out[-200:])


def _from_version() -> str:
    """The version that ran before this update (this process may already be the new code: interrupted update)."""
    return _UPDATE_CTX.get("from_version") or __version__


def _mark_updated(new_version: str, a) -> None:
    """The restarted server verifies extensions and customizations (and, for the Update button, opens the
    upgrade-notes session) - see smartupdate.after_update."""
    from . import smartupdate
    with contextlib.suppress(Exception):               # never fail an update for this
        smartupdate.mark_updated(_from_version(), new_version, smart=bool(getattr(a, "smart", False)),
                                 auto=bool(getattr(a, "auto", False)))


def cmd_update_with_harness(a) -> int:
    """One command for a server the plain update cannot move (its customizations conflict with the new version):
    simple -> the usual update; otherwise the "Update with Harness" session is opened, unattended (it adapts the
    changes, then updates, or says in the notifications what blocks)."""
    from . import auto_update, smartupdate
    print(f"Harness Maxxing {__version__} - update with Harness")
    rep = smartupdate.preflight(a.branch)
    if not rep.get("ok"):
        line(FAIL, "cannot check", rep.get("error", ""))
        return 1
    if rep["verdict"] == "up_to_date":
        line(OK, "up to date")
        return 0
    if auto_update._simple(rep):
        line(OK, f"{rep['current']} -> {rep['latest']}: nothing to adapt, plain update")
        a.with_harness = False
        return cmd_update(a)
    s = smartupdate.start_assist(rep, unattended=True)
    n = sum(1 for c in rep.get("customs") or [] if c.get("status") == "conflict")
    line(OK, f"{rep['current']} -> {rep['latest']}: a Harness session adapts this server's changes"
         + (f" ({n} customization(s) in conflict)" if n else "") + ", then updates",
         f"session {s.get('id')} in {smartupdate.update_topic_path()} (/sessions/{s.get('id')})")
    return 0


def cmd_update_preflight(a) -> int:
    from . import smartupdate
    rep = smartupdate.preflight(a.branch)
    if a.json:
        print(json.dumps(rep, indent=2, default=str))
        return 0 if rep.get("ok") else 1
    print(f"Harness Maxxing {__version__} - update preflight (nothing is changed)")
    if not rep.get("ok"):
        line(FAIL, "cannot check", rep.get("error", ""))
        return 1
    if rep["verdict"] == "up_to_date":
        line(OK, "up to date")
    else:
        line(OK, f"{rep['current']} -> {rep['latest']} ({rep['behind']} new commit(s))")
    labels = {"ok": (OK, "carries over"), "review": (WARN, "carries over, on code that changed - verified after"),
              "included": (INFO, "now included in the new version - can be dropped"),
              "conflict": (FAIL, "conflicts - must be adapted"), "unknown": (WARN, "could not be checked")}
    for c in rep.get("customs", []):
        lvl, txt = labels.get(c["status"], (INFO, c["status"]))
        line(lvl, f"customization {c['id']} \"{c['title']}\": {txt}", ", ".join(c.get("conflicts") or c.get("overlap") or []))
    if rep.get("unsaved"):
        line(WARN if rep.get("unsaved_overlap") else INFO, f"{len(rep['unsaved'])} unsaved change(s): saved as a "
             "customization by the update", ", ".join(rep["unsaved"][:6]))
    if rep.get("web_changes"):
        line(WARN, f"{len(rep['web_changes'])} edit(s) of the shipped web build (web/dist): set aside by the update "
             "(redo them in the sources under web/)", ", ".join(rep["web_changes"][:4]))
    ui = rep.get("ui_build") or {}
    if ui.get("status") == "ok":
        line(OK, f"your customized web UI builds on the new version ({ui.get('seconds')} s)")
    elif ui.get("status") == "unchecked" and ui.get("reason") == "never_built":
        line(INFO, "your customized web UI: not checked, it was never built on this server (maxxing custom build); "
             "built during the update")
    elif ui.get("status") == "unchecked":
        line(INFO, "your customized web UI: checked during the update (the new version changes its build tools)")
    elif ui.get("status") == "failed":
        line(FAIL, "your customized web UI does not build on the new version - must be adapted",
             (ui.get("error") or "").strip().splitlines()[-1][:200] if (ui.get("error") or "").strip() else "")
    for e in rep.get("extensions", []):
        line(FAIL, f"extension {e['id']}: {e['reason']}")
    for n in rep.get("notes", []):
        line(INFO, f"upgrade note {n['version']}: Harness applies it after the update")
    if rep["verdict"] == "simple":
        line(OK, "verdict: simple - `maxxing update` (or the Update button) does it all")
    elif rep["verdict"] == "adapt":
        line(WARN, "verdict: some changes need adapting first",
             f"Settings -> Updates -> Update with Harness, or the topic {update_topic()}: say \"update\"")
    return 0


def cmd_update_verify(a) -> int:
    from . import smartupdate
    rep = smartupdate.verify()
    if a.json:
        print(json.dumps(rep, indent=2, default=str))
        return 0 if rep["ok"] else 1
    print(f"Harness Maxxing {__version__} - verification")
    for x in rep["extensions"]:
        if x.get("skipped"):
            line(INFO, f"extension {x['id']}: turned off")
        else:
            line(OK if x["ok"] else FAIL, f"extension {x['id']} ({x['type']})", x["error"])
    for x in rep["checks"]:
        line(OK if x["ok"] else FAIL, f"customization {x['id']} \"{x['title']}\": {x['check']}", "" if x["ok"] else x["output"])
    if not rep["checks"]:
        line(INFO, "no customization check recorded", "maxxing custom check ID \"COMMAND\"")
    line(OK if rep["ok"] else FAIL, "everything works" if rep["ok"] else f"{rep['problems']} problem(s)")
    return 0 if rep["ok"] else 1


def _update_rollback(a) -> int:
    from . import customs
    old = _rev(customs.PRE_UPDATE_REF)
    if not old:
        line(FAIL, "no previous version recorded (rollback is available after an update)")
        return 1
    if customs.rebase_in_progress():
        customs.git("rebase", "--abort")
    try:
        dirty = customs.dirty_files(strict=True)
    except customs.CustomError as e:                   # unknown is not clean: no reset --hard
        line(FAIL, f"cannot tell whether {config.CODE} has uncommitted changes - nothing changed", str(e))
        return 1
    if dirty:                                          # a reset --hard would destroy them
        line(FAIL, f"{len(dirty)} uncommitted change(s) in {config.CODE} - nothing changed",
             f"put them aside (git -C {config.CODE} stash push -u -m \"before rollback\"), run the rollback again, "
             "then put them back (git stash pop): " + ", ".join(dirty[:5]))
        return 1
    start = _recorded_start(old)                       # after `--branch X`: back on the branch that ran, X untouched
    here, here_branch = _rev("HEAD"), _start_branch()
    running = customs.list_customs()                   # saved since the update (or auto-saved by it): kept
    if not _goto_start(start, old):                    # the reset would move the branch checked out now
        line(FAIL, f"cannot check out {start or old[:8]} (in use by another worktree?) - nothing changed",
             f"inspect: git -C {config.CODE} worktree list")
        return 1
    customs.git("reset", "-q", "--hard", old)
    have = {c["id"] for c in customs.list_customs()}
    later = [c for c in running if c["id"] not in have]
    if later:
        customs.ensure_identity()
    for c in later:
        status, out = customs.pick(c["commit"])
        if status == "conflict":                       # back to what runs: nothing changed
            if here_branch and here_branch != _current_branch():
                customs.git("checkout", "-q", "-f", here_branch)
            elif not here_branch:
                customs.git("checkout", "-q", "-f", "--detach", here)
            customs.git("reset", "-q", "--hard", here)
            line(FAIL, f"customization \"{c['title']}\" was saved after the update and does not apply to the "
                       f"previous version - nothing changed", out.strip()[-300:])
            print(f"\nFor Claude (topic {update_topic()}, skill maxxing-customize): drop it first if the rollback "
                  f"is still wanted (maxxing custom drop {c['id']}), or keep the current version")
            return 1
        line(OK if status == "ok" else INFO, f"customization \"{c['title']}\" "
             + ("kept" if status == "ok" else "already in the previous version"))
    customs.export()
    (config.STATE / IN_PROGRESS).unlink(missing_ok=True)
    ok, err = _sync_deps()
    line(OK if ok else FAIL, f"code back to {old[:8]}" + (f" (branch {start})" if start else ""), "" if ok else err)
    customs.clear_pending()
    if not a.no_restart and UNIT_PATH.exists():
        code, out = systemctl("restart", SERVICE, timeout=60)
        line(OK if code == 0 else FAIL, f"service {SERVICE} restarted" if code == 0 else "restart failed", out.strip())
        return 0 if code == 0 else 1
    return 0 if ok else 1


def _cfg_update(p: argparse.ArgumentParser) -> None:
    p.add_argument("--branch", help="switch to / follow this branch")
    p.add_argument("--check", action="store_true",
                   help="only check: installed vs latest version and the changelog in between (changes nothing)")
    p.add_argument("--notify", action="store_true",
                   help="with --check: send a Telegram message when an update is available")
    p.add_argument("--json", action="store_true", help="with --check: machine-readable output")
    p.add_argument("--no-restart", action="store_true", help="do not restart the service")
    p.add_argument("--resume", action="store_true",
                   help="finish an update after the customizations were adapted (rebase completed by hand)")
    p.add_argument("--rollback", action="store_true", help="go back to the code that ran before the last update")
    p.add_argument("--preflight", action="store_true",
                   help="simulate the update on a throw-away copy: what carries over, conflicts, is now included "
                        "(changes nothing; with --json: machine-readable)")
    p.add_argument("--verify", action="store_true",
                   help="check that every extension loads and every customization check passes")
    p.add_argument("--with-harness", action="store_true",
                   help="update even when customizations conflict: a Harness session adapts them, then updates "
                        "(nothing to adapt: the usual update)")
    p.add_argument("--smart", action="store_true",
                   help="update started from the UI: afterwards the server applies the upgrade notes in a session")
    p.add_argument("--auto", action="store_true",
                   help="update started by the server itself (Settings -> Updates, automatic update): afterwards "
                        "the upgrade notes left to apply are announced in the notifications")


# ---- status --------------------------------------------------------------------------------
# optional pages (Settings -> Features): a session reads them here to offer one that is off before building a substitute
OPTIONAL_PAGES = (("agents_page", "Agents"), ("tasks_page", "Tasks"), ("team_page", "Team"), ("mail_page", "E-mail"),
                  ("infra_page", "Infra"), ("git_page", "Git"), ("local_models_feature", "Local models"))


def collect_status() -> dict:
    cfg = config.load_config()
    code, out = systemctl("is-active", SERVICE, timeout=10)
    from . import engines
    eng = engines.active(cfg)
    acct = engines.driver(eng).account()
    tg = check_telegram(cfg)
    return {
        "version": __version__,
        "url": cli._base(cfg),
        "service": out.strip() if code != 127 else "no systemd",
        "password_set": _password_set(),
        "engine": eng,
        "engine_label": engines.caps(eng)["label"],
        "engine_account": acct["method"] if acct["ok"] else None,
        "claude_auth": acct["method"] if acct["ok"] and eng == engines.DEFAULT else None,   # (older readers of --json)
        "telegram": tg["title"],
        "backup": backup_info(cfg),
        "workspace": cfg["workspace"],
        "state": str(config.STATE),
        "code": str(config.CODE),
        "pages": {name: bool(cfg.get(key)) for key, name in OPTIONAL_PAGES},
    }


def cmd_status(a) -> int:
    s = collect_status()
    if a.json:
        print(json.dumps(s, indent=2))
        return 0
    b = s["backup"]
    rows = [
        ("Version", s["version"]),
        ("URL", s["url"] + ("" if s["password_set"] else "   (setup not done: maxxing setup-link)")),
        ("Service", s["service"]),
        ("Engine", f"{s['engine_label']} ({s['engine_account'] or 'not ready: maxxing doctor'})"),
        ("Telegram", s["telegram"]),
        ("Backup", (f"{b['repo']}" + (f", {b['age_h']:.0f} h ago" if b["age_h"] is not None else ", never ran"))
         if b["repo"] else "not configured"),
        ("Workspace", s["workspace"]),
        ("State", s["state"]),
        ("Code", s["code"]),
        ("Pages", "on: " + (", ".join(n for n, on in s["pages"].items() if on) or "none")
         + " · off: " + (", ".join(n for n, on in s["pages"].items() if not on) or "none")
         + "   (Settings -> Features)"),
    ]
    for k, v in rows:
        print(f"{k:<10} {v}")
    return 0


def _cfg_status(p: argparse.ArgumentParser) -> None:
    p.add_argument("--json", action="store_true")


# ---- uninstall -----------------------------------------------------------------------------
def _confirm(question: str, assume_yes: bool) -> bool:
    if assume_yes:
        return True
    try:
        with open("/dev/tty") as tty:
            print(f"{question} [y/N] ", end="", flush=True)
            return tty.readline().strip().lower() in ("y", "yes")
    except OSError:
        return False


def remove_crontab_block() -> str:
    """Remove the managed block (and stray `maxxing cron run` lines); other lines are kept."""
    crons = _optional("crons")
    begin = getattr(crons, "BLOCK_BEGIN", "# >>> claude-maxxing (managed) >>>")
    end = getattr(crons, "BLOCK_END", "# <<< claude-maxxing <<<")
    text = crons.read_crontab() if crons is not None else _crontab_text()
    if not text:
        return "no crontab"
    keep, inside, removed = [], False, 0
    closed = any(ln.strip() == end for ln in text.splitlines())   # no end marker: the user's lines after begin stay
    for ln in text.splitlines():
        s = ln.strip()
        if s == begin:
            inside, removed = closed, removed + 1
        elif inside:
            removed += 1
            inside = s != end
        elif "maxxing cron run" in ln:
            removed += 1
        else:
            keep.append(ln)
    if not removed:
        return "no managed crontab lines"
    while keep and not keep[-1].strip():
        keep.pop()
    new = "\n".join(keep) + "\n" if keep else ""
    if crons is not None:
        crons.write_crontab(new)
    elif os.environ.get("MAXXING_CRONTAB_FILE"):
        Path(os.environ["MAXXING_CRONTAB_FILE"]).write_text(new)
    else:
        run(["crontab", "-"], input=new, timeout=10)
    return f"{removed} managed crontab line(s) removed"


def remove_caddy_site() -> str:
    # surrogateescape: a Caddyfile with a Latin-1 comment is rewritten byte for byte instead of stopping the uninstall
    text = CADDYFILE.read_text(errors="surrogateescape") if CADDYFILE.exists() else ""
    if not CADDY_SITE.exists() and str(CADDY_SITE) not in text:
        return "no Caddy site"
    if CADDYFILE.exists():
        lines = [ln for ln in text.splitlines() if str(CADDY_SITE) not in ln]
        CADDYFILE.write_text("\n".join(lines).strip("\n") + "\n" if any(x.strip() for x in lines) else "",
                             errors="surrogateescape")
    CADDY_SITE.unlink(missing_ok=True)
    code, out = systemctl("is-active", "caddy", timeout=10)
    if out.strip() == "active":
        systemctl("reload", "caddy", timeout=30)
    return "Caddy site removed"


def _is_install_dir(p: Path) -> bool:
    p = p.resolve()
    return (p not in (Path("/"), home().resolve(), Path("/opt"), Path("/root"))
            and (p / "install.sh").is_file() and (p / "server" / "maxxing").is_dir())


_SYSTEM_DIRS = tuple(Path(d) for d in ("/", "/var", "/var/lib", "/opt", "/root", "/etc", "/usr", "/srv", "/home"))
_SYSTEM_PREFIXES = tuple(Path(d) for d in ("/bin", "/boot", "/dev", "/etc", "/lib", "/lib32", "/lib64", "/proc",
                                           "/run", "/sbin", "/sys", "/usr"))


def _is_state_dir(p: Path) -> bool:
    """--purge deletes the state directory only if it is one (a typo like STATE_DIR=/var/lib must not wipe it)."""
    p = p.resolve()
    return p not in (*_SYSTEM_DIRS, home().resolve()) and (p / "config.json").is_file()


def _purge_dir(p: Path, what: str) -> None:
    """--purge of the code / state directory: says "removed" only when it is gone. A link is kept (rmtree refuses
    it, and what it points to may be shared), as for the workspace."""
    if p.is_symlink():
        line(WARN, f"{p} is a link (to {p.resolve()}) - kept: delete it by hand")
        return
    shutil.rmtree(p, ignore_errors=True)
    if p.exists():
        line(WARN, f"{what} not fully removed ({p}) - delete it by hand")
    else:
        line(OK, f"{what} removed ({p})")


def _is_workspace_dir(p: Path) -> bool:
    """--purge-workspace deletes the workspace only if it is one: never a link (its target would go), a system
    directory, the home directory nor a folder without CLAUDE.md or projects/ (a workspace set to /usr by mistake)."""
    if p.is_symlink():
        return False
    p = p.resolve()
    return (p not in (*_SYSTEM_DIRS, home().resolve()) and not any(p.is_relative_to(d) for d in _SYSTEM_PREFIXES)
            and p.is_dir() and ((p / "CLAUDE.md").is_file() or (p / "projects").is_dir()))


def cmd_harden(a) -> int:
    """Write (or with --undo remove) the sandboxing drop-in, reload systemd and restart the service.
    If the service does not come back, the drop-in is removed again and the service restarted."""
    if not UNIT_PATH.exists():
        line(FAIL, f"service {SERVICE} not installed ({UNIT_PATH})")
        return 1
    p = hardening_path()
    before = p.read_text(errors="replace") if p.is_file() else None
    if a.undo:
        if before is None:
            line(OK, "service sandboxing not applied - nothing to remove")
            return 0
        p.unlink()
        line(OK, f"removed {p}")
    else:
        if before == HARDENING:
            line(OK, f"service sandboxing already applied ({p})")
            return 0
        _write_if_changed(p, HARDENING)
        line(OK, f"wrote {p}")
    code, out = systemctl("daemon-reload", timeout=60)
    if code != 0:
        line(FAIL, "systemctl daemon-reload failed", out.strip()[-300:])
        return 1
    if a.no_restart:
        line(INFO, f"takes effect at the next restart: {RESTART_CMD}")
        return 0
    code, out = systemctl("restart", SERVICE, timeout=60)
    if code == 0 and _healthy(__version__):
        line(OK, f"service {SERVICE} restarted")
        return 0
    line(FAIL, "the service does not answer after the restart" if code == 0 else "restart failed",
         out.strip()[-300:])
    if before is None:
        p.unlink(missing_ok=True)
    else:
        p.write_text(before)
    systemctl("daemon-reload", timeout=60)
    systemctl("restart", SERVICE, timeout=60)
    line(WARN, "previous service settings restored", LOGS_CMD)
    return 1


def _cfg_harden(p: argparse.ArgumentParser) -> None:
    p.add_argument("--undo", action="store_true", help="remove the sandboxing drop-in")
    p.add_argument("--no-restart", action="store_true", help="do not restart the service")


def cmd_uninstall(a) -> int:
    cfg = config.load_config()
    what = "service, Caddy site, crontab block, CLI link and product skills"
    if a.purge:
        what += f", the code ({config.CODE}) and the state ({config.STATE})"
    if a.purge_workspace:
        what += f", and THE WORKSPACE ({cfg['workspace']})"
    if not _confirm(f"Remove {what}?", a.yes):
        print("Aborted.")
        return 1
    print("Harness Maxxing - uninstall")
    try:
        changed = (config.STATE / "install-manifest").read_text().splitlines()
    except OSError:
        changed = []
    systemctl("disable", "--now", SERVICE, timeout=60)
    systemctl("stop", "maxxing-*", timeout=60)        # running turns (transient units)
    service_memory_path().unlink(missing_ok=True)
    if hardening_path().is_file():
        hardening_path().unlink()
        with contextlib.suppress(OSError):
            hardening_path().parent.rmdir()
    from . import cpu
    for p in () if USER_MODE else (JOBS_SLICE_PATH, cpu.SLICE_DIR / cpu.SLICES[cpu.LIVE],
                                   cpu.SLICE_DIR / cpu.SLICES[cpu.NORMAL], service_cpu_path()):
        p.unlink(missing_ok=True)       # system files: an installation without root never wrote them
    if UNIT_PATH.exists():
        UNIT_PATH.unlink()
        systemctl("daemon-reload")
    line(OK, f"service {SERVICE} removed")
    try:
        if not USER_MODE:
            line(OK, remove_caddy_site())
    except OSError as e:                               # the next steps still run
        line(WARN, f"Caddy site not removed: {e}")
    line(OK, remove_crontab_block())
    for n in _install_state().get("skills", []):
        d = skills_target() / n
        if d.is_dir() and not d.is_symlink():
            shutil.rmtree(d, ignore_errors=True)
    line(OK, "product skills removed")
    if BIN_LINK.is_symlink() or (
            BIN_LINK.is_file() and any(k in BIN_LINK.read_text(errors="ignore") for k in ("claude-maxxing", "Harness Maxxing command"))):
        BIN_LINK.unlink()
        line(OK, f"{BIN_LINK} removed")
    _uninstall_components(changed, a.purge)
    if a.purge:
        if _is_install_dir(config.CODE):
            _purge_dir(config.CODE, "code")
        else:
            line(WARN, f"{config.CODE} does not look like an install directory - kept")
        if _is_state_dir(config.STATE):
            _purge_dir(config.STATE, "state")
            if USER_MODE:                              # ~/.harness-maxxing, once empty
                with contextlib.suppress(OSError):
                    config.STATE.parent.rmdir()
        elif config.STATE.is_dir():
            line(WARN, f"{config.STATE} does not look like a Harness Maxxing state directory (no config.json) - kept")
    if a.purge_workspace:
        ws = Path(cfg["workspace"])
        if _is_workspace_dir(ws):
            shutil.rmtree(ws.resolve(), ignore_errors=True)
            line(OK, f"workspace removed ({ws})")
        elif ws.exists() or ws.is_symlink():
            line(WARN, f"{ws} does not look like a Harness Maxxing workspace (a link, a system directory, or no "
                       "CLAUDE.md nor projects/) - kept")
    else:
        line(INFO, f"workspace kept: {cfg['workspace']}")
    if not a.purge:
        line(INFO, f"code and state kept ({config.CODE}, {config.STATE}) - use --purge to remove them")
        line(INFO, "Claude Code, uv, Node.js and the tools were left installed (--purge removes them)")
    for c in changed:                                  # what install.sh changed on this server
        if c == "ufw enabled":
            line(INFO, "the installer turned the ufw firewall on - `ufw disable` turns it off")
        elif c == "firewalld enabled":
            line(INFO, "the installer turned the firewalld firewall on - `systemctl disable --now firewalld` turns it off")
        elif c == "ssh key-only":
            line(INFO, "the installer turned SSH password logins off (kept: safer) - to undo: "
                       "rm /etc/ssh/sshd_config.d/01-harness-maxxing.conf && systemctl reload ssh")
        elif c.startswith("timezone "):
            line(INFO, f"the system time zone was {c[9:]} before - timedatectl set-timezone {c[9:]}")
    return 0


F2B_JAIL = Path("/etc/fail2ban/jail.d/harness-maxxing.local")
CADDY_ADMIN_DROPIN = Path("/etc/systemd/system/caddy.service.d/harness-maxxing-admin.conf")
FSTAB = Path("/etc/fstab")


def _uninstall_components(changed: list[str], purge: bool) -> None:
    """What deps.toml and the install-manifest list: the commands in /usr/local/bin always (they point into the
    state dir), the components themselves with --purge (Caddy only when the installer installed it)."""
    deps = _optional("deps")
    if deps is None:
        return
    for name in ("scrapling", "node"):
        c = deps.get(name)
        for n in c.get("links", []):
            link = deps.LINK_DIR / n
            text = ""
            if link.is_file() and not link.is_symlink():
                with contextlib.suppress(OSError):
                    text = link.read_text(errors="ignore")[:400]
            if (link.is_symlink() and os.readlink(link).startswith(str(config.STATE))) or "Harness Maxxing wrapper" in text:
                link.unlink()
    if purge and deps.LINK_DIR.is_dir():               # any other link into the state folder (uv's python3.x) would dangle
        for link in deps.LINK_DIR.iterdir():
            if link.is_symlink() and os.readlink(link).startswith(str(config.STATE) + os.sep):
                link.unlink()
    line(OK, f"tool commands removed from {deps.LINK_DIR} (scrapling, node...)")
    if USER_MODE:                                      # no root: the jail, the proxy address and the rest are the system's
        pass
    elif F2B_JAIL.is_file():
        F2B_JAIL.unlink()
        systemctl("try-restart", "fail2ban", timeout=60)
        line(OK, f"fail2ban jail removed ({F2B_JAIL})")
    from . import proxylisten
    if not USER_MODE and proxylisten.saved(config.load_config()):
        r = proxylisten.disable()
        line(OK, f"proxy address {r['was']} closed" + (" and its ufw rules removed" if r["ufw"] else ""),
             "remove the harness-maxxing block from your Traefik")
    if not purge:
        return
    removed = []
    for name in ("frame-maxxing", "remotion", "chromium", "scrapling", "whisper", "node", "python", "claude", "uv"):
        try:
            if name in ("claude", "uv") and f"{name} installed" not in changed and name not in deps.read_record():
                continue                               # it was here before Harness Maxxing: not ours to remove
            if deps.remove(name, force=True):
                removed.append(name)
        except Exception as e:  # noqa: BLE001 - uninstall goes on
            line(WARN, f"{name} not removed", str(e)[:200])
    if removed:
        line(OK, "removed: " + ", ".join(removed))
    if "caddy installed" in changed:
        c = deps.get("caddy")
        systemctl("disable", "--now", "caddy", timeout=60)
        code, out = run(pkg.purge_cmd(c["package"]), timeout=600,
                        env={**os.environ, "DEBIAN_FRONTEND": "noninteractive"})
        for f in [Path(x) for x in c["remove"]] + [CADDY_ADMIN_DROPIN]:
            with contextlib.suppress(OSError):
                f.unlink()
        with contextlib.suppress(OSError):
            CADDY_ADMIN_DROPIN.parent.rmdir()
        systemctl("daemon-reload")
        line(OK if code == 0 else WARN, "Caddy removed (installed by the installer)" if code == 0 else "Caddy not purged",
             "" if code == 0 else out[-200:])
    for c in changed:
        if c.startswith("swapfile "):
            sw = Path(c[9:].strip())
            run(["swapoff", str(sw)], timeout=120)
            with contextlib.suppress(OSError):
                lines = FSTAB.read_text().splitlines()
                keep = [ln for ln in lines if ln.split()[:1] != [str(sw)]]
                if keep != lines:
                    FSTAB.write_text("".join(ln + "\n" for ln in keep))
            with contextlib.suppress(OSError):
                sw.unlink()
            line(OK, f"swap file removed ({sw})")
    if Path(deps.get("garage")["path"]).exists():
        line(INFO, "Garage (S3 buckets) kept: it holds your buckets - maxxing deps remove garage removes the program")


def _cfg_uninstall(p: argparse.ArgumentParser) -> None:
    p.add_argument("--purge", action="store_true", help="also remove the code and the state dir")
    p.add_argument("--purge-workspace", action="store_true", help="also remove the workspace (irreversible)")
    p.add_argument("--yes", action="store_true", help="do not ask for confirmation")


cli.register("init", "create or refresh config, workspace, skills and default jobs", _cfg_init, cmd_init)
cli.register("doctor", "check the installation", _cfg_doctor, cmd_doctor)
cli.register("update", "update the code, dependencies and skills, then restart", _cfg_update, cmd_update)
cli.register("status", "short status summary", _cfg_status, cmd_status)
cli.register("harden", "apply (or --undo) the systemd sandboxing of the service, then restart it",
             _cfg_harden, cmd_harden)
cli.register("uninstall", "remove the service and integrations", _cfg_uninstall, cmd_uninstall)
