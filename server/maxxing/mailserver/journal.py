"""The mail log as a list of events a person can read: one line per message received, sent, waiting, failed or
refused, instead of the raw lines of Postfix."""
from __future__ import annotations

import re

LINE = re.compile(r"^(\S+) \S+ postfix/([\w/-]+)\[\d+\]: (.*)$")
QID = re.compile(r"^([0-9A-F]{6,}|[0-9B-Zb-z]{10,}): (.*)$")
FROM = re.compile(r"from=<([^>]*)>")
TO = re.compile(r"\bto=<([^>]*)>")
STATUS = re.compile(r"status=(\w+) \((.*)\)$")
RELAY = re.compile(r"relay=([^,\[]+)")
REFUSED = re.compile(r"^(?:NOQUEUE|[0-9A-Za-z]{6,}): reject: ")   # this server refused it (not a remote answer)
REJECT = re.compile(r"reject: \w+ from (\S+): \d{3} (?:\d\.\d+\.\d+ )?(.*?); from=")


def events(text: str, limit: int = 200) -> list[dict]:
    """[{at, kind: received|sent|waiting|failed|refused, from, to, detail}], newest first. `received` = put in a
    mailbox of this server; `sent` = accepted by another server; `waiting` = will be tried again; `failed` = given
    up (the sender gets a report); `refused` = a message this server did not take (unknown address, relay attempt)."""
    senders: dict[str, str] = {}
    out: list[dict] = []
    for raw in text.splitlines():
        m = LINE.match(raw)
        if not m:
            continue
        at, prog, rest = m.groups()
        if prog.rsplit("/", 1)[-1] in ("smtpd", "cleanup", "postscreen") and REFUSED.match(rest):
            r = REJECT.search(rest)
            f, t = FROM.search(rest), TO.search(rest)
            why = r.group(2) if r else rest
            if t and why.startswith(f"<{t.group(1)}>: "):
                why = why[len(t.group(1)) + 4:]
            out.append({"at": at, "kind": "refused", "from": f.group(1) if f else "", "to": t.group(1) if t else "",
                        "detail": f"{why} ({r.group(1)})" if r else why})
            continue
        q = QID.match(rest)
        if not q:
            continue
        qid, body = q.groups()
        if prog.endswith("qmgr"):
            f = FROM.match(body)
            if f and "status=expired" in body:            # tried for days: given up, the sender gets a report
                out.append({"at": at, "kind": "failed", "from": f.group(1), "to": "",
                            "detail": "expired, returned to sender"})
            elif f:
                senders[qid] = f.group(1)
            continue
        s, t = STATUS.search(body), TO.search(body)
        if not s or not t:
            continue
        status, why = s.groups()
        relay = RELAY.search(body)
        local = prog.endswith("lmtp") or prog.endswith("virtual") or prog.endswith("local")
        kind = {"sent": "received" if local else "sent", "deferred": "waiting"}.get(status, "failed")
        out.append({"at": at, "kind": kind, "from": senders.get(qid, ""), "to": t.group(1),
                    "detail": (relay.group(1) if relay and relay.group(1) != "none" else "") if kind in ("sent", "received") and not local
                    else "" if kind == "received" else why})
    return out[::-1][:limit]


def last_received(text: str, domains: list[str]) -> dict | None:
    """The last message that came from outside (a sender that is not of this server): proof that mail gets in."""
    mine = {d.lower() for d in domains}
    for e in events(text, limit=100000):
        if e["kind"] == "received" and e["from"] and e["from"].rsplit("@", 1)[-1].lower() not in mine:
            return {"at": e["at"], "from": e["from"]}
    return None
