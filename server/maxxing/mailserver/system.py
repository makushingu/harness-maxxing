"""The system side of the mail server: the packages (Postfix, Dovecot, OpenDKIM from the distribution), their
configuration files, the services, the certificate, the queue and the log.

Debian and Ubuntu only (apt). Tests never reach the real system: MAXXING_MAILSERVER_ETC moves the configuration
files and MAXXING_MAILSERVER_DRY=1 turns every command into a no-op.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import socket
import stat
import subprocess
import threading
from pathlib import Path

from . import store
from .store import MailServerError

PACKAGES = ["postfix", "dovecot-core", "dovecot-imapd", "dovecot-lmtpd", "opendkim", "openssl", "ca-certificates"]
SERVICES = ("postfix", "dovecot", "opendkim")
PORTS = (25, 587, 993)                       # mail from other servers, sending from mail apps, IMAP
SITE = "mail-server"                         # the Caddy site that holds the certificate of the mail name
TIMER = "maxxing-mail-certs"
CONF = Path(__file__).resolve().parent / "conf"
UFW_COMMENT = "Harness Maxxing mail server"


def etc() -> Path:
    return Path(os.environ.get("MAXXING_MAILSERVER_ETC", "/etc"))


def dry() -> bool:
    return os.environ.get("MAXXING_MAILSERVER_DRY") == "1"


def _path() -> str:
    """The service's PATH may leave out the folders of the system programs (postconf, useradd, ufw...)."""
    have = os.environ.get("PATH", "/usr/bin:/bin").split(":")
    return ":".join(have + [d for d in ("/usr/local/sbin", "/usr/sbin", "/sbin") if d not in have])


def _sh(*cmd: str, timeout: int = 120, input: str | None = None, env: dict | None = None) -> tuple[int, str]:
    """Run a system command. (code, output); (0, "") in dry mode; (127, reason) when the program is missing."""
    if dry():
        return 0, ""
    try:
        r = subprocess.run(list(cmd), capture_output=True, text=True, timeout=timeout, input=input,
                           env={**os.environ, **(env or {}), "PATH": _path()})
    except FileNotFoundError:
        return 127, f"{cmd[0]}: not installed"
    except subprocess.TimeoutExpired:
        return 124, f"{cmd[0]}: no answer after {timeout} s"
    return r.returncode, (r.stdout + r.stderr).strip()


# ---- can this machine host it? ------------------------------------------------------------------------------------

WHY_NOT = {"not_root": "the mail server needs Harness to run as root",
           "not_debian": "the mail server installs on Debian and Ubuntu (apt and systemd)"}


def unsupported_reason() -> str | None:
    """not_root, not_debian, or None when this machine can host the mail server."""
    if dry():
        return None
    if not shutil.which("apt-get", path=_path()) or not shutil.which("systemctl", path=_path()):
        return "not_debian"
    if os.geteuid() != 0:
        return "not_root"
    return None


def unsupported() -> str | None:
    """Why this machine cannot host the mail server, in words, or None."""
    return WHY_NOT.get(unsupported_reason() or "")


def foreign_packages() -> list[str]:
    """Mail packages already on the machine before our install: someone else's mail server. Postfix, Dovecot and
    OpenDKIM installed by Harness are ours; Exim or Sendmail installed since are always someone else's."""
    if dry():
        return []
    ours = store.installed() or _ours().exists()
    out = []
    for p in ("postfix", "dovecot-core", "opendkim", "exim4-daemon-light", "exim4-daemon-heavy", "sendmail-bin"):
        if ours and not p.startswith(("exim4", "sendmail")):
            continue
        code, text = _sh("dpkg-query", "-W", "-f=${Status}", p, timeout=30)
        if code == 0 and "install ok installed" in text:
            out.append(p)
    return out


def _ours() -> Path:
    """Marks the mail packages as installed by Harness (a failed install can then be tried again)."""
    return store.root() / "installed-by-harness"


def _was_on() -> Path:
    """The mail services that were enabled / running before an install took over the mail packages (--replace):
    {"enabled": [..], "active": [..]} (a plain list, from older versions: enabled and running)."""
    return store.root() / "backup" / "services-before.json"


def remember_services() -> None:
    """Before taking over a mail server already there: which of its services ran, to start them again on uninstall."""
    if dry() or _was_on().exists():
        return
    on = [s for s in SERVICES if _sh("systemctl", "is-enabled", s, timeout=30)[1].strip() == "enabled"]
    up = [s for s in SERVICES if _sh("systemctl", "is-active", s, timeout=30)[1].strip() == "active"]
    _was_on().parent.mkdir(parents=True, exist_ok=True)
    _was_on().write_text(json.dumps({"enabled": on, "active": up}))


def _services_before() -> tuple[list[str], list[str]]:
    """(enabled, running) before the install took over, [] each when nothing was taken over."""
    try:
        d = json.loads(_was_on().read_text())
    except (OSError, ValueError):
        return [], []
    if isinstance(d, list):
        return [x for x in d if x in SERVICES], [x for x in d if x in SERVICES]
    if not isinstance(d, dict):
        return [], []
    return ([x for x in d.get("enabled") or [] if x in SERVICES], [x for x in d.get("active") or [] if x in SERVICES])


def claim() -> None:
    """From here the mail packages are ours: written before they are installed, so that an install cut in the middle
    (a restart of Harness) is simply run again."""
    store.root().mkdir(parents=True, exist_ok=True)
    _ours().touch()


def port_busy(port: int) -> bool:
    import socket
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            s.bind(("0.0.0.0", port))
        except OSError:
            return True
    return False


# ---- packages and configuration -----------------------------------------------------------------------------------

def install_packages() -> None:
    # needrestart (Ubuntu) restarts services after a package install - Harness itself among them, in the middle of this
    env = {"DEBIAN_FRONTEND": "noninteractive", "NEEDRESTART_SUSPEND": "1"}
    _sh("debconf-set-selections", input="postfix postfix/main_mailer_type select No configuration\n")
    code, out = _sh("apt-get", "install", "-y", "--no-install-recommends", *PACKAGES, timeout=900, env=env)
    if code != 0:                                         # stale package lists: refresh once and try again
        _sh("apt-get", "update", timeout=300, env=env)
        code, out = _sh("apt-get", "install", "-y", "--no-install-recommends", *PACKAGES, timeout=900, env=env)
    if code != 0:
        raise MailServerError("install_failed", "the mail packages did not install: " + out[-400:], 500)
    if _sh("id", "vmail")[0] != 0:
        code, out = _sh("useradd", "--system", "--home-dir", str(store.mail_dir()), "--shell", "/usr/sbin/nologin",
                        "--user-group", "vmail")
        if code != 0:
            raise MailServerError("install_failed", "the user vmail was not created: " + out[-200:], 500)


_memo: dict[str, tuple] = {}


def _bin_key(*names: str) -> tuple:
    """Where each program is and when it was installed: what a cached answer about it depends on."""
    out = []
    for n in names:
        p = shutil.which(n, path=_path())
        try:
            out.append((p, os.stat(p).st_mtime_ns) if p else None)
        except OSError:
            out.append(None)
    return tuple(out)


def _cached(name: str, key, compute):
    """compute(), again only when key changed (the page asks every 30 s: no program run each time)."""
    hit = _memo.get(name)
    if hit and hit[0] == key:
        return hit[1]
    value = compute()
    _memo[name] = (key, value)
    return value


def dovecot_version() -> tuple[int, int]:
    def ask() -> tuple[int, int]:
        m = re.match(r"(\d+)\.(\d+)", _sh("dovecot", "--version", timeout=30)[1])
        return (int(m.group(1)), int(m.group(2))) if m else (2, 3)
    return _cached("dovecot_version", _bin_key("dovecot"), ask)


OURS = "Harness Maxxing mail server"                  # in the first line of every file we write


def _backup(path: Path) -> None:
    """Remember what was there before our first install (put back by uninstall): the file, or that there was none.
    A file of ours left by an earlier install is never taken for the original."""
    keep = store.root() / "backup" / path.name
    gone = keep.with_name(keep.name + ".absent")
    if keep.exists() or gone.exists():
        return
    keep.parent.mkdir(parents=True, exist_ok=True)
    if not path.exists():
        gone.touch()
    elif OURS not in path.read_text(errors="replace")[:300]:
        shutil.copy2(path, keep)


def config_files() -> dict[Path, str]:
    """Where each template goes."""
    dovecot = "dovecot-2.4.conf" if dovecot_version() >= (2, 4) else "dovecot-2.3.conf"
    e = etc()
    return {e / "postfix" / "main.cf": "main.cf", e / "postfix" / "master.cf": "master.cf",
            e / "dovecot" / "dovecot.conf": dovecot, e / "opendkim.conf": "opendkim.conf"}


def _put(dst: Path, text: str) -> None:
    """Write a daemon's file atomically (a daemon that reads it meanwhile never gets half of it), keeping the mode and
    owner the file had."""
    try:
        st = dst.stat()
        mode, owner = stat.S_IMODE(st.st_mode), (st.st_uid, st.st_gid)
    except FileNotFoundError:
        mode, owner = 0o644, None
    tmp = dst.with_name(f".{dst.name}.{os.getpid()}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode)
    with os.fdopen(fd, "w") as f:
        f.write(text)
    os.chmod(tmp, mode)
    if owner:
        try:
            os.chown(tmp, *owner)
        except PermissionError:
            pass
    os.replace(tmp, dst)


def render(host: str) -> None:
    """Write the configuration of the three daemons for this mail name, and the folders they use."""
    r = store.root()
    for d, mode in ((r, 0o755), (store.etc(), 0o755), (store.dkim_dir(), 0o750), (store.mail_dir(), 0o700),
                    (r / "certs", 0o755), (r / "www", 0o755)):
        d.mkdir(parents=True, exist_ok=True)
        os.chmod(d, mode)
    if not dry():
        shutil.chown(store.mail_dir(), "vmail", "vmail")
        shutil.chown(store.dkim_dir(), "root", "opendkim")
    (r / "www" / "index.html").write_text(f"<!doctype html><meta charset=utf-8><title>{host}</title><p>{host}</p>\n")
    for dst, name in config_files().items():
        _backup(dst)
        dst.parent.mkdir(parents=True, exist_ok=True)
        _put(dst, (CONF / name).read_text().replace("__HOST__", host).replace("__ROOT__", str(r)))
    _backup(etc() / "mailname")
    _put(etc() / "mailname", host + "\n")
    store.apply(reload=False)


def set_postfix(values: dict[str, str]) -> bool:
    """Set Postfix parameters; True when one changed."""
    if dry():
        return False
    code, cur = _sh("postconf", "-h", *values, timeout=30)
    if code == 0 and [x.strip() for x in cur.split("\n")] == list(values.values()):
        return False
    code, out = _sh("postconf", "-e", *(f"{k}={v}" for k, v in values.items()), timeout=30)
    if code != 0:
        raise MailServerError("start_failed", "Postfix's settings were not changed: " + out[-400:], 500)
    return True


# ---- certificate --------------------------------------------------------------------------------------------------

def _caddy_cert(host: str) -> tuple[Path, Path] | None:
    """The newest certificate + key Caddy holds for host (any authority)."""
    best = None
    base = Path(os.environ.get("MAXXING_CADDY_CERTS", "/var/lib/caddy/.local/share/caddy/certificates"))
    for crt in base.glob(f"*/{host}/{host}.crt") if base.is_dir() else []:
        key = crt.with_suffix(".key")
        if key.exists() and (best is None or crt.stat().st_mtime > best[0].stat().st_mtime):
            best = (crt, key)
    return best


def _linked_name(d: Path, full: Path) -> str:
    """The mail name the current certificate link was made for: Caddy's <host>/<host>.crt, or the self-signed one's
    (written next to it; its subject for one made before that). "" when unknown."""
    if not full.is_symlink():
        return ""
    target = Path(os.readlink(full))
    if target.name != "selfsigned.crt":
        return target.stem
    mark = d / "selfsigned.host"
    if mark.exists():
        return mark.read_text().strip()
    code, out = _sh("openssl", "x509", "-noout", "-subject", "-in", str(target))
    m = re.search(r"CN\s*=\s*([^,/\s]+)", out) if code == 0 else None
    return m.group(1) if m else ""


def _expiring(crt: Path) -> bool:
    """The temporary certificate ends within 10 days (it is made for 90): asked of openssl at most once an hour."""
    import time
    try:
        key = (crt.stat().st_mtime_ns, int(time.time() // 3600))
    except OSError:
        return False
    return _cached("selfsigned_expiring", key,
                   lambda: _sh("openssl", "x509", "-checkend", "864000", "-noout", "-in", str(crt))[0] == 1)


def link_cert(host: str) -> dict:
    """Point certs/fullchain.pem and privkey.pem to Caddy's certificate of the mail name (the daemons open them as
    root, and Caddy renews in place); a self-signed one until Caddy has it. {real, changed}. One at a time (the page
    asks every 30 s from each tab, the timer and the CLI too): two would race on the links and on the self-signed
    key and certificate."""
    with store.lock():
        return _link_cert(host)


def _link_cert(host: str) -> dict:
    d = store.root() / "certs"
    d.mkdir(parents=True, exist_ok=True)
    full, priv = d / "fullchain.pem", d / "privkey.pem"
    src = _caddy_cert(host)
    changed = False
    if not src:
        if full.exists() and priv.exists() and _linked_name(d, full) == host and not _expiring(d / "selfsigned.crt"):
            return {"real": False, "changed": False}
        code, out = _sh("openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "90", "-subj",
                        f"/CN={host}", "-keyout", str(d / "selfsigned.key"), "-out", str(d / "selfsigned.crt"))
        if code != 0:
            raise MailServerError("install_failed", "no temporary certificate: " + out[-200:], 500)
        (d / "selfsigned.host").write_text(host)
        src = (d / "selfsigned.crt", d / "selfsigned.key")
        changed = True                                    # a new self-signed one at the same path: read it again
    real = src[0].name != "selfsigned.crt"
    for link, target in ((full, src[0]), (priv, src[1])):
        if not (link.is_symlink() and Path(os.readlink(link)) == target):
            tmp = link.with_name(f".{link.name}.{os.getpid()}.{threading.get_ident()}.new")
            tmp.unlink(missing_ok=True)
            tmp.symlink_to(target)
            os.replace(tmp, link)
            changed = True
    return {"real": real, "changed": changed}


def signature() -> str:
    """What the configuration files were written for: the templates and the Dovecot version (2.3 and 2.4 do not read
    the same file). When it changes, they are written again."""
    import hashlib
    major, minor = dovecot_version()
    files = sorted(CONF.iterdir())

    def digest() -> str:
        h = hashlib.sha256()
        for f in files:
            h.update(f.name.encode() + f.read_bytes())
        return h.hexdigest()[:16]
    key = tuple((f.name, f.stat().st_mtime_ns, f.stat().st_size) for f in files)
    return f"{major}.{minor}-{_cached('templates', key, digest)}"


def install_timer() -> None:
    """Every day `maxxing mailserver refresh`: the certificate Caddy renewed (or got from another authority), and the
    configuration written again after an upgrade of Dovecot or of Harness."""
    if dry():
        return
    from ..crons import maxxing_bin
    unit = Path("/etc/systemd/system")
    (unit / f"{TIMER}.service").write_text(
        "[Unit]\nDescription=Harness Maxxing mail server: certificate and configuration up to date\n\n[Service]\n"
        f"Type=oneshot\nExecStart={maxxing_bin()} mailserver refresh\n")
    (unit / f"{TIMER}.timer").write_text(
        "[Unit]\nDescription=Harness Maxxing mail server: daily refresh\n\n[Timer]\nOnCalendar=daily\n"
        "RandomizedDelaySec=6h\nPersistent=true\n\n[Install]\nWantedBy=timers.target\n")
    _sh("systemctl", "daemon-reload")
    _sh("systemctl", "enable", "--now", f"{TIMER}.timer")


# ---- services ------------------------------------------------------------------------------------------------------

def start() -> None:
    """Enable and (re)start the three daemons; raise with the log's last lines when one does not come up."""
    _sh("systemctl", "enable", *SERVICES, timeout=60)
    for s in ("opendkim", "postfix", "dovecot"):          # Postfix first: it creates the folder of Dovecot's sockets
        code, out = _sh("systemctl", "restart", s, timeout=120)
        if code != 0:
            raise MailServerError("start_failed", f"{s} did not start: " + (logs(15) or out)[-600:], 500)


def reload(service: str) -> None:
    code, out = _sh("systemctl", "reload", service, timeout=60)
    if code != 0:
        raise MailServerError("start_failed", f"{service} did not read its configuration again: "
                              + (logs(15) or out)[-600:], 500)


def restart(service: str) -> None:
    code, out = _sh("systemctl", "restart", service, timeout=120)
    if code != 0:
        raise MailServerError("start_failed", f"{service} did not restart: " + (logs(15) or out)[-600:], 500)


def kick(user: str) -> None:
    """Close the IMAP sessions of a mailbox (after a new password or its removal): an app already signed in would
    else go on reading it. Errors are ignored (nobody connected, Dovecot stopped)."""
    _sh("doveadm", "kick", user, timeout=30)


def services() -> dict[str, bool]:
    if dry():
        return {s: True for s in SERVICES}
    out = _sh("systemctl", "is-active", *SERVICES, timeout=30)[1].split("\n")
    return {s: (out[i].strip() == "active" if i < len(out) else False) for i, s in enumerate(SERVICES)}


def listening() -> dict[str, bool]:
    """{"25": bool, "587": bool, "993": bool}: does a program of this machine answer on each mail port?"""
    if dry():
        return {str(p): True for p in PORTS}
    out = {}
    for p in PORTS:
        try:
            with socket.create_connection(("127.0.0.1", p), timeout=3):
                out[str(p)] = True
        except OSError:
            out[str(p)] = False
    return out


def _opened() -> Path:
    """The firewall rules this install added (uninstall removes them, and only them)."""
    return store.root() / "backup" / "ufw-opened.json"


def open_firewall() -> bool:
    """With ufw on, let the mail ports in. True when rules were added."""
    if dry() or not shutil.which("ufw", path=_path()):
        return False
    have = _sh("ufw", "status", timeout=30)[1]
    if "Status: active" not in have:
        return False
    try:
        added = set(json.loads(_opened().read_text()))
    except (OSError, ValueError):
        added = set()
    for p in PORTS:
        rule = re.search(rf"^{p}/tcp\s+ALLOW.*$", have, re.MULTILINE)
        if rule and UFW_COMMENT in rule.group(0):          # ours, from an earlier install
            added.add(p)
        elif not rule and _sh("ufw", "allow", f"{p}/tcp", "comment", UFW_COMMENT, timeout=30)[0] == 0:
            added.add(p)                                   # (a rule of the owner's is left as it is)
    _opened().parent.mkdir(parents=True, exist_ok=True)
    _opened().write_text(json.dumps(sorted(added)))
    return True


def close_firewall() -> None:
    """Remove the rules open_firewall added: once the mail server is gone, nothing should keep its ports open."""
    try:
        added = json.loads(_opened().read_text())
    except (OSError, ValueError):
        return
    for p in added:
        _sh("ufw", "delete", "allow", f"{p}/tcp", timeout=30)
    _opened().unlink(missing_ok=True)


def queue() -> list[dict]:
    """Mail waiting to leave: [{id, queue, from, arrived, size, to: [{address, reason}]}]."""
    out = []
    for line in _sh("postqueue", "-j", timeout=30)[1].splitlines():
        try:
            j = json.loads(line)
        except ValueError:
            continue
        out.append({"id": j.get("queue_id"), "queue": j.get("queue_name"), "from": j.get("sender"),
                    "arrived": j.get("arrival_time"), "size": j.get("message_size"),
                    "to": [{"address": r.get("address"), "reason": r.get("delay_reason", "")}
                           for r in j.get("recipients", [])]})
    return out


QUEUES = ("maildrop", "incoming", "active", "deferred", "hold")


def queue_count() -> int:
    """How many messages wait (what queue() lists), from the files of Postfix's queue folders: no program to run."""
    if dry():
        return 0
    spool = Path(os.environ.get("MAXXING_POSTFIX_SPOOL", "/var/spool/postfix"))
    if not spool.is_dir():
        return len(queue())
    n = 0
    for q in QUEUES:
        for _base, _dirs, files in os.walk(spool / q):
            n += len(files)
    return n


def flush() -> None:
    _sh("postqueue", "-f", timeout=30)


def logs(tail: int = 200) -> str:
    """The last lines of the mail log (Postfix, Dovecot, OpenDKIM all write to the system's mail facility)."""
    return _sh("journalctl", "--facility=mail", "-n", str(int(tail)), "--no-pager", "-o", "short-iso", timeout=30)[1]


def versions() -> dict[str, str]:
    def ask() -> dict[str, str]:
        out = {}
        for name, cmd in (("postfix", ["postconf", "-h", "mail_version"]), ("dovecot", ["dovecot", "--version"])):
            out[name] = (_sh(*cmd, timeout=30)[1].split() or [""])[0]
        return out
    return dict(_cached("versions", _bin_key("postconf", "dovecot"), ask))


# ---- removal --------------------------------------------------------------------------------------------------------

def uninstall(purge: bool = False) -> None:
    """Stop the daemons and put back the configuration files that were there before (a file we created is removed).
    The packages stay installed; the mail and the keys stay in the data folder unless purge."""
    _sh("systemctl", "disable", "--now", *SERVICES, f"{TIMER}.timer", timeout=120)
    if not dry():
        for f in (f"{TIMER}.service", f"{TIMER}.timer"):
            Path("/etc/systemd/system", f).unlink(missing_ok=True)
        _sh("systemctl", "daemon-reload")
    backup = store.root() / "backup"
    for dst in [*config_files(), etc() / "mailname"]:
        # once put back, the copy goes: a next install keeps aside what is there then (the owner's later changes)
        if (backup / dst.name).exists():
            shutil.copy2(backup / dst.name, dst)
            (backup / dst.name).unlink()
        elif (backup / (dst.name + ".absent")).exists():   # nothing was there before us
            dst.unlink(missing_ok=True)
            (backup / (dst.name + ".absent")).unlink()
    close_firewall()
    # the mail server that was there before runs again, as it was (the list stays: true again for a next install)
    enabled, active = _services_before()
    both = [x for x in enabled if x in active]
    for cmd, names in ((("enable", "--now"), both), (("enable",), [x for x in enabled if x not in both]),
                       (("start",), [x for x in active if x not in both])):
        if names:
            _sh("systemctl", *cmd, *names, timeout=120)
    if purge:
        ours = _ours().exists()
        was_on = _was_on().read_text() if _was_on().exists() else None
        shutil.rmtree(store.root(), ignore_errors=True)
        if ours:                                           # the packages stay, and stay ours for a next install
            claim()
        if was_on is not None:                             # and the mail server that was there before is known
            _was_on().parent.mkdir(parents=True, exist_ok=True)
            _was_on().write_text(was_on)
    else:
        for name in DB_FILES:                              # no database = not installed; the mail stays
            f = store.root() / name
            if f.exists():
                f.rename(f.with_name(name + ".removed"))


DB_FILES = ("email.db", "email.db-wal", "email.db-shm")


def purge_left(limit: int = 5) -> list[str]:
    """After uninstall(purge=True): what of the data folder could not be deleted (a folder on another disk, a read
    error...), at most `limit` paths. The marks a purge keeps on purpose are not counted."""
    root, kept = store.root(), {_ours(), _was_on(), _was_on().parent}
    out: list[str] = []
    for base, dirs, files in os.walk(root):
        for name in [*dirs, *files]:
            p = Path(base) / name
            if p not in kept and not (p.is_dir() and not p.is_symlink()):
                out.append(str(p))
                if len(out) >= limit:
                    return out
    return out


def restore_data() -> bool:
    """Bring back the database an uninstall put aside (the Maildirs and the DKIM keys never left)."""
    old = store.root() / "email.db.removed"
    if not old.exists() or store.installed():
        return False
    for name in DB_FILES:
        f = store.root() / (name + ".removed")
        if f.exists():
            f.rename(store.root() / name)
    return True
