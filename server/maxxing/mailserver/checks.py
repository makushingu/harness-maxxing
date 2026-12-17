"""What the mail server page verifies, only when asked: the DNS records of a domain, and whether this machine may
send by itself (outgoing port 25 open, reverse DNS of its address = the mail name)."""
from __future__ import annotations

import ipaddress
import socket
import time
from concurrent.futures import ThreadPoolExecutor

import httpx

from ..infra import dnsinfo

T = {"A": 1, "MX": 15, "TXT": 16, "PTR": 12}
OUTBOUND_MX = ("gmail-smtp-in.l.google.com", "mx1.mail.ovh.net", "outlook-com.olc.protection.outlook.com")


def _q(c: httpx.Client, name: str, rtype: str) -> list[str]:
    return [a["data"] for a in dnsinfo._query(c, name, rtype) if a.get("type") == T[rtype]]


def _txt(c: httpx.Client, name: str) -> list[str]:
    # DNS-over-HTTPS gives TXT data quoted, long records split in several quoted strings
    return ["".join(p for p in x.split('"') if p.strip()) if '"' in x else x for x in _q(c, name, "TXT")]


_egress: dict = {}


def _egress_ipv4() -> str | None:
    """The address other machines see when this one goes out (Cloudflare's trace), kept 10 minutes."""
    if time.time() - _egress.get("at", 0) < 600:
        return _egress.get("ip")
    ip = None
    try:
        r = httpx.get("https://1.1.1.1/cdn-cgi/trace", timeout=4)
        found = next((x[3:] for x in r.text.splitlines() if x.startswith("ip=")), "")
        ip = found if found and ipaddress.ip_address(found).version == 4 and ipaddress.ip_address(found).is_global \
            else None
    except (httpx.HTTPError, ValueError):
        pass
    _egress.update(at=time.time(), ip=ip)
    return ip


def public_ipv4() -> str | None:
    """This server's public IPv4, as other machines see it: the address of the default route, or - behind the 1:1
    address translation of clouds such as AWS, Google Cloud, Azure, Oracle - the one it goes out with."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("1.1.1.1", 53))
            ip = s.getsockname()[0]
    except OSError:
        return None
    return ip if ipaddress.ip_address(ip).is_global else _egress_ipv4()


def _dkim_p(record: str) -> str:
    """The public key (p=) of a DKIM record, without the spaces DNS providers may add."""
    for part in record.split(";"):
        k, _, v = part.strip().partition("=")
        if k.strip() == "p":
            return "".join(v.split())
    return ""


def spf_covers(record: str, domain: str, host: str, ip: str | None, a_of=lambda name: []) -> bool:
    """Does this SPF record let the server send? A pass term (no qualifier or +, any case) among: mx (of the domain),
    a (of the mail name, or of a name whose A records hold the server's address: a_of(name)), ip4 holding the address.
    include: and redirect= are not followed (the record the page gives never needs them)."""
    for term in record.lower().split()[1:]:        # in order: the first term that matches decides
        passes = term[:1] not in "-~?"
        term = term.lstrip("+-~?")
        base = term.split("/", 1)[0]
        mech, _, target = base.partition(":")
        target = target.rstrip(".")
        if mech == "mx" and target in ("", domain):
            return passes
        if mech == "a":
            name = target or domain
            if name == host or (ip and ip in a_of(name)):
                return passes
        if mech == "ip4" and ip and target:
            try:
                if ipaddress.ip_address(ip) in ipaddress.ip_network(term[4:], strict=False):
                    return passes
            except ValueError:
                pass
    return False


def dns(domain: str, host: str, ip: str | None, selector: str, dkim_key: str = "") -> dict[str, dict]:
    """{a, mx, spf, dkim, dmarc: {ok, found}}: is each record of the domain published as the server needs it?
    dkim_key: the public key the server signs with (a record with another key fails). ok None = DNS could not be read."""
    out: dict[str, dict] = {}
    with httpx.Client(timeout=8) as c:
        def a_rec() -> dict:
            a = _q(c, host, "A")
            return {"ok": bool(a) and (ip is None or ip in a), "found": ", ".join(a)}

        def mx_rec() -> dict:
            mx = sorted({m.split()[-1].rstrip(".").lower() for m in _q(c, domain, "MX")})
            return {"ok": host in mx, "found": ", ".join(mx)}

        def spf_rec() -> dict:
            spf = [t for t in _txt(c, domain) if t.lower().startswith("v=spf1")]
            ok = len(spf) == 1 and spf_covers(spf[0], domain, host, ip, lambda n: _q(c, n, "A"))
            return {"ok": ok, "found": " | ".join(spf)}

        def dkim_rec() -> dict:
            dk = [t for t in _txt(c, f"{selector}._domainkey.{domain}") if "p=" in t]
            return {"ok": bool(dk) and (not dkim_key or any(_dkim_p(t) == dkim_key for t in dk)),
                    "found": (dk[0][:60] + "...") if dk else ""}

        def dmarc_rec() -> dict:
            dm = [t for t in _txt(c, f"_dmarc.{domain}") if t.upper().startswith("V=DMARC1")]
            return {"ok": bool(dm), "found": dm[0] if dm else ""}

        jobs = {"a": a_rec, "mx": mx_rec, "spf": spf_rec, "dkim": dkim_rec, "dmarc": dmarc_rec}
        with ThreadPoolExecutor(max_workers=len(jobs)) as ex:            # at once: 1-2 s, not 5 answers in a row
            futures = {k: ex.submit(f) for k, f in jobs.items()}
            for k, f in futures.items():
                try:
                    out[k] = f.result()
                except (httpx.HTTPError, ValueError) as e:
                    out[k] = {"ok": None, "found": f"DNS not readable: {type(e).__name__}"}
    return out


def _open(host: str, port: int = 25, timeout: float = 6) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def outbound25() -> bool:
    """Can this machine reach other mail servers on port 25? (Many hosting providers block it.)"""
    with ThreadPoolExecutor(max_workers=len(OUTBOUND_MX)) as ex:
        return any(ex.map(_open, OUTBOUND_MX))


def ptr(ip: str | None, host: str) -> dict:
    """{ok, found}: the reverse DNS of the address is the mail name (set at the hosting provider)."""
    if not ip:
        return {"ok": None, "found": ""}
    try:
        with httpx.Client(timeout=8) as c:
            found = [p.rstrip(".").lower() for p in _q(c, ".".join(reversed(ip.split("."))) + ".in-addr.arpa", "PTR")]
    except (httpx.HTTPError, ValueError):
        return {"ok": None, "found": ""}
    return {"ok": host in found, "found": ", ".join(found)}
