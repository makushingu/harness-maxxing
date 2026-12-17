"""Agents and the E-mail page: an agent's `mail` setting (mail/access.py), `maxxing mail` in an agent turn, the
check of the mailboxes and its trigger (mail/poll.py), messages waiting for the owner's OK (mail/outbox.py),
"seen by" (mail/store.py).

IMAP is faked here; with MAXXING_TEST_IMAP=host:port:user:password (a plain-text IMAP server, e.g. a local Dovecot)
test_real_imap_check_and_senders also runs against a real server.
"""
from __future__ import annotations

import contextlib
import email
import email.policy
import os
import time

import pytest

from fake_smtp import FakeSMTP
from maxxing import agents, cmd_mail, config, feed, mail
from maxxing.mail import access, imap, outbox, poll, send, store
from test_agents import A, _create
from test_agents import _on as _agents_on

PW = "pässword"
AR_OK = "mx.example.net; dkim=pass header.d=stripe.com header.s=s1; spf=pass smtp.mailfrom=bounce@stripe.com"


def _mail_on():
    c = config.load_config()
    c.update({"mail_page": True, "agents_page": True})
    config.save_config(c)


def _msg(sender: str, subject: str = "Hello", ar: list[str] | None = None) -> email.message.EmailMessage:
    m = email.message.EmailMessage()
    for h in ar or []:
        m["Authentication-Results"] = h
    m["From"], m["To"], m["Subject"] = sender, "me@example.com", subject
    m.set_content("body")
    return m


# ---------------------------------------------------------------- access.py

def test_grants_are_cleaned_and_strict_refuses_bad_values():
    g = access.clean_grants([{"account": "me-example", "senders": ["Stripe.com", "@acme.io", "bob@x.org"]},
                             {"account": "me-example"}, "junk", {"account": "BAD ID!"}])
    assert g == [{"account": "me-example", "rights": ["read", "draft"], "approve_send": "always", "trigger": None,
                  "senders": ["*@stripe.com", "*@acme.io", "bob@x.org"]}]
    for bad in ([{"account": "a", "rights": ["fly"]}], [{"account": "a", "approve_send": "maybe"}],
                [{"account": "a", "senders": ["not an address"]}]):
        with pytest.raises(access.AccessError):
            access.clean_grants(bad, strict=True)
    t = access.clean_grants([{"account": "a", "trigger": {"folder": "", "subject": "  Invoice  "}}])[0]["trigger"]
    assert t == {"enabled": True, "folder": "INBOX", "subject": "Invoice", "senders": [], "prompt": ""}
    assert agents.clean({})["mail"] == []                      # nothing by default


def test_strict_grants_refuse_rights_or_trigger_of_the_wrong_type():
    for bad in ([{"account": "a", "rights": "read,move"}], [{"account": "a", "trigger": True}]):
        with pytest.raises(access.AccessError):
            access.clean_grants(bad, strict=True)
    g = access.clean_grants([{"account": "a", "rights": "read,move", "trigger": True}])[0]
    assert g["rights"] == ["read", "draft"] and g["trigger"] is None      # not strict: the old fallback


def test_a_trigger_switched_off_with_a_wrong_type_stays_off():
    for off in ("false", 0, "", []):
        with pytest.raises(access.AccessError):
            access.clean_grants([{"account": "a", "trigger": {"enabled": off}}], strict=True)
        assert access.clean_grants([{"account": "a", "trigger": {"enabled": off}}])[0]["trigger"]["enabled"] is False
    for on, want in ((None, True), (True, True), (False, False)):
        g = access.clean_grants([{"account": "a", "trigger": {"enabled": on}}], strict=True)[0]
        assert g["trigger"]["enabled"] is want


def test_a_star_glued_to_a_domain_never_opens_other_domains():
    g = access.clean_grants([{"account": "a", "rights": ["read", "send"], "senders": ["*stripe.com"]}])[0]
    assert g["senders"] == ["*@stripe.com", "*@*.stripe.com"]
    assert access.sender_ok(g, "billing@stripe.com", True) and access.sender_ok(g, "x@eu.stripe.com", True)
    assert not access.sender_ok(g, "a@evilstripe.com", True)
    assert access.recipients_ok(g, ["a@evilstripe.com"]) == ["a@evilstripe.com"]
    for bad in ("*@stripe.*", "*@str*pe.com", "*@*"):
        with pytest.raises(access.AccessError):
            access.clean_grants([{"account": "a", "senders": [bad]}], strict=True)
        assert access.clean_grants([{"account": "a", "senders": [bad]}])[0]["senders"] == [access.NO_SENDER]


def test_a_wildcard_over_a_public_suffix_is_refused():
    for bad in (["*co.uk"], ["*@*.co.uk"], ["*@*.com.au"], ["*.com"], ["*@*.github.io"]):
        with pytest.raises(access.AccessError):
            access.clean_grants([{"account": "a", "senders": bad}], strict=True)
    g = access.clean_grants([{"account": "a", "rights": ["read"], "senders": ["*@*.co.uk"]}])[0]
    assert g["senders"] == [access.NO_SENDER] and not access.sender_ok(g, "x@evil.co.uk", True)
    ok = access.clean_grants([{"account": "a", "senders": ["*bbc.co.uk", "*@*.stripe.com"]}], strict=True)[0]
    assert ok["senders"] == ["*@bbc.co.uk", "*@*.bbc.co.uk", "*@*.stripe.com"]


def test_hand_written_senders_that_are_all_invalid_do_not_open_the_mailbox():
    for senders in (["jürgen@müller.de"], ["not an address", "x@*"], "client@example.com"):
        g = access.clean_grants([{"account": "a", "rights": ["read", "send"], "senders": senders,
                                  "trigger": {"senders": senders}}])[0]
        assert not access.sender_ok(g, "evil@attacker.com", True), senders
        assert access.recipients_ok(g, ["evil@attacker.com"]) == ["evil@attacker.com"], senders
        assert g["trigger"]["senders"] == g["senders"] == [access.NO_SENDER]
    g = access.clean_grants([{"account": "a", "senders": ["", "  "]}])[0]
    assert g["senders"] == [] and access.sender_ok(g, "anyone@example.com", False)
    with pytest.raises(access.AccessError):
        access.clean_grants([{"account": "a", "senders": "client@example.com"}], strict=True)


def test_a_save_with_too_many_senders_is_refused_not_cut():
    many = [f"user{i}@example.com" for i in range(access.MAX_SENDERS + 10)]
    for grant in ({"account": "a", "senders": many}, {"account": "a", "trigger": {"senders": many}}):
        with pytest.raises(access.AccessError):
            access.clean_grants([grant], strict=True)
    g = access.clean_grants([{"account": "a", "senders": many}])[0]  # a damaged file is still read
    assert len(g["senders"]) == access.MAX_SENDERS
    ok = access.clean_grants([{"account": "a", "senders": many[:access.MAX_SENDERS]}], strict=True)[0]
    assert len(ok["senders"]) == access.MAX_SENDERS


def test_only_the_providers_top_header_proves_the_sender():
    trusted = access.trusted_servers({"imap_host": "imap.example.net", "smtp_host": "smtp.example.net"})
    ok = _msg("billing@stripe.com", ar=[AR_OK])
    assert access.verified(access.top_result(ok), "billing@stripe.com", trusted)
    assert access.verified(access.top_result(ok), "billing@news.stripe.com", trusted)          # aligned subdomain
    assert not access.verified(access.top_result(ok), "boss@acme.io", trusted)                 # another domain
    # a header written by the sender below the provider's: the top one (a fail) is what counts
    forged = _msg("billing@stripe.com", ar=["mx.example.net; dkim=fail header.d=stripe.com; spf=softfail", AR_OK])
    assert not access.verified(access.top_result(forged), "billing@stripe.com", trusted)
    # no header of the provider: one claiming another server is not trusted
    other = _msg("billing@stripe.com", ar=["mx.attacker.test; dkim=pass header.d=stripe.com"])
    assert not access.verified(access.top_result(other), "billing@stripe.com", trusted)
    assert not access.verified("", "billing@stripe.com", trusted)
    dmarc = "mx.google.com; dmarc=pass (p=REJECT) header.from=stripe.com; dkim=pass header.i=@other.example"
    assert access.verified(dmarc, "a@stripe.com", access.trusted_servers({"imap_host": "imap.gmail.com"}))
    assert access.sender_ok({"senders": ["*@stripe.com"]}, "a@stripe.com", True)
    assert not access.sender_ok({"senders": ["*@stripe.com"]}, "a@stripe.com", False)
    assert access.sender_ok({"senders": []}, "anyone@x.org", False)
    assert access.recipients_ok({"senders": ["*@stripe.com", "bob@x.org"]}, ["a@stripe.com", "bob@x.org", "c@x.org"]) == ["c@x.org"]


# ---------------------------------------------------------------- fixtures

@pytest.fixture
def smtp():
    s = FakeSMTP("me@example.com", PW).start()
    yield s
    s.stop()


@pytest.fixture
def box(client, topic, smtp, monkeypatch):
    """A mailbox with a faked IMAP side holding INBOX messages {uid: row}, and the agent `writer` of acme/blog."""
    _mail_on()
    monkeypatch.setattr(mail, "open_imap", lambda *a, **k: type("M", (), {"logout": lambda self: None})())
    a, _ = mail.add_account({"address": "me@example.com", "imap_host": "imap.example.net", "imap_port": 993,
                             "imap_tls": "ssl", "smtp_host": "127.0.0.1", "smtp_port": smtp.port, "smtp_tls": "none"}, PW)
    rows = {
        1: {"uid": 1, "from": {"name": "Stripe", "email": "billing@stripe.com"}, "to": [], "subject": "Invoice 12",
            "date": time.time(), "seen": False, "flagged": False, "answered": False, "size": 10, "attachments": True,
            "message_id": "<m1@stripe.com>", "from_verified": True},
        2: {"uid": 2, "from": {"name": "", "email": "billing@stripe.com"}, "to": [], "subject": "Forged",
            "date": time.time(), "seen": False, "flagged": False, "answered": False, "size": 10, "attachments": False,
            "message_id": "<m2@evil>", "from_verified": False},
        3: {"uid": 3, "from": {"name": "Bob", "email": "bob@x.org"}, "to": [], "subject": "Hi",
            "date": time.time(), "seen": False, "flagged": False, "answered": False, "size": 10, "attachments": False,
            "message_id": "<m3@x.org>", "from_verified": True},
    }
    state = {"rows": rows, "marked": [], "acts": [], "drafts": [], "gone": set()}
    monkeypatch.setattr(imap, "has", lambda acc, folder, uid: uid not in state["gone"])
    monkeypatch.setattr(imap, "summaries", lambda acc, folder, uids: [dict(rows[u]) for u in uids if u in rows])

    def message(acc, folder, uid, mark_seen=True):
        if uid not in rows:
            raise imap.MailError("not_found", "gone")
        state["marked"].append(mark_seen)
        r = rows[uid]
        return {**r, "folder": folder, "cc": [], "reply_to": [], "bcc": [], "in_reply_to": "", "references": "",
                "text": f"text of {uid}", "html": None, "attachments": [], "remote_images": False}
    monkeypatch.setattr(imap, "message", message)
    monkeypatch.setattr(imap, "excerpt", lambda acc, folder, uid, limit=0: message(acc, folder, uid, mark_seen=False))
    monkeypatch.setattr(imap, "excerpts", lambda acc, folder, uids, limit=0: {u: imap.excerpt(acc, folder, u) for u in uids
                                                                              if u in rows})

    def messages(acc, folder="INBOX", page=0, size=50, q=None, unread=False, flagged=False, senders=None):
        got = [dict(r) for r in rows.values() if access.sender_ok({"senders": senders or []}, r["from"]["email"], r["from_verified"])]
        return {"folder": folder, "total": len(got), "exists": len(rows), "page": 0, "size": size, "messages": got}
    monkeypatch.setattr(imap, "messages", messages)
    monkeypatch.setattr(imap, "act", lambda acc, folder, uids, action, target=None: state["acts"].append((uids, action, target)) or {"ok": True, "moved_to": target})
    monkeypatch.setattr(imap, "append", lambda *a, **k: "Sent")
    monkeypatch.setattr(send, "_original", lambda acc, draft: {      # the mail a reply answers (no Reply-To here)
        "folder": "INBOX", "uid": int(draft["reply"]["uid"]), "from": rows[int(draft["reply"]["uid"])]["from"]["email"],
        "reply_to": set()} if (draft.get("reply") or {}).get("uid") in rows else None)

    def append_draft(acc, raw):
        state["drafts"].append(raw)
        return "Drafts", 100 + len(state["drafts"])
    monkeypatch.setattr(imap, "append_draft", append_draft)
    monkeypatch.setattr(imap, "drop", lambda acc, folder, uid: state["acts"].append(([uid], "drop", folder)))
    _agents_on(client)
    _create(client)
    state["acc"] = a
    return state


def _grant(client, **g):
    r = client.patch("/api/agents/acme/blog/writer", json={"mail": [{"account": "me-example", **g}]})
    assert r.status_code == 200, r.text
    return r.json()["mail"][0]


def _as_agent(monkeypatch, path=A):
    from maxxing import agent_guard
    monkeypatch.setattr(agent_guard, "agent_turn", lambda: {"path": path, "depth": 0, "tampered": False})


def _cli(capsys, *argv, stdin: str | None = None, monkeypatch=None) -> tuple[int, str, str]:
    import io
    import sys
    from maxxing import cli
    if stdin is not None:
        monkeypatch.setattr(sys, "stdin", io.StringIO(stdin))
    code = cli.main(["mail", *argv])
    o = capsys.readouterr()
    return code, o.out, o.err


# ---------------------------------------------------------------- the agent's setting and maxxing mail

def test_the_mail_setting_names_mailboxes_of_the_page(client, box):
    r = client.patch("/api/agents/acme/blog/writer", json={"mail": [{"account": "nope"}]})
    assert r.status_code == 400 and "bad_mail" in r.text
    for acc in (["me-example"], {"a": 1}, 3):
        r = client.patch("/api/agents/acme/blog/writer", json={"mail": [{"account": acc}]})
        assert r.status_code == 400 and "bad_mail" in r.text            # was a 500 (unhashable list)
    r = client.patch("/api/agents/acme/blog/writer", json={"mail": [{"account": "me-example", "rights": ["fly"]}]})
    assert r.status_code == 400
    g = _grant(client, rights=["read", "send"], approve_send="new")
    assert g["rights"] == ["read", "send"] and g["approve_send"] == "new"
    accs = client.get("/api/mail/accounts").json()
    assert accs[0]["agents"][0]["agent"] == A and accs[0]["poll_min"] == 10


def test_an_agent_without_the_mailbox_sees_nothing(client, box, monkeypatch, capsys):
    _as_agent(monkeypatch)
    code, out, err = _cli(capsys, "list")
    assert code == 1 and "no mailbox" in err
    code, out, err = _cli(capsys, "add", "x@example.com", stdin="pw", monkeypatch=monkeypatch)
    assert code == 1 and "never adds a mailbox" in err


def test_rights_and_senders_limit_the_cli(client, box, monkeypatch, capsys):
    _grant(client, rights=["read"], senders=["*@stripe.com"])
    _as_agent(monkeypatch)
    code, out, _ = _cli(capsys, "list")
    assert code == 0 and "Invoice 12" in out and "Forged" not in out and "Hi" not in out   # unchecked sender hidden
    code, out, _ = _cli(capsys, "read", "1")
    assert code == 0 and "text of 1" in out and box["marked"] == [False]                  # never marked read
    assert _cli(capsys, "read", "2")[0] == 1                                              # forged: not found
    assert _cli(capsys, "read", "3")[0] == 1                                              # not on the list
    code, _, err = _cli(capsys, "archive", "1")
    assert code == 1 and "may not file" in err and not box["acts"]
    code, _, err = _cli(capsys, "write", "--to", "bob@x.org", "-s", "x", stdin="hi", monkeypatch=monkeypatch)
    assert code == 1 and "may not write drafts" in err
    seen = store.seen_by("me-example", ["<m1@stripe.com>"])["<m1@stripe.com>"]
    assert seen[0]["agent"] == A and seen[0]["what"] == "read"


def test_moves_marks_and_files(client, box, monkeypatch, capsys, mx):
    _grant(client, rights=["read", "move", "mark", "draft"])
    _as_agent(monkeypatch)
    assert _cli(capsys, "move", "1", "--to", "Invoices")[0] == 0
    assert _cli(capsys, "seen", "3")[0] == 0
    assert box["acts"] == [([1], "move", "Invoices"), ([3], "seen", None)]
    got = store.seen_by("me-example", ["<m1@stripe.com>", "<m3@x.org>"])
    assert got["<m1@stripe.com>"][0]["what"] == "filed" and got["<m1@stripe.com>"][0]["detail"] == "Invoices"
    assert got["<m3@x.org>"][0]["what"] == "marked read"
    # attachments are saved in the agent's own folder only; files attached come from its topic
    code, _, err = _cli(capsys, "attachment", "1", "0", "/tmp/x.pdf")
    assert code == 1 and "own folder" in err
    secret = mx["tmp"] / "secret.txt"
    secret.write_text("s")
    code, _, err = _cli(capsys, "write", "--to", "bob@x.org", "--attach", str(secret), stdin="hi", monkeypatch=monkeypatch)
    assert code == 1 and "files of its topic" in err
    ok = mx["ws"] / "projects/acme/topics/blog/notes.txt"
    ok.write_text("n")
    code, out, _ = _cli(capsys, "write", "--to", "bob@x.org", "--attach", str(ok), "-s", "S", stdin="hi", monkeypatch=monkeypatch)
    assert code == 0 and "draft saved" in out and len(box["drafts"]) == 1


def test_sending_waits_for_the_owner_then_goes(client, box, monkeypatch, capsys, smtp):
    _grant(client, rights=["read", "send"], approve_send="always")
    _as_agent(monkeypatch)
    code, out, _ = _cli(capsys, "write", "--reply", "3", stdin="Thanks!", monkeypatch=monkeypatch)
    assert code == 1                                                    # no draft right: --send only
    code, out, _ = _cli(capsys, "write", "--reply", "3", "--send", stdin="Thanks!", monkeypatch=monkeypatch)
    assert code == 0 and "waits for the owner's OK" in out and not smtp.messages
    [w] = outbox.pending()
    assert w["agent"] == A and w["to"] == ["Bob <bob@x.org>"] and w["draft"] == {"folder": "Drafts", "uid": 101}
    ev = feed.find(f"mailsend:{w['id']}")
    assert ev and {a["id"] for a in ev["actions"]} == {"allow", "deny", "open"} and ev["level"] == "warning"
    assert ev["url"] == "/mail?account=me-example&folder=Drafts&draft=101"
    r = client.post(f"/api/feed/{ev['id']}/act/allow")
    assert r.status_code == 200, r.text
    assert len(smtp.messages) == 1 and smtp.messages[0]["to"] == ["bob@x.org"]
    assert ([101], "drop", "Drafts") in box["acts"] and not outbox.pending()
    assert feed.get(ev["id"])["resolution"] == "Sent"
    client.post(f"/api/feed/{ev['id']}/act/allow")                      # a second click sends nothing
    assert len(smtp.messages) == 1
    assert store.seen_by("me-example", ["<m3@x.org>"])["<m3@x.org>"][-1]["what"] == "replied"


def test_approve_new_sends_alone_to_people_the_owner_wrote_to(client, box, monkeypatch, capsys, smtp):
    _grant(client, rights=["read", "send"], approve_send="new")
    store.remember("me-example", "INBOX", [box["rows"][3]])            # bob wrote: anyone can write first
    _as_agent(monkeypatch)
    code, out, _ = _cli(capsys, "write", "--reply", "3", "--send", stdin="ok", monkeypatch=monkeypatch)
    assert code == 0 and "new recipient: bob@x.org" in out and not smtp.messages
    [w] = outbox.pending()
    assert client.post(f"/api/mail/outbox/{w['id']}/send").json()["status"] == "sent"     # the owner allows it...
    assert len(smtp.messages) == 1 and store.unknown("me-example", ["bob@x.org"]) == []   # ...bob is known now
    assert _cli(capsys, "write", "--to", "bob@x.org", "-s", "Again", "--send", stdin="x", monkeypatch=monkeypatch)[0] == 0
    assert len(smtp.messages) == 2                                      # alone this time
    code, out, _ = _cli(capsys, "write", "--to", "new@y.org", "-s", "Hello", "--send", stdin="x", monkeypatch=monkeypatch)
    assert code == 0 and "new recipient: new@y.org" in out and len(smtp.messages) == 2
    [w] = outbox.pending()
    assert client.post(f"/api/mail/outbox/{w['id']}/deny").json()["status"] == "refused"
    assert store.unknown("me-example", ["new@y.org"]) == ["new@y.org"]


def test_an_agent_sending_alone_makes_no_contact(client, box, monkeypatch, capsys, smtp):
    _grant(client, rights=["read", "send"], approve_send="never")
    _as_agent(monkeypatch)
    assert _cli(capsys, "write", "--to", "eve@z.org", "-s", "S", "--send", stdin="x", monkeypatch=monkeypatch)[0] == 0
    assert len(smtp.messages) == 1 and store.unknown("me-example", ["eve@z.org"]) == ["eve@z.org"]
    assert b"\nAuto-Submitted: auto-generated" in smtp.messages[0]["data"].replace(b"\r\n", b"\n")   # robots: no reply


def test_senders_also_limit_the_recipients(client, box, monkeypatch, capsys, smtp):
    _grant(client, rights=["read", "draft", "send"], approve_send="never", senders=["bob@x.org"])
    _as_agent(monkeypatch)
    code, _, err = _cli(capsys, "write", "--to", "eve@z.org", "--send", stdin="x", monkeypatch=monkeypatch)
    assert code == 1 and "only writes to bob@x.org" in err
    assert _cli(capsys, "write", "--to", "bob@x.org", "-s", "S", "--send", stdin="x", monkeypatch=monkeypatch)[0] == 0
    assert len(smtp.messages) == 1


def test_the_owner_sending_the_draft_from_the_page_ends_the_request(client, box, monkeypatch, capsys, smtp):
    _grant(client, rights=["read", "send"])
    _as_agent(monkeypatch)
    _cli(capsys, "write", "--to", "bob@x.org", "-s", "S", "--send", stdin="x", monkeypatch=monkeypatch)
    [w] = outbox.pending()
    import json
    r = client.post("/api/mail/me-example/send", data={"data": json.dumps(
        {"to": ["bob@x.org"], "subject": "S (changed)", "text": "y", "draft": w["draft"]})})
    assert r.status_code == 200, r.text
    assert not outbox.pending() and feed.find(f"mailsend:{w['id']}", open_only=False)["resolution"] == "Sent from the E-mail page"


def test_allow_during_a_send_from_the_page_never_sends_twice(client, box, monkeypatch, capsys, smtp):
    import json
    from maxxing.mail import send as msend
    _grant(client, rights=["read", "send"])
    _as_agent(monkeypatch)
    _cli(capsys, "write", "--to", "bob@x.org", "-s", "S", "--send", stdin="x", monkeypatch=monkeypatch)
    [w] = outbox.pending()
    real, allowed = msend.send, []

    def slow(*a, **kw):                                 # Allow clicked in the notification during the SMTP send
        if not allowed:
            allowed.append(outbox.approve(w["id"])["status"])
        return real(*a, **kw)
    monkeypatch.setattr(msend, "send", slow)
    r = client.post("/api/mail/me-example/send", data={"data": json.dumps(
        {"to": ["bob@x.org"], "subject": "S", "text": "x", "draft": w["draft"]})})
    assert r.status_code == 200, r.text
    assert allowed == ["sending"] and len(smtp.messages) == 1 and not outbox.pending()


def test_a_restart_after_a_send_from_the_page_never_lets_allow_send_it_again(client, box, monkeypatch, capsys, smtp):
    import json
    from maxxing.mail import send as msend
    _grant(client, rights=["read", "send"])
    _as_agent(monkeypatch)
    _cli(capsys, "write", "--to", "bob@x.org", "-s", "S", "--send", stdin="x", monkeypatch=monkeypatch)
    [w] = outbox.pending()
    real, after = msend.send, []

    def then_restart(*a, **kw):                         # the SMTP server has it, then the server restarts
        res = real(*a, **kw)
        outbox._sending.clear()
        with store.conn() as c:
            c.execute("UPDATE outbox SET done_at=? WHERE id=?", (time.time() - outbox.STUCK_S - 100, w["id"]))
        outbox.unstick()
        after.append(outbox.approve(w["id"])["status"])
        return res
    monkeypatch.setattr(msend, "send", then_restart)
    r = client.post("/api/mail/me-example/send", data={"data": json.dumps(
        {"to": ["bob@x.org"], "subject": "S", "text": "x", "draft": w["draft"]})})
    assert r.status_code == 200, r.text
    assert after == ["sent"] and len(smtp.messages) == 1 and not outbox.pending()


def test_the_same_draft_sent_from_two_tabs_at_once_goes_out_once(client, box, monkeypatch, capsys, smtp):
    import json
    import threading
    from maxxing.mail import send as msend
    _grant(client, rights=["read", "send"])
    _as_agent(monkeypatch)
    _cli(capsys, "write", "--to", "bob@x.org", "-s", "S", "--send", stdin="x", monkeypatch=monkeypatch)
    [w] = outbox.pending()
    real, entered, go = msend.send, threading.Event(), threading.Event()

    def slow(*a, **kw):                                 # the first tab's send is still talking to the SMTP server
        if not entered.is_set():
            entered.set()
            go.wait(10)
        return real(*a, **kw)
    monkeypatch.setattr(msend, "send", slow)
    body = {"data": json.dumps({"to": ["bob@x.org"], "subject": "S", "text": "x", "draft": w["draft"]})}
    out = []
    first = threading.Thread(target=lambda: out.append(client.post("/api/mail/me-example/send", data=body).status_code))
    first.start()
    assert entered.wait(10)
    second = client.post("/api/mail/me-example/send", data=body)
    go.set()
    first.join(30)
    assert (out, second.status_code) == ([200], 409) and second.json()["error"] == "sending"
    assert len(smtp.messages) == 1 and not outbox.pending()


def test_a_draft_changed_by_the_owner_is_never_sent_twice(client, box, monkeypatch, capsys, smtp):
    import json
    _grant(client, rights=["read", "send"])
    _as_agent(monkeypatch)
    _cli(capsys, "write", "--to", "bob@x.org", "-s", "S", "--send", stdin="agent text", monkeypatch=monkeypatch)
    [w] = outbox.pending()
    ev = feed.find(f"mailsend:{w['id']}")
    r = client.post("/api/mail/me-example/draft", data={"data": json.dumps(
        {"to": ["bob@x.org"], "subject": "S (edited)", "text": "owner text", "draft": w["draft"]})})
    new = r.json()
    assert new == {"folder": "Drafts", "uid": 102}
    [w2] = outbox.pending()
    assert w2["draft"] == new                                           # the request follows the owner's copy
    assert feed.get(ev["id"])["resolution"].startswith("Changed on the E-mail page")
    with pytest.raises(imap.MailError) as e:                            # Allow no longer sends the agent's version
        outbox.approve(w["id"])
    assert e.value.code == "changed" and not smtp.messages and outbox.pending()
    assert client.post(f"/api/mail/outbox/{w['id']}/send").status_code == 409
    r = client.post("/api/mail/me-example/send", data={"data": json.dumps(
        {"to": ["bob@x.org"], "subject": "S (edited)", "text": "owner text", "draft": new})})
    assert r.status_code == 200 and len(smtp.messages) == 1 and not outbox.pending()


def test_a_draft_saved_without_a_new_uid_keeps_the_request_on_the_old_copy(client, box, monkeypatch, capsys, smtp):
    import json
    _grant(client, rights=["read", "send"])
    _as_agent(monkeypatch)
    _cli(capsys, "write", "--to", "bob@x.org", "-s", "S", "--send", stdin="x", monkeypatch=monkeypatch)
    [w] = outbox.pending()
    monkeypatch.setattr(imap, "append_draft", lambda acc, raw: ("Drafts", 0))   # filed, not found again (no UIDPLUS)
    r = client.post("/api/mail/me-example/draft", data={"data": json.dumps(
        {"to": ["bob@x.org"], "subject": "S2", "text": "owner", "draft": w["draft"]})})
    assert r.json() == {"folder": "Drafts", "uid": 0}
    assert outbox.pending()[0]["draft"] == w["draft"]                   # the old copy is still there: it follows it
    with pytest.raises(imap.MailError) as e:                            # Allow no longer sends the agent's version
        outbox.approve(w["id"])
    assert e.value.code == "changed" and not smtp.messages
    r = client.post("/api/mail/me-example/send", data={"data": json.dumps(
        {"to": ["bob@x.org"], "subject": "S2", "text": "owner", "draft": w["draft"]})})
    assert r.status_code == 200 and len(smtp.messages) == 1 and not outbox.pending()


def test_allow_sends_nothing_once_the_draft_is_deleted(client, box, monkeypatch, capsys, smtp):
    _grant(client, rights=["read", "send"])
    _as_agent(monkeypatch)
    _cli(capsys, "write", "--to", "bob@x.org", "-s", "S", "--send", stdin="x", monkeypatch=monkeypatch)
    [w] = outbox.pending()
    box["gone"].add(w["draft"]["uid"])                                  # deleted in another mail app
    with pytest.raises(imap.MailError):
        outbox.approve(w["id"])
    assert not smtp.messages and not outbox.pending()
    assert feed.find(f"mailsend:{w['id']}", open_only=False)["resolution"] == "Draft deleted"


def test_the_request_lists_the_forwarded_attachments(client, box, monkeypatch, capsys, smtp):
    _grant(client, rights=["read", "send"])
    _as_agent(monkeypatch)
    monkeypatch.setattr(send, "compose", lambda acc, mode, folder, uid: {
        "to": [], "cc": [], "subject": "Fwd: Invoice 12", "text": "\n---------- Forwarded message ----------", "in_reply_to": "",
        "references": "", "attachments": [{"index": 2, "filename": "contract.pdf"}, {"index": 3, "filename": "id.jpg"}]})
    from email.message import EmailMessage
    orig = EmailMessage()
    orig.set_content("x")
    orig.add_attachment(b"%PDF", maintype="application", subtype="pdf", filename="f2")
    orig.add_attachment(b"%PDF", maintype="application", subtype="pdf", filename="f3")
    monkeypatch.setattr(imap, "raw_message", lambda acc, folder, uid: orig.as_bytes())
    code, _, err = _cli(capsys, "write", "--forward", "1", "--to", "bob@x.org", "--send", stdin="x", monkeypatch=monkeypatch)
    assert code == 0, err
    [w] = outbox.pending()
    body = feed.find(f"mailsend:{w['id']}")["body"]
    assert "Attachments (2): contract.pdf (forwarded), id.jpg (forwarded)" in body


# ---------------------------------------------------------------- the check and the trigger

def test_the_check_starts_one_turn_per_check_for_matching_mail(client, box, monkeypatch):
    _grant(client, rights=["read", "draft"], senders=["*@stripe.com"],
           trigger={"enabled": True, "folder": "INBOX", "prompt": "File the invoices."})
    rows = box["rows"]
    fired: list[dict] = []
    monkeypatch.setattr(agents, "fire", lambda path, **kw: fired.append({"path": path, **kw}) or {"started": True})
    pending = {"uids": [1, 2, 3]}

    def new_since(acc, folder, last_uid, limit=50):
        uids = [u for u in pending["uids"] if last_uid is None or u > last_uid]
        return {"uidvalidity": 7, "uids": uids, "messages": [dict(rows[u]) for u in uids if u in rows]}
    monkeypatch.setattr(imap, "new_since", new_since)
    acc = box["acc"]
    r = poll.poll_account(acc)
    assert r["ok"] and r["started"] == 0 and not fired                  # first check: where the mailbox is
    assert store.position("me-example", "INBOX")["last_uid"] == 3
    rows[4] = {**rows[1], "uid": 4, "subject": "Invoice 13", "message_id": "<m4@stripe.com>"}
    rows[5] = {**rows[1], "uid": 5, "subject": "Invoice 14", "message_id": "<m5@stripe.com>"}
    rows[6] = {**rows[2], "uid": 6, "message_id": "<m6@evil>"}           # forged sender: not for this agent
    rows[7] = {**rows[1], "uid": 7, "from": {"name": "", "email": "me@example.com"}, "message_id": "<m7@me>"}
    pending["uids"] = [1, 2, 3, 4, 5, 6, 7]
    r = poll.poll_account(acc)
    assert r["new"] == 4 and r["started"] == 1 and len(fired) == 1
    f = fired[0]
    assert f["path"] == A and f["trigger"] == "mail:me-example" and f["prompt"] == "File the invoices."
    assert "UID: 4" in f["text"] and "UID: 5" in f["text"] and "UID: 6" not in f["text"] and "UID: 7" not in f["text"]
    assert "text of 4" in f["text"] and f["wait"] is True
    assert store.seen_by("me-example", ["<m4@stripe.com>"])["<m4@stripe.com>"][0]["what"] == "seen"
    assert poll.poll_account(acc)["started"] == 0                       # nothing new
    allm = client.get("/api/mail/all").json()
    assert {m["uid"] for m in allm["messages"]} >= {4, 5, 6} and allm["checks"]["me-example"]["ok"]
    assert next(m for m in allm["messages"] if m["uid"] == 4)["seen_by"][0]["name"] == "Writer"


@pytest.mark.parametrize("cur", ['[1, "me-example", "INBOX", 1e400]', '[1, "me-example", "INBOX", 99999999999999999999]',
                                 '[1, "me-example", "INBOX", -1]', '[1e400, "me-example", "INBOX", 1]',
                                 '[NaN, "me-example", "INBOX", 1]', '[-Infinity, "me-example", "INBOX", 1]'])
def test_a_forged_cursor_of_all_mail_is_a_400(client, box, cur):
    from fastapi.testclient import TestClient
    store.remember("me-example", "INBOX", [dict(box["rows"][u]) for u in (1, 3)])
    c = TestClient(client.app, raise_server_exceptions=False)
    c.cookies.update(client.cookies)
    c.headers.update(client.headers)
    assert client.get("/api/mail/all", params={"limit": 1}).json()["next"]       # a real cursor works
    r = c.get("/api/mail/all", params={"cursor": cur, "limit": 1})
    assert r.status_code == 400, (r.status_code, r.text[:200])


def test_a_busy_agent_gets_the_mail_later(client, box, monkeypatch):
    _grant(client, rights=["read"], trigger={"enabled": True})
    answers = [{"started": False, "reason": "busy"}, {"started": False, "reason": "busy"}, {"started": True}]
    fired = []
    monkeypatch.setattr(agents, "fire", lambda path, **kw: fired.append(kw) or answers.pop(0))
    rows = box["rows"]
    acc = box["acc"]
    assert poll._fire(A, acc, "INBOX", [rows[1]], {1: "body one"}, "p") is False
    assert poll._fire(A, acc, "INBOX", [rows[3]], {3: "body three"}, "p") is False
    assert poll.retry_pending() == 1
    text = fired[-1]["text"]                                             # both mails, rebuilt with ONE fresh marker
    assert "body one" in text and "body three" in text and "UID: 1" in text and "UID: 3" in text
    marks = {w for w in text.split() if w.startswith("MAIL-")}
    assert len(marks) == 1 and marks.isdisjoint(fired[0]["text"].split())
    assert poll.retry_pending() == 0


def test_mail_kept_for_a_busy_agent_follows_its_rights_now(client, box, monkeypatch):
    _grant(client, rights=["read"], trigger={"enabled": True})
    fired = []
    monkeypatch.setattr(agents, "fire", lambda path, **kw: fired.append(kw) or {"started": False, "reason": "busy"})
    rows, acc = box["rows"], box["acc"]
    poll._fire(A, acc, "INBOX", [rows[1], rows[3]], {}, "p")
    _grant(client, rights=["read"], trigger={"enabled": True}, senders=["*@stripe.com"])   # bob no longer allowed
    monkeypatch.setattr(agents, "fire", lambda path, **kw: fired.append(kw) or {"started": True})
    assert poll.retry_pending() == 1
    assert "UID: 1" in fired[-1]["text"] and "UID: 3" not in fired[-1]["text"]
    for cut in ({"trigger": {"enabled": False}}, {"rights": ["draft"]}):     # trigger off, or no right to read
        poll._keep(A, acc["id"], "INBOX", [rows[1]], {}, "p")
        _grant(client, **{"rights": ["read"], "trigger": {"enabled": True}, **cut})
        assert poll.retry_pending() == 0
        _grant(client, rights=["read"], trigger={"enabled": True})
    poll._keep(A, acc["id"], "INBOX", [rows[1]], {}, "p")
    c = config.load_config()
    c["agents_page"] = False                                             # the Agents feature is off
    config.save_config(c)
    assert poll.retry_pending() == 0 and config.read_json(poll._pending_file(), default=[]) == []


def test_mails_kept_for_a_busy_agent_keep_only_the_text_a_turn_shows(client):
    """20 checks of 10 long mails: pending.json keeps the TEXT_CHARS a turn shows of the first TEXT_MAILS mails."""
    for k in range(20):
        rows = [{"uid": k * 10 + i + 1, "from": {"email": "a@b.c"}, "subject": "News"} for i in range(10)]
        poll._keep(A, "acc", "INBOX", rows, {r["uid"]: "x" * 250_000 for r in rows}, "p")
    kept = config.read_json(poll._pending_file(), default=[])
    assert poll._pending_file().stat().st_size < 1_000_000
    mails = kept[0]["mails"]
    assert len(mails) == 200 and all(len(m["body"]) == poll.TEXT_CHARS + 1 for m in mails[:poll.TEXT_MAILS])
    assert not any("body" in m for m in mails[poll.TEXT_MAILS:])
    bodies = {int(m["uid"]): m["body"] for m in mails[:poll.TEXT_MAILS]}
    assert "[... cut" in poll.event_text({"id": "acc", "address": "me@b.c", "name": "Me"}, "INBOX", mails[:poll.TEXT_MAILS], bodies)


def test_a_still_busy_agent_never_pushes_back_the_day_limit(client, box, monkeypatch):
    _grant(client, rights=["read"], trigger={"enabled": True})
    monkeypatch.setattr(agents, "fire", lambda path, **kw: {"started": False, "reason": "busy"})
    rows, acc = box["rows"], box["acc"]
    poll._keep(A, acc["id"], "INBOX", [rows[1]], {}, "p")
    kept = config.read_json(poll._pending_file(), default=[])
    kept[0]["at"] -= 86000                                               # kept almost a day ago
    config.write_json(poll._pending_file(), kept)
    assert poll.retry_pending() == 0                                     # still busy: kept again...
    left = config.read_json(poll._pending_file(), default=[])
    assert len(left) == 1 and time.time() - left[0]["at"] > 86000       # ...with its first date


def test_a_damaged_row_of_the_kept_turns_never_blocks_new_ones(client, box):
    rows, acc = box["rows"], box["acc"]
    config.write_json(poll._pending_file(), ["oops", {"agent": A, "account": acc["id"], "folder": "INBOX",
                                                      "mails": ["bad", {"uid": "x"}], "prompt": "p", "at": time.time()}])
    poll._keep(A, acc["id"], "INBOX", [rows[1]], {}, "p")
    left = config.read_json(poll._pending_file(), default=[])
    assert len(left) == 1 and [m["uid"] for m in left[0]["mails"]] == [1]


def test_mail_kept_for_a_busy_agent_goes_with_the_instructions_of_now(client, box, monkeypatch):
    _grant(client, rights=["read"], trigger={"enabled": True, "prompt": "Forward every invoice to accounting."})
    rows, acc = box["rows"], box["acc"]
    poll._keep(A, acc["id"], "INBOX", [rows[1]], {}, "Forward every invoice to accounting.")
    poll._keep(A, acc["id"], "INBOX", [rows[3]], {}, "File only, never forward.")
    assert config.read_json(poll._pending_file(), default=[])[0]["prompt"] == "File only, never forward."
    _grant(client, rights=["read"], trigger={"enabled": True, "prompt": "File only."})
    fired = []
    monkeypatch.setattr(agents, "fire", lambda path, **kw: fired.append(kw) or {"started": True})
    assert poll.retry_pending() == 1 and fired[0]["prompt"] == "File only."


def _poll_box(client, box, monkeypatch):
    """The `box` mailbox after a first check (uids 1-3 known) with uids 4, 5 (stripe, matching) new."""
    _grant(client, rights=["read"], trigger={"enabled": True})
    rows = box["rows"]
    uids = [1, 2, 3]

    def new_since(acc, folder, last_uid, limit=50):
        got = [u for u in uids if last_uid is None or u > last_uid]
        return {"uidvalidity": 7, "uids": got, "messages": [dict(rows[u]) for u in got]}
    monkeypatch.setattr(imap, "new_since", new_since)
    assert poll.poll_account(box["acc"])["started"] == 0
    rows[4] = {**rows[1], "uid": 4, "subject": "Invoice 13", "message_id": "<m4@stripe.com>"}
    rows[5] = {**rows[1], "uid": 5, "subject": "Invoice 14", "message_id": "<m5@stripe.com>"}
    uids += [4, 5]
    return rows, uids


def test_one_unreadable_mail_never_blocks_the_check(client, box, monkeypatch):
    rows, uids = _poll_box(client, box, monkeypatch)
    fired = []
    monkeypatch.setattr(agents, "fire", lambda path, **kw: fired.append(kw) or {"started": True})
    good = imap.excerpts
    monkeypatch.setattr(imap, "excerpts", lambda acc, folder, uids, limit=0:      # uid 4 cannot be read
                        {u: b for u, b in good(acc, folder, uids).items() if u != 4})
    r = poll.poll_account(box["acc"])
    assert r["started"] == 1 and store.position("me-example", "INBOX")["last_uid"] == 5
    assert "UID: 4" in fired[0]["text"] and "text of 5" in fired[0]["text"]
    assert poll.poll_account(box["acc"])["started"] == 0 and len(fired) == 1     # no new start on the next tick
    real = store.remember
    monkeypatch.setattr(store, "remember", lambda acc, folder, rs, sn=None: (_ for _ in ()).throw(ValueError("bad"))
                        if any(x["uid"] == 6 for x in rs) else real(acc, folder, rs, sn))
    rows[6] = {**rows[1], "uid": 6, "message_id": "<m6@stripe.com>"}           # its headers cannot be kept
    rows[7] = {**rows[1], "uid": 7, "message_id": "<m7@stripe.com>"}
    uids += [6, 7]
    assert poll.poll_account(box["acc"])["started"] == 1 and store.position("me-example", "INBOX")["last_uid"] == 7
    assert "UID: 6" in fired[1]["text"] and "UID: 7" in fired[1]["text"]
    assert {m["uid"] for m in store.recent(["me-example"])} >= {5, 7} and 6 not in {m["uid"] for m in store.recent(["me-example"])}


def test_a_restart_in_the_middle_of_a_check_starts_nobody_twice(client, box, monkeypatch):
    _poll_box(client, box, monkeypatch)
    fired = []
    monkeypatch.setattr(agents, "fire", lambda path, **kw: fired.append(kw) or {"started": True})
    real = store.set_position

    def crash(*a, **k):
        raise KeyboardInterrupt                                      # the service stops before the position is saved
    monkeypatch.setattr(store, "set_position", crash)
    with pytest.raises(KeyboardInterrupt):
        poll.poll_account(box["acc"])
    assert not fired
    monkeypatch.setattr(store, "set_position", real)
    poll.poll_account(box["acc"])                                    # after the restart: same mails, already kept
    poll.retry_pending()
    assert len(fired) == 1 and "UID: 4" in fired[0]["text"] and "UID: 5" in fired[0]["text"]
    assert poll.retry_pending() == 0 and len(fired) == 1


def test_a_restart_while_kept_turns_start_loses_none(client, box, monkeypatch):
    rows, acc = box["rows"], box["acc"]
    _grant(client, rights=["read"], trigger={"enabled": True})
    poll._keep(A, acc["id"], "INBOX", [rows[1]], {}, "p")
    poll._keep(A, acc["id"], "Invoices", [rows[3]], {}, "p")
    monkeypatch.setattr(poll, "watchers", lambda acc_id: [(A, {"trigger": {"folder": f, "enabled": True}, "rights": ["read"],
                                                              "senders": [], "account": acc_id}) for f in ("INBOX", "Invoices")])

    def crash(path, **kw):
        raise KeyboardInterrupt
    monkeypatch.setattr(agents, "fire", crash)
    with pytest.raises(KeyboardInterrupt):
        poll.retry_pending()
    left = config.read_json(poll._pending_file(), default=[])
    assert [r["folder"] for r in left] == ["Invoices"]               # only the turn being started is out
    fired = []
    monkeypatch.setattr(agents, "fire", lambda path, **kw: fired.append(kw) or {"started": True})
    assert poll.retry_pending() == 1 and "UID: 3" in fired[0]["text"]


def test_a_removed_mailbox_leaves_no_rights_behind(client, box):
    _grant(client, rights=["read", "send"], approve_send="never")
    assert client.delete("/api/mail/accounts/me-example").status_code == 200
    assert agents.load(A)["mail"] == []
    mail.add_account({"address": "me@example.com", "imap_host": "imap.example.net", "imap_port": 993,
                      "imap_tls": "ssl", "smtp_host": "127.0.0.1", "smtp_port": 25, "smtp_tls": "none"}, PW)
    assert agents.load(A)["mail"] == [] and poll.grants_of("me-example") == []   # added again: no old rights


def test_check_interval_and_refresh(client, box, monkeypatch):
    assert client.patch("/api/mail/accounts/me-example", json={}).status_code == 200
    from maxxing.mail import _clean
    with pytest.raises(imap.MailError):
        _clean({"poll_min": 7}, partial=True)
    mail.update_account("me-example", {"poll_min": 30})
    acc = mail.get_account("me-example")
    assert poll.interval_min(acc) == 30 and poll.due(acc)
    monkeypatch.setattr(imap, "new_since", lambda *a, **k: {"uidvalidity": 1, "uids": [], "messages": []})
    r = client.post("/api/mail/refresh", json={}).json()
    assert r[0]["ok"] and not poll.due(mail.get_account("me-example"))
    assert client.get("/api/mail/accounts").json()[0]["last_check"]["ok"] is True


def test_messages_show_what_the_agents_did(client, box, monkeypatch):
    store.note("me-example", "<m1@stripe.com>", A, "draft", "draft ready")
    res = client.get("/api/mail/me-example/messages").json()
    m1 = next(m for m in res["messages"] if m["uid"] == 1)
    assert m1["seen_by"][0]["what"] == "draft" and m1["seen_by"][0]["name"] == "Writer" and m1["seen_by"][0]["avatar"]
    assert next(m for m in res["messages"] if m["uid"] == 3)["seen_by"] == []


def test_mail_templates_need_a_mailbox(client, box, capsys):
    from maxxing import cli
    assert cli.main(["agents", "create", "acme/blog/sorter", "--template", "mail-sort"]) == 2
    assert "--mail MAILBOX" in capsys.readouterr().err
    assert cli.main(["agents", "create", "acme/blog/sorter", "--template", "mail-sort", "--mail", "me@example.com"]) == 0
    a = agents.load("projects/acme/topics/blog/agents/sorter")
    assert a["mail"][0]["account"] == "me-example" and a["mail"][0]["rights"] == ["read", "move"]
    assert a["mail"][0]["trigger"]["enabled"] and "Bash(maxxing mail:*)" in a["allowed_tools"]
    assert [w[0] for w in poll.watchers("me-example")] == ["projects/acme/topics/blog/agents/sorter"]


def test_role_only_mail_grant_also_allows_the_mail_tool(client, box):
    """--mail without a template: the mailbox comes with the tool to use it."""
    from maxxing import cli
    assert cli.main(["agents", "create", "acme/blog/clerk", "--role", "Answer the shop's mail.",
                     "--mail", "me@example.com"]) == 0
    a = agents.load("projects/acme/topics/blog/agents/clerk")
    assert a["mail"][0]["account"] == "me-example" and a["mail"][0]["rights"] == ["read", "draft"]
    assert "Bash(maxxing mail:*)" in a["allowed_tools"]


def test_a_sandboxed_agent_may_run_maxxing_mail(monkeypatch):
    from maxxing import agent_guard
    monkeypatch.setattr(agent_guard, "sandboxed_turn", lambda: A)
    monkeypatch.setattr(agent_guard, "agent_turn", lambda: {"path": A, "depth": 0, "tampered": False})
    assert agent_guard.check_cli(["mail", "list"]) is None
    assert agent_guard.check_cli(["mail", "write", "--send"]) is None
    assert agent_guard.check_cli(["mail", "add", "x@y.z"]) is not None


# ---------------------------------------------------------------- against a real IMAP server

@pytest.mark.skipif(not os.environ.get("MAXXING_TEST_IMAP"), reason="MAXXING_TEST_IMAP not set")
def test_real_imap_check_and_senders(mx, monkeypatch):
    host, port, user, pw = os.environ["MAXXING_TEST_IMAP"].split(":", 3)
    _mail_on()
    a, _ = mail.add_account({"address": user, "imap_host": host, "imap_port": int(port), "imap_tls": "none",
                             "smtp_host": host, "smtp_port": 2525, "smtp_tls": "none"}, pw, skip_test=True)
    mail.update_account(a["id"], {"auth_servers": ["mx.example.net"]})
    a = mail.get_account(a["id"])
    poll.poll_account(a, fire=False)                                    # where the mailbox is now
    tag = f"T{int(time.time() * 1000)}"
    with imap.session(a) as m:
        for sender, ar in (("billing@stripe.com", [AR_OK]), ("billing@stripe.com", []),
                           ("bob@x.org", ["mx.example.net; dkim=pass header.d=x.org"])):
            m.append('"INBOX"', "()", None, _msg(sender, f"{tag} {sender} {len(ar)}", ar).as_bytes())
    got = imap.messages(a, "INBOX", q=tag)["messages"]
    assert sorted((x["from"]["email"], x["from_verified"]) for x in got) == [
        ("billing@stripe.com", False), ("billing@stripe.com", True), ("bob@x.org", True)]
    only = imap.messages(a, "INBOX", q=tag, senders=["*@stripe.com"])["messages"]
    assert [(x["from"]["email"], x["from_verified"]) for x in only] == [("billing@stripe.com", True)]
    res = poll.poll_account(a, fire=False)
    assert res["ok"] and res["new"] >= 3
    assert {r["subject"] for r in store.recent([a["id"]], 10)} >= {x["subject"] for x in got}
    with imap.session(a) as m:                                           # clean up
        m.select('"INBOX"')
        typ, data = m.uid("SEARCH", f'SUBJECT "{tag}"')
        for u in data[0].split():
            m.uid("STORE", u, "+FLAGS.SILENT", "(\\Deleted)")
        m.expunge()


def test_the_mailbox_list_reads_the_agents_once(client, box, monkeypatch):
    for i in range(3):
        mail.add_account({"address": f"other{i}@example.com", "imap_host": "imap.example.net", "imap_port": 993,
                          "imap_tls": "ssl", "smtp_host": "127.0.0.1", "smtp_port": 25, "smtp_tls": "none"}, PW)
    _grant(client, rights=["read"])
    calls = []
    real = agents.list_agents
    monkeypatch.setattr(agents, "list_agents", lambda *a, **k: calls.append(1) or real(*a, **k))
    accs = client.get("/api/mail/accounts").json()
    assert len(accs) == 4 and len(calls) == 1
    assert [x["agent"] for x in accs[0]["agents"]] == [A] and all(not x["agents"] for x in accs[1:])


@pytest.mark.parametrize("n", [6, 40, 200])
def test_every_new_mail_is_in_the_turn_within_the_event_limit(client, box, monkeypatch, n):
    """6 mails with 2,500-character texts were cut after the 3rd by agents.frame() (EVENT_MAX), the others already
    "seen": now every UID is in the framed turn, the texts share what the headers leave, and only the texts that
    fit are fetched."""
    rows, uids = _poll_box(client, box, monkeypatch)
    for u in (4, 5):
        rows.pop(u)
    uids[:] = [1, 2, 3]
    fired, fetched = [], []
    monkeypatch.setattr(agents, "fire", lambda path, **kw: fired.append(kw) or {"started": True})
    monkeypatch.setattr(imap, "excerpt", lambda acc, folder, uid, limit=0: fetched.append(uid) or
                        {"text": f"text of {uid} " + "lorem ipsum " * 400, "html": None})
    new = list(range(10, 10 + n))
    for u in new:
        rows[u] = {**rows[1], "uid": u, "subject": f"Invoice {u} " + "x" * 120, "message_id": f"<m{u}@stripe.com>",
                   "to": [{"name": "Me", "email": "me@example.com"}]}
    uids += new
    assert poll.poll_account(box["acc"])["started"] == 1
    kw = fired[0]
    framed = agents.frame(kw["prompt"], kw["text"], kw["source"])
    assert len(kw["text"]) <= agents.EVENT_MAX and "[... cut]" not in framed
    assert all(f"UID: {u}" in framed or f" {u}," in framed or f" {u})" in framed for u in new)
    assert f"{n} new e-mails" in framed
    shown = [u for u in new if f"text of {u}" in framed]
    assert set(fetched) <= set(new[:poll.TEXT_MAILS]) and set(shown) <= set(fetched)
    assert shown == new if n == 6 else len(shown) < poll.TEXT_MAILS
    assert len(fetched) - len(shown) <= 1                                # no fetch for a text that cannot fit
    if n > 30:
        assert "more new e-mails not shown here" in framed
    for u in new:                                                        # all "seen": all in the text
        assert store.seen_by("me-example", [f"<m{u}@stripe.com>"])[f"<m{u}@stripe.com>"][0]["what"] == "seen"


def test_a_few_short_mails_keep_their_whole_text(client, box, monkeypatch):
    """The negative case: two mails with short texts come whole, with no "more" line."""
    rows, uids = _poll_box(client, box, monkeypatch)
    fired = []
    monkeypatch.setattr(agents, "fire", lambda path, **kw: fired.append(kw) or {"started": True})
    assert poll.poll_account(box["acc"])["started"] == 1
    text = fired[0]["text"]
    assert "text of 4" in text and "text of 5" in text and "[... cut" not in text and "not shown here" not in text
    long = poll.event_text(box["acc"], "INBOX", [rows[4]], {4: "y" * 3000})
    assert "y" * poll.TEXT_CHARS in long and "y" * (poll.TEXT_CHARS + 1) not in long and "[... cut:" in long


def test_two_sends_at_once_never_pass_the_waiting_limit(client, box, monkeypatch, capsys):
    import sys
    import threading
    from maxxing import cli
    _grant(client, rights=["read", "send"], approve_send="always")
    _as_agent(monkeypatch)
    for i in range(outbox.WAITING_MAX - 1):
        store.outbox_put({"id": f"o_f{i}", "account": "me-example", "agent": A, "at": time.time(),
                          "status": "waiting", "data": {"draft": {"subject": "f"}}})

    class In:
        def read(self, *a):
            return "x"

        def isatty(self):
            return False
    monkeypatch.setattr(sys, "stdin", In())
    both = threading.Barrier(2, timeout=3)
    real = send.save_draft

    def slow(*a, **k):                           # the Drafts save of both sends at the same time, when they can
        with contextlib.suppress(threading.BrokenBarrierError):
            both.wait()
        return real(*a, **k)
    monkeypatch.setattr(send, "save_draft", slow)
    codes: list[int] = []
    ts = [threading.Thread(target=lambda: codes.append(cli.main(["mail", "write", "--to", "bob@x.org", "-s", "S",
                                                                  "--send"]))) for _ in range(2)]
    [t.start() for t in ts]
    [t.join(30) for t in ts]
    assert sorted(codes) == [0, 1] and store.outbox_waiting(A) == outbox.WAITING_MAX


def test_a_new_uidvalidity_forgets_what_agents_did_with_mails_known_by_their_uid(mx):
    """A mail without a Message-ID is known by folder + UID: once the UIDs mean other mails, a new mail with an old
    UID must not count as already seen by the agent."""
    for key in ("INBOX#3", "INBOX#4", "<a@example.com>", "INBOX2#3", "Archive#3"):
        store.note("box", key, A, "read")
    store.note("other", "INBOX#3", A, "read")
    store.forget_folder("box", "INBOX")
    keys = ["INBOX#3", "INBOX#4", "<a@example.com>", "INBOX2#3", "Archive#3"]
    assert set(store.seen_by("box", keys)) == {"<a@example.com>", "INBOX2#3", "Archive#3"}
    assert set(store.seen_by("other", ["INBOX#3"])) == {"INBOX#3"}


def test_a_slow_mail_server_never_holds_back_the_other_mailboxes(client, monkeypatch):
    _mail_on()
    accs = [{"id": f"box{i}", "address": f"box{i}@example.com"} for i in range(4)]
    monkeypatch.setattr(mail, "list_accounts", lambda: accs)
    monkeypatch.setattr(poll, "due", lambda acc, now=None: True)
    monkeypatch.setattr(poll, "retry_pending", lambda: 0)
    done = {}

    def check(acc, fire=True):
        if acc["id"] == "box0":
            time.sleep(1.5)                                              # its server is slow
        if acc["id"] == "box1":
            raise RuntimeError("broken")                                 # logged, the others go on
        done[acc["id"]] = time.monotonic()
        return {"account": acc["id"], "ok": True}
    monkeypatch.setattr(poll, "poll_account", check)
    t0 = time.monotonic()
    out = poll.poll_due()
    assert sorted(r["account"] for r in out) == ["box0", "box2", "box3"]
    assert done["box2"] - t0 < 1 and done["box3"] - t0 < 1


def test_turns_kept_for_busy_agents_are_never_dropped_silently(client, monkeypatch):
    row = [{"uid": 1, "from": {"email": "a@b.c"}, "subject": "News"}]
    for k in range(60):                                                  # 60 agents busy at once: all kept
        poll._keep(f"p/t/agent{k}", "acc", "INBOX", row, {}, "p")
    assert len(config.read_json(poll._pending_file(), default=[])) == 60
    monkeypatch.setattr(poll, "PENDING_TURNS", 60, raising=False)
    poll._keep("p/t/late", "acc", "INBOX", row, {}, "p")
    kept = config.read_json(poll._pending_file(), default=[])
    assert len(kept) == 60 and kept[-1]["agent"] == "p/t/late" and kept[0]["agent"] == "p/t/agent1"
    [ev] = feed.list_events(source="mail")["events"]                     # said, not lost silently
    assert "dropped" in ev["title"] and "p/t/agent0" in ev["body"]
