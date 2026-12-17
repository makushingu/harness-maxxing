"""The mail server's data: domains, mailboxes, aliases (a SQLite file, the source of truth) and the map files
Postfix, Dovecot and OpenDKIM read, written again from it after every change.

Everything lives in one folder (`root()`, /var/lib/maxxing-mail): email.db, etc/ (maps, DKIM keys), mail/ (Maildirs),
certs/, www/. It is outside the state folder because the mail daemons, which run as their own users, read it.
"""
from __future__ import annotations

import base64
import contextlib
import fcntl
import os
import re
import secrets
import shutil
import sqlite3
import subprocess
import threading
import time
from pathlib import Path

DOMAIN_RE = re.compile(r"^(?=.{3,253}\Z)([a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}$")
LOCAL_RE = re.compile(r"^[a-z0-9](?:[a-z0-9._+-]{0,62}[a-z0-9])?$")
EMAIL_RE = re.compile(r"^[^@\s<>\"'\x00-\x1f\x7f]{1,64}@[^@\s<>\"'\x00-\x1f\x7f]{3,253}$")
RESERVED = ("postmaster", "abuse")
DEFAULT_QUOTA_MB = 10240                                  # a mailbox's limit when quota_mb is 0 (Dovecot's quota)


class MailServerError(Exception):
    def __init__(self, code: str, message: str, status: int = 400):
        super().__init__(message)
        self.code, self.message, self.status = code, message, status


def root() -> Path:
    return Path(os.environ.get("MAXXING_MAILSERVER_DIR", "/var/lib/maxxing-mail"))


def etc() -> Path:
    return root() / "etc"


def dkim_dir() -> Path:
    return etc() / "dkim"


def mail_dir() -> Path:
    return root() / "mail"


SCHEMA = """
CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS domains (name TEXT PRIMARY KEY, selector TEXT NOT NULL, created INTEGER);
CREATE TABLE IF NOT EXISTS mailboxes (address TEXT PRIMARY KEY, domain TEXT NOT NULL, name TEXT DEFAULT '',
  hash TEXT NOT NULL, quota_mb INTEGER DEFAULT 0, enabled INTEGER DEFAULT 1, created INTEGER);
CREATE TABLE IF NOT EXISTS aliases (source TEXT PRIMARY KEY, domain TEXT NOT NULL, targets TEXT NOT NULL,
  created INTEGER);
"""


def installed() -> bool:
    """The database is there (an install may still be running: see ready())."""
    return (root() / "email.db").is_file()


def ready() -> bool:
    """Installed to the end: the page and the API treat anything less as not installed."""
    return installed() and setting("ready") == "1"


def create() -> None:
    """The empty database: from here on the mail server counts as installed."""
    root().mkdir(parents=True, exist_ok=True)
    path = root() / "email.db"
    os.close(os.open(path, os.O_WRONLY | os.O_CREAT, 0o600))
    os.chmod(path, 0o600)
    _schema.clear()
    db().close()                                          # its tables, now (another process may read it first)


_schema: set = set()                                      # database files whose tables this process made sure of


def db() -> sqlite3.Connection:
    path = root() / "email.db"
    try:
        st = path.stat()
    except FileNotFoundError:
        st = None
    if st is None or not path.is_file():
        raise MailServerError("not_installed", "the mail server is not installed", 404)
    c = sqlite3.connect(path, timeout=30, isolation_level=None)
    c.row_factory = sqlite3.Row
    key = (str(path), st.st_dev, st.st_ino)
    if key not in _schema:                                # once per file and process: the page asks every 30 s
        c.execute("PRAGMA journal_mode=WAL")
        c.executescript(SCHEMA)
        _schema.add(key)
    return c


@contextlib.contextmanager
def tx():
    """A write transaction (BEGIN IMMEDIATE): what is checked in it stays true until it is written, against the page,
    the CLI and another tab. A row that exists after all is `409 exists`, never a raw database error."""
    c = db()
    try:
        c.execute("BEGIN IMMEDIATE")
        try:
            yield c
        except BaseException:
            c.execute("ROLLBACK")
            raise
        c.execute("COMMIT")
    except sqlite3.IntegrityError as e:
        raise MailServerError("exists", f"already exists ({e})", 409) from None
    finally:
        c.close()


def now() -> int:
    return int(time.time())


def setting(key: str, default: str = "") -> str:
    with db() as c:
        r = c.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
    return r["value"] if r and r["value"] is not None else default


def set_setting(key: str, value: str) -> None:
    with db() as c:
        c.execute("INSERT INTO settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                  (key, value))


def host() -> str:
    """The server's mail name (mail.example.com): MX target, certificate, what mail apps connect to."""
    return setting("host")


# ---- validation --------------------------------------------------------------------------------------------------

def clean_domain(d: str) -> str:
    d = (d or "").strip().lower().rstrip(".")
    if not DOMAIN_RE.fullmatch(d):
        raise MailServerError("invalid", f"not a domain name: {d!r}")
    return d


def clean_address(a: str) -> tuple[str, str, str]:
    a = (a or "").strip().lower()
    if "@" not in a:
        raise MailServerError("invalid", f"not an e-mail address: {a!r}")
    local, domain = a.rsplit("@", 1)
    if not LOCAL_RE.fullmatch(local):
        raise MailServerError("invalid", f"the part before @ uses a-z, 0-9, . _ + - : {a!r}")
    domain = clean_domain(domain)
    return f"{local}@{domain}", local, domain


def clean_email(a: str) -> str:
    a = (a or "").strip().rstrip(".")                     # ann@example.com. is ann@example.com (Postfix drops the dot)
    if not EMAIL_RE.fullmatch(a) or any(ch in a for ch in "\r\n,;"):
        raise MailServerError("invalid", f"not an e-mail address: {a!r}")
    return a.lower()


def hash_password(pw: str) -> str:
    """SHA512-CRYPT, the scheme Dovecot reads (openssl: the password goes through stdin, never the command line)."""
    if len(pw or "") < 10:
        raise MailServerError("invalid", "passwords have at least 10 characters")
    if "\n" in pw or "\r" in pw:
        raise MailServerError("invalid", "a password is one line")
    r = subprocess.run(["openssl", "passwd", "-6", "-stdin"], input=pw + "\n", capture_output=True, text=True,
                       timeout=30)
    out = r.stdout.strip()
    if r.returncode != 0 or not out.startswith("$6$"):
        raise MailServerError("failed", "openssl could not hash the password", 500)
    return "{SHA512-CRYPT}" + out


def new_password() -> str:
    return secrets.token_urlsafe(15)


# ---- domains -----------------------------------------------------------------------------------------------------

def _dkim_key(domain: str, selector: str) -> Path:
    return dkim_dir() / f"{domain}.{selector}.key"


_public: dict[str, tuple] = {}


def dkim_public(domain: str, selector: str) -> str:
    """The public key of a domain's DKIM key (base64 DER), kept while the key file stays the same."""
    path = _dkim_key(domain, selector)
    st = path.stat()
    key = (st.st_ino, st.st_mtime_ns, st.st_size)
    hit = _public.get(str(path))
    if hit and hit[0] == key:
        return hit[1]
    out = subprocess.run(["openssl", "rsa", "-in", str(path), "-pubout", "-outform", "DER"],
                         capture_output=True, check=True, timeout=30).stdout
    value = base64.b64encode(out).decode()
    _public[str(path)] = (key, value)
    return value


def add_domain(name: str) -> dict:
    name = clean_domain(name)
    selector = "mx" + time.strftime("%Y%m")
    with tx() as c:
        if c.execute("SELECT 1 FROM domains WHERE name=?", (name,)).fetchone():
            raise MailServerError("exists", f"{name} is already a domain of this server", 409)
        dkim_dir().mkdir(parents=True, exist_ok=True)
        subprocess.run(["openssl", "genrsa", "-out", str(_dkim_key(name, selector)), "2048"], capture_output=True,
                       check=True, timeout=60)
        c.execute("INSERT INTO domains(name,selector,created) VALUES(?,?,?)", (name, selector, now()))
    apply()
    return domain(name)


def domain(name: str) -> dict:
    with db() as c:
        r = c.execute("SELECT * FROM domains WHERE name=?", (clean_domain(name),)).fetchone()
        if not r:
            raise MailServerError("not_found", f"{name} is not a domain of this server", 404)
        boxes = c.execute("SELECT COUNT(*) FROM mailboxes WHERE domain=?", (r["name"],)).fetchone()[0]
        aliases = c.execute("SELECT COUNT(*) FROM aliases WHERE domain=?", (r["name"],)).fetchone()[0]
    return {"name": r["name"], "selector": r["selector"], "created": r["created"], "mailboxes": boxes,
            "aliases": aliases}


def list_domains() -> list[dict]:
    with db() as c:
        names = [r["name"] for r in c.execute("SELECT name FROM domains ORDER BY created, name")]
    return [domain(n) for n in names]


def remove_domain(name: str) -> None:
    with tx() as c:                                       # a mailbox added meanwhile (another tab) keeps its domain
        d = c.execute("SELECT name, selector FROM domains WHERE name=?", (clean_domain(name),)).fetchone()
        if not d:
            raise MailServerError("not_found", f"{name} is not a domain of this server", 404)
        if c.execute("SELECT COUNT(*) FROM domains").fetchone()[0] <= 1:   # checked here: two removals at once
            raise MailServerError("in_use", "the last domain of the server stays: uninstall the mail server instead", 409)
        boxes = c.execute("SELECT COUNT(*) FROM mailboxes WHERE domain=?", (d["name"],)).fetchone()[0]
        if boxes:
            raise MailServerError("in_use", f"{d['name']} still has {boxes} mailbox(es): remove them first", 409)
        gone = [r["source"] for r in c.execute("SELECT source FROM aliases WHERE domain=?", (d["name"],))]
        c.execute("DELETE FROM aliases WHERE domain=?", (d["name"],))
        c.execute("DELETE FROM domains WHERE name=?", (d["name"],))
        for src in gone:                                  # aliases of other domains that led to them go too
            _drop_dangling(c, src)
    _dkim_key(d["name"], d["selector"]).unlink(missing_ok=True)
    apply()


def dns(name: str, ip: str = "") -> list[dict]:
    """The DNS records the domain needs. ip: the server's public address (the A record of the mail host)."""
    d = domain(name)
    n, h = d["name"], host()
    spf = "v=spf1 mx" + (f" a:{h}" if not h.endswith("." + n) else "") + " ~all"
    rows = []
    if ip:
        rows.append({"type": "A", "name": h, "value": ip, "required": True})
    rows += [
        {"type": "MX", "name": n, "value": h, "priority": 10, "required": True},
        {"type": "TXT", "name": n, "value": spf, "required": True},
        {"type": "TXT", "name": f"{d['selector']}._domainkey.{n}",
         "value": f"v=DKIM1; k=rsa; p={dkim_public(n, d['selector'])}", "required": True},
        {"type": "TXT", "name": f"_dmarc.{n}", "value": f"v=DMARC1; p=none; rua=mailto:postmaster@{n}",
         "required": True},
        {"type": "SRV", "name": f"_imaps._tcp.{n}", "value": f"0 1 993 {h}", "required": False},
        {"type": "SRV", "name": f"_submission._tcp.{n}", "value": f"0 1 587 {h}", "required": False},
    ]
    return rows


# ---- mailboxes and aliases ---------------------------------------------------------------------------------------

def _need_domain(c: sqlite3.Connection, d: str) -> None:
    if not c.execute("SELECT 1 FROM domains WHERE name=?", (d,)).fetchone():
        raise MailServerError("not_found", f"{d} is not a domain of this server: add it first", 404)


SIZE_TTL_S = 60
_sizes: dict[str, tuple[float, int]] = {}


def _size(folder: Path) -> int:
    """Bytes in a mailbox's folder, read again at most every SIZE_TTL_S (a big Maildir has many files)."""
    hit = _sizes.get(str(folder))
    if hit and time.monotonic() - hit[0] < SIZE_TTL_S:
        return hit[1]
    size = 0
    for base, _dirs, files in os.walk(folder):
        for f in files:
            try:
                size += os.path.getsize(os.path.join(base, f))
            except OSError:
                pass
    _sizes[str(folder)] = (time.monotonic(), size)
    return size


def _public_box(r: sqlite3.Row) -> dict:
    local, dom = r["address"].split("@")
    size = _size(mail_dir() / dom / local)
    return {"address": r["address"], "domain": r["domain"], "name": r["name"], "quota_mb": r["quota_mb"],
            "enabled": bool(r["enabled"]), "created": r["created"], "used_mb": round(size / 1048576, 1)}


def list_mailboxes() -> list[dict]:
    with db() as c:
        return [_public_box(r) for r in c.execute("SELECT * FROM mailboxes ORDER BY address")]


def _reserved(c: sqlite3.Connection, dom: str) -> None:
    """postmaster@ and abuse@ must exist (RFC 2142): when missing, they go to the first mailbox of the domain."""
    first = c.execute("SELECT address FROM mailboxes WHERE domain=? ORDER BY created, address", (dom,)).fetchone()
    if not first:
        return
    for r in RESERVED:
        src = f"{r}@{dom}"
        if not c.execute("SELECT 1 FROM mailboxes WHERE address=? UNION SELECT 1 FROM aliases WHERE source=?",
                         (src, src)).fetchone():
            c.execute("INSERT INTO aliases(source,domain,targets,created) VALUES(?,?,?,?)",
                      (src, dom, first["address"], now()))


def add_mailbox(address: str, password: str | None = None, name: str = "") -> dict:
    """A new mailbox. The password (generated when none is given) comes back once, in `password`."""
    address, local, dom = clean_address(address)
    if "+" in local:                                      # Dovecot reads ann+news@ as ann@ (its address extension)
        raise MailServerError("invalid", f"a mailbox has no + in its name ({address}): ann+news@ already reaches ann@; "
                              "make it an alias")
    password = password or new_password()
    h = hash_password(password)
    with tx() as c:
        _need_domain(c, dom)
        if c.execute("SELECT 1 FROM mailboxes WHERE address=?", (address,)).fetchone():
            raise MailServerError("exists", f"{address} already exists", 409)
        if c.execute("SELECT 1 FROM aliases WHERE source=?", (address,)).fetchone():
            raise MailServerError("exists", f"{address} is an alias: remove the alias first", 409)
        c.execute("INSERT INTO mailboxes(address,domain,name,hash,created) VALUES(?,?,?,?,?)",
                  (address, dom, (name or "").strip()[:100], h, now()))
        _reserved(c, dom)
        row = c.execute("SELECT * FROM mailboxes WHERE address=?", (address,)).fetchone()
    apply()
    return {**_public_box(row), "password": password}


def set_password(address: str, password: str) -> dict:
    address = clean_address(address)[0]
    h = hash_password(password)
    with db() as c:
        if not c.execute("UPDATE mailboxes SET hash=? WHERE address=?", (h, address)).rowcount:
            raise MailServerError("not_found", f"{address} does not exist", 404)
        row = c.execute("SELECT * FROM mailboxes WHERE address=?", (address,)).fetchone()
    apply()
    return _public_box(row)


def remove_mailbox(address: str, purge: bool = False) -> None:
    """Remove the mailbox; its mail stays on disk unless purge."""
    address, local, dom = clean_address(address)
    with tx() as c:
        if not c.execute("DELETE FROM mailboxes WHERE address=?", (address,)).rowcount:
            raise MailServerError("not_found", f"{address} does not exist", 404)
        _drop_dangling(c, address)                        # postmaster@ / abuse@ led to it: they go to another mailbox
    if purge:
        shutil.rmtree(mail_dir() / dom / local, ignore_errors=True)
    _sizes.pop(str(mail_dir() / dom / local), None)
    apply()


def list_aliases() -> list[dict]:
    with db() as c:
        return [{"source": r["source"], "domain": r["domain"], "targets": r["targets"].split(","),
                 "created": r["created"]} for r in c.execute("SELECT * FROM aliases ORDER BY source")]


def set_alias(source: str, targets: list[str]) -> dict:
    """source: an address, or @example.com for every address of the domain that is not a mailbox."""
    source = (source or "").strip().lower()
    if source.startswith("@"):
        dom = clean_domain(source[1:])
        source = "@" + dom
    else:
        source, _l, dom = clean_address(source)
    targets = list(dict.fromkeys(clean_email(t) for t in targets if t and t.strip()))
    if not targets:
        raise MailServerError("invalid", "an alias needs at least one target address")
    if source in targets:
        raise MailServerError("invalid", f"{source} cannot forward to itself")
    with tx() as c:
        _need_domain(c, dom)
        if c.execute("SELECT 1 FROM mailboxes WHERE address=?", (source,)).fetchone():
            raise MailServerError("exists", f"{source} is a mailbox", 409)
        _check_targets(c, source, targets)
        c.execute("INSERT INTO aliases(source,domain,targets,created) VALUES(?,?,?,?) ON CONFLICT(source) DO UPDATE "
                  "SET targets=excluded.targets", (source, dom, ",".join(targets), now()))
    apply()
    return {"source": source, "domain": dom, "targets": targets}


def _base(a: str) -> str:
    """ann+news@example.com -> ann@example.com (the address extension reaches ann@)."""
    local, _, d = a.partition("@")
    return f"{local.split('+')[0]}@{d}"


def _drop_dangling(c: sqlite3.Connection, gone: str) -> None:
    """`gone` was just removed: the alias targets that only reached it go (ann+news@ too), then the aliases left with
    none, and on down the chains (b@ -> a@ -> ann@), else the server would accept mail it can only bounce. postmaster@
    and abuse@ of a domain with a mailbox come back (RFC 2142)."""
    removed = {gone}
    changed = True
    while changed:
        changed = False
        boxes = {r["address"] for r in c.execute("SELECT address FROM mailboxes")}
        aliases = {r["source"]: r["targets"].split(",") for r in c.execute("SELECT source, targets FROM aliases")}

        def dangling(t: str) -> bool:
            return (t in removed or _base(t) in removed) and not ({t, _base(t)} & (boxes | aliases.keys()))
        for src, targets in aliases.items():
            left = [t for t in targets if not dangling(t)]
            if not left:
                c.execute("DELETE FROM aliases WHERE source=?", (src,))
                if src.partition("@")[0] in RESERVED:
                    _reserved(c, src.rpartition("@")[2])  # back at once, to another mailbox: support@ -> postmaster@ stays
                if not c.execute("SELECT 1 FROM aliases WHERE source=?", (src,)).fetchone():
                    removed.add(src)
                changed = True
            elif len(left) != len(targets):
                c.execute("UPDATE aliases SET targets=? WHERE source=?", (",".join(left), src))
                changed = True
            if changed:
                break                                     # read again: what is left changed
    for dom in sorted({a.rpartition("@")[2] for a in removed}):
        _reserved(c, dom)


def _check_targets(c: sqlite3.Connection, source: str, targets: list[str]) -> None:
    """A target on a domain of this server must exist (a mailbox or an alias; ann+news@ is ann@), and no chain of
    aliases may lead back to the source: else the server would accept mail it then bounces to strangers, or loop."""
    hosted = {r["name"] for r in c.execute("SELECT name FROM domains")}
    boxes = {r["address"] for r in c.execute("SELECT address FROM mailboxes")}
    aliases = {r["source"]: r["targets"].split(",") for r in c.execute("SELECT source, targets FROM aliases")}
    aliases[source] = targets
    base = _base
    for t in targets:
        if t.rpartition("@")[2] in hosted and t not in boxes and t not in aliases and base(t) not in boxes \
                and base(t) not in aliases:
            raise MailServerError("not_found", f"{t} is neither a mailbox nor an alias of this server: create it first", 404)
    seen, todo = set(), list(targets)
    while todo:
        t = todo.pop()
        if source in (t, base(t)):                        # a+x@ reaches a@ too
            raise MailServerError("invalid", f"{source} would forward to itself through other aliases (a loop)")
        if t not in seen:
            seen.add(t)
            todo += aliases.get(t, []) + aliases.get(base(t), [])


def remove_alias(source: str) -> None:
    """Remove an alias. postmaster@ and abuse@ of a domain with a mailbox stay (RFC 2142): they can be pointed
    elsewhere (set_alias), not removed."""
    source = (source or "").strip().lower()
    local, _, dom = source.rpartition("@")
    with tx() as c:
        if local in RESERVED and c.execute("SELECT 1 FROM mailboxes WHERE domain=?", (dom,)).fetchone() \
                and c.execute("SELECT 1 FROM aliases WHERE source=?", (source,)).fetchone():
            raise MailServerError("in_use", f"{source} must exist (mail servers write to it about problems): change "
                                  "where it goes instead of removing it", 409)
        if not c.execute("DELETE FROM aliases WHERE source=?", (source,)).rowcount:
            raise MailServerError("not_found", f"no alias {source}", 404)
        _drop_dangling(c, source)
    apply()


# ---- the files Postfix, Dovecot and OpenDKIM read ----------------------------------------------------------------

def _write(path: Path, text: str, mode: int = 0o644, group: str | None = None) -> bool:
    """Write atomically; True when the content changed."""
    try:
        if path.read_text() == text:
            return False
    except FileNotFoundError:
        pass
    tmp = path.with_name(f"{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode)
    with os.fdopen(fd, "w") as f:
        f.write(text)
    os.chmod(tmp, mode)
    if group:
        try:
            shutil.chown(tmp, "root", group)
        except (LookupError, PermissionError):
            pass
    os.replace(tmp, path)
    return True


def _drop_relay() -> dict[str, str]:
    """Relays are gone (mail leaves directly, port 25): an install that had one set goes back to direct delivery.
    The Postfix parameters to reset, {} when there is nothing to undo."""
    f = etc() / "relay_password"
    if not f.exists() and not setting("relay_host"):
        return {}
    f.unlink(missing_ok=True)
    with db() as c:
        c.execute("DELETE FROM settings WHERE key LIKE 'relay_%'")
    return {"relayhost": "", "smtp_sasl_auth_enable": "no", "smtp_tls_wrappermode": "no",
            "smtp_tls_security_level": "may"}


_held = threading.local()


@contextlib.contextmanager
def lock():
    """One change of the files at a time, across threads and processes (the page, the CLI, the daily timer).
    Re-entrant within a thread (refresh() writes the maps under it)."""
    if getattr(_held, "n", 0):
        _held.n += 1
        try:
            yield
        finally:
            _held.n -= 1
        return
    etc().mkdir(parents=True, exist_ok=True)
    with open(etc() / ".apply.lock", "a") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        _held.n = 1
        try:
            yield
        finally:
            _held.n = 0


def apply(reload: bool = True) -> dict:
    """Write the maps from the database and tell the daemons that read them. {postfix, dkim}: what changed.
    One at a time, across processes too (the page and the CLI): else the older maps could be written last."""
    with lock():
        return _apply(reload)


def _apply(reload: bool) -> dict:
    dkim_dir().mkdir(parents=True, exist_ok=True)
    with db() as c:
        domains = c.execute("SELECT * FROM domains ORDER BY name").fetchall()
        boxes = [b for b in c.execute("SELECT * FROM mailboxes ORDER BY address").fetchall() if b["enabled"]]
        aliases = c.execute("SELECT * FROM aliases ORDER BY source").fetchall()
    live = {b["address"] for b in boxes}
    # who may send as which address: a mailbox as itself, and as the aliases that lead to it
    senders: dict[str, list[str]] = {a: [a] for a in live}
    for a in aliases:
        owners = [t for t in a["targets"].split(",") if t in live]
        if owners and not a["source"].startswith("@"):
            senders[a["source"]] = owners
    from . import system
    # the limit of each mailbox, in the field its Dovecot version reads (2.3 quota_rule, 2.4 quota_storage_size)
    field = "quota_storage_size=" if system.dovecot_version() >= (2, 4) else "quota_rule=*:storage="
    passwd = []
    for b in boxes:
        local, dom = b["address"].split("@")
        passwd.append(f"{b['address']}:{b['hash']}::::{mail_dir()}/{dom}/{local}::"
                      f"userdb_{field}{int(b['quota_mb'] or 0) or DEFAULT_QUOTA_MB}M")
    e = etc()
    changed = False
    changed |= _write(e / "domains", "".join(f"{d['name']} OK\n" for d in domains))
    changed |= _write(e / "mailboxes", "".join(f"{b['address']} {b['domain']}/{b['address'].split('@')[0]}/\n"
                                               for b in boxes))
    # a catch-all (@example.com) is looked up before the mailboxes: without a line of its own, each mailbox of that
    # domain would get nothing and the catch-all everything
    catch = {a["source"][1:] for a in aliases if a["source"].startswith("@")}
    own = [f"{b['address']} {b['address']}\n" for b in boxes if b["domain"] in catch]
    # the server's own notices (bounces it could not deliver, mail to root) go to postmaster@<mail name>: without
    # these lines they would loop back to this server and be lost. They reach the postmaster@ of the oldest domain
    # with a mailbox (only those have one, RFC 2142), else of the oldest domain
    h, names = setting("host"), [d["name"] for d in sorted(domains, key=lambda d: (d["created"] or 0, d["name"]))]
    if h and names and h not in names:
        with_box = {b["domain"] for b in boxes}
        to = next((n for n in names if n in with_box), names[0])
        own += [f"{u}@{h} postmaster@{to}\n" for u in ("postmaster", "root", "abuse")]
    changed |= _write(e / "aliases", "".join(own) + "".join(f"{a['source']} {a['targets']}\n" for a in aliases))
    changed |= _write(e / "senders", "".join(f"{k} {','.join(v)}\n" for k, v in sorted(senders.items())))
    _write(e / "passwd", "".join(x + "\n" for x in passwd), 0o640, "dovecot")
    undo = _drop_relay()
    dk = _write(dkim_dir() / "key.table",
                "".join(f"{d['selector']}._domainkey.{d['name']} {d['name']}:{d['selector']}:"
                        f"{_dkim_key(d['name'], d['selector'])}\n" for d in domains), 0o640, "opendkim")
    dk |= _write(dkim_dir() / "signing.table",
                 "".join(f"*@{d['name']} {d['selector']}._domainkey.{d['name']}\n" for d in domains), 0o640, "opendkim")
    for d in domains:
        k = _dkim_key(d["name"], d["selector"])
        if k.exists():
            os.chmod(k, 0o640)
            try:
                shutil.chown(k, "root", "opendkim")
            except (LookupError, PermissionError):
                pass
    if reload:
        if undo:
            changed |= system.set_postfix(undo)
        if changed:
            system.reload("postfix")
        if dk:
            system.restart("opendkim")
    return {"postfix": changed, "dkim": dk}
