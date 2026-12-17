"""Messages an agent wrote that wait for the owner's OK (`approve_send`, access.py).

The message is filed in the mailbox's Drafts (the owner can open it on the E-mail page, change it and send it
there) and kept in <state>/mail/outbox/<id>/ (the draft fields + attachments) with a "to do" event in the
Notifications feed: Allow sends it through the mailbox's SMTP server, Refuse drops the draft, Open shows it on the
E-mail page. The same buttons on Telegram (feed alerts). ref of the event: `mailsend:<id>` (feed.HANDLERS).
"""
from __future__ import annotations

import contextlib
import fcntl
import hashlib
import logging
import os
import re
import secrets
import shutil
import threading
import time
import unicodedata
from pathlib import Path
from urllib.parse import quote

from .. import config
from . import store
from .imap import MailError

log = logging.getLogger("maxxing.mail")

KEEP_DAYS = 14
TEXT_SHOWN = 1500                                   # in the Notifications / Telegram card
TEXT_PAGE = 100_000                                 # on the mail page
SUBJECT_SHOWN, RCPTS_SHOWN, FILES_SHOWN = 200, 600, 400   # in the card: the text must keep its place under them
WAITING_MAX = 20                                    # messages of one agent waiting for the owner's OK at once


def _dir(oid: str) -> Path:
    return config.state_dir("mail") / "outbox" / oid


def _agent_name(path: str) -> str:
    try:
        from .. import agents
        return agents.load(path)["name"] or path.rsplit("/", 1)[-1]
    except Exception:  # noqa: BLE001
        return path.rsplit("/", 1)[-1]


def page_url(acc_id: str, folder: str | None, uid: int | None) -> str:
    q = f"/mail?account={quote(acc_id)}"
    if folder and uid:
        q += f"&folder={quote(folder)}&draft={int(uid)}"
    return q


@contextlib.contextmanager
def agent_lock(agent: str):
    """Held from the count of an agent's waiting messages to its new row (the Drafts save between is slow): two
    sends at once, from two processes, never pass WAITING_MAX together."""
    d = config.state_dir("mail") / "locks"
    d.mkdir(parents=True, exist_ok=True)
    fd = os.open(d / (hashlib.sha256(agent.encode("utf-8", "surrogatepass")).hexdigest()[:24] + ".lock"),
                 os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)


# bidi marks, embeddings, overrides, isolates and zero-width characters (imap._BIDI plus the invisible ones)
# Invisible on the card: every format (Cf: bidi, zero-width, tags U+E0000-E007F, soft hyphen...) and private-use (Co)
# character, plus the invisible marks and fillers of other categories (variation selectors, grapheme joiner, Hangul
# and Khmer fillers).
_INVISIBLE_EXTRA = re.compile(r"[\u034f\u115f\u1160\u17b4\u17b5\u3164\ufe00-\ufe0f\uffa0\U000e0100-\U000e01ef]")


def _is_hidden(c: str) -> bool:
    return unicodedata.category(c) in ("Cf", "Co", "Cs") or bool(_INVISIBLE_EXTRA.match(c))


def _has_hidden(s: str) -> bool:
    return any(_is_hidden(c) for c in s)


def _strip_hidden(s: str) -> str:
    return "".join(c for c in s if not _is_hidden(c))


def queue(acc: dict, agent: str, draft: dict, files: list[tuple[str, str, bytes]], why: str) -> dict:
    """File the agent's message in Drafts and ask the owner. -> {id, folder, uid, waiting: True}."""
    from . import send
    from .. import feed
    fwd = draft.get("forward") or {}
    # the forwarded attachments are copied now, like the uploaded ones: the original may be filed or deleted before
    # the owner allows it (a download at that time would fail every time)
    draft, forwarded = send.take_forwarded(acc, draft)
    saved = send.save_draft(acc, draft, files + forwarded)
    oid = "o_" + secrets.token_hex(6)
    d = _dir(oid)
    d.mkdir(parents=True, exist_ok=True)
    names = []
    for i, (name, ctype, data) in enumerate(files + forwarded):
        (d / f"{i}.bin").write_bytes(data)
        names.append({"name": name, "type": ctype, "size": len(data), **({"forwarded": True} if i >= len(files) else {})})
    data = {"draft": {k: v for k, v in draft.items() if k != "draft"}, "files": names, "saved": saved, "why": why}
    row = {"id": oid, "account": acc["id"], "agent": agent, "at": time.time(), "status": "waiting", "data": data}
    store.outbox_put(row)
    to = ", ".join((draft.get("to") or []) + (draft.get("cc") or []) + (draft.get("bcc") or []))
    subject = str(draft.get("subject") or "")
    text = str(draft.get("text") or "").strip()
    fnames = list(fwd.get("names") or [])
    fnames += [n["name"] for n in names[len(files):]][len(fnames):]
    shown = [n["name"] for n in names[:len(files)]] + [f"{x} (forwarded)" for x in fnames]
    listed = ", ".join(shown)
    # the subject and the recipients of a reply come from the incoming mail: a long one must not push the agent's
    # text out of the card while Send stays one tap away
    cut = len(text) > TEXT_SHOWN or len(to) > RCPTS_SHOWN or len(subject) > SUBJECT_SHOWN or len(listed) > FILES_SHOWN
    # bidi controls and invisible characters make the card read otherwise than what goes out ("facture\u202efdp.exe"
    # shows "facture exe.pdf", a reversed IBAN): they are taken out of the card and Send is never one tap away
    hidden = any(_has_hidden(s) for s in (to, subject, text, listed))
    to, subject, text, listed = (_strip_hidden(s) for s in (to, subject, text, listed))

    def short(s: str, n: int) -> str:
        return s if len(s) <= n else s[:n] + " [...]"
    if len(text) > TEXT_SHOWN:
        text = text[:TEXT_SHOWN] + " [...]"
    if cut:
        text += "\n\n(Longer than shown: open it to read it all before sending it.)"
    if hidden:
        text += "\n\n(Hidden or reversing characters were taken out of what is shown: open it to check it before " \
                "sending it.)"
    cut = cut or hidden
    body = f"From: {acc['address']}\nTo: {short(to, RCPTS_SHOWN)}\nSubject: {short(subject, SUBJECT_SHOWN)}\n"
    if shown:                                       # every file that goes out, the forwarded ones too
        body += f"Attachments ({len(shown)}): {short(listed, FILES_SHOWN)}\n"
    body += f"\n{text}"
    cut = cut or len(body) > feed.BODY_MAX
    ev = feed.post(f"{_agent_name(agent)} wants to send an e-mail", body, level="warning", source="mail",
                   url=page_url(acc["id"], saved.get("folder"), saved.get("uid")), ref=f"mailsend:{oid}",
                   agent=agent, actions=([] if cut else [{"id": "allow", "label": "Send", "style": "primary"}])
                   # a cut text is never sent in one tap: the owner reads it all first (the mail page sends it)
                   + [{"id": "deny", "label": "Refuse", "style": "danger"},
                      {"id": "open", "label": "Open", "style": "link"}])
    if ev:
        store.outbox_event(oid, ev["id"])
    return {"id": oid, "waiting": True, **saved}


def _files(oid: str, names: list[dict]) -> list[tuple[str, str, bytes]]:
    d = _dir(oid)
    return [(n["name"], n["type"], (d / f"{i}.bin").read_bytes()) for i, n in enumerate(names)]


def _end(row: dict, resolution: str) -> None:
    from .. import feed
    if row.get("event_id"):
        with contextlib.suppress(Exception):
            feed.update(int(row["event_id"]), resolve=True, resolution=resolution, read=True)
    with contextlib.suppress(OSError):
        shutil.rmtree(_dir(row["id"]))


def _post_agent(row: dict, text: str) -> None:
    with contextlib.suppress(Exception):
        from .. import agents
        if agents.exists(row["agent"]):
            agents.post(row["agent"], "note", text, status="mail")


def _mark(oid: str, status: str) -> None:
    """Written as soon as the SMTP server has the message (send.send `on_sent`), outside mail.db: if what follows
    fails (mail.db locked, the server stops during the Sent copy), `unstick` and `approve` read it and never offer
    the message again. "sent" or "sent_unknown"."""
    with contextlib.suppress(OSError):
        p = _dir(oid)
        p.mkdir(parents=True, exist_ok=True)
        (p / "result").write_text(status)


def _marked(oid: str) -> str | None:
    try:
        v = (_dir(oid) / "result").read_text().strip()
    except OSError:
        return None
    return v if v in ("sent", "sent_unknown") else None


def _finish(row: dict, status: str, by: str, done: bool = True) -> None:
    """The request of a message that went out (or probably did): every step on its own, none can undo the send.
    The files stay when the row could not be written, so the mark is still there for `unstick`."""
    oid, data = row["id"], row["data"]
    sent = status == "sent"
    note = (f"by {by}" if done else "the mail server had it before the send was interrupted") if sent \
        else "connection cut after the message was handed over: check the Sent folder"
    try:
        store.outbox_set(oid, status, note)
        saved = True
    except Exception:  # noqa: BLE001
        log.exception("mail outbox %s: %s but its row could not be written", oid, status)
        saved = False
    resolution = "Sent" if sent else "Probably sent (connection cut): check the Sent folder"
    if saved:
        _end(row, resolution)
    elif row.get("event_id"):                       # at least no Send button left
        from .. import feed
        with contextlib.suppress(Exception):
            feed.update(int(row["event_id"]), resolve=True, resolution=resolution, read=True)
    if not done:
        return
    try:
        _note_sent(row["account"], row["agent"], data["draft"], "sent",
                   f"approved ({by})" if sent else f"approved ({by}), result unknown")
    except Exception:  # noqa: BLE001
        log.exception("mail outbox %s: note of the sent message", oid)
    subject = data["draft"].get("subject") or ""
    _post_agent(row, f"E-mail \"{subject}\" sent (the owner allowed it)." if sent else
                f"E-mail \"{subject}\": the connection to the mail server broke after it received the message, it "
                "was probably sent. Do not send it again.")


def approve(oid: str, by: str = "web") -> dict:
    """Send the waiting message (once). The draft it came from is dropped by the send."""
    row = store.outbox_get(oid)
    if not row:
        raise MailError("not_found", "no such message waiting")
    if row["status"] != "waiting":
        return row
    if len(str(row["data"]["draft"].get("text") or "")) > TEXT_PAGE:    # no screen shows it all: the owner never read it
        raise MailError("too_long", "this message is longer than the E-mail page shows: open its draft to read it all "
                        "and send it from there")
    if not store.outbox_claim(oid, "sending"):
        return store.outbox_get(oid) or row
    with _sending_lock:
        _sending.add(oid)
    try:
        return _approve(oid, row, by)
    finally:
        with _sending_lock:
            _sending.discard(oid)


def _approve(oid: str, row: dict, by: str) -> dict:
    from . import get_account, send
    row = store.outbox_get(oid) or row                  # as claimed: the owner may have just changed the draft
    data = row["data"]
    done = _marked(oid)
    if done:                            # it already went out (a row left behind by an older version): never again
        _finish(row, done, by, done=False)
        return {**row, "status": done}
    if data.get("changed"):                 # the owner rewrote it on the E-mail page: the agent's copy never goes
        store.outbox_set(oid, "waiting", "changed by the owner")
        raise MailError("changed", "the owner changed this message on the E-mail page: send it from there")
    saved = data.get("saved") or {}
    try:
        acc = get_account(row["account"])
        gone = bool(saved.get("uid")) and imap_gone(acc, saved)    # deleted from Drafts (another mail app)
        if not gone:
            res = send.send(acc, {**data["draft"], "draft": saved or None},
                            _files(oid, data.get("files") or []),      # allowed by the owner: contacts
                            on_sent=lambda status: _mark(oid, status))
    except MailError as e:
        if e.code != "sent_unknown":
            store.outbox_set(oid, "waiting", e.message)                 # surely not sent: try again
            raise
        # handed to the mail server, then the connection broke: probably sent. Never offered again as "Send" (that
        # would send it twice); the draft stays in Drafts for the owner to send by hand after checking
        _finish(row, "sent_unknown", by)
        raise
    except BaseException as e:
        if _marked(oid):                    # it went out, then the follow-ups broke (or the thread was stopped)
            _finish(row, _marked(oid) or "sent", by)
            raise
        store.outbox_set(oid, "waiting", getattr(e, "message", None) or str(e) or type(e).__name__)  # try again
        raise
    if gone:
        store.outbox_set(oid, "deleted", "the draft was deleted")
        _end(row, "Draft deleted")
        raise MailError("not_found", "the draft was deleted from the mailbox: nothing was sent")
    _finish(row, "sent", by)
    return {**row, "status": "sent", "result": res}


def deny(oid: str, by: str = "web") -> dict:
    """Refuse the waiting message: its draft is dropped, nothing is sent."""
    from . import get_account, send
    row = store.outbox_get(oid)
    if not row:
        raise MailError("not_found", "no such message waiting")
    if not store.outbox_claim(oid, "refused", f"by {by}"):
        return store.outbox_get(oid) or row
    with contextlib.suppress(Exception):
        send._drop_draft(get_account(row["account"]), {"draft": row["data"].get("saved")})
    _end(row, "Refused")
    _post_agent(row, f"E-mail \"{row['data']['draft'].get('subject') or ''}\" refused by the owner: not sent.")
    return {**row, "status": "refused"}


def feed_action(oid: str, action: str, by: str, ev: dict) -> None:
    """A button of the event (web or Telegram): allow / deny. Open only shows the draft."""
    from .. import feed
    from . import enabled
    if action in ("allow", "deny") and not enabled():
        raise feed.FeedError(409, "mail_off", "The E-mail page is switched off (Settings -> Features)")
    try:
        if action in ("allow", "deny"):     # IMAP / SMTP work: on the mail pool, like the E-mail page's own calls
            fn = approve if action == "allow" else deny
            try:
                from ..api.mail import run_on_pool
            except Exception:  # noqa: BLE001 - no web part loaded (a script): in place
                fn(oid, by)
            else:
                run_on_pool(fn, oid, by)
    except MailError as e:                  # shown on the button that was clicked; the request stays open
        raise feed.FeedError(424 if e.code in ("smtp", "unreachable", "tls", "connection", "imap") else 409,
                             e.code, e.message) from None


def imap_gone(acc: dict, saved: dict) -> bool:
    """True only when the drafts folder answers and the draft is not in it (an IMAP error says nothing)."""
    from . import imap
    try:
        return not imap.has(acc, str(saved.get("folder") or ""), int(saved["uid"]))
    except Exception:  # noqa: BLE001
        return False


def draft_saved(acc_id: str, old: dict, new: dict) -> None:
    """The owner saved a new version of a waiting draft on the E-mail page: the request follows the new copy (so
    sending or deleting it there still ends it), and Allow no longer sends the agent's version. A new copy filed but
    not found again (uid 0): the old one stays in Drafts and the request keeps pointing at it."""
    for row in store.outbox_list("waiting", acc_id):
        saved = row["data"].get("saved") or {}
        if saved.get("folder") == old.get("folder") and int(saved.get("uid") or 0) == int(old.get("uid") or 0):
            follow = {"folder": new.get("folder"), "uid": new.get("uid")} if new.get("uid") else saved
            data = {**row["data"], "saved": follow, "changed": True}
            if store.outbox_data(row["id"], data) and row.get("event_id"):
                from .. import feed
                with contextlib.suppress(Exception):
                    feed.update(int(row["event_id"]), resolve=True, read=True,
                                resolution="Changed on the E-mail page: send it from there")


def draft_hold(acc_id: str, folder: str, uid: int) -> list[dict]:
    """The owner sends a waiting draft from the E-mail page: its requests are held ("sending") during the send, so
    Allow in the notification never sends it a second time. Then draft_done(..., held) or draft_release(held)."""
    held = []
    for row in store.outbox_list("waiting", acc_id):
        saved = row["data"].get("saved") or {}
        if saved.get("folder") == folder and int(saved.get("uid") or 0) == int(uid) \
                and store.outbox_claim(row["id"], "sending", "sending from the E-mail page"):
            held.append(row)
    with _sending_lock:
        _sending.update(r["id"] for r in held)
    return held


def draft_release(held: list[dict]) -> None:
    """The send from the E-mail page failed: the held requests wait again."""
    for row in held:
        store.outbox_set(row["id"], "waiting", row.get("note") or "")
    with _sending_lock:
        _sending.difference_update(r["id"] for r in held)


def draft_done(acc_id: str, folder: str, uid: int, how: str, held: list[dict] | None = None) -> None:
    """The owner sent (or deleted) a waiting draft from the E-mail page: its request ends there. how: "sent",
    "sent_unknown" (the connection broke after the message: probably sent, never offered again) or "deleted".
    held: the requests draft_hold took for this send."""
    def end(row: dict) -> None:
        _end(row, {"sent": "Sent from the E-mail page",
                   "sent_unknown": "Probably sent from the E-mail page (connection cut): check the Sent folder"}
             .get(how, "Draft deleted"))
        if how == "sent":
            _note_sent(acc_id, row["agent"], row["data"]["draft"], "sent", "changed by the owner")
    for row in held or []:
        store.outbox_set(row["id"], how, "from the E-mail page")
        end(row)
    with _sending_lock:
        _sending.difference_update(r["id"] for r in held or [])
    for row in store.outbox_list("waiting", acc_id):
        saved = row["data"].get("saved") or {}
        if saved.get("folder") == folder and int(saved.get("uid") or 0) == int(uid):
            if store.outbox_claim(row["id"], how, "from the E-mail page"):
                end(row)


def _note_sent(acc_id: str, agent: str, draft: dict, what: str, detail: str) -> None:
    rep = draft.get("reply") or {}
    if draft.get("in_reply_to"):
        store.note(acc_id, store.mkey(draft["in_reply_to"]), agent, "replied" if what == "sent" else what, detail)
    elif rep.get("uid"):
        store.note(acc_id, store.mkey(None, rep.get("folder") or "INBOX", int(rep["uid"])), agent, what, detail)


def pending(acc_id: str | None = None) -> list[dict]:
    out = []
    for r in store.outbox_list("waiting", acc_id):
        d = r["data"]["draft"]
        out.append({"id": r["id"], "account": r["account"], "agent": r["agent"], "agent_name": _agent_name(r["agent"]),
                    "at": r["at"], "to": d.get("to") or [], "cc": d.get("cc") or [], "bcc": d.get("bcc") or [], "subject": d.get("subject") or "",
                    # the whole text: the owner sends what they read (a cut one is never sent from here)
                    "text": str(d.get("text") or "")[:TEXT_PAGE], "text_cut": len(str(d.get("text") or "")) > TEXT_PAGE,
                    "files": r["data"].get("files") or [],
                    "draft": r["data"].get("saved") or None, "why": r["data"].get("why") or "",
                    "event_id": r.get("event_id"), "note": r.get("note") or ""})
    return out


STUCK_S = 600
# sends running in this process: a slow one (25 MB on a slow uplink, a server scanning it) can pass STUCK_S, and
# `unstick` must not offer it again while it is still going (a second Allow would send it twice)
_sending: set[str] = set()
_sending_lock = threading.Lock()


def unstick() -> int:
    """A send cut in the middle (the server stopped): the message waits again, with a note to look in Sent first.
    One the SMTP server had already taken (its `result` mark) ends as sent / sent_unknown instead: never offered
    again."""
    with store.conn() as c:
        stuck = [r[0] for r in c.execute("SELECT id FROM outbox WHERE status='sending' AND done_at<?",
                                         (time.time() - STUCK_S,))]
    with _sending_lock:
        stuck = [oid for oid in stuck if oid not in _sending]
    n = 0
    for oid in stuck:
        done = _marked(oid)
        if done:
            row = store.outbox_get(oid)
            if row and row["status"] == "sending":
                _finish(row, done, "", done=False)
            continue
        with store.conn() as c:
            n += c.execute("UPDATE outbox SET status='waiting', note=? WHERE id=? AND status='sending' AND done_at<?",
                           ("interrupted while sending: check the Sent folder before sending it again", oid,
                            time.time() - STUCK_S)).rowcount
    return n


def forget(acc_id: str) -> None:
    """The mailbox is removed: its waiting messages end, their files go."""
    for row in store.outbox_list(None, acc_id, limit=10_000):
        if row["status"] in ("waiting", "sending"):
            store.outbox_set(row["id"], "refused", "mailbox removed")
            _end(row, "Mailbox removed")
        else:
            with contextlib.suppress(OSError):
                shutil.rmtree(_dir(row["id"]))


def tidy() -> None:
    """Old decided rows and their files go; old notes and contacts too (store.prune)."""
    with contextlib.suppress(Exception):
        store.prune()
    cutoff = time.time() - KEEP_DAYS * 86400
    with store.conn() as c:
        old = [r[0] for r in c.execute("SELECT id FROM outbox WHERE status!='waiting' AND COALESCE(done_at, at)<?",
                                       (cutoff,))]
        c.execute("DELETE FROM outbox WHERE status!='waiting' AND COALESCE(done_at, at)<?", (cutoff,))
    for oid in old:
        with contextlib.suppress(OSError):
            shutil.rmtree(_dir(oid))

