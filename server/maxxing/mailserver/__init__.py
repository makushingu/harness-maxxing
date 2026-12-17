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

__all__ = ["MailServerError", "status", "install", "uninstall", "check", "publish_dns", "unpublish_dns", "add_domain",
           "remove_domain", "refresh", "create_mailbox", "set_password", "mailbox_password", "delete_mailbox", "connection"]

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


def _merge(change) -> None:
    """Read the kept answers again, change(last) them, save: under the lock, so that two checks (or a check and a new
    domain) at the same time each keep what they found."""
    with store.lock():
        last = _last()
        change(last)
        _save(last)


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
    # Harness or Dovecot changed: the files are written again by refresh() (the daily timer, the CLI, the page's
    # button), never here: the page asks every 30 s, from several tabs
    stale = store.setting("rendered") != system.signature()
    cert = system.link_cert(host)
    if cert["changed"]:                                   # Caddy got the certificate since the last look
        try:                                              # the page shows the services' state; refresh() says why
            system.reload("postfix")
            system.reload("dovecot")
        except MailServerError:
            pass
    last = _last()
    sending = last.get("sending") or {}
    mode = "blocked" if sending.get("outbound25") is False else "direct"
    domains = []
    for d in store.list_domains():
        found = (last.get("dns") or {}).get(d["name"]) or {}
        rows = []
        for r in store.dns(d["name"], last.get("ip") or ""):
            k = _kind(r)
            f = found.get(k) or {}
            rows.append({**r, "kind": k, "ok": f.get("ok"), "found": f.get("found", "")})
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
            "queue": system.queue_count(), "domains": domains, "connection": connection(), "needs_refresh": stale}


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
    other = [p for p in foreign if p.startswith(("exim4", "sendmail"))]
    if other:                                             # installing Postfix removes them: nothing to give back
        raise MailServerError("other_mail_server", f"this machine already has a mail program ({', '.join(other)}): "
                              "installing Postfix would remove it. Uninstall it first if it is not used.", 409)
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
    if foreign:
        system.remember_services()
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
        if _await_certificate(host, 12 if pointed.get("done") and not system.dry() else 0):
            system.reload("postfix")
            system.reload("dovecot")
        system.install_timer()
        store.set_setting("rendered", system.signature())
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


def _await_certificate(host: str, tries: int) -> bool:
    """Wait for Caddy's certificate of the mail name (5 s per try) and point to it. True when the links changed since
    the daemons were started, on any call: they must read it again."""
    changed = False
    for _ in range(tries):
        cert = system.link_cert(host)
        changed |= cert["changed"]
        if cert["real"]:
            break
        time.sleep(5)
    return system.link_cert(host)["changed"] or changed


def refresh() -> dict:
    """Run every day (and by `maxxing mailserver refresh`): point to the certificate Caddy holds now, and write the
    configuration again when Dovecot or Harness changed since. {certificate, rewritten}."""
    _need()
    with store.lock():                                    # one at a time: the page, the CLI and the timer
        host = store.host()
        rewritten = store.setting("rendered") != system.signature()
        if rewritten:
            system.render(host)
            system.start()
            system.install_timer()
            store.set_setting("rendered", system.signature())
        cert = system.link_cert(host)
        if cert["changed"] or not rewritten:              # a renewed certificate is read again
            system.reload("postfix")
            system.reload("dovecot")
    return {"certificate": "valid" if cert["real"] else "temporary", "rewritten": rewritten}


def unpublish_dns(domains: list[str], host: str = "", keep: list[str] | None = None, keep_address: str = "") -> dict | None:
    """Delete from Cloudflare the records publish_dns made (comment CF_COMMENT) for these domains (their names and
    the names under them, except the mail name and the names of `keep`, hosted domains that stay, such as a
    subdomain) and, when given, the mail name's own. keep_address: a name whose A/AAAA records stay (the mail
    name of a server that keeps running; its other records, such as an MX when it is also a removed domain, go).
    None without a Cloudflare key; else {removed: [..], errors: [..]}: a failure is told, never blocking."""
    from ..infra import providers
    _, token = providers._key(providers.CF_TOKEN_KEYS)
    if not token:
        return None
    out: dict = {"removed": [], "errors": []}
    cf = providers._CF(token)
    try:
        zones = cf.all("/zones", 50)
        for name in [*domains, *([host] if host else [])]:
            zone = next((z for z in sorted(zones, key=lambda z: -len(z["name"]))
                         if name == z["name"] or name.endswith("." + z["name"])), None)
            if not zone:
                continue
            for r in cf.all(f"/zones/{zone['id']}/dns_records", 100):
                n = str(r.get("name") or "").rstrip(".").lower()
                mine = n == name if name == host else (n == name or n.endswith("." + name)) and n != host \
                    and not any(n == k or n.endswith("." + k) for k in keep or [] if k.endswith("." + name)) \
                    and n not in (keep or []) and not (n == keep_address and r.get("type") in ("A", "AAAA"))
                if r.get("comment") != CF_COMMENT or not mine:
                    continue
                label = f"{r.get('type')} {n}"
                try:
                    j = cf.c.delete(f"{providers.cf_api()}/zones/{zone['id']}/dns_records/{r['id']}").json()
                    (out["removed"] if j.get("success") else out["errors"]).append(label)
                except Exception as e:  # noqa: BLE001 - told, never blocking
                    out["errors"].append(f"{label}: {type(e).__name__}")
    except providers.ProviderError as e:
        out["errors"].append(e.message)
    except Exception as e:  # noqa: BLE001 - Cloudflare never blocks a removal
        out["errors"].append(f"Cloudflare unreachable: {type(e).__name__}")
    finally:
        cf.c.close()
    return out


def uninstall(purge: bool = False) -> dict | None:
    """Stop the mail server and remove its address from Caddy, and the DNS records it published on Cloudflare
    (unpublish_dns, returned). The mail stays on disk unless purge; the mailboxes leave the E-mail page."""
    from .. import mail
    from ..infra import caddy
    if not store.installed():
        raise MailServerError("not_installed", "the mail server is not installed", 404)
    mine, host = {b["address"] for b in store.list_mailboxes()}, store.host()
    names = [d["name"] for d in store.list_domains()]
    try:
        caddy.remove_site(system.SITE)
    except caddy.CaddyError:
        pass
    system.uninstall(purge)
    for a in mail.list_accounts():
        if a.get("address") in mine and (a.get("imap_host") or "").lower() == host:   # the same address read elsewhere stays
            mail.delete_account(a["id"])
    return unpublish_dns(names, host)


def check(domain: str | None = None) -> dict:
    """Check now: the DNS records of one domain (a second or two), or of every domain plus sending (port 25 out,
    reverse DNS) and receiving (a public address, the mail ports answered, the last mail that came from outside).
    Returns status()."""
    from ..infra import providers
    _need()
    domain = store.clean_domain(domain) if domain else None
    host = store.host()
    public = checks.public_ipv4()
    ip = public or _last().get("ip")
    doms = [d for d in store.list_domains() if not domain or d["name"] == domain]
    if domain and not doms:
        raise MailServerError("not_found", f"{domain} is not a domain of this server", 404)
    def one(d: dict) -> dict:
        return checks.dns(d["name"], host, ip, d["selector"], store.dkim_public(d["name"], d["selector"]))
    with ThreadPoolExecutor(max_workers=8) as ex:
        # everything at once: the ports and the log while DNS answers
        f_recv = None if domain else (ex.submit(system.listening), ex.submit(system.logs, 3000))
        f_send = None if domain else (ex.submit(checks.outbound25), ex.submit(checks.ptr, ip, host))
        f_zone = ex.submit(providers.cf_zones_of, [d["name"] for d in doms])
        f_dns = {d["name"]: ex.submit(one, d) for d in doms}
        now = int(time.time())
        found = {name: {**f.result(), "checked": now} for name, f in f_dns.items()}
        zones = f_zone.result()
        sending = receiving = None
        if f_send and f_recv:
            sending = {"checked": now, "outbound25": f_send[0].result(), "ptr": f_send[1].result()}
            receiving = {"checked": now, "public": bool(public), "ports": f_recv[0].result(),
                         "last": journal.last_received(f_recv[1].result(), [d["name"] for d in store.list_domains()])}

    def change(last: dict) -> None:                       # only what this check found
        last.setdefault("dns", {}).update(found)
        for d in doms:
            last.setdefault("cloudflare", {})[d["name"]] = bool(zones.get(d["name"]))
        if sending:
            last["sending"], last["receiving"] = sending, receiving
        last["ip"] = ip
    _merge(change)
    return status()


def publish_dns(domain: str) -> dict:
    """Create the domain's records on Cloudflare (zone in the account of the vault's token). A record that is
    already there and differs is never changed, except one this tool created. {done, updated, same, conflicts}."""
    from ..infra import providers
    _need()
    ip = checks.public_ipv4() or _last().get("ip") or ""
    return providers.cf_records(store.dns(domain, ip), comment=CF_COMMENT, update_own=True)


def add_domain(name: str) -> dict:
    from ..infra import providers
    _need()
    d = store.add_domain(name)
    on_cf = bool(providers.cf_zones_of([d["name"]]).get(d["name"]))
    _merge(lambda last: last.setdefault("cloudflare", {}).__setitem__(d["name"], on_cf))
    return d


def remove_domain(name: str) -> dict | None:
    """Remove a domain, and the DNS records published for it on Cloudflare (unpublish_dns, returned)."""
    _need()
    name = store.clean_domain(name)
    store.remove_domain(name)                             # refuses the last one, in its transaction
    doms = store.list_domains()
    # a hosted subdomain keeps its own, the mail name its A record
    return unpublish_dns([name], "", [d["name"] for d in doms], keep_address=store.host())


# ---- mailboxes: here and on the E-mail page -----------------------------------------------------------------------

def _account_of(address: str) -> dict | None:
    """The E-mail page account of a mailbox of this server (the same address read elsewhere is another account)."""
    from .. import mail
    h = store.host()
    return next((a for a in mail.list_accounts() if a.get("address") == address
                 and (a.get("imap_host") or "").lower() == h), None)


def create_mailbox(address: str, name: str = "", password: str | None = None, add_to_page: bool = True) -> dict:
    """Create the mailbox and (by default) add it to the E-mail page. The password comes back once."""
    from .. import mail, vault
    _need()
    box = store.add_mailbox(address, password, name)
    acc = _account_of(box["address"])
    if acc:                                               # already on the E-mail page: it signs in with the new password
        vault.put(mail.password_key(acc["id"]), box["password"], expose=False)
        box["account"] = acc["id"]
    elif add_to_page and not any(a.get("address") == box["address"] for a in mail.list_accounts()):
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
    system.kick(box["address"])                           # signed in with the old password: signed out
    acc = _account_of(box["address"])
    if acc:
        vault.put(mail.password_key(acc["id"]), pw, expose=False)
    return {**box, "password": pw, "kept": bool(acc)}


def mailbox_password(address: str) -> str | None:
    """The password Harness keeps for a mailbox (key of the E-mail page), for the owner's eyes."""
    from .. import mail, vault
    acc = _account_of((address or "").strip().lower())
    return vault.get(mail.password_key(acc["id"])) if acc else None


def delete_mailbox(address: str, purge: bool = False) -> None:
    from .. import mail
    _need()
    store.remove_mailbox(address, purge)
    system.kick((address or "").strip().lower())
    acc = _account_of((address or "").strip().lower())
    if acc:
        mail.delete_account(acc["id"])
