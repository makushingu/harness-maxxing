"""What the mail server page verifies, only when asked: the DNS records of a domain, and whether this machine may
send by itself (outgoing port 25 open, reverse DNS of its address = the mail name)."""
from __future__ import annotations

import ipaddress
import socket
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


def public_ipv4() -> str | None:
    """This server's public IPv4, as other machines see it (the address of the default route)."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("1.1.1.1", 53))
            ip = s.getsockname()[0]
        return ip if ipaddress.ip_address(ip).is_global else None
    except OSError:
        return None


def _dkim_p(record: str) -> str:
    """The public key (p=) of a DKIM record, without the spaces DNS providers may add."""
    for part in record.split(";"):
        k, _, v = part.strip().partition("=")
        if k.strip() == "p":
            return "".join(v.split())
    return ""


def dns(domain: str, host: str, ip: str | None, selector: str, dkim_key: str = "") -> dict[str, dict]:
    """{a, mx, spf, dkim, dmarc: {ok, found}}: is each record of the domain published as the server needs it?
    dkim_key: the public key the server signs with (a record with another key fails). ok None = DNS could not be read."""
    out: dict[str, dict] = {}
    try:
        with httpx.Client(timeout=8) as c:
            a = _q(c, host, "A")
            out["a"] = {"ok": bool(a) and (ip is None or ip in a), "found": ", ".join(a)}
            mx = sorted({m.split()[-1].rstrip(".").lower() for m in _q(c, domain, "MX")})
            out["mx"] = {"ok": host in mx, "found": ", ".join(mx)}
            spf = [t for t in _txt(c, domain) if t.lower().startswith("v=spf1")]
            ok = len(spf) == 1 and any(k in spf[0].split() for k in ("mx", f"a:{host}", f"ip4:{ip}"))
            out["spf"] = {"ok": ok, "found": " | ".join(spf)}
            dk = [t for t in _txt(c, f"{selector}._domainkey.{domain}") if "p=" in t]
            out["dkim"] = {"ok": bool(dk) and (not dkim_key or any(_dkim_p(t) == dkim_key for t in dk)),
                           "found": (dk[0][:60] + "...") if dk else ""}
            dm = [t for t in _txt(c, f"_dmarc.{domain}") if t.upper().startswith("V=DMARC1")]
            out["dmarc"] = {"ok": bool(dm), "found": dm[0] if dm else ""}
    except (httpx.HTTPError, ValueError) as e:
        for k in ("a", "mx", "spf", "dkim", "dmarc"):
            out.setdefault(k, {"ok": None, "found": f"DNS not readable: {type(e).__name__}"})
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
