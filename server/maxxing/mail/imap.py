"""IMAP client of the E-mail page (stdlib imaplib): folders, message lists, one message, flags, moves, folders.

One pooled connection per account (`session()`): a page view runs 2-3 requests and an IMAP login costs a TLS
handshake + LOGIN, so the connection is kept for IDLE_S seconds and checked with NOOP before reuse. Every call
holds the account lock for its whole duration (imaplib is not thread safe). A slow or silent server must never hold
the caller for long: connections time out (CONNECT_S, TIMEOUT_S per operation), the lock is waited for LOCK_WAIT_S at
most (then `mail_busy`), at most MAX_WAITING callers wait on one account, and a server that just timed out is not
tried again for DOWN_S (the check of the mailboxes would otherwise wait CONNECT_S for each folder in turn).
"""
from __future__ import annotations

import base64
import codecs
import contextlib
import datetime
import email
import email.header
import email.parser
import email.policy
import email.utils
import imaplib
import json
import re
import socket
import ssl
import threading
import time
from email.message import EmailMessage
from typing import Any, Iterator

from . import access

CONNECT_S = 15         # TCP + TLS + greeting
TIMEOUT_S = 25          # each read or write on an open connection
LOCK_WAIT_S = 30        # another call on the same account: longer than this -> mail_busy
MAX_WAITING = 2         # callers waiting on one account's lock (more -> mail_busy at once)
DOWN_S = 60             # a server that timed out is not tried again before this
AUTH_BACKOFF_S = 1800   # a refused sign-in: the checks leave the account alone this long (doubled on each new refusal)
AUTH_BACKOFF_MAX_S = 6 * 3600
IDLE_S = 240            # a pooled connection older than this is closed instead of reused
CHECK_S = 20            # NOOP before reusing a connection idle for longer than this
QUICK_S = 5             # that NOOP, and the LOGOUT of a connection dropped: a healthy server answers at once
MAX_FETCH = 50 * 1024 * 1024
MAX_INLINE = 3 * 1024 * 1024
PAGE = 50

imaplib._MAXLINE = 10_000_000   # long LIST/SEARCH lines on big mailboxes


class MailError(Exception):
    timed_out = False       # the server did not answer in time (session() then fails fast for DOWN_S)

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


def tls_error(host: str, port: int, tls: str, e: ssl.SSLError) -> MailError:
    """An SSL error, said plainly when the cause is known: SSL/TLS on a port that answers in clear text (587, 25,
    143) fails with WRONG_VERSION_NUMBER, and the fix is STARTTLS."""
    reason = str(e.reason or e)
    if tls == "ssl" and "WRONG_VERSION_NUMBER" in reason:
        return MailError("tls", f"{host}:{port}: this port expects STARTTLS, not SSL/TLS: set Security to STARTTLS ({reason})")
    return MailError("tls", f"{host}:{port}: TLS error ({reason})")


# ---------------------------------------------------------------- modified UTF-7 (RFC 3501 folder names)

def mutf7_decode(s: str) -> str:
    out, i = [], 0
    while i < len(s):
        c = s[i]
        if c != "&":
            out.append(c)
            i += 1
            continue
        j = s.find("-", i)
        if j < 0:
            out.append(s[i:])
            break
        chunk = s[i + 1:j]
        if not chunk:
            out.append("&")
        else:
            b = chunk.replace(",", "/")
            b += "=" * (-len(b) % 4)
            try:
                out.append(base64.b64decode(b).decode("utf-16-be"))
            except Exception:  # noqa: BLE001 - keep the raw name rather than fail
                out.append(s[i:j + 1])
        i = j + 1
    return "".join(out)


def mutf7_encode(s: str) -> str:
    out, buf = [], []

    def flush():
        if buf:
            b = base64.b64encode("".join(buf).encode("utf-16-be")).decode().rstrip("=").replace("/", ",")
            out.append("&" + b + "-")
            buf.clear()

    for c in s:
        if 0x20 <= ord(c) <= 0x7E:
            flush()
            out.append("&-" if c == "&" else c)
        else:
            buf.append(c)
    flush()
    return "".join(out)


def _q(name: str) -> str:
    """A folder name as an IMAP quoted string (modified UTF-7)."""
    # NUL, CR/LF...: no folder has them; a lone surrogate cannot be encoded
    if any(ord(c) < 0x20 or ord(c) == 0x7F or 0xD800 <= ord(c) <= 0xDFFF for c in name):
        raise MailError("bad_folder", "invalid folder name")
    return '"' + mutf7_encode(name).replace("\\", "\\\\").replace('"', '\\"') + '"'


# ---------------------------------------------------------------- connections

def _password(acc: dict) -> str:
    from .. import vault
    pw = vault.get(acc.get("password_key") or "")
    if not pw:
        raise MailError("no_password", f"the password of {acc.get('address')} is missing (Settings -> Keys: {acc.get('password_key')})")
    return pw


def open_imap(host: str, port: int, tls: str, username: str, password: str) -> imaplib.IMAP4:
    ctx = ssl.create_default_context()
    try:
        if tls == "ssl":
            m = imaplib.IMAP4_SSL(host, port, ssl_context=ctx, timeout=CONNECT_S)
        else:
            m = imaplib.IMAP4(host, port, timeout=CONNECT_S)
            if tls == "starttls":
                m.starttls(ssl_context=ctx)
        m.sock.settimeout(TIMEOUT_S)
    except (socket.timeout, TimeoutError):
        e = MailError("unreachable", f"{host}:{port} does not answer (blocked port or wrong server)")
        e.timed_out = True
        raise e from None
    except ssl.SSLError as e:
        raise tls_error(host, port, tls, e) from None
    except (OSError, imaplib.IMAP4.error) as e:
        raise MailError("unreachable", f"{host}:{port}: {e}") from None
    try:
        if username.isascii() and password.isascii():
            m.login(username, password)
        elif "AUTH=PLAIN" in m.capabilities:          # LOGIN only takes ASCII: AUTHENTICATE PLAIN carries UTF-8
            m.authenticate("PLAIN", lambda _: f"\0{username}\0{password}".encode())
        else:
            raise MailError("auth", f"{host} only accepts user names and passwords in plain ASCII (no accents)")
    except (imaplib.IMAP4.error, UnicodeError, OSError) as e:
        with contextlib.suppress(Exception):
            m.shutdown()
        if isinstance(e, OSError):
            raise MailError("connection", f"connection to {host} lost during sign-in: {e}") from None
        raise MailError("auth", f"sign-in refused by {host}: {_text(e)}") from None
    except MailError:
        with contextlib.suppress(Exception):
            m.shutdown()
        raise
    return m


class _Slot:
    def __init__(self):
        self.lock = threading.Lock()
        self.conn: imaplib.IMAP4 | None = None
        self.used = 0.0
        self.key: tuple = ()
        self.waiting = 0
        self.stale = False                      # forget() could not get the lock: close before the next use
        self.down: tuple[float, str] | None = None   # (until, message): the server timed out a moment ago
        self.auth: tuple[float, str, float] | None = None   # (until, message, delay): the sign-in was refused


_slots: dict[str, _Slot] = {}
_slots_lock = threading.Lock()


def _slot(acc_id: str) -> _Slot:
    with _slots_lock:
        return _slots.setdefault(acc_id, _Slot())


def _shut(conn: imaplib.IMAP4) -> None:
    """Close the socket, never an error (already closed by a LOGOUT that went through: nothing to do)."""
    with contextlib.suppress(Exception):
        conn.shutdown()


def _close(slot: _Slot) -> None:
    if slot.conn is not None:
        try:
            slot.conn.sock.settimeout(QUICK_S)
            slot.conn.logout()
        except Exception:  # noqa: BLE001 - imaplib's logout() leaves the socket open when LOGOUT fails
            pass
        finally:
            _shut(slot.conn)
    slot.conn = None


def forget(acc_id: str) -> None:
    """Drop the pooled connection (account changed or deleted)."""
    s = _slot(acc_id)
    s.down = s.auth = None
    if s.lock.acquire(timeout=LOCK_WAIT_S):
        try:
            _close(s)
            s.stale = False
        finally:
            s.lock.release()
    else:                                       # a call is stuck on it: the next one starts afresh
        s.stale = True


def auth_failed(acc_id: str) -> str | None:
    """The message of a sign-in refused a moment ago (the checks of the mailboxes do not try again before its
    backoff is over, so a wrong password is not sent every few minutes); None otherwise. A sign-in that works, or
    forget() (the account changed), clears it."""
    with _slots_lock:
        s = _slots.get(acc_id)
    a = s.auth if s else None
    return a[1] if a and a[0] > time.time() else None


def _busy(acc: dict) -> MailError:
    return MailError("mail_busy", f"{acc.get('address') or acc['id']} is busy with another request (its mail server is "
                                  "slow): try again in a moment")


def _acquire(s: _Slot, acc: dict) -> None:
    with _slots_lock:
        if s.waiting >= MAX_WAITING and s.lock.locked():
            raise _busy(acc)
        s.waiting += 1
    try:
        got = s.lock.acquire(timeout=LOCK_WAIT_S)
    finally:
        with _slots_lock:
            s.waiting -= 1
    if not got:
        raise _busy(acc)


@contextlib.contextmanager
def session(acc: dict) -> Iterator[imaplib.IMAP4]:
    s = _slot(acc["id"])
    _acquire(s, acc)
    try:
        key = (acc["imap_host"], acc["imap_port"], acc["imap_tls"], acc["username"], acc.get("password_key"))
        now = time.time()
        if s.down and s.down[0] > now and s.conn is None:
            raise MailError("unreachable", s.down[1])
        if s.conn is not None and (s.stale or s.key != key or now - s.used > IDLE_S):
            _shut(s.conn)                       # no LOGOUT round trip under the lock (an old one is often dead)
            s.conn = None
        s.stale = False
        if s.conn is not None and now - s.used > CHECK_S:
            try:
                s.conn.sock.settimeout(QUICK_S)  # a dead connection must not hold the account TIMEOUT_S
                s.conn.noop()
                s.conn.sock.settimeout(TIMEOUT_S)
            except Exception:  # noqa: BLE001 - dead connection: open a new one
                _shut(s.conn)
                s.conn = None
        if s.conn is None:
            try:
                s.conn = open_imap(acc["imap_host"], int(acc["imap_port"]), acc["imap_tls"], acc["username"], _password(acc))
            except MailError as e:
                if e.timed_out:
                    s.down = (time.time() + DOWN_S, e.message)
                if e.code == "auth":            # a wrong or expired password: the checks back off (auth_failed)
                    delay = min(AUTH_BACKOFF_MAX_S, s.auth[2] * 2) if s.auth else AUTH_BACKOFF_S
                    s.auth = (time.time() + delay, e.message, delay)
                raise
            s.key = key
            s.down = s.auth = None
        try:
            yield s.conn
        except (imaplib.IMAP4.abort, OSError) as e:
            _shut(s.conn)
            s.conn = None
            if isinstance(e, TimeoutError):
                s.down = (time.time() + DOWN_S, f"{acc['imap_host']} stopped answering (more than {TIMEOUT_S} s)")
                err = MailError("unreachable", s.down[1])
                err.timed_out = True
                raise err from None
            raise MailError("connection", f"connection to {acc['imap_host']} lost: {e}") from None
        except imaplib.IMAP4.error as e:        # a tagged BAD (a command the server refused): the connection is fine
            raise MailError("imap", f"{acc['imap_host']} refused a command: {_text(e)}") from None
        finally:
            s.used = time.time()
    finally:
        s.lock.release()


def _text(x: Any) -> str:
    if isinstance(x, BaseException):
        x = x.args[0] if x.args else str(x)
    if isinstance(x, str) and x.startswith(("b'", 'b"')):
        x = x[2:-1]
    if isinstance(x, (list, tuple)):
        x = x[0] if x else b""
    if isinstance(x, bytes):
        return x.decode("utf-8", "replace")
    return str(x)


def _ok(typ: str, data: Any, what: str) -> Any:
    if typ != "OK":
        raise MailError("imap", f"{what}: {_text(data)}")
    return data


# ---------------------------------------------------------------- folders

_LIST = re.compile(rb'^\((?P<flags>[^)]*)\) (?P<delim>"(?:[^"\\]|\\.)*"|NIL) (?P<name>.+)$')
ROLE_FLAGS = {"\\sent": "sent", "\\drafts": "drafts", "\\trash": "trash", "\\junk": "junk", "\\archive": "archive",
              "\\all": "all", "\\flagged": "flagged"}
ROLE_NAMES = {
    "sent": {"sent", "sent items", "sent messages", "sent mail", "envoyés", "envoyes", "éléments envoyés", "messages envoyés"},
    "drafts": {"drafts", "draft", "brouillons", "brouillon"},
    "trash": {"trash", "deleted", "deleted items", "deleted messages", "bin", "corbeille", "éléments supprimés"},
    "junk": {"junk", "spam", "junk e-mail", "junk email", "bulk mail", "courrier indésirable", "indésirables", "pourriel"},
    "archive": {"archive", "archives"},
}
ROLE_ORDER = ["inbox", "drafts", "sent", "archive", "junk", "trash"]


def _unquote(b: bytes) -> str:
    s = b.decode("utf-8", "replace")
    if s.startswith('"') and s.endswith('"'):
        s = s[1:-1].replace('\\"', '"').replace("\\\\", "\\")
    return s


LIST_TTL_S = 60         # the folder list of a connection is asked again after this (or when we change a folder)


def _list_raw(m: imaplib.IMAP4, fresh: bool = False) -> list[dict]:
    """The folders of the account: LIST once per LIST_TTL_S on a connection (role lookups, moves, appends ask for
    it on every call); fresh=True asks the server (the folder list of the page)."""
    got = getattr(m, "_mx_folders", None)
    if not fresh and got and time.time() - got[0] < LIST_TTL_S:
        return [dict(f) for f in got[1]]
    folders = _list_server(m)
    m._mx_folders = (time.time(), [dict(f) for f in folders])
    return folders


def _folders_changed(m: imaplib.IMAP4) -> None:
    m._mx_folders = None


def _list_server(m: imaplib.IMAP4) -> list[dict]:
    out = []
    for item in _ok(*m.list(), "LIST"):
        if isinstance(item, tuple):                  # name sent as a literal
            mm = _LIST.match(item[0].rstrip())
            if mm:
                out.append((mm.group("flags"), mm.group("delim"), item[1]))
        elif item:
            mm = _LIST.match(item)
            if mm:
                out.append((mm.group("flags"), mm.group("delim"), mm.group("name")))
    folders = []
    for flags, delim, name in out:
        raw = _unquote(name)
        fl = [f.lower() for f in flags.decode().split()]
        if "\\noselect" in fl or "\\nonexistent" in fl:
            continue
        d = None if delim == b"NIL" else _unquote(delim)
        folders.append({"raw": raw, "name": mutf7_decode(raw), "delim": d, "flags": fl})
    return folders


def _role(f: dict) -> str | None:
    if f["raw"].upper() == "INBOX":
        return "inbox"
    r = next((ROLE_FLAGS[fl] for fl in f["flags"] if fl in ROLE_FLAGS), None)
    if r:
        return r
    leaf = (f["name"].split(f["delim"])[-1] if f["delim"] else f["name"]).strip().lower()
    return next((role for role, names in ROLE_NAMES.items() if leaf in names), None)


def _roles(fs: list[dict]) -> dict[str, dict]:
    """role -> its folder: the folder the server flags (special-use \\Sent, \\Drafts...) wins over one only named
    like it (a "Sent" label listed before Gmail's "[Gmail]/Sent Mail"); then the first of each role."""
    out: dict[str, dict] = {}
    for f in fs:
        if f["raw"].upper() == "INBOX":
            out.setdefault("inbox", f)
            continue
        r = next((ROLE_FLAGS[fl] for fl in f["flags"] if fl in ROLE_FLAGS), None)
        if r:
            out.setdefault(r, f)
    taken = {id(f) for f in out.values()}
    for f in fs:
        r = _role(f)
        if r and r not in out and id(f) not in taken:
            out[r] = f
            taken.add(id(f))
    return out


def folders(acc: dict, counts: bool = True) -> list[dict]:
    with session(acc) as m:
        fs = _list_raw(m, fresh=True)
        by = {id(f): r for r, f in _roles(fs).items()}
        for f in fs:
            f["role"] = by.get(id(f))
            f["unread"] = f["total"] = None
            if counts:
                typ, data = m.status(_q(f["name"]), "(MESSAGES UNSEEN)")
                if typ == "OK" and data and data[0]:
                    st = _text(data[0])
                    mt, mu = re.search(r"MESSAGES (\d+)", st), re.search(r"UNSEEN (\d+)", st)
                    f["total"] = int(mt.group(1)) if mt else None
                    f["unread"] = int(mu.group(1)) if mu else None
    fs.sort(key=lambda f: (ROLE_ORDER.index(f["role"]) if f["role"] in ROLE_ORDER else len(ROLE_ORDER), f["name"].lower()))
    return [{"name": f["name"], "role": f["role"], "delim": f["delim"], "unread": f["unread"], "total": f["total"]} for f in fs]


def _folder_of_role(m: imaplib.IMAP4, role: str) -> str | None:
    f = _roles(_list_raw(m)).get(role)
    return f["name"] if f else None


def _prefix(m: imaplib.IMAP4, fs: list[dict] | None = None) -> tuple[str, str]:
    """(personal namespace prefix, delimiter): where new folders go ("INBOX." on servers that keep every folder
    under INBOX). `fs`: the folders when the caller listed them already."""
    fs = _list_raw(m) if fs is None else fs
    delim = next((f["delim"] for f in fs if f["delim"]), "/")
    if "NAMESPACE" in m.capabilities:
        typ, data = m.namespace()
        if typ == "OK" and data:
            mm = re.match(r'^\(\("([^"]*)" (?:"((?:[^"\\]|\\.)*)"|NIL)', _text(data))
            if mm:
                return mm.group(1), (mm.group(2) or delim).replace("\\\\", "\\")
    others = [f["name"] for f in fs if f["name"].upper() != "INBOX"]
    if others and all(n.upper().startswith("INBOX" + delim) for n in others):
        return "INBOX" + delim, delim
    return "", delim


def _resolve(m: imaplib.IMAP4, name: str) -> str:
    """A folder named the way a person says it ("Invoices") -> its name on the server ("INBOX.Invoices" on servers
    that keep every folder under INBOX). Unknown names are returned as they are."""
    fs = _list_raw(m)
    names = [f["name"] for f in fs]
    if name in names:
        return name
    prefix, _ = _prefix(m, fs)
    if prefix and prefix + name in names:
        return prefix + name
    low = [n for n in names if n.lower() == name.lower() or n.lower() == (prefix + name).lower()]
    return low[0] if len(low) == 1 else name


def create_folder(acc: dict, name: str, parent: str | None = None) -> str:
    name = name.strip()
    if not name or len(name) > 200 or any(c in name for c in "\r\n\0*%"):
        raise MailError("invalid", "invalid folder name")
    with session(acc) as m:
        prefix, delim = _prefix(m)
        full = (parent + delim + name) if parent else (prefix + name if not name.startswith(prefix) else name)
        _folders_changed(m)
        _ok(*m.create(_q(full)), f"create {full}")
        m.subscribe(_q(full))
    return full


def delete_folder(acc: dict, name: str) -> None:
    if name.upper() == "INBOX":
        raise MailError("invalid", "INBOX cannot be deleted")
    with session(acc) as m:
        _folders_changed(m)
        _ok(*m.delete(_q(name)), f"delete {name}")


def rename_folder(acc: dict, name: str, new: str) -> str:
    if name.upper() == "INBOX":
        raise MailError("invalid", "INBOX cannot be renamed")
    new = new.strip()
    if not new or any(c in new for c in "\r\n\0*%"):
        raise MailError("invalid", "invalid folder name")
    with session(acc) as m:
        _, delim = _prefix(m)
        parent = name.rsplit(delim, 1)[0] + delim if delim and delim in name else ""
        full = new if (parent and new.startswith(parent)) else parent + new
        _folders_changed(m)
        _ok(*m.rename(_q(name), _q(full)), f"rename {name}")
    return full


# ---------------------------------------------------------------- messages

HEADERS = "FROM TO CC SUBJECT DATE MESSAGE-ID CONTENT-TYPE AUTHENTICATION-RESULTS AUTO-SUBMITTED PRECEDENCE"
_UID = re.compile(rb"UID (\d+)")
_FLAGS = re.compile(rb"FLAGS \(([^)]*)\)")
_SIZE = re.compile(rb"RFC822\.SIZE (\d+)")
_IDATE = re.compile(rb'INTERNALDATE "([^"]+)"')


def _select(m: imaplib.IMAP4, folder: str, readonly: bool) -> int:
    try:
        typ, data = m.select(_q(folder), readonly=readonly)
    except imaplib.IMAP4.readonly:      # a subclass of abort: caught here, so the healthy connection is kept
        raise MailError("invalid", f"folder {folder} is read-only") from None
    if typ != "OK":
        raise MailError("no_folder", f"folder {folder}: {_text(data)}")
    try:
        return int(_text(data))
    except ValueError:
        return 0


_CONTROL = re.compile(r"[\x00-\x1f\x7f\u0080-\u009f\u2028\u2029]")
# bidi marks, embeddings, overrides and isolates: "PayPal \u202e...", "facture\u202efdp.exe" would show a reversed name
_BIDI = re.compile(r"[\u061c\u200e\u200f\u202a-\u202e\u2066-\u2069]")


def _line(s: Any) -> str:
    """A header value on one line: `=?utf-8?q?hi=0AFrom:_x?=` decodes to two lines that would read like Harness's own
    (the text of an agent's turn, `maxxing mail read`). Raw 8-bit bytes (`From: \u00c9lodie <...>`, read as lone
    surrogates by the parser) are decoded as UTF-8, and the bidi controls are taken out."""
    if not s:
        return ""
    s = str(s)
    if any("\ud800" <= c <= "\udfff" for c in s):
        with contextlib.suppress(UnicodeError):
            s = s.encode("utf-8", "surrogateescape").decode("utf-8", "replace")
        s = s.encode("utf-8", "replace").decode("utf-8")          # any other lone surrogate
    return _CONTROL.sub(" ", _BIDI.sub("", s))


HDR_CAP = 16 * 1024          # characters of one header field parsed (the stdlib parser is quadratic: a 1 MB Subject took 11 s)
ADDR_CAP = 4 * 1024          # an address list (about a hundred recipients) is cut at the last comma under this: the
                             # address parser is quadratic (64 KB of commas took 18 s, on every list of the folder)
ADDR_MORE = 200              # addresses kept in all from a list past ADDR_CAP (the rest is scanned without the parser)
_ADDR_SPEC = re.compile(r"[^\s<>,;:\"()\[\]@]{1,64}@[A-Za-z0-9.-]{1,253}")
# whitespace between two encoded-words is not part of the text (RFC 2047 6.2): "=?utf-8?b?..Dupo?= =?utf-8?b?bnQ=?="
# is "Dupont"; the stdlib joins them with a space in display names (Subject is right)
_EW = r"=\?[^?\s]+\?[bBqQ]\?[^?\s]*\?="
_EW_GAP = re.compile(rf"({_EW})\s+(?={_EW})")


def _raw(msg: Any, name: str) -> str | None:
    """The first `name` header as it came, never parsed (a value the parser rejects, `To: a@[`, raises on `msg[name]`
    and on `get_all` alike); None when there is none."""
    name = name.lower()
    try:
        for k, v in msg.raw_items():
            if k.lower() == name:
                return v if isinstance(v, str) else str(v)
    except Exception:  # noqa: BLE001
        pass
    return None


def _decoded(raw: str) -> str:
    """The encoded-words of a raw value decoded without the header parser (the fallback of a header it rejects)."""
    with contextlib.suppress(Exception):
        return str(email.header.make_header(email.header.decode_header(raw)))
    return raw


def _parsed(msg: Any, name: str, raw: str) -> Any:
    policy = getattr(msg, "policy", None) or email.policy.default
    if not hasattr(policy, "header_factory"):   # compat32 message: a parser of the default policy
        policy = email.policy.default
    return policy.header_fetch_parse(name, raw)


def _hdr(msg: Any, name: str, parse: bool = True) -> str:
    """One header on one line, never an error: the first HDR_CAP characters parsed, and when the parser rejects it,
    the raw value with its encoded-words decoded. parse=False: the raw value unfolded (References: message ids
    only, a long thread's must neither be parsed nor cut)."""
    raw = _raw(msg, name)
    if raw is None:
        return ""
    if not parse:
        return _line(" ".join(raw.split()))
    raw = raw[:HDR_CAP]
    try:
        return _line(str(_parsed(msg, name, raw)))
    except Exception:  # noqa: BLE001 - a header the parser cannot read
        return _line(" ".join(_decoded(raw).split()))


def _addrs(msg: Any, name: str) -> list[dict]:
    """The addresses of a From / To / Cc / Reply-To header, never an error: a list the parser rejects comes back as
    one entry holding the raw text."""
    raw = _raw(msg, name)
    if raw is None or not raw.strip():
        return []
    rest = ""
    if len(raw) > ADDR_CAP:
        head = raw[:ADDR_CAP]
        if "," not in head:                     # one address longer than the cap: its text, never a half address
            return [{"name": _line(" ".join(_decoded(head).split())), "email": ""}]
        raw, rest = head.rsplit(",", 1)[0], raw[len(head.rsplit(",", 1)[0]):]
    try:
        v = _parsed(msg, name, _EW_GAP.sub(r"\1", raw))
        out = [{"name": _line(a.display_name or ""), "email": _line(a.addr_spec or "")} for a in v.addresses]
    except Exception:  # noqa: BLE001 - malformed header
        s = " ".join(_decoded(raw).split())
        out = [{"name": "", "email": _line(s)}] if s else []
    # past the cap: the addresses of the rest found without the parser (linear), so none is hidden (a Reply-To)
    seen = {a["email"].lower() for a in out}
    for e in _ADDR_SPEC.findall(rest[:HDR_CAP]):
        if e.lower() not in seen and len(out) < ADDR_MORE:
            seen.add(e.lower())
            out.append({"name": "", "email": _line(e)})
    return out


def _idate(internal: bytes | None) -> float | None:
    with contextlib.suppress(Exception):
        t = imaplib.Internaldate2tuple(b'INTERNALDATE "' + internal + b'"') if internal else None
        if t:
            return time.mktime(t)
    return None


def _date(msg: Any, internal: bytes | None) -> float | None:
    try:
        d = email.utils.parsedate_to_datetime(_hdr(msg, "date"))
        if d is not None:
            # "-0000" (and a Date with no zone) parses naive: it means UTC (RFC 5322 3.3), not the server's zone
            return (d if d.tzinfo else d.replace(tzinfo=datetime.timezone.utc)).timestamp()
    except Exception:  # noqa: BLE001
        pass
    return _idate(internal)


def _flags(raw: bytes | None) -> list[str]:
    return [f.lower() for f in (raw or b"").decode().split()]


_BULK = {"bulk", "junk", "list", "auto_reply"}


def _automatic(msg: Any) -> bool:
    """Sent by a program, not a person (RFC 3834): an out-of-office, a bounce, a newsletter, another agent. An
    agent's turn never starts for it: two robots answering each other would never stop."""
    a = _hdr(msg, "auto-submitted").split(";", 1)[0].strip().lower()
    return bool(a and a != "no") or _hdr(msg, "precedence").strip().lower() in _BULK


_NO_FILES = ("multipart/alternative", "multipart/related")    # texts, and the images shown inside an HTML text


def _has_files(ctype: str) -> bool:
    """Whether a message holds files, from its top Content-Type only (the list never downloads the body):
    multipart/mixed, a lone file (application/pdf, image/png), a signed / encrypted / report message; not a text,
    nor text + HTML, nor an HTML text with its images."""
    t = ctype.split(";", 1)[0].strip().lower()
    return bool(t) and not t.startswith("text/") and t not in _NO_FILES


def _fetch_summaries(m: imaplib.IMAP4, uids: list[int]) -> list[dict]:
    if not uids:
        return []
    typ, data = m.uid("FETCH", ",".join(map(str, uids)), f"(UID FLAGS INTERNALDATE RFC822.SIZE BODY.PEEK[HEADER.FIELDS ({HEADERS})])")
    _ok(typ, data, "FETCH")
    parser = email.parser.BytesHeaderParser(policy=email.policy.default)
    rows: dict[int, dict] = {}
    for i, item in enumerate(data):
        if not isinstance(item, tuple):
            continue
        meta = item[0]
        nxt = data[i + 1] if i + 1 < len(data) else None
        if isinstance(nxt, bytes):
            meta += nxt                                # FLAGS sometimes come after the literal
        u = _UID.search(meta)
        if not u:
            continue
        uid = int(u.group(1))
        fm = _FLAGS.search(meta)
        fl = _flags(fm.group(1) if fm else b"")
        idate = _IDATE.search(meta)
        internal = idate.group(1) if idate else None
        size = _SIZE.search(meta)
        row = {
            "uid": uid, "from": {"name": "", "email": ""}, "to": [], "subject": "",
            "date": _idate(internal),
            "received": _idate(internal),     # by the server (Date: is the sender's)
            "seen": "\\seen" in fl,
            "flagged": "\\flagged" in fl,
            "answered": "\\answered" in fl,
            "size": int(size.group(1)) if size else None,
            "attachments": False, "message_id": "", "auth": "",
        }
        try:
            msg = parser.parsebytes(item[1] if isinstance(item[1], bytes) else b"")
            row.update({
                "from": (_addrs(msg, "from") or [{"name": "", "email": ""}])[0],
                "to": _addrs(msg, "to"),
                "subject": _hdr(msg, "subject"),
                "date": _date(msg, internal),
                "attachments": _has_files(_hdr(msg, "content-type")),
                "auto": _automatic(msg),
                "message_id": _hdr(msg, "message-id").strip(),
                "auth": access.top_result(msg),          # replaced by from_verified (with_trust)
            })
        except Exception:  # noqa: BLE001 - headers that still cannot be read: the row is listed without them
            pass
        rows[uid] = row
    return [rows[u] for u in uids if u in rows]


def _search_args(q: str | None, unread: bool, flagged: bool) -> tuple[list[str], bytes | None]:
    crit: list[str] = []
    if unread:
        crit.append("UNSEEN")
    if flagged:
        crit.append("FLAGGED")
    lit = None
    if q:
        # control characters never reach the server: a CR/LF inside a quoted string would end the command and let
        # the text send its own (UID STORE \Deleted, EXPUNGE) - `maxxing mail list -s` is open to read-only agents
        q = " ".join(_CONTROL.sub(" ", q).split())[:200]
        if q and q.isascii():
            crit.append("TEXT " + '"' + q.replace("\\", "\\\\").replace('"', '\\"') + '"')
        elif q:
            lit = q.encode()
    return crit or ["ALL"], lit


_mx_cache: dict[str, tuple[float, list[str] | None]] = {}
MX_TTL_S = 86400
MX_FAIL_TTL_S = 300


def _mx_of(domain: str) -> list[str] | None:
    """MX hosts of a domain, looked up once a day (a failed lookup again after 5 min) -> None when unknown."""
    from . import _mx
    hit = _mx_cache.get(domain)
    if hit and time.time() - hit[0] < (MX_TTL_S if hit[1] is not None else MX_FAIL_TTL_S):
        return hit[1]
    mx = _mx(domain, strict=True)
    _mx_cache[domain] = (time.time(), mx)
    return mx


def sender_check(acc: dict) -> dict:
    """{state, server}: access.sender_check with what the checks noted (store.auth_samples) and the MX."""
    from . import store
    domain = (acc.get("address") or "").rsplit("@", 1)[-1].lower()
    samples: list = []
    if not acc.get("auth_servers"):
        with contextlib.suppress(Exception):
            samples = store.auth_samples(acc["id"])
    return access.sender_check(acc, samples, lambda: (_mx_of(domain) or []) if domain else [])


def trust(acc: dict) -> set[str]:
    """The base domains whose topmost Authentication-Results make a sender verified for this mailbox: the owner's
    auth_servers, or the provider found by sender_check; none otherwise."""
    c = sender_check(acc)
    if c["state"] == "owner":
        return {access.base_domain(s) for s in acc["auth_servers"]}
    return {c["server"]} if c["state"] == "auto" else set()


def with_trust(acc: dict, rows: list[dict], t: set[str] | None = None) -> list[dict]:
    """`auth` (the top Authentication-Results) -> `from_verified`: the provider checked the sender's domain;
    `auth_server`: who wrote that header (the checks note it: sender_check). t: trust(acc), computed before."""
    if t is None:
        t = trust(acc) if any(r.get("auth") for r in rows) else set()
    for r in rows:
        top = r.pop("auth", "") or ""
        r["auth_server"] = access.authserv_id(top)
        r["from_verified"] = access.verified(top, (r.get("from") or {}).get("email") or "", t)
    return rows


SCAN_MAX = 1000         # messages looked at to fill a page when an agent only sees some senders

# Every UID of a folder (`UID SEARCH ALL`: about 590 kB for 100k mails), kept while the folder has the same
# UIDVALIDITY, UIDNEXT and EXISTS: a mail can only come (UIDNEXT grows) or go (EXISTS drops, or UIDNEXT grows with
# it), so the same three numbers mean the same UIDs. The page change and the 60 s refresh then ask for nothing.
ALL_CACHE = 16
_all_cache: dict[tuple, tuple[tuple, list[int]]] = {}
_all_lock = threading.Lock()


def _folder_state(m: imaplib.IMAP4, exists: int) -> tuple | None:
    """(UIDVALIDITY, UIDNEXT, EXISTS) of the folder just selected, None when the server leaves one out."""
    try:
        validity = int(_text(m.untagged_responses.get("UIDVALIDITY", [b""])[-1]) or 0)
        nxt = int(_text(m.untagged_responses.get("UIDNEXT", [b""])[-1]) or 0)
    except (ValueError, TypeError, IndexError):
        return None
    return (validity, nxt, exists) if validity and nxt else None


def _all_cache_get(acc: dict, folder: str, state: tuple | None) -> list[int] | None:
    if state is None:
        return None
    with _all_lock:
        got = _all_cache.get((acc["id"], acc.get("imap_host"), acc.get("username"), folder))
    return got[1] if got and got[0] == state else None


def _all_cache_put(acc: dict, folder: str, state: tuple | None, uids: list[int]) -> None:
    if state is None or len(uids) != state[2]:          # EXISTS and the answer disagree: the folder changed meanwhile
        return
    with _all_lock:
        _all_cache[(acc["id"], acc.get("imap_host"), acc.get("username"), folder)] = (state, uids)
        while len(_all_cache) > ALL_CACHE:
            _all_cache.pop(next(iter(_all_cache)))


def messages(acc: dict, folder: str = "INBOX", page: int = 0, size: int = PAGE, q: str | None = None,
             unread: bool = False, flagged: bool = False, senders: list[str] | None = None) -> dict:
    """A page of a folder, newest first. senders: only the mails from these addresses / domains whose sender the
    provider checked (an agent's `senders`, access.py); `total` then counts the matches among the newest SCAN_MAX."""
    size = max(1, min(200, size))
    t = trust(acc)                      # before the connection is held: it may look up the MX (up to 6 s)
    with session(acc) as m:
        exists = _select(m, folder, readonly=True)
        crit, lit = _search_args(q, unread, flagged)
        if senders:
            crit = [c for c in crit if c != "ALL"] + access.imap_from(senders) or ["ALL"]
        state = _folder_state(m, exists)
        uids = _all_cache_get(acc, folder, state) if crit == ["ALL"] and lit is None else None
        if uids is None:
            if lit is not None:
                m.literal = lit
                typ, data = m.uid("SEARCH", "CHARSET", "UTF-8", *crit if crit != ["ALL"] else [], "TEXT")
            else:
                typ, data = m.uid("SEARCH", *crit)
            _ok(typ, data, "SEARCH")
            uids = sorted((int(x) for x in _text(data).split()), reverse=True)
            if crit == ["ALL"] and lit is None:
                _all_cache_put(acc, folder, state, uids)
        if not senders:
            total = len(uids)
            rows = with_trust(acc, _fetch_summaries(m, uids[page * size:(page + 1) * size]), t)
        else:
            kept: list[dict] = []
            grant = {"senders": senders}
            for i in range(0, min(len(uids), SCAN_MAX), 100):
                kept += [r for r in with_trust(acc, _fetch_summaries(m, uids[i:i + 100]), t)
                         if access.sender_ok(grant, r["from"]["email"], r["from_verified"])]
            total = len(kept)
            rows = kept[page * size:(page + 1) * size]
    return {"folder": folder, "total": total, "exists": exists, "page": page, "size": size, "messages": rows}


def summaries(acc: dict, folder: str, uids: list[int]) -> list[dict]:
    """The list rows of some messages (with from_verified), in the order of `uids`; missing ones are left out."""
    if not uids:
        return []
    with session(acc) as m:
        _select(m, folder, readonly=True)
        rows = _fetch_summaries(m, [int(u) for u in uids])
    return with_trust(acc, rows)


def identity(acc: dict, folder: str, uid: int) -> str | None:
    """What tells this message from another one given the same uid later (size, arrival, Message-ID), from a
    headers-only FETCH; None when the message is gone."""
    with session(acc) as m:
        _select(m, folder, readonly=True)
        rows = _fetch_summaries(m, [int(uid)])
    if not rows:
        return None
    r = rows[0]
    return json.dumps([r.get("size"), r.get("received"), r.get("message_id") or ""])


def new_since(acc: dict, folder: str, last_uid: int | None, limit: int = 50) -> dict:
    """{uidvalidity, uids, more, messages}: the oldest `limit` messages of `folder` after last_uid (more: others
    follow), or with last_uid None the newest `limit`."""
    t = trust(acc)
    with session(acc) as m:
        _select(m, folder, readonly=True)
        validity = 0
        with contextlib.suppress(Exception):
            validity = int(_text(m.response("UIDVALIDITY")[1]) or 0)
        crit = f"{int(last_uid) + 1}:*" if last_uid is not None else "1:*"
        typ, data = m.uid("SEARCH", "UID", crit)
        _ok(typ, data, "SEARCH")
        uids = sorted(int(x) for x in _text(data).split())
        more = False
        if last_uid is not None:
            uids = [u for u in uids if u > int(last_uid)]   # "N:*" also returns the last message when none is newer
            more = len(uids) > limit
            uids = uids[:limit]                 # the oldest first: the rest comes with the next check, none is lost
        else:
            uids = uids[-limit:]                # a first look: only the newest
        rows = _fetch_summaries(m, uids) if uids else []
    return {"uidvalidity": validity, "uids": uids, "more": more, "messages": with_trust(acc, rows, t)}


# charsets mail clients write that Python does not know, or that mean another one in practice (the WHATWG rules:
# iso-8859-1 and us-ascii are decoded as windows-1252, which Outlook sends under those names)
_CHARSETS = {"iso-8859-1": "cp1252", "latin1": "cp1252", "latin-1": "cp1252", "l1": "cp1252", "us-ascii": "cp1252",
             "ascii": "cp1252", "iso-8859-8-i": "iso-8859-8", "iso-8859-6-i": "iso-8859-6", "windows-874": "cp874",
             "x-windows-874": "cp874", "gb2312": "gbk", "x-gbk": "gbk", "ks_c_5601-1987": "cp949", "x-sjis": "shift_jis",
             "x-mac-roman": "mac_roman", "utf8": "utf-8"}


def _codec(charset: str | None) -> str | None:
    name = (charset or "").strip().strip('"\'').lower()
    if not name:
        return None
    name = _CHARSETS.get(name, name)
    try:
        return codecs.lookup(name).name
    except (LookupError, ValueError):
        return None                                # unknown-8bit, x-bogus...: guessed below


def _decode(payload: bytes, charset: str | None) -> str:
    """Bytes of a text part -> str, never an error: the declared charset when Python knows it (bad bytes replaced),
    else UTF-8 when the bytes are UTF-8, else windows-1252 (else latin-1, which takes any byte)."""
    codec = _codec(charset)
    if codec:
        with contextlib.suppress(Exception):
            return payload.decode(codec, "replace")
    for c in ("utf-8", "cp1252"):
        with contextlib.suppress(UnicodeDecodeError):
            return payload.decode(c)
    return payload.decode("latin-1")


def _part_text(part: Any) -> str:
    try:
        payload = part.get_payload(decode=True)
        if payload is None:                          # a multipart or message part: no text of its own
            return ""
        charset = None
        with contextlib.suppress(Exception):
            charset = part.get_content_charset()
        return _decode(payload, charset).replace("\r\n", "\n")
    except Exception:  # noqa: BLE001 - a broken part shows no text, it never fails the message
        return ""


_CID = re.compile(r"""(["'(])cid:([^"')\s>]+)""", re.I)
_REMOTE = re.compile(r"""(?:src|background)\s*=\s*["']?\s*https?:|url\(\s*["']?https?:""", re.I)
_BLOCK_OPEN = {t: re.compile(rf"<{t}\b", re.I) for t in ("script", "style", "head")}
_BLOCK_CLOSE = {t: re.compile(rf"</{t}\s*>", re.I) for t in ("script", "style", "head")}
MAX_DEPTH = 40              # MIME parts nested deeper are not looked into (no mail needs it; 1000 levels = RecursionError)
MAX_PARTS = 1000            # parts of one mail looked at (20,000 empty attachments took seconds of header parsing)
MAX_INLINE_TOTAL = 8 * 1024 * 1024
MAX_INLINE_COUNT = 30


def strip_blocks(h: str, tags: tuple[str, ...] = ("script",)) -> str:
    """`h` without its <script> (or other) blocks, in one pass: a block never closed runs to the end, as in a
    browser. (A lazy `<script.*?</script>` regex rescans the rest of the mail for every unclosed tag: 256 KB of
    `<script>` took 52 s.)"""
    for t in tags:
        out, pos = [], 0
        while True:
            m = _BLOCK_OPEN[t].search(h, pos)
            if not m:
                out.append(h[pos:])
                break
            out.append(h[pos:m.start()])
            end = _BLOCK_CLOSE[t].search(h, m.end())
            if not end:
                break
            pos = end.end()
        h = "".join(out)
    return h


def _parse(raw: bytes) -> EmailMessage:
    """Never an error: a mail the parser cannot read (MIME nested ~1000 levels deep is a RecursionError inside the
    email package) keeps its headers and shows no body."""
    with contextlib.suppress(Exception):
        return email.message_from_bytes(raw, policy=email.policy.default)  # type: ignore[return-value]
    head = raw.split(b"\r\n\r\n", 1)[0] if b"\r\n\r\n" in raw else raw.split(b"\n\n", 1)[0]
    try:
        msg = email.parser.BytesHeaderParser(policy=email.policy.default).parsebytes(head + b"\r\n\r\n")
        del msg["content-type"]                       # no parts to look into
        return msg  # type: ignore[return-value]
    except Exception:  # noqa: BLE001
        return EmailMessage()


def _is_message(p: Any) -> bool:
    with contextlib.suppress(Exception):
        return p.get_content_maintype() == "message" and p.get_content_subtype() in ("rfc822", "global")
    return False


def _subparts(p: Any) -> list:
    with contextlib.suppress(Exception):
        subs = p.get_payload() if p.is_multipart() else None
        if isinstance(subs, list):
            return [c for c in subs if hasattr(c, "get_content_type")]
    return []


def _left_out(stack: list[tuple[Any, int, bool]]) -> int:
    """The leaf parts a walk stopped at MAX_PARTS did not reach, counted without reading their headers (the parts
    are already parsed: only the headers were slow); a mail attached inside counts as one."""
    n, todo = 0, [(p, d) for p, d, inside in stack if not inside]
    while todo:
        p, depth = todo.pop()
        subs = _subparts(p) if depth < MAX_DEPTH and not (depth > 0 and _is_message(p)) else []
        if subs:
            todo.extend((c, depth + 1) for c in subs)
        else:
            n += 1
    return n


def _walk(msg: Any, rest: list[int] | None = None) -> Iterator[tuple[int, Any, bool]]:
    """(index, part, inside) in the order of `msg.walk()` (the indexes of the attachments, also in drafts and
    forwards saved before), without recursion, at most MAX_DEPTH levels down and MAX_PARTS parts. inside: the part belongs to a mail
    attached to this one (message/rfc822), listed as one attachment. rest: gets the number of leaf parts left out
    when the walk stops at MAX_PARTS (never silently: the reader says how many are not listed)."""
    stack: list[tuple[Any, int, bool]] = [(msg, 0, False)]
    i = 0
    while stack and i < MAX_PARTS:
        p, depth, inside = stack.pop()
        yield i, p, inside
        i += 1
        if depth >= MAX_DEPTH:
            continue
        subs = _subparts(p)
        if subs:
            child_inside = inside or (depth > 0 and _is_message(p))
            stack.extend((c, depth + 1, child_inside) for c in reversed(subs))
    if stack and rest is not None:
        rest.append(_left_out(stack))


def _body_of(msg: Any, kind: str) -> Any:
    """The text/plain or text/html body like `get_body`, which recurses without limit (RecursionError on a mail
    nested 1000 levels deep): None when it fails, then the first such part outside attachments."""
    with contextlib.suppress(Exception):
        return msg.get_body(preferencelist=(kind,))
    for _, p, inside in _walk(msg):
        with contextlib.suppress(Exception):
            if not inside and p.get_content_type() == f"text/{kind}" and not p.is_attachment():
                return p
    return None


def _parts(msg: EmailMessage, rest: list[int] | None = None) -> tuple[Any, Any, list[tuple[int, Any]]]:
    """(plain, html, leaves): leaves are the parts shown as attachments, a forwarded mail (message/rfc822) is one
    of them (its own parts are not listed). rest: see `_walk`."""
    plain = _body_of(msg, "plain")
    html = _body_of(msg, "html")
    leaves = []
    for i, p, inside in _walk(msg, rest):
        if inside:
            continue
        if i > 0 and _is_message(p):
            leaves.append((i, p))
            continue
        with contextlib.suppress(Exception):
            if not p.is_multipart():
                leaves.append((i, p))
    return plain, html, leaves


def _inner(p: Any) -> Any:
    with contextlib.suppress(Exception):
        sub = p.get_payload()
        return sub[0] if isinstance(sub, list) and sub else None
    return None


def _eml_name(p: Any, idx: int) -> str:
    name = ""
    with contextlib.suppress(Exception):
        name = _line(p.get_filename() or "")
    if not name:
        inner = _inner(p)
        subj = _hdr(inner, "subject") if inner is not None else ""
        name = re.sub(r'[\\/:*?"<>|]+', "_", subj).strip(" .")[:120]
        name = (name or f"message-{idx}") + ".eml"
    return name


def _eml_bytes(p: Any) -> bytes:
    inner = _inner(p)
    if inner is None:
        return b""
    try:
        return inner.as_bytes()
    except Exception:  # noqa: BLE001 - raw 8-bit headers: written back as they came
        with contextlib.suppress(Exception):
            return str(inner).encode("utf-8", "surrogateescape")
    return b""


def _part_name(idx: int, ctype: str) -> str:
    """The name of an attachment without one: a meeting invite (text/calendar, inside multipart/alternative) opens
    in a calendar as invite.ics."""
    return "invite.ics" if ctype == "text/calendar" else f"part-{idx}.{ctype.split('/')[-1]}"


def _size(p: Any) -> int:
    """The decoded size of a part from its encoded text (decoding every attachment of a 47 MB mail only to show
    its size took seconds)."""
    try:
        if _is_message(p):
            return len(_eml_bytes(p))
        raw = p.get_payload(decode=False)
        if not isinstance(raw, str):
            return 0
        cte = str(p.get("content-transfer-encoding") or "").strip().lower()
        if cte == "base64":
            n = len(raw) - sum(raw.count(c) for c in "\r\n \t")
            return max(0, n * 3 // 4 - raw.rstrip()[-2:].count("="))
        if cte == "quoted-printable":
            return len(raw) - 2 * raw.count("=") - raw.count("=\r\n")    # "=XX" is 1 byte, a "=\r\n" soft break 0
        return len(raw.encode("utf-8", "surrogateescape"))
    except Exception:  # noqa: BLE001
        return 0


def _render(msg: EmailMessage, uid: int, folder: str, seen_flags: list[str]) -> dict:
    rest: list[int] = []
    plain, html, leaves = _parts(msg, rest)
    html_s = _part_text(html) if html is not None else None
    cids: dict[str, str] = {}
    inline_total = 0
    attachments = []
    for idx, p in leaves:
        if p is plain or p is html:
            continue
        try:
            ctype = p.get_content_type()
            if _is_message(p):
                attachments.append({"index": idx, "filename": _eml_name(p, idx), "content_type": "message/rfc822",
                                    "size": _size(p)})
                continue
            size = _size(p)
            cid = str(p.get("content-id") or "").strip().strip("<>")
            if (cid and ctype.startswith("image/") and html_s and ("cid:" + cid) in html_s and size <= MAX_INLINE
                    and inline_total + size <= MAX_INLINE_TOTAL and len(cids) < MAX_INLINE_COUNT):
                payload = p.get_payload(decode=True) or b""     # only the images the mail shows, within a budget
                inline_total += len(payload)
                cids[cid] = f"data:{ctype};base64," + base64.b64encode(payload).decode()
                continue
            name = ""
            with contextlib.suppress(Exception):
                name = _line(p.get_filename() or "")
            if not name and p.get_content_disposition() != "attachment" and ctype in ("text/plain", "text/html"):
                continue                                  # alternative bodies already shown (an invite, text/calendar, is listed)
            attachments.append({"index": idx, "filename": name or _part_name(idx, ctype),
                                "content_type": ctype, "size": size})
        except Exception:  # noqa: BLE001 - a broken part is left out, the mail still opens
            continue
    if html_s is not None:
        html_s = strip_blocks(html_s)
        html_s = _CID.sub(lambda mm: mm.group(1) + cids.get(mm.group(2), "about:blank"), html_s)
    return {
        "uid": uid, "folder": folder,
        "from": (_addrs(msg, "from") or [{"name": "", "email": ""}])[0],
        "to": _addrs(msg, "to"),
        "cc": _addrs(msg, "cc"),
        "reply_to": _addrs(msg, "reply-to"),
        "bcc": _addrs(msg, "bcc"),
        "in_reply_to": _hdr(msg, "in-reply-to"),
        "subject": _hdr(msg, "subject"),
        "date": _date(msg, None),
        "message_id": _hdr(msg, "message-id"),
        "references": _hdr(msg, "references", parse=False),
        "text": _part_text(plain) if plain is not None else None,
        "html": html_s,
        "remote_images": bool(html_s and _REMOTE.search(html_s)),
        "attachments": attachments,
        "attachments_more": sum(rest),          # parts past MAX_PARTS: not listed, not downloadable, not forwarded
        "auth": access.top_result(msg),
        "seen": "\\seen" in seen_flags, "flagged": "\\flagged" in seen_flags, "answered": "\\answered" in seen_flags,
    }


def _fetch_raw(m: imaplib.IMAP4, uid: int) -> tuple[bytes, list[str]]:
    typ, data = m.uid("FETCH", str(uid), "(RFC822.SIZE FLAGS)")
    _ok(typ, data, "FETCH")
    meta = b" ".join(x if isinstance(x, bytes) else x[0] for x in data if x)
    if not _UID.search(meta) and b"RFC822.SIZE" not in meta:
        raise MailError("not_found", f"message {uid} not found (moved or deleted)")
    size = _SIZE.search(meta)
    if size and int(size.group(1)) > MAX_FETCH:
        raise MailError("too_large", "message larger than 50 MB")
    fl = _flags(_FLAGS.search(meta).group(1)) if _FLAGS.search(meta) else []
    typ, data = m.uid("FETCH", str(uid), "(BODY.PEEK[])")
    _ok(typ, data, "FETCH")
    raw = next((x[1] for x in data if isinstance(x, tuple)), None)
    if raw is None:
        raise MailError("not_found", f"message {uid} not found (moved or deleted)")
    return raw, fl


def message(acc: dict, folder: str, uid: int, mark_seen: bool = True) -> dict:
    with session(acc) as m:
        _select(m, folder, readonly=not mark_seen)
        raw, fl = _fetch_raw(m, uid)
        if mark_seen and "\\seen" not in fl:
            m.uid("STORE", str(uid), "+FLAGS.SILENT", "(\\Seen)")
            fl.append("\\seen")
    return with_trust(acc, [_render(_parse(raw), uid, folder, fl)])[0]


EXCERPT_BYTES = 256 * 1024


def excerpt(acc: dict, folder: str, uid: int, limit: int = EXCERPT_BYTES) -> dict:
    """{text, html} of a message from its first `limit` bytes only (the check of the mailboxes: the text comes before
    the attachments, which are never downloaded). Never marks it read."""
    with session(acc) as m:
        _select(m, folder, readonly=True)
        typ, data = m.uid("FETCH", str(int(uid)), f"(BODY.PEEK[]<0.{int(limit)}>)")
        _ok(typ, data, "FETCH")
    raw = next((x[1] for x in data if isinstance(x, tuple)), None)
    if raw is None:
        raise MailError("not_found", f"message {uid} not found (moved or deleted)")
    return _excerpt_of(raw)


def _excerpt_of(raw: bytes) -> dict:
    msg = _parse(raw)
    plain, html = _body_of(msg, "plain"), _body_of(msg, "html")
    return {"text": _part_text(plain) if plain is not None else None,
            "html": strip_blocks(_part_text(html)) if html is not None else None}


def excerpts(acc: dict, folder: str, uids: list[int], limit: int = EXCERPT_BYTES) -> dict[int, dict]:
    """excerpt() of several messages of a folder in one SELECT and one FETCH -> {uid: {text, html}}; a message gone
    or that cannot be read is left out (the others are not held back by it)."""
    uids = sorted({int(u) for u in uids})
    if not uids:
        return {}
    with session(acc) as m:
        _select(m, folder, readonly=True)
        typ, data = m.uid("FETCH", ",".join(map(str, uids)), f"(UID BODY.PEEK[]<0.{int(limit)}>)")
        _ok(typ, data, "FETCH")
    out: dict[int, dict] = {}
    for i, item in enumerate(data):
        if not isinstance(item, tuple):
            continue
        meta = item[0]
        nxt = data[i + 1] if i + 1 < len(data) else None
        if isinstance(nxt, bytes):
            meta += nxt                                # the UID sometimes comes after the literal
        u = _UID.search(meta)
        if not u or int(u.group(1)) not in uids:
            continue
        try:
            out[int(u.group(1))] = _excerpt_of(item[1] if isinstance(item[1], bytes) else b"")
        except Exception:  # noqa: BLE001 - one mail the parser cannot read
            pass
    return out


def attachment(acc: dict, folder: str, uid: int, index: int) -> tuple[str, str, bytes]:
    return part_at(_parse(raw_message(acc, folder, uid)), index)


def attachments_of(acc: dict, folder: str, uid: int, indexes: list[int]) -> list[tuple[int, str, str, bytes]]:
    """(index, name, type, bytes) of several attachments of one message, fetched once; a missing index is skipped."""
    msg, out = _parse(raw_message(acc, folder, uid)), []
    for i in dict.fromkeys(indexes):
        with contextlib.suppress(MailError):
            out.append((i, *part_at(msg, i)))
    return out


def part_at(msg: Any, index: int) -> tuple[str, str, bytes]:
    """(name, type, bytes) of the attachment number `index` (as listed by `_render`); a forwarded mail comes as
    its .eml."""
    for i, p, inside in _walk(msg):
        if i != index:
            continue
        if i > 0 and not inside and _is_message(p):
            return _eml_name(p, i), "message/rfc822", _eml_bytes(p)
        if not p.is_multipart():
            ctype = p.get_content_type()
            name = ""
            with contextlib.suppress(Exception):
                name = _line(p.get_filename() or "")
            return name or _part_name(i, ctype), ctype, p.get_payload(decode=True) or b""
        break
    raise MailError("not_found", "attachment not found")


def raw_message(acc: dict, folder: str, uid: int) -> bytes:
    with session(acc) as m:
        _select(m, folder, readonly=True)
        raw, _ = _fetch_raw(m, uid)
    return raw


# ---------------------------------------------------------------- actions

ACTIONS = ("seen", "unseen", "flag", "unflag", "move", "archive", "trash", "junk", "inbox", "delete")
STORE = {"seen": ("+FLAGS.SILENT", "(\\Seen)"), "unseen": ("-FLAGS.SILENT", "(\\Seen)"),
         "answered": ("+FLAGS.SILENT", "(\\Answered)"),
         "flag": ("+FLAGS.SILENT", "(\\Flagged)"), "unflag": ("-FLAGS.SILENT", "(\\Flagged)")}


def _expunge(m: imaplib.IMAP4, uids: str) -> None:
    """Delete for good the messages `uids` (flagged \\Deleted by the caller) of the selected folder, and only them.
    Without UIDPLUS, a plain EXPUNGE would also remove what another mail app only marked deleted: those lose the flag
    for the EXPUNGE, then get it back (a cut connection leaves them unmarked, never erased)."""
    if "UIDPLUS" in m.capabilities:
        m.uid("EXPUNGE", uids)
        return
    mine = set(_uid_set(uids))
    typ, data = m.uid("SEARCH", "DELETED")
    _ok(typ, data, "SEARCH")
    others = ",".join(str(u) for u in sorted({int(x) for x in _text(data).split()} - mine))
    if others:
        _ok(*m.uid("STORE", others, "-FLAGS.SILENT", "(\\Deleted)"), "keep the other deleted mails")
    try:
        m.expunge()
    finally:
        if others:
            m.uid("STORE", others, "+FLAGS.SILENT", "(\\Deleted)")


def _uid_set(uids: str) -> list[int]:
    out: list[int] = []
    for part in uids.split(","):
        a, _, b = part.partition(":")
        out += range(int(a), int(b or a) + 1)
    return out


def _move(m: imaplib.IMAP4, uids: str, target: str) -> None:
    if "MOVE" in m.capabilities:
        _ok(*m.uid("MOVE", uids, _q(target)), f"move to {target}")
        return
    _ok(*m.uid("COPY", uids, _q(target)), f"copy to {target}")
    m.uid("STORE", uids, "+FLAGS.SILENT", "(\\Deleted)")
    _expunge(m, uids)


def act(acc: dict, folder: str, uids: list[int], action: str, target: str | None = None) -> dict:
    """Flag, move, archive, trash, mark as junk, back to the inbox, or delete for good (only from the trash or
    junk folder). Returns {"ok", "moved_to"}. The archive folder is created when the account has none."""
    if action not in ACTIONS and action != "answered":
        raise MailError("invalid", f"unknown action {action}")
    uids = sorted({int(u) for u in uids if int(u) > 0})
    if not uids:
        raise MailError("invalid", "no message")
    us = ",".join(map(str, uids))
    moved_to = None
    with session(acc) as m:
        _select(m, folder, readonly=False)
        if action in STORE:
            _ok(*m.uid("STORE", us, *STORE[action]), action)
        elif action == "delete":
            here = next((f for f in _list_raw(m) if f["name"] == folder), None)
            if not here or _role(here) not in ("trash", "junk"):
                raise MailError("invalid", "delete for good only works from the trash or the junk folder; use trash")
            m.uid("STORE", us, "+FLAGS.SILENT", "(\\Deleted)")
            _expunge(m, us)
        else:
            if action == "move":
                if not target:
                    raise MailError("invalid", "move needs a target folder")
                moved_to = _resolve(m, target)
            elif action == "inbox":
                moved_to = "INBOX"
            else:
                moved_to = _folder_of_role(m, action)
                if not moved_to and action == "archive" and "X-GM-EXT-1" in m.capabilities:
                    moved_to = _folder_of_role(m, "all")    # Gmail: archiving = out of the inbox, still in All Mail
                if not moved_to:
                    if action != "archive":
                        raise MailError("no_folder", f"this account has no {action} folder")
                    prefix, _ = _prefix(m)
                    moved_to = prefix + "Archive"
                    _folders_changed(m)
                    _ok(*m.create(_q(moved_to)), f"create {moved_to}")
                    m.subscribe(_q(moved_to))
                    _select(m, folder, readonly=False)
            if moved_to == folder:
                return {"ok": True, "moved_to": None}
            _move(m, us, moved_to)
    return {"ok": True, "moved_to": moved_to}


def append(acc: dict, role: str, raw: bytes, flags: str = "(\\Seen)") -> str | None:
    """Store a message in the folder of `role` (sent copy, draft). Returns the folder or None when there is none."""
    with session(acc) as m:
        target = _folder_of_role(m, role)
        if not target:
            return None
        _ok(*m.append(_q(target), flags, imaplib.Time2Internaldate(time.time()), raw), f"append to {target}")
    return target


_APPENDUID = re.compile(r"APPENDUID \d+ (\d+)")


def append_draft(acc: dict, raw: bytes) -> tuple[str | None, int]:
    """File a draft in the drafts folder. Returns (folder, uid); uid 0 when the server does not tell it."""
    with session(acc) as m:
        target = _folder_of_role(m, "drafts")
        if not target:
            return None, 0
        typ, data = m.append(_q(target), "(\\Draft \\Seen)", imaplib.Time2Internaldate(time.time()), raw)
        _ok(typ, data, f"append to {target}")
        got = _APPENDUID.search(_text(data))
        if got:
            return target, int(got.group(1))
        mid = re.search(rb"^Message-ID:\s*(\S+)", raw, re.I | re.M)
        if mid:                                        # no UIDPLUS: find it back by its Message-ID
            _select(m, target, readonly=True)
            typ, data = m.uid("SEARCH", "HEADER", "Message-ID", '"' + mid.group(1).decode("ascii", "replace").replace('"', "") + '"')
            uids = [int(x) for x in _text(data).split()] if typ == "OK" else []
            if uids:
                return target, max(uids)
    return target, 0


def has(acc: dict, folder: str, uid: int) -> bool:
    """Whether message `uid` is still in `folder` (not flagged deleted). Raises MailError when the server does not say."""
    with session(acc) as m:
        _select(m, folder, readonly=True)
        typ, data = m.uid("SEARCH", "UID", str(int(uid)), "UNDELETED")
        _ok(typ, data, "SEARCH")
        return int(uid) in {int(x) for x in _text(data).split()}


def drop(acc: dict, folder: str, uid: int) -> None:
    """Delete a draft for good (a draft replaced by its new version, or sent). Only in the drafts folder."""
    with session(acc) as m:
        here = next((f for f in _list_raw(m) if f["name"] == folder), None)
        if not here or _role(here) != "drafts":
            raise MailError("invalid", "only a draft can be dropped")
        _select(m, folder, readonly=False)
        m.uid("STORE", str(uid), "+FLAGS.SILENT", "(\\Deleted)")
        _expunge(m, str(int(uid)))
