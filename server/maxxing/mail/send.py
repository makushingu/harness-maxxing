"""Writing on the E-mail page: new message, reply, reply all, forward, drafts, sending through the SMTP server of the
mailbox (never from this server directly: port 25 is blocked on most hosts and a server's IP is a poor sender).

Plain text only. The signature is part of the text the composer starts with (`signature_block`), so what is sent is
what was shown. Sending is capped per mailbox and per day
(`mail_send_per_day`) and per message (`MAX_RECIPIENTS`): this is a mailbox, not a bulk sender.
"""
from __future__ import annotations

import base64
import contextlib
import email
import email.policy
import email.utils
import logging
import mimetypes
import re
import smtplib
import time
from email.message import EmailMessage
from typing import Any

from .. import config
from . import imap
from .imap import MailError

MAX_RECIPIENTS = 20
MAX_ATTACH = 25 * 1024 * 1024          # total size of the attachments of one message
MAX_FORWARDED = 50                      # attachments of the original a forward carries
DEFAULT_PER_DAY = 100
MODES = ("reply", "replyall", "forward", "draft")
# SMTP servers that file the sent copy by themselves (an IMAP copy would show the message twice)
AUTO_SENT = ("gmail.com", "googlemail.com", "office365.com", "outlook.com")

log = logging.getLogger("maxxing.mail")

_count_lock = config.ProcessLock("mail-sent-count")    # the server and `maxxing mail write --send` count together


_HEADER_BREAK = re.compile("[\r\n\0\x0b\x0c\x1c-\x1e\x85\u2028\u2029]")   # what Python's header folding splits on


def _bad_header(s: str) -> bool:
    """A value no header can hold: a line break of any kind (email raises ValueError on U+2028 and the like) or a lone
    surrogate (UnicodeEncodeError when the message is written)."""
    return bool(_HEADER_BREAK.search(s)) or not _utf8(s)


def _utf8(s: str) -> bool:
    try:
        s.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


def _addr_list(values: Any) -> list[str]:
    """`a@x.com, "B" <b@y.com>` or a list -> ['a@x.com', 'B <b@y.com>'], each checked."""
    if not values:
        return []
    if isinstance(values, str):
        values = [values]
    if not isinstance(values, (list, tuple)):
        raise MailError("invalid", "invalid address list")
    pairs = []
    for v in values:
        v = str(v).strip(" \t\r\n,")
        if not v:
            continue
        got = email.utils.getaddresses([v])
        # a list the parser rejects comes back as one ('', ''): never drop a recipient the user typed without a word
        if not any(a.strip() for _, a in got) or any(n.strip() and not a.strip() for n, a in got):
            raise MailError("invalid", f"invalid address: {v[:200]}")
        pairs += got
    out = []
    for name, addr in pairs:
        addr = addr.strip()
        if not addr:
            continue
        if _bad_header(addr + name) or not re.match(r"^[^@\s]+@[^@\s]+\.[^@\s]+$", addr):
            raise MailError("invalid", f"invalid address: {addr or name}")
        addr = _idna(addr)
        name = name.strip()
        if not name:
            out.append(addr)
        elif addr.isascii():
            out.append(email.utils.formataddr((name, addr)))
        else:       # non-ASCII before the @ (SMTPUTF8): formataddr cannot, the header is written as UTF-8 (`build`)
            out.append(_fmt({"name": name, "email": addr}))
    return out


def _idna(addr: str) -> str:
    """`user@例え.jp` -> `user@xn--r8jz45g.jp`: a non-ASCII domain goes out in its ASCII form (every mail server
    takes it). A non-ASCII part before the @ stays: it needs SMTPUTF8 (`send`). IDNA 2008 (UTS 46, non-transitional),
    as browsers and registries: Python's own `idna` codec is IDNA 2003 and turns `straße.de` into `strasse.de`,
    another domain."""
    local, _, domain = addr.rpartition("@")
    if domain.isascii():
        return addr
    import idna
    try:
        return f"{local}@{idna.encode(domain, uts46=True, transitional=False).decode('ascii')}"
    except (UnicodeError, ValueError):          # idna.IDNAError (a disallowed character: an emoji...)
        raise MailError("invalid", f"invalid address: {addr}") from None


def _bare(a: str) -> str:
    return email.utils.parseaddr(a)[1].lower()


def _subject(prefix: str, subject: str) -> str:
    s = (subject or "").strip()
    if re.match(rf"^{prefix}\s*:", s, re.I):
        return s
    return f"{prefix}: {s}" if s else f"{prefix}:"


QUOTED_MAX = 200_000        # characters of the original kept in a reply / forward (a sent text is capped at MAX_TEXT)
MAX_TEXT = 2_000_000


def _cut(body: str | None) -> str:
    """The text of the original, cut past QUOTED_MAX with a marker: a 5 MB log quoted whole could never be sent."""
    body = (body or "").strip()
    if len(body) <= QUOTED_MAX:
        return body
    return body[:QUOTED_MAX] + f"\n\n[... cut: {len(body) - QUOTED_MAX:,} more characters of the original message]"


def _text(m: dict) -> str | None:
    """The plain text of a message, or its HTML as text when it has no plain part (an HTML-only mail)."""
    body = m.get("text")
    if body is None and m.get("html"):
        from ..cmd_mail import _html_text
        body = _html_text(m["html"])
    return body


def _quote(m: dict) -> str:
    body = _cut(_text(m))
    who = m["from"]["name"] or m["from"]["email"]
    when = time.strftime("%Y-%m-%d %H:%M", time.localtime(m["date"])) if m.get("date") else ""
    lines = (body or "").strip().splitlines()
    return f"\n\n{when}, {who} <{m['from']['email']}>:\n" + "\n".join("> " + ln if ln else ">" for ln in lines)


def _fmt(a: dict) -> str:
    """`Name <addr>` as a person reads it (formataddr would RFC 2047-encode a non-ASCII name: `=?utf-8?q?...?=` in
    the To field and in a forwarded text). `_addr_list` parses it back and the header is encoded when sent."""
    name = (a.get("name") or "").strip()
    if not name:
        return a["email"]
    if re.search(r'[()<>\[\]:;@\\,."]', name):
        name = '"' + name.replace("\\", "\\\\").replace('"', '\\"') + '"'
    return f"{name} <{a['email']}>"


def signature_block(acc: dict) -> str:
    sig = (acc.get("signature") or "").strip()
    return "\n\n-- \n" + sig if sig else ""


def compose(acc: dict, mode: str, folder: str, uid: int) -> dict:
    """The prefilled fields of a reply / reply all / forward of a message: {to, cc, subject, text, in_reply_to,
    references, attachments (forward only)}."""
    if mode not in MODES:
        raise MailError("invalid", f"mode: one of {', '.join(MODES)}")
    m = imap.message(acc, folder, uid, mark_seen=False)
    if mode == "draft":
        return {"to": [_fmt(x) for x in m["to"]], "cc": [_fmt(x) for x in m["cc"]], "bcc": [_fmt(x) for x in m.get("bcc") or []],
                "subject": m["subject"], "text": (_text(m) or "").rstrip(), "in_reply_to": m.get("in_reply_to") or "",
                "references": m.get("references") or "", "attachments": m["attachments"]}
    me = (acc.get("address") or "").lower()
    refs = " ".join(x for x in ((m.get("references") or "").split() + [m.get("message_id") or ""]) if x)
    if mode == "forward":
        who = _fmt(m["from"])
        when = time.strftime("%Y-%m-%d %H:%M", time.localtime(m["date"])) if m.get("date") else ""
        body = _text(m)
        head = ["", "", "---------- Forwarded message ----------", f"From: {who}", f"Date: {when}",
                f"Subject: {m['subject']}", f"To: {', '.join(_fmt(x) for x in m['to'])}"]
        if m["cc"]:
            head.append(f"Cc: {', '.join(_fmt(x) for x in m['cc'])}")
        return {"to": [], "cc": [], "subject": _subject("Fwd", m["subject"]),
                "text": signature_block(acc) + "\n".join(head) + "\n\n" + _cut(body),
                "in_reply_to": "", "references": "", "attachments": m["attachments"]}
    if (m["from"]["email"] or "").lower() == me:       # replying to one's own sent message: same recipients
        first = [x for x in m["to"] if (x["email"] or "").lower() != me] or [m["from"]]    # a note to oneself
    else:
        first = m["reply_to"] or [m["from"]]
    to: list[str] = []
    seen: set[str] = set()
    for x in first:
        if x["email"] and x["email"].lower() not in seen:
            seen.add(x["email"].lower())
            to.append(_fmt(x))
    seen.add(me)
    cc: list[str] = []
    if mode == "replyall":
        for x in m["to"] + m["cc"]:
            if x["email"] and x["email"].lower() not in seen:
                seen.add(x["email"].lower())
                cc.append(_fmt(x))
    from ..cmd_mail import _reply_to_differs
    return {"to": to, "cc": cc, "subject": _subject("Re", m["subject"]), "text": signature_block(acc) + _quote(m),
            "in_reply_to": m.get("message_id") or "", "references": refs, "attachments": [],
            "from": m["from"]["email"] or "", "reply_to": _reply_to_differs(m)}    # where the answer goes instead of the sender


# ---------------------------------------------------------------- daily cap

def _counts_path():
    return config.state_dir("mail") / "sent-count.json"


def per_day() -> int:
    try:
        return max(0, int(config.load_config().get("mail_send_per_day", DEFAULT_PER_DAY)))
    except (TypeError, ValueError):
        return DEFAULT_PER_DAY


def sent_today(acc_id: str) -> int:
    day = time.strftime("%Y-%m-%d")
    data = config.read_json(_counts_path(), default={}) or {}
    row = data.get(acc_id) if isinstance(data, dict) else None
    return int(row.get("n", 0)) if isinstance(row, dict) and row.get("day") == day else 0


def _take(acc_id: str, n: int) -> None:
    """Count n recipients for today; refuse past the cap."""
    cap = per_day()
    day = time.strftime("%Y-%m-%d")
    with _count_lock:
        p = _counts_path()
        data = config.read_json(p, default={}) or {}
        if not isinstance(data, dict):
            data = {}
        row = data.get(acc_id) if isinstance(data.get(acc_id), dict) else {}
        used = int(row.get("n", 0)) if row.get("day") == day else 0
        if used + n > cap:
            raise MailError("limit", f"daily limit reached for this mailbox ({cap} recipients a day, "
                                     "`mail_send_per_day` in config.json). For newsletters or bulk sending use a service made for it (Resend...)")
        data[acc_id] = {"day": day, "n": used + n}
        p.parent.mkdir(parents=True, exist_ok=True)
        config.write_json(p, data)


def _give_back(acc_id: str, n: int) -> None:
    day = time.strftime("%Y-%m-%d")
    with _count_lock:
        p = _counts_path()
        data = config.read_json(p, default={}) or {}
        row = data.get(acc_id) if isinstance(data, dict) else None
        if isinstance(row, dict) and row.get("day") == day:
            row["n"] = max(0, int(row.get("n", 0)) - n)
            config.write_json(p, data)


# ---------------------------------------------------------------- building and sending

def _uint(v: Any) -> bool:
    return (isinstance(v, int) and not isinstance(v, bool) and v >= 0) or \
        (isinstance(v, str) and re.fullmatch(r"[0-9]{1,20}", v) is not None)


def _check_refs(draft: dict) -> None:
    """reply / draft / forward: {folder, uid, indexes}. Another shape is refused before anything is sent or written:
    a 500 once the SMTP server has the message would make the page send it again."""
    for key in ("reply", "draft", "forward"):
        v = draft.get(key)
        if not v:
            continue
        idx = v.get("indexes") if isinstance(v, dict) else None
        if not isinstance(v, dict) or not isinstance(v.get("folder") or "", str) \
                or (v.get("uid") not in (None, "") and not _uint(v.get("uid"))) \
                or (idx is not None and not (isinstance(idx, list) and all(_uint(i) for i in idx))) \
                or (key == "forward" and idx and not _uint(v.get("uid"))):
            raise MailError("invalid", f"invalid {key}")


def build(acc: dict, draft: dict, files: list[tuple[str, str, bytes]] | None = None) -> tuple[EmailMessage, list[str]]:
    """The message of a draft {to, cc, bcc, subject, text, in_reply_to, references, forward: {folder, uid,
    indexes}} + uploaded files [(name, type, bytes)]. Returns (message, every recipient address)."""
    _check_refs(draft)
    to, cc, bcc = (_addr_list(draft.get(k)) for k in ("to", "cc", "bcc"))
    subject = str(draft.get("subject") or "").strip()[:500]
    if _bad_header(subject):
        raise MailError("invalid", "invalid subject")
    text = str(draft.get("text") or "")
    if len(text) > MAX_TEXT:
        raise MailError("too_large", f"message text too long (at most {MAX_TEXT:,} characters)")
    if not _utf8(text):
        raise MailError("invalid", "invalid character in the message text")
    text = text.replace("\r\n", "\n")
    # a non-ASCII address (before the @): headers in UTF-8 (RFC 6532), the only valid form; the default policy would
    # RFC 2047-encode the address itself, which no server reads. Sending it needs SMTPUTF8 (`send`)
    me = _idna(acc["address"])          # info@münchen.de: its ASCII form (formataddr and Message-ID need it)
    msg = EmailMessage(policy=email.policy.SMTPUTF8) if not all(a.isascii() for a in to + cc + bcc + [me]) else EmailMessage()
    if acc.get("name") and _bad_header(str(acc["name"])):   # saved before names were checked
        raise MailError("invalid", "invalid account name (Settings of the mailbox)")
    msg["From"] = email.utils.formataddr((acc["name"], me)) if acc.get("name") and me.isascii() else \
        _fmt({"name": acc.get("name") or "", "email": me})
    if to:
        msg["To"] = ", ".join(to)
    if cc:
        msg["Cc"] = ", ".join(cc)
    if bcc:             # kept in the draft and the Sent copy; smtplib's send_message never transmits it
        msg["Bcc"] = ", ".join(bcc)
    msg["Subject"] = subject
    msg["Date"] = email.utils.formatdate(localtime=True)
    msg["Message-ID"] = email.utils.make_msgid(domain=me.rsplit("@", 1)[1])
    irt = str(draft.get("in_reply_to") or "").strip()
    if irt and not _bad_header(irt):
        msg["In-Reply-To"] = irt
        refs = str(draft.get("references") or "").strip()
        msg["References"] = refs if refs and not _bad_header(refs) else irt
    msg.set_content(text)
    total = 0
    parts: list[tuple[str, str, bytes]] = list(files or [])
    fwd = draft.get("forward") or None
    if fwd and fwd.get("indexes"):
        if len(fwd["indexes"]) > MAX_FORWARDED:        # never cut silently: the page listed them all
            raise MailError("limit", f"at most {MAX_FORWARDED} forwarded attachments per message "
                                     f"({len(fwd['indexes'])} chosen): remove some, or forward it in two messages")
        parts += _forwarded(acc, str(fwd.get("folder") or "INBOX"), int(fwd["uid"]), [int(i) for i in fwd["indexes"]])
    for name, ctype, data in parts:
        total += len(data)
        if total > MAX_ATTACH:
            raise MailError("too_large", "attachments larger than 25 MB in total")
        ctype = (ctype or "").split(";", 1)[0].strip().lower()
        if not _CTYPE.match(ctype):                     # CR/LF or parameters: not a header we write as given
            ctype = mimetypes.guess_type(_name(name))[0] or "application/octet-stream"
        if ctype == "message/rfc822":                   # a mail inside a mail: embedded as is, never base64 (RFC 2046)
            msg.add_attachment(email.message_from_bytes(data, policy=email.policy.default), filename=_name(name))
            continue
        if ctype.startswith(("message/", "multipart/")):  # bytes under these types make email raise: sent as a file
            ctype = "application/octet-stream"
        maintype, _, subtype = ctype.partition("/")
        msg.add_attachment(data, maintype=maintype, subtype=subtype, filename=_name(name))
    return msg, [_bare(a) for a in to + cc + bcc]


_CTYPE = re.compile(r"^[a-z0-9][a-z0-9!#$&^_.+-]*/[a-z0-9][a-z0-9!#$&^_.+-]*$")


def _name(name: str) -> str:
    """A file name that fits in a header: one line, no folder part, never `.` / `..` / empty."""
    n = imap._line(str(name or "")).replace("/", "_").replace("\\", "_").strip()[:200]
    return n if n.strip(".") else "attachment"


def _forwarded(acc: dict, folder: str, uid: int, indexes: list[int]) -> list[tuple[str, str, bytes]]:
    """The attachments of a forwarded message, from ONE download of it (not one per attachment), numbered like the
    reader lists them (`imap.part_at`: a forwarded mail inside it comes as its .eml)."""
    msg = imap._parse(imap.raw_message(acc, folder, uid))
    return [imap.part_at(msg, i) for i in indexes]


def take_forwarded(acc: dict, draft: dict) -> tuple[dict, list[tuple[str, str, bytes]]]:
    """The draft without its `forward` + the forwarded attachments, downloaded now: a message kept to be sent later
    (outbox) carries its own copies, the original may be filed or deleted by then."""
    _check_refs(draft)
    fwd = draft.get("forward") or None
    rest = {k: v for k, v in draft.items() if k != "forward"}
    if not (fwd and fwd.get("indexes")):
        return rest, []
    if len(fwd["indexes"]) > MAX_FORWARDED:
        raise MailError("limit", f"at most {MAX_FORWARDED} forwarded attachments per message "
                                 f"({len(fwd['indexes'])} chosen): remove some, or forward it in two messages")
    return rest, _forwarded(acc, str(fwd.get("folder") or "INBOX"), int(fwd["uid"]), [int(i) for i in fwd["indexes"]])


def _auto_sent(acc: dict) -> bool:
    h = (acc.get("smtp_host") or "").lower()
    return any(h == d or h.endswith("." + d) for d in AUTO_SENT)


class _Watch:
    """Tells whether the message itself went out: smtplib sends `data`, reads 354, then the whole message with its
    final "." in ONE `send`. `body` is True only once that write is complete: a failure after it says nothing about
    the result (the server may have queued it before the connection broke); a failure during it means the server
    never got the end of the message, so it was not sent.

    The message is written in chunks, each with the socket timeout: Python's timeout covers a whole `sendall`, so a
    25 MB attachment on a slow uplink timed out after 15 s although bytes kept flowing. The answer to the final "."
    then gets DATA_REPLY_S (a server may scan a big message before it answers)."""

    def __init__(self, s: smtplib.SMTP):
        self.data_cmd = self.writing = self.body = self.stopped = False
        real = s.send

        def watch(x):
            if self.stopped or self.body:               # the QUIT / RSET after the message is not the message
                return real(x)
            if self.data_cmd:
                return self._write(s, x)
            if (x if isinstance(x, str) else x.decode("ascii", "replace")).strip().lower() == "data":
                self.data_cmd = True
            return real(x)
        s.send = watch                                  # type: ignore[method-assign]

    def _write(self, s: smtplib.SMTP, x) -> None:
        data = x.encode(s.command_encoding) if isinstance(x, str) else bytes(x)
        sock = s.sock
        if sock is None:
            raise smtplib.SMTPServerDisconnected("please run connect() first")
        self.writing = True
        try:
            view = memoryview(data)
            for i in range(0, len(data), WRITE_CHUNK):
                sock.sendall(view[i:i + WRITE_CHUNK])
        except OSError as e:
            s.close()
            raise smtplib.SMTPServerDisconnected(f"{type(e).__name__} while sending the message: {e}") from None
        self.body = True                                # all of it, final "." included, is with the server
        with contextlib.suppress(OSError):
            from . import SMTP_TIMEOUT_S
            sock.settimeout(max(SMTP_TIMEOUT_S, DATA_REPLY_S))


WRITE_CHUNK = 64 * 1024     # each chunk gets the socket timeout: a stall, not a slow line, fails the send
DATA_REPLY_S = 60           # wait for the answer to the end of the message (RFC 5321 suggests up to 10 min)

UNKNOWN = ("the connection to the mail server broke after it received the message: it was probably sent. "
           "Check the Sent folder (or ask the recipient) before sending it again. The draft is kept.")


def send(acc: dict, draft: dict, files: list[tuple[str, str, bytes]] | None = None, contacts: bool = True,
         on_sent=None) -> dict:
    """Send through the SMTP server of the mailbox, file a copy in Sent, flag the replied message, drop the draft
    it came from. Returns {ok, message_id, sent_folder, recipients, to, cc, bcc}. contacts: the recipients become
    known contacts (approve_send "new") - only for what the owner sent or allowed, never for an agent's own send;
    the Reply-To of the mail answered never does by itself (it can be anyone's address).
    on_sent(status): called as soon as the SMTP server has the message ("sent", or "sent_unknown" just before that
    error), before the slow follow-ups (Sent copy...): the outbox records it there.
    MailError "sent_unknown": the connection broke or timed out after the whole message was handed over (it
    probably left): the daily count is kept, the draft too, and nothing must send it again blindly. Any answer of
    the server (554 spam, 552 too large, 5xx on MAIL / RCPT) and any failure while the message was still being
    written are "not sent": the count is given back."""
    from . import open_smtp
    msg, rcpts = build(acc, draft, files)
    if not contacts:                    # an agent's own send: other robots do not answer it (RFC 3834), nor ours
        msg["Auto-Submitted"] = "auto-replied" if _is_reply(draft) else "auto-generated"
    if not rcpts:
        raise MailError("invalid", "no recipient")
    if len(rcpts) > MAX_RECIPIENTS:
        raise MailError("limit", f"at most {MAX_RECIPIENTS} recipients per message: for newsletters or bulk sending "
                                 "use a service made for it (Resend...)")
    _take(acc["id"], len(rcpts))
    w: _Watch | None = None

    def cut(e: BaseException) -> MailError:
        """A disconnect or timeout: after the whole message = unknown (count kept), else nothing was sent."""
        if w is not None and w.body:
            log.warning("mail %s: %s after the message was sent (%s): result unknown", acc["id"], type(e).__name__, e)
            if on_sent:
                with contextlib.suppress(Exception):
                    on_sent("sent_unknown")
            return MailError("sent_unknown", UNKNOWN)
        _give_back(acc["id"], len(rcpts))
        if w is not None and w.writing:
            return MailError("connection", f"the connection to {acc['smtp_host']} broke or stalled while the message "
                                           f"was being sent ({e}): the server never got all of it, nothing was sent. "
                                           "You can try again (large attachments need a steady connection)")
        return MailError("connection", f"connection to {acc['smtp_host']} lost before the message was sent "
                                       f"({type(e).__name__}): nothing was sent, you can try again")
    try:
        s = open_smtp(acc["smtp_host"], int(acc["smtp_port"]), acc["smtp_tls"], acc["username"], imap._password(acc))
        try:
            out_msg, opts = _for_smtp(s, msg, rcpts)
            w = _Watch(s)
            refused = s.send_message(out_msg, to_addrs=rcpts, mail_options=opts)
        finally:
            if w is not None:
                w.stopped = True
            with contextlib.suppress(Exception):
                s.quit()
    # order matters: every smtplib error is an OSError (SMTPException subclasses it), so the server's answers come
    # before the disconnect / timeout branches
    except MailError:
        _give_back(acc["id"], len(rcpts))
        raise
    except smtplib.SMTPRecipientsRefused as e:
        _give_back(acc["id"], len(rcpts))
        raise MailError("refused", "every recipient was refused: " + ", ".join(e.recipients)) from None
    except smtplib.SMTPServerDisconnected as e:
        raise cut(e) from None
    except smtplib.SMTPNotSupportedError as e:         # raised before MAIL FROM: nothing went out
        _give_back(acc["id"], len(rcpts))
        if not all(a.isascii() for a in rcpts):
            raise MailError("smtp", "this mail server does not accept addresses with non-ASCII characters before "
                                    "the @ (no SMTPUTF8 support): nothing was sent") from None
        raise MailError("smtp", f"the mail server refused the message: {e}") from None
    except smtplib.SMTPException as e:                 # an answer of the server (SMTPResponseException...): not sent
        _give_back(acc["id"], len(rcpts))
        err = e.smtp_error.decode("utf-8", "replace") if isinstance(getattr(e, "smtp_error", None), bytes) else str(e)
        code = getattr(e, "smtp_code", None)
        raise MailError("smtp", f"the mail server refused the message: {f'{code} ' if code else ''}{err}") from None
    except OSError as e:                               # a socket error smtplib did not wrap (timeout, reset)
        raise cut(e) from None
    if on_sent:
        with contextlib.suppress(Exception):
            on_sent("sent")
    # the follow-ups never fail the send: the message is gone
    orig = _original(acc, draft)
    if contacts:
        skip = set(orig["reply_to"]) if orig else set(rcpts) if _is_reply(draft) else set()
        with contextlib.suppress(Exception):
            from . import store
            store.add_contacts(acc["id"], [r for r in rcpts if r not in skip])
    out: dict[str, Any] = {"ok": True, "message_id": msg["Message-ID"], "recipients": len(rcpts),
                           "refused": sorted(refused or {}), "sent_folder": None,
                           **{k: _addr_list(draft.get(k)) for k in ("to", "cc", "bcc")}}
    if not _auto_sent(acc):
        with contextlib.suppress(Exception):           # imaplib.IMAP4.error too: the message is gone
            out["sent_folder"] = imap.append(acc, "sent", msg.as_bytes(), "(\\Seen)")
    rep = draft.get("reply") or None
    with contextlib.suppress(Exception):
        target = (orig["folder"], orig["uid"]) if orig else (str(rep.get("folder") or "INBOX"), int(rep["uid"])) \
            if rep and rep.get("uid") else None
        if target:
            imap.act(acc, target[0], [target[1]], "answered")
    _drop_draft(acc, draft)
    return out


def _for_smtp(s: smtplib.SMTP, msg: EmailMessage, rcpts: list[str]) -> tuple[EmailMessage, tuple[str, ...]]:
    """A non-ASCII text goes as 8bit: announced with BODY=8BITMIME (RFC 6152) when the server takes it, else sent
    as quoted-printable (7bit), any other 8bit part in base64. Only the copy for SMTP changes: drafts and the Sent
    copy keep the message as built.
    An international message (SMTPUTF8) gets BODY=8BITMIME from smtplib itself."""
    if not any(p.get("content-transfer-encoding", "").lower() == "8bit" for p in msg.walk()):
        return msg, ()
    if not all(a.isascii() for a in rcpts + [email.utils.parseaddr(str(msg.get("from") or ""))[1]]):   # the address, not its name
        return msg, ()
    s.ehlo_or_helo_if_needed()
    if s.has_extn("8bitmime"):
        return msg, ("BODY=8BITMIME",)
    out = email.message_from_bytes(msg.as_bytes(), policy=msg.policy)
    for p in out.walk():
        if p.is_multipart() or p.get("content-transfer-encoding", "").lower() != "8bit":
            continue
        if p.get_content_maintype() != "text":                  # 8-bit bytes of a file (a forwarded .eml): base64
            _base64(p)
            continue
        try:
            p.set_content(p.get_content(), subtype=p.get_content_subtype(), cte="quoted-printable",
                          disposition=p.get_content_disposition(), filename=p.get_filename())
        except (LookupError, UnicodeError, ValueError):         # a charset Python does not know (a forwarded .eml)
            _base64(p)
    return out, ()


def _base64(p: EmailMessage) -> None:
    """The part's bytes as they are, in base64: its headers (charset...) unchanged, nothing 8-bit left."""
    data = p.get_payload(decode=True) or b""
    del p["content-transfer-encoding"]
    p["Content-Transfer-Encoding"] = "base64"
    p.set_payload(base64.encodebytes(data).decode("ascii"))


def _is_reply(draft: dict) -> bool:
    return bool((draft.get("reply") or {}).get("uid") or str(draft.get("in_reply_to") or "").strip())


def _original(acc: dict, draft: dict) -> dict | None:
    """The mail a reply answers: {folder, uid, from, reply_to (addresses other than From)}. From `reply` {folder,
    uid}, else found by its Message-ID (a reply saved as a draft and sent later). None when unknown."""
    if not _is_reply(draft):
        return None
    rep = draft.get("reply") or {}
    irt = str(draft.get("in_reply_to") or "").strip()
    try:
        with imap.session(acc) as m:
            if rep.get("uid"):
                folder, uid = str(rep.get("folder") or "INBOX"), int(rep["uid"])
                imap._select(m, folder, readonly=True)
            else:
                if not re.match(r"^<[^<>\s\"\\]+>$", irt):
                    return None
                folder, uid = "", 0
                for f in ("INBOX", imap._folder_of_role(m, "archive")):
                    if not f:
                        continue
                    imap._select(m, f, readonly=True)
                    typ, data = m.uid("SEARCH", "HEADER", "Message-ID", f'"{irt}"')
                    found = (data[0] or b"").split() if typ == "OK" and data else []
                    if found:
                        folder, uid = f, int(found[-1])
                        break
                if not uid:
                    return None
            typ, data = m.uid("FETCH", str(uid), "(BODY.PEEK[HEADER.FIELDS (FROM REPLY-TO)])")
            raw = next((x[1] for x in data or [] if isinstance(x, tuple)), None) if typ == "OK" else None
    except Exception:  # noqa: BLE001 - the message is gone: a follow-up only
        return None
    if raw is None:
        return None
    h = email.message_from_bytes(raw)
    sender = _bare(str(h.get("from") or ""))
    others = {a.lower() for _, a in email.utils.getaddresses([str(v) for v in h.get_all("reply-to") or []]) if a}
    return {"folder": folder, "uid": uid, "from": sender, "reply_to": others - {sender}}


def _drop_draft(acc: dict, draft: dict) -> None:
    d = draft.get("draft") or None
    if d and d.get("uid"):
        with contextlib.suppress(Exception):
            imap.drop(acc, str(d.get("folder") or ""), int(d["uid"]))


def save_draft(acc: dict, draft: dict, files: list[tuple[str, str, bytes]] | None = None) -> dict:
    """File the message in Drafts (replacing the previous version of the same draft). Returns {folder, uid}."""
    msg, _ = build(acc, draft, files)
    folder, uid = imap.append_draft(acc, msg.as_bytes())
    if not folder:
        raise MailError("no_folder", "this mailbox has no drafts folder")
    prev = draft.get("draft") or None
    # uid 0: the new copy was filed but not found again; the old one stays (its attachments are still read from it)
    if uid and prev and prev.get("uid") and not (prev.get("folder") == folder and int(prev["uid"]) == uid):
        _drop_draft(acc, draft)
    return {"folder": folder, "uid": uid}
