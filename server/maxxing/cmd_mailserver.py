"""`maxxing mailserver`: the mail server of this installation (mailboxes on your own domain, hosted here): install,
domains and DNS, mailboxes, aliases. Passwords never go to the terminal unless asked (--show-password): they
are kept in the Keys vault (key of the E-mail page)."""
from __future__ import annotations

import json
import sys

from . import cli


def _unpublished(dns: dict | None) -> None:
    """What was deleted from Cloudflare with a domain or the server."""
    if dns and dns["removed"]:
        print("DNS records removed from Cloudflare: " + ", ".join(dns["removed"]))
    if dns and dns["errors"]:
        print("DNS records left on Cloudflare (remove them there): " + "; ".join(dns["errors"]), file=sys.stderr)


def _configure(p) -> None:
    sub = p.add_subparsers(dest="action", required=True)
    sub.add_parser("status", help="installed? services, sending, domains")
    sub.add_parser("refresh", help="the renewed certificate, and the configuration written again after an upgrade "
                   "(run every day by itself)")
    ins = sub.add_parser("install", help="install the mail server for a domain (packages, mail.<domain>, certificate)")
    ins.add_argument("domain")
    ins.add_argument("--host", help="the server's mail name (default: mail.<domain>)")
    ins.add_argument("--replace", action="store_true", help="take over a Postfix, Dovecot or OpenDKIM already on the "
                     "machine (its configuration is kept aside, put back by uninstall; Exim and Sendmail are never "
                     "taken over)")
    un = sub.add_parser("uninstall", help="stop the mail server (the mail stays on disk)")
    un.add_argument("--purge", action="store_true", help="delete the mail and the keys too")
    un.add_argument("--yes", action="store_true")
    ck = sub.add_parser("check", help="check DNS and sending now")
    ck.add_argument("domain", nargs="?")
    lg = sub.add_parser("logs", help="the mail log (Postfix, Dovecot, OpenDKIM)")
    lg.add_argument("--tail", type=int, default=200)
    lg.add_argument("--raw", action="store_true", help="the lines of the system log instead of one line per message")
    dm = sub.add_parser("domain", help="domains: add, remove")
    dm.add_argument("verb", choices=["add", "remove"])
    dm.add_argument("name")
    dn = sub.add_parser("dns", help="the DNS records of a domain (as a zone file)")
    dn.add_argument("domain")
    dn.add_argument("--publish", action="store_true", help="create them on Cloudflare (never changes a record that "
                    "differs, except its own)")
    bx = sub.add_parser("box", help="mailboxes: list, add, remove, password (new password on stdin, else generated)")
    bx.add_argument("verb", choices=["list", "add", "remove", "password"])
    bx.add_argument("address", nargs="?")
    bx.add_argument("--name", default="")
    bx.add_argument("--purge", action="store_true", help="remove: delete its mail too")
    bx.add_argument("--no-page", action="store_true", help="add: do not add it to the E-mail page")
    bx.add_argument("--show-password", action="store_true", help="print the password (else: kept in the vault)")
    al = sub.add_parser("alias", help="aliases and forwards: list, set SOURCE TARGET[,TARGET], remove SOURCE")
    al.add_argument("verb", choices=["list", "set", "remove"])
    al.add_argument("source", nargs="?", help="hello@example.com, or @example.com for every other address")
    al.add_argument("targets", nargs="?")
    for sp in sub.choices.values():
        sp.add_argument("--json", action="store_true")


def _json(data) -> None:
    print(json.dumps(data, indent=2, ensure_ascii=False))


def _stdin() -> str | None:
    return None if sys.stdin.isatty() else (sys.stdin.read().strip() or None)


def zone(records: list[dict]) -> str:
    """The records as zone file lines (what DNS providers import)."""
    out = []
    for r in records:
        # a TXT string holds 255 characters at most: a DKIM key is cut in several strings of one record
        v = f"{r['priority']} {r['value']}." if r["type"] == "MX" else \
            " ".join(f'"{r["value"][i:i + 250]}"' for i in range(0, max(len(r["value"]), 1), 250)) \
            if r["type"] == "TXT" else r["value"] + ("." if r["type"] == "SRV" else "")
        out.append(f"{r['name']}.\t3600\tIN\t{r['type']}\t{v}")
    return "\n".join(out)


def _status(st: dict) -> None:
    if not st["installed"]:
        print(st.get("unsupported") or "not installed: maxxing mailserver install example.com (or the E-mail page)")
        return
    sv = st["services"]
    print(f"mail server {st['host']} ({', '.join(f'{k} ' + ('up' if v else 'DOWN') for k, v in sv.items())}; "
          f"certificate {st['certificate']})")
    s = st["sending"]
    how = {"direct": "directly (port 25)",
           "blocked": "BLOCKED: outgoing port 25 is closed here: ask the hosting provider of this server to open it "
                      "(its console or its support), then maxxing mailserver check"}
    print(f"  sending: {how[s['mode']]}; {st['queue']} message(s) waiting")
    rc = st["receiving"]
    if rc["public"] is False:
        print("  receiving: this machine has NO public address: mail from the internet cannot reach it (a mail server "
              "needs a server with its own public address, such as a VPS)")
    elif rc["ports"] and not all(rc["ports"].values()):
        print("  receiving: nothing answers on port " + ", ".join(p for p, up in rc["ports"].items() if not up))
    elif rc["last"]:
        print(f"  receiving: last mail from outside {rc['last']['at']} ({rc['last']['from']})")
    elif rc["checked"]:
        print("  receiving: ready, no mail from outside seen yet (a firewall of the hosting provider must let ports "
              "25, 587, 993 in)")
    if s["mode"] == "direct" and (s.get("ptr") or {}).get("ok") is False:
        print(f"  reverse DNS of {st['ip']} is {s['ptr']['found'] or 'not set'}: set it to {st['host']} at your "
              "hosting provider, or Gmail and Outlook refuse the mail")
    for d in st["domains"]:
        mark = {True: "DNS ok", False: "DNS incomplete", None: "DNS not checked"}[d["ok"]]
        print(f"  {d['name']}: {d['mailboxes']} mailbox(es), {mark}")
        for x in d["records"]:
            if x["ok"] is False and x["required"]:
                print(f"    missing {x['kind'].upper()}: {x['type']} {x['name']}" + (f" (found: {x['found']})"
                                                                                      if x["found"] else ""))


def _handler(a) -> int:
    from . import agent_guard, mailserver
    from .mailserver import store, system
    if agent_guard.agent_turn()["path"]:
        print("mailserver: an agent never manages the mail server: the owner does it (E-mail page)", file=sys.stderr)
        return 1
    try:
        if a.action == "status":
            st = mailserver.status()
            _json(st) if a.json else _status(st)
            return 0
        if a.action == "refresh":
            r = mailserver.refresh()
            _json(r) if a.json else print(f"certificate {r['certificate']}"
                                          + ("; configuration written again" if r["rewritten"] else ""))
            return 0
        if a.action == "install":
            print("installing Postfix, Dovecot and OpenDKIM (a minute or two)...", file=sys.stderr)
            st = mailserver.install(a.domain, a.host, a.replace)
            if a.json:
                _json(st)
                return 0
            _status(st)
            dom = store.clean_domain(a.domain)
            print(f"Next: publish the DNS records (maxxing mailserver dns {dom} [--publish]), then "
                  f"maxxing mailserver box add you@{dom}")
            return 0
        if a.action == "uninstall":
            if not a.yes:
                print("mailserver uninstall: add --yes (every mailbox stops working" +
                      (" and its mail is deleted)" if a.purge else "; the mail stays on disk)"), file=sys.stderr)
                return 2
            dns = mailserver.uninstall(a.purge)
            left = system.purge_left() if a.purge else []
            if left:
                print("mailserver: some of its data could not be deleted, delete it by hand: " + ", ".join(left),
                      file=sys.stderr)
            if a.json:
                _json({"uninstalled": True, "purged": a.purge and not left, "left": left, "dns": dns})
                return 1 if left else 0
            print("mail server stopped" + ("" if not a.purge else " but its data was not all deleted" if left
                                           else " and its data deleted") + ("" if a.purge else f"; its data stays in {store.root()}"))
            _unpublished(dns)
            return 1 if left else 0
        if a.action == "check":
            st = mailserver.check(a.domain)
            _json(st) if a.json else _status(st)
            return 0
        if a.action == "logs":
            text = system.logs(a.tail)
            if a.json:
                from .mailserver import journal
                _json(text.splitlines() if a.raw else journal.events(text, limit=max(a.tail, 1)))
            elif a.raw:
                print(text)
            else:
                from .mailserver import journal
                for e in journal.events(text, limit=max(a.tail, 1))[::-1]:
                    print(f"{e['at']}  {e['kind']:<8}  {e['from'] or '(report)'} -> {e['to']}" + (f"  {e['detail']}" if e["detail"] else ""))
            return 0
        if a.action == "domain":
            if a.verb == "add":
                d = mailserver.add_domain(a.name)
                _json(d) if a.json else print(f"{d['name']} added: publish its records (maxxing mailserver dns {d['name']})")
            else:
                dns = mailserver.remove_domain(a.name)
                if a.json:
                    _json({"removed": a.name, "dns": dns})
                    return 0
                print(f"{a.name} removed")
                _unpublished(dns)
            return 0
        if a.action == "dns":
            if a.publish:
                _json(mailserver.publish_dns(store.clean_domain(a.domain)))
                return 0
            st = mailserver.status()
            d = next((d for d in st.get("domains", []) if d["name"] == store.clean_domain(a.domain)), None)
            if not d:
                raise mailserver.MailServerError("not_found", f"{a.domain} is not a domain of this server")
            _json(d["records"]) if a.json else print(zone(d["records"]))
            return 0
        if a.action == "box":
            if a.verb == "list":
                boxes = store.list_mailboxes() if store.ready() else []
                _json(boxes) if a.json else print("\n".join(f"{b['address']}\t{b['used_mb']} MB" for b in boxes))
                return 0
            if not a.address:
                print("mailserver box: give the address", file=sys.stderr)
                return 2
            if a.verb == "add":
                b = mailserver.create_mailbox(a.address, a.name, _stdin(), not a.no_page)
                shown = b.pop("password", None)
                if not b.get("account"):                  # not on the E-mail page: the vault does not keep it
                    a.show_password = True
                if a.show_password:
                    b["password"] = shown
                if a.json:
                    _json(b)
                    return 0
                c = b["connection"]
                print(f"{b['address']} created" + (" and added to the E-mail page" if b.get("account") else "")
                      + (f"; password: {shown}" if a.show_password else "; the password is kept in the vault "
                         "(--show-password prints it)")
                      + f"\nmail apps: IMAP {c['imap']['host']}:993 (SSL/TLS), SMTP {c['smtp']['host']}:587 "
                      "(STARTTLS), user name = the full address")
                return 0
            if a.verb == "remove":
                mailserver.delete_mailbox(a.address, a.purge)
                if a.json:
                    _json({"removed": a.address, "purged": a.purge})
                    return 0
                print(f"{a.address} removed" + (" with its mail" if a.purge else " (its mail stays on disk)"))
                return 0
            b = mailserver.set_password(a.address, _stdin())
            if not b.get("kept"):                         # not on the E-mail page: printed, or it is lost
                a.show_password = True
            if a.json:
                _json({k: v for k, v in b.items() if k != "password" or a.show_password})
                return 0
            print(f"new password for {b['address']}" + (f": {b['password']}" if a.show_password else
                                                         " (kept in the vault)"))
            return 0
        if not store.ready():
            raise mailserver.MailServerError("not_installed", "the mail server is not installed")
        if a.action == "alias":
            if a.verb == "list":
                al = store.list_aliases()
                _json(al) if a.json else print("\n".join(f"{x['source']} -> {', '.join(x['targets'])}" for x in al))
            elif a.verb == "set":
                x = store.set_alias(a.source or "", (a.targets or "").split(","))
                _json(x) if a.json else print(f"{x['source']} -> {', '.join(x['targets'])}")
            else:
                store.remove_alias(a.source or "")
                _json({"removed": a.source}) if a.json else print(f"alias {a.source} removed")
            return 0
    except mailserver.MailServerError as e:
        print(f"mailserver: {e.message}", file=sys.stderr)
        return 1
    return 2


cli.register("mailserver", "the mail server of this installation: mailboxes on your own domain (install, DNS, "
             "mailboxes, aliases)", _configure, _handler)
