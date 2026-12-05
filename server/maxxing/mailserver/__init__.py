"""The mail server of this installation: mailboxes on the user's own domain, hosted here.

Postfix (25 in, 587 for mail apps), Dovecot (IMAP 993) and OpenDKIM come from the distribution's packages; Harness
writes their configuration and their maps (`store`), runs them as system services (`system`) and checks DNS and
sending on demand (`checks`). A mailbox created here is added to the E-mail page at once. Nothing is checked by
itself: the page asks. See docs/dev/API.md#mail-server.
"""
from __future__ import annotations

import json
import time
from concurrent.futures import ThreadPoolExecutor

from . import checks, journal, store, system
from .store import MailServerError

__all__ = ["MailServerError", "status", "install", "uninstall", "check", "publish_dns", "add_domain",
           "remove_domain", "set_relay", "create_mailbox", "set_password", "mailbox_password", "delete_mailbox", "connection"]

CF_COMMENT = "Harness Maxxing mail server"
KINDS = {"A": "a", "MX": "mx", "SRV": "srv"}


def _need() -> None:
    if not store.ready():
        raise MailServerError("not_installed", "the mail server is not installed", 404)


def _kind(r: dict) -> str:
    """a, mx, spf, dkim, dmarc or srv: the role of a DNS record."""
    if r["type"] == "TXT":
        v = str(r["value"])
        return "dkim" if v.startswith("v=DKIM1") else "dmarc" if v.startswith("v=DMARC1") else "spf"
    return KINDS[r["type"]]


def _last() -> dict:
    """What the last checks found: {ip, cloudflare: {domain: bool}, dns: {domain: {checked, a, mx, ...}},
    sending: {checked, outbound25, ptr}, receiving: {checked, public, ports, last}}."""
    try:
        return json.loads(store.setting("checks") or "{}")
    except ValueError:
        return {}


def _save(last: dict) -> None:
    store.set_setting("checks", json.dumps(last))


def connection() -> dict:
    """What a mail app (phone, Thunderbird, Outlook) needs."""
    h = store.host()
    return {"imap": {"host": h, "port": 993, "security": "SSL/TLS"},
            "smtp": {"host": h, "port": 587, "security": "STARTTLS"}}


def status() -> dict:
    """Everything the page shows, without any network call: the answers of the last checks are kept."""
    if not store.ready():
        return {"installed": False, "unsupported": system.unsupported(), "reason": system.unsupported_reason(),
                "public": bool(checks.public_ipv4()), "unfinished": store.installed()}
    host = store.host()
    cert = system.link_cert(host)
    if cert["changed"]:                                   # Caddy got the certificate since the last look
        system.reload("postfix")
        system.reload("dovecot")
    last = _last()
    relay = store.relay()
    sending = last.get("sending") or {}
    mode = "relay" if relay["host"] else "blocked" if sending.get("outbound25") is False else "direct"
    domains = []
    for d in store.list_domains():
        found = (last.get("dns") or {}).get(d["name"]) or {}
        rows = []
        for r in store.dns(d["name"], last.get("ip") or ""):
            k = _kind(r)
            f = found.get(k) or {}
            ok = f.get("ok")
            if k == "spf" and ok and relay["spf_include"] and f"include:{relay['spf_include']}" not in f.get("found", ""):
                ok = False                                # the relay was set after the last check
            rows.append({**r, "kind": k, "ok": ok, "found": f.get("found", "")})
        need = [r["ok"] for r in rows if r["required"]]
        domains.append({**d, "cloudflare": bool((last.get("cloudflare") or {}).get(d["name"])),
                        "checked": found.get("checked"), "records": rows,
                        "ok": None if not found.get("checked") else all(x is True for x in need)})
    return {"installed": True, "host": host, "ip": last.get("ip"), "services": system.services(),
            "certificate": "valid" if cert["real"] else "temporary",
            "certificate_note": "" if cert["real"] else store.setting("certificate_note"), "versions": system.versions(),
            "sending": {"mode": mode, "outbound25": sending.get("outbound25"), "ptr": sending.get("ptr"),
                        "checked": sending.get("checked")},
            "receiving": {"public": None, "ports": None, "last": None, "checked": None, **(last.get("receiving") or {})},
            "relay": relay, "queue": len(system.queue()), "domains": domains, "connection": connection()}


def install(domain: str, host: str | None = None, replace: bool = False) -> dict:
    """Install the packages, write the configuration for mail.<domain>, start the services, get the certificate
    through Caddy, add the domain. replace: take over mail packages that were already on the machine (their
    configuration files are kept aside and put back by uninstall)."""
    from ..infra import caddy, providers
    domain = store.clean_domain(domain)
    host = store.clean_domain(host or f"mail.{domain}")
    if store.ready():
        raise MailServerError("exists", "the mail server is already installed", 409)
    why = system.unsupported()
    if why:
        raise MailServerError("unsupported", why, 409)
    foreign = system.foreign_packages()
    if foreign and not replace:
        raise MailServerError("other_mail_server", f"this machine already has a mail program ({', '.join(foreign)}): "
                              "Harness does not replace it by itself. `maxxing mailserver install DOMAIN --replace` "
                              "takes it over (its configuration is kept aside).", 409)
    if not foreign and not system.dry() and not system._ours().exists():
        busy = [p for p in system.PORTS if system.port_busy(p)]
        if busy:
            raise MailServerError("port_taken", f"port {', '.join(map(str, busy))} is already used on this machine "
                                  "(another mail server?): stop it first", 409)
    ip = checks.public_ipv4()
    pointed = providers.cf_point(host, ip) if ip else {"done": False, "message": "no public IPv4 found"}
    system.claim()
    system.install_packages()
    if not system.restore_data() and not store.installed():   # installed before: domains, mailboxes and keys are back
        store.create()
    store.set_setting("ready", "0")                       # until the end: an install cut in the middle is run again
    store.set_setting("host", host)
    try:
        system.render(host)
        system.link_cert(host)
        system.open_firewall()
        system.start()
        if domain not in [d["name"] for d in store.list_domains()]:
            store.add_domain(domain)
        try:
            caddy.add_site(system.SITE, root=str(store.root() / "www"), host=host, kind="mail")
        except caddy.CaddyError as e:                     # no Caddy here: the temporary certificate stays
            if e.code != "exists":
                store.set_setting("certificate_note", str(e)[:300])
        for _ in range(12 if pointed.get("done") and not system.dry() else 0):   # the certificate, up to a minute
            if system.link_cert(host)["real"]:
                break
            time.sleep(5)
        if system.link_cert(host)["changed"]:
            system.reload("postfix")
            system.reload("dovecot")
        system.install_timer()
    except BaseException:
        try:
            caddy.remove_site(system.SITE)
        except caddy.CaddyError:
            pass
        system.uninstall()
        raise
    _save({"ip": ip, "cloudflare": {domain: bool(providers.cf_zones_of([domain]).get(domain))},
           "sending": {"checked": int(time.time()), "outbound25": checks.outbound25(), "ptr": checks.ptr(ip, host)}})
    store.set_setting("ready", "1")
    return {**status(), "pointed": pointed}


def uninstall(purge: bool = False) -> None:
    """Stop the mail server and remove its address from Caddy. The mail stays on disk unless purge; the mailboxes
    leave the E-mail page."""
    from .. import mail
    from ..infra import caddy
    if not store.installed():
        raise MailServerError("not_installed", "the mail server is not installed", 404)
    mine = {b["address"] for b in store.list_mailboxes()}
    try:
        caddy.remove_site(system.SITE)
    except caddy.CaddyError:
        pass
    system.uninstall(purge)
    for a in mail.list_accounts():
        if a.get("address") in mine:
            mail.delete_account(a["id"])


def check(domain: str | None = None) -> dict:
    """Check now: the DNS records of one domain (a second or two), or of every domain plus sending (port 25 out,
    reverse DNS) and receiving (a public address, the mail ports answered, the last mail that came from outside).
    Returns status()."""
    from ..infra import providers
    _need()
    host, last = store.host(), _last()
    public = checks.public_ipv4()
    ip = public or last.get("ip")
    doms = [d for d in store.list_domains() if not domain or d["name"] == domain]
    if domain and not doms:
        raise MailServerError("not_found", f"{domain} is not a domain of this server", 404)
    inc = store.relay()["spf_include"]
    with ThreadPoolExecutor(max_workers=6) as ex:
        f_dns = {d["name"]: ex.submit(checks.dns, d["name"], host, ip, d["selector"], inc) for d in doms}
        f_zone = ex.submit(providers.cf_zones_of, [d["name"] for d in doms])
        f_send = None if domain else (ex.submit(checks.outbound25), ex.submit(checks.ptr, ip, host))
        now = int(time.time())
        for name, f in f_dns.items():
            last.setdefault("dns", {})[name] = {**f.result(), "checked": now}
        zones = f_zone.result()
        for d in doms:
            last.setdefault("cloudflare", {})[d["name"]] = bool(zones.get(d["name"]))
        if f_send:
            last["sending"] = {"checked": now, "outbound25": f_send[0].result(), "ptr": f_send[1].result()}
            last["receiving"] = {"checked": now, "public": bool(public), "ports": system.listening(),
                                 "last": journal.last_received(system.logs(3000), [d["name"] for d in store.list_domains()])}
    last["ip"] = ip
    _save(last)
    return status()


def publish_dns(domain: str) -> dict:
    """Create the domain's records on Cloudflare (zone in the account of the vault's token). A record that is
    already there and differs is never changed, except one this tool created. {done, updated, same, conflicts}."""
    from ..infra import providers
    _need()
    ip = checks.public_ipv4() or _last().get("ip") or ""
    return providers.cf_records(store.dns(domain, ip), comment=CF_COMMENT, update_own=True)


def set_relay(host: str = "", port: int = 587, username: str = "", password: str | None = None,
              spf_include: str = "") -> dict:
    """Send through a relay (empty host: directly again). Refused when this machine cannot reach the relay's port
    (hosting providers that block 25 often block 465 too). The SPF record changes with the relay: it is brought up
    to date on the domains whose records Harness published on Cloudflare."""
    _need()
    host = (host or "").strip().lower()
    if host and not system.dry() and not checks._open(host, int(port), 8):
        raise MailServerError("unreachable", f"this server cannot reach {host} on port {port}: the hosting provider "
                              "blocks that port, or the name is wrong. Try the relay's other port (587 or 2525).", 409)
    before = store.relay()["spf_include"]
    out = store.set_relay(host, port, username, password, spf_include)
    if out["spf_include"] != before:
        for name, on in (_last().get("cloudflare") or {}).items():
            if on:
                try:
                    publish_dns(name)
                except MailServerError:
                    pass
    return out


def add_domain(name: str) -> dict:
    from ..infra import providers
    _need()
    d = store.add_domain(name)
    last = _last()
    last.setdefault("cloudflare", {})[d["name"]] = bool(providers.cf_zones_of([d["name"]]).get(d["name"]))
    _save(last)
    return d


def remove_domain(name: str) -> None:
    _need()
    doms = store.list_domains()
    if doms and doms[0]["name"] == store.clean_domain(name):
        raise MailServerError("in_use", "the first domain of the server stays: its name is the server's", 409)
    store.remove_domain(name)


# ---- mailboxes: here and on the E-mail page -----------------------------------------------------------------------

def _account_of(address: str) -> dict | None:
    from .. import mail
    return next((a for a in mail.list_accounts() if a.get("address") == address), None)


def create_mailbox(address: str, name: str = "", password: str | None = None, add_to_page: bool = True) -> dict:
    """Create the mailbox and (by default) add it to the E-mail page. The password comes back once."""
    from .. import mail
    _need()
    box = store.add_mailbox(address, password, name)
    if add_to_page and not _account_of(box["address"]):
        h = store.host()
        data = {"address": box["address"], "name": name or "", "username": box["address"], "label": box["address"],
                "imap_host": h, "imap_port": 993, "imap_tls": "ssl", "smtp_host": h, "smtp_port": 587,
                "smtp_tls": "starttls"}
        try:
            box["account"] = mail.add_account(data, box["password"], skip_test=True)[0]["id"]
        except mail.MailError as e:
            box["account_error"] = str(e)
    box["connection"] = connection()
    return box


def set_password(address: str, password: str | None = None) -> dict:
    """A new password (generated when none), on the server and in the key of the E-mail page."""
    from .. import mail, vault
    _need()
    pw = password or store.new_password()
    box = store.set_password(address, pw)
    acc = _account_of(box["address"])
    if acc:
        vault.put(mail.password_key(acc["id"]), pw, expose=False)
    return {**box, "password": pw}


def mailbox_password(address: str) -> str | None:
    """The password Harness keeps for a mailbox (key of the E-mail page), for the owner's eyes."""
    from .. import mail, vault
    acc = _account_of((address or "").strip().lower())
    return vault.get(mail.password_key(acc["id"])) if acc else None


def delete_mailbox(address: str, purge: bool = False) -> None:
    from .. import mail
    _need()
    store.remove_mailbox(address, purge)
    acc = _account_of((address or "").strip().lower())
    if acc:
        mail.delete_account(acc["id"])
