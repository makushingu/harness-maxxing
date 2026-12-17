"""Team between servers: connections, signed requests, delivery. See docs/dev/INTERNALS.md#maxxing.teampeer.

Every Harness talks straight to the others over HTTPS - no server in between, ours included. Standard library only.

Connecting (one-time invitation, the code never travels):
  A: create_invite() -> "<A address>#<code>" (32 random bytes, 15 min, one use), sent by A through a channel A trusts.
  B: join(invitation) -> POST A/api/team-peer/hello {from, to, nonce_b, proof = HMAC(code, hello|from|to|nonce_b),
     profile}. A finds the open invitation the proof matches, consumes it, answers {nonce_a, proof_a, profile}.
     Both derive the link key K = HMAC(code, key|A|B|nonce_a|nonce_b) and show the same fingerprint (sha256(K)).
  A sees a request and accepts it (or refuses): the `accept` event, signed with K, is delivered at once - an address
  B lied about cannot answer it, so the contact is not created.
Requests between servers: headers X-Team-From / -Time / -Nonce / -Sig, Sig = HMAC(K, method|path|from|to|time|nonce|
sha256(body)); refused when the time is off by more than 5 min, the nonce was seen, or no key of that sender checks.
Groups (no host): the creator sends the group to every member with, for each other member, a key for that pair (unless
they are already contacts: a key handed by someone else is never stored for a contact); each member then sends its
events straight to every other member. A group key only signs messages, votes, reactions and pins of its own group, and only
its files: never contact events (accept, refuse, bye, profile) nor a group change.
Files stay on the sender's server: the event carries their ids, every member downloads them with a signed GET.
Outgoing requests go only to https addresses with public IPs (`team_insecure` / MAXXING_TEAM_INSECURE=1: local tests).
"""
from __future__ import annotations

import base64
import contextlib
import hashlib
import hmac
import ipaddress
import json
import logging
import os
import secrets
import socket
import threading
import time
import unicodedata
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import urlsplit

import httpcore
import httpx

from . import bus, config, profile_photo

log = logging.getLogger("maxxing.teampeer")

INVITE_TTL = 15 * 60
CLOCK_SKEW = 300
NONCE_TTL = 15 * 60
TIMEOUT = 10.0
RETRY = (10, 30, 60, 300, 900, 3600, 3 * 3600, 6 * 3600)   # seconds before each new try
OUTBOX_DAYS = 7
NEWER_KINDS = ("pin",)          # chat events older servers do not know: a refusal of one is final (never retried)
HELLO_FAILS = 5                                            # wrong invitations per IP and hour, then refused
INBOX_PER_MIN = 240                                        # requests per sender IP and minute

_lock = config.ProcessLock("team-peer")       # also written by `maxxing team send` (outbox, shared files)
_STARTED = time.time()                                     # nonces live in memory: nothing signed before this is taken
_nonces: dict[str, float] = {}
_fails: dict[str, list[float]] = {}
_hits: dict[str, list[float]] = {}
_wake = threading.Event()
_worker: threading.Thread | None = None


class PeerError(Exception):
    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status, self.code, self.message = status, code, message


# ---- this server's address ------------------------------------------------------------------------------------
def insecure() -> bool:
    return os.environ.get("MAXXING_TEAM_INSECURE") == "1" or bool(config.load_config().get("team_insecure"))


_NAT64_LOCAL = ipaddress.ip_network("64:ff9b:1::/48")
_NAT64 = ipaddress.ip_network("64:ff9b::/96")


def _ip_kind(host: str) -> str:
    """public | tailscale | private for an IP or a host name (resolved)."""
    if host.endswith(".ts.net"):
        return "tailscale"
    if host == "localhost" or host.endswith((".local", ".internal")):
        return "private"
    try:
        ips = [ipaddress.ip_address(host)]
    except ValueError:
        try:
            ips = [ipaddress.ip_address(i[4][0]) for i in socket.getaddrinfo(host, None)]
        except OSError:
            return "unknown"
    for ip in ips:
        if ip.version == 6 and ip in _NAT64_LOCAL:            # local-use NAT64: any address behind it may be internal
            return "private"
        if ip.version == 6 and ip in _NAT64:                  # an IPv4 address in disguise: judge the one inside
            ip = ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF)
        if ip.version == 4 and ip in ipaddress.ip_network("100.64.0.0/10"):
            return "tailscale"
        if not ip.is_global:
            return "private"
    return "public"


def _same(given: str, expected: str) -> bool:
    """Constant-time check of a proof or signature (non-ASCII text is just wrong: compare_digest would raise on it)."""
    return hmac.compare_digest(given.encode("utf-8", "surrogatepass"), expected.encode())


def normalize(address: str) -> str:
    """'https://Ui.Example.com/' -> 'https://ui.example.com' (scheme + host + port, nothing else)."""
    try:
        u = urlsplit((address or "").strip())
        port = f":{u.port}" if u.port else ""          # a port out of 0-65535 raises ValueError
    except ValueError:
        raise PeerError(400, "bad_address", "An address looks like https://ui.example.com") from None
    if u.scheme not in ("https", "http") or not u.hostname or u.username or u.password:
        raise PeerError(400, "bad_address", "An address looks like https://ui.example.com")
    host = u.hostname.lower()
    if ":" in host:                                  # an IPv6 literal: without its brackets the port cannot be told apart
        host = f"[{host}]"
    return f"{u.scheme}://{host}{port}"


def readiness() -> dict:
    """Can this server connect? -> {ok, address, reason: '' | no_address | not_https | tailscale | local}."""
    raw = (config.load_config().get("public_url") or "").strip()
    if not raw:
        return {"ok": False, "address": "", "reason": "no_address"}
    try:
        addr = normalize(raw)
    except PeerError:
        return {"ok": False, "address": raw, "reason": "no_address"}
    if insecure():
        return {"ok": True, "address": addr, "reason": ""}
    reason = {"tailscale": "tailscale", "private": "local"}.get(_ip_kind(urlsplit(addr).hostname or ""))
    reason = reason or ("" if addr.startswith("https://") else "not_https")
    return {"ok": not reason, "address": addr, "reason": reason}


OWN_TTL = 60.0                                             # own_address() resolves the public URL at most this often
_own: tuple[tuple, float, dict] | None = None


def own_address() -> str:
    """This server's address (readiness() is cached OWN_TTL s per public URL: it resolves the host name)."""
    global _own
    key = ((config.load_config().get("public_url") or "").strip(), insecure())
    now = time.monotonic()
    if _own is None or _own[0] != key or now - _own[1] > OWN_TTL:
        _own = (key, now, readiness())
    r = _own[2]
    if not r["ok"]:
        raise PeerError(409, "not_reachable", "This server cannot connect: " + r["reason"])
    return r["address"]


def _check_target(addr: str) -> str:
    """An address we may call: https and a public IP (any in insecure mode), never this server."""
    addr = normalize(addr)
    if insecure():
        return addr
    if not addr.startswith("https://"):
        raise PeerError(400, "not_https", "Only https addresses")
    if _ip_kind(urlsplit(addr).hostname or "") != "public":
        raise PeerError(400, "not_public", "This address is not reachable from the internet")
    return addr


class _PublicBackend(httpcore.SyncBackend):
    """Resolves the host once and connects to that very IP, refused unless public: a name that answers a public IP
    to _check_target then 127.0.0.1 to the connection (DNS rebinding) never reaches this server. TLS still checks the
    host name (httpcore passes it as server_hostname)."""

    def connect_tcp(self, host, port, timeout=None, local_address=None, socket_options=None):
        try:
            infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
        except OSError as e:
            raise httpcore.ConnectError(str(e)) from None
        ips = [i[4][0] for i in infos]
        if not ips or any(_ip_kind(ip) != "public" for ip in ips):
            raise httpcore.ConnectError(f"{host} does not resolve to a public address")
        return super().connect_tcp(ips[0], port, timeout, local_address, socket_options)


_client_lock = threading.Lock()
_public_client: httpx.Client | None = None


def _http():
    """What calls other servers: plain httpx in insecure mode, else a client that only connects to the IP it checked."""
    global _public_client
    if insecure():
        return httpx
    with _client_lock:
        if _public_client is None:
            t = httpx.HTTPTransport()
            t._pool._network_backend = _PublicBackend()
            _public_client = httpx.Client(transport=t)
        return _public_client


def pid(address: str) -> str:
    """The local person id of an address."""
    return "p_" + hashlib.sha256(address.encode()).hexdigest()[:10]


# ---- stored state ---------------------------------------------------------------------------------------------
def _path() -> Path:
    return config.state_dir("team") / "peers.json"


def _load() -> dict:
    doc = config.read_json(_path(), None)
    doc = doc if isinstance(doc, dict) else {}
    doc.setdefault("peers", {})       # address -> {key, status, name, emoji, color, fingerprint, last_seen, group_keys}
    doc.setdefault("invites", [])     # [{code, expires}]
    doc.setdefault("files", {})       # file id -> {path, chat, name, size, mime}
    doc.setdefault("outbox", [])      # [{id, to, event, tries, next, created, chat, msg}]
    return doc


_peeked: tuple[tuple | None, dict] | None = None


def _sig(path: Path) -> tuple | None:
    """What tells a file changed (peers.json here, team.json in team)."""
    try:
        st = path.stat()
    except OSError:
        return None
    return (st.st_ino, st.st_mtime_ns, st.st_size)


def _peek() -> dict:
    """peers.json for reading only (never change what it returns): parsed again only when the file changed."""
    global _peeked
    cached = _peeked
    if (sig := _sig(_path())) is None or cached is None or cached[0] != sig:
        cached = _peeked = (sig, _load())
    return cached[1]


def _known(p: dict) -> bool:
    """A Team person: a contact, or a member of a group we share (a request alone is not)."""
    return p.get("status") in ("accepted", "group") or bool(p.get("group_keys"))


def _save(doc: dict) -> None:
    global _peeked
    config.keep_damaged(_path())                        # a file that did not parse was read as empty: keep it first
    config.write_json(_path(), doc, mode=0o600)
    _peeked = None
    bus.invalidate("team")
    try:                            # people gone or photos changed: their old copies go too
        profile_photo.prune({pid(a): str(p.get("photo") or "") for a, p in doc["peers"].items() if _known(p)})
    except OSError:
        log.warning("team: could not prune the cached photos", exc_info=True)


def _b64(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).decode().rstrip("=")


def _unb64(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def _mac(key: bytes, *parts: str) -> str:
    return hmac.new(key, "\n".join(parts).encode(), hashlib.sha256).hexdigest()


def fingerprint(key: bytes) -> str:
    h = hashlib.sha256(key).hexdigest()[:8].upper()
    return f"{h[:4]}-{h[4:]}"


def peers() -> dict:
    with _lock:
        return _load()["peers"]


def _invisible_free(s: str) -> str:
    """s without its format characters (zero-width spaces, BOM, direction marks...): they show nothing."""
    return "".join(c for c in s if unicodedata.category(c) != "Cf")


def _name_key(name: str) -> str:
    """How a name looks on screen: compatibility forms folded (full-width letters...), invisible characters dropped,
    case and spaces ignored."""
    return " ".join(_invisible_free(unicodedata.normalize("NFKC", name)).split()).casefold()


def people() -> dict:
    """Contacts as Team people (accepted ones, and members of shared groups), keyed by person id."""
    out = {}
    now = time.time()
    peers = _peek()["peers"]
    contacts = {_name_key(str(p.get("name") or "")) for p in peers.values() if p.get("status") == "accepted"} - {""}
    for addr, p in peers.items():
        if not _known(p):
            continue                # a group member with a request not answered yet stays in its groups
        seen = now - float(p.get("last_seen") or 0)
        name = str(p.get("name") or "") or urlsplit(addr).hostname or ""
        if p.get("status") != "accepted" and _name_key(name) in contacts:
            # its name was given by a group's creator: never shown as the exact name of one of my contacts
            name = f"{name} ({urlsplit(addr).hostname})"
        out[pid(addr)] = {"name": name, "emoji": p.get("emoji", ""),
                          "color": p.get("color") or "zinc", "photo": p.get("photo", ""), "photo_url": photo_url(addr, p),
                          "server": urlsplit(addr).hostname, "address": addr,
                          "status": "online" if seen < ONLINE_S + SEEN_WRITE_S else "away" if seen < 3600 else "offline",
                          "contact": p.get("status") == "accepted", "peer": True,
                          "last_seen": float(p.get("last_seen") or 0)}
    return out


def connections() -> dict:
    """For the Connections dialog: readiness, contacts, requests to answer, requests sent."""
    r = readiness()
    with _lock:
        doc = _load()
        now = time.time()
        rows = [{"address": a, "id": pid(a), "name": p.get("name", ""), "emoji": p.get("emoji", ""),
                 "color": p.get("color", ""), "photo_url": photo_url(a, p), "status": p["status"], "fingerprint": p.get("fingerprint", ""),
                 "since": p.get("since", 0), "last_seen": p.get("last_seen", 0)}
                for a, p in doc["peers"].items() if p.get("status") in ("accepted", "request", "waiting")]
        invites = sum(1 for i in doc["invites"] if i["expires"] > now)
    return r | {"insecure": insecure(), "contacts": rows, "open_invites": invites}


def _profile() -> dict:
    from .api.settings import profile
    p = profile()
    return {"name": p["name"][:32], "emoji": p["emoji"][:8], "color": p["color"][:12], "photo": p["photo"]}


def _clean_profile(p: dict) -> dict:
    p = p if isinstance(p, dict) else {}
    photo = str(p.get("photo") or "")          # the version of its photo (servers before 2.0.0a132 send none)
    return {"name": " ".join(_invisible_free(str(p.get("name") or "")).split())[:32], "emoji": str(p.get("emoji") or "")[:8],
            "color": str(p.get("color") or "")[:12], "photo": photo if profile_photo.VERSION.fullmatch(photo) else ""}


def photo_url(address: str, p: dict) -> str:
    """Where the UI shows a contact's photo ("" = none), fetched once per version (profile_photo.cached())."""
    v = str(p.get("photo") or "")
    return f"/api/team/people/{pid(address)}/photo?v={v}" if profile_photo.VERSION.fullmatch(v) else ""


# ---- connecting -----------------------------------------------------------------------------------------------
def create_invite() -> dict:
    addr = own_address()
    code = _b64(secrets.token_bytes(32))
    with _lock:
        doc = _load()
        now = time.time()
        doc["invites"] = [i for i in doc["invites"] if i["expires"] > now][-20:]
        doc["invites"].append({"code": code, "expires": now + INVITE_TTL})
        _save(doc)
    return {"invitation": f"{addr}#{code}", "expires": now + INVITE_TTL}


def join(invitation: str) -> dict:
    """B's side: use an invitation of A. -> the contact, waiting for A's answer."""
    me = own_address()
    raw = (invitation or "").strip()
    if "#" not in raw:
        raise PeerError(400, "bad_invitation", "An invitation looks like https://ui.example.com#code")
    addr_raw, code = raw.rsplit("#", 1)
    addr = _check_target(addr_raw)
    if addr == me:
        raise PeerError(400, "self", "This is your own invitation")
    if (key0 := _key_ok(code)) is None:
        raise PeerError(400, "bad_invitation", "Damaged invitation")
    nonce_b = _b64(secrets.token_bytes(16))
    body = {"from": me, "to": addr, "nonce": nonce_b, "proof": _mac(key0, "hello", me, addr, nonce_b), "profile": _profile()}
    try:
        r = _request("POST", f"{addr}/api/team-peer/hello", TIMEOUT, json=body)
    except httpx.HTTPError as e:
        raise PeerError(502, "unreachable", f"{addr} does not answer ({type(e).__name__})") from None
    if r.status_code == 409:
        raise PeerError(409, "already_connected", f"{addr} already has you as a contact or a request: ask them to remove "
                                                  "you, then use a new invitation")
    if r.status_code != 200:
        msg = "The invitation was refused (used, expired or wrong)" if r.status_code in (403, 404, 410) else f"{addr} answered {r.status_code}"
        raise PeerError(400 if r.status_code < 500 else 502, "refused", msg)
    try:
        data = _scrub(r.json())      # like hello: a lone surrogate would fail the MAC or the save
        nonce_a, proof_a = str(data["nonce"])[:64], str(data["proof"])
    except (ValueError, KeyError, TypeError):
        raise PeerError(502, "bad_answer", "Unexpected answer") from None
    if not _same(proof_a, _mac(key0, "welcome", addr, me, nonce_a, nonce_b)):
        raise PeerError(502, "bad_answer", "The other server could not prove it made this invitation")
    key = _unb64(_mac_b(key0, "key", addr, me, nonce_a, nonce_b))
    with _lock:
        doc = _load()
        doc["peers"][addr] = {**doc["peers"].get(addr, {}), **_clean_profile(data.get("profile")), "key": _b64(key),
                              "status": "waiting", "fingerprint": fingerprint(key), "since": time.time()}
        _save(doc)
    return {"address": addr, "fingerprint": fingerprint(key), "status": "waiting"}


def _mac_b(key: bytes, *parts: str) -> str:
    return _b64(hmac.new(key, "\n".join(parts).encode(), hashlib.sha256).digest())


def _rate(table: dict[str, list[float]], ip: str, limit: int, window: float) -> bool:
    now = time.time()
    if len(table) > 5000:                                  # many senders: forget those quiet for a whole window
        for k in [k for k, v in table.items() if not v or now - v[-1] >= window]:
            del table[k]
    hits = [t for t in table.get(ip, []) if now - t < window]
    table[ip] = hits
    return len(hits) >= limit


def _scrub(x: object, depth: int = 0) -> object:
    """Strings from another server, made writable: a lone surrogate ("\\ud800") passes json.loads but makes every
    later save of team.json / peers.json fail."""
    if isinstance(x, str):
        return x.encode("utf-8", "replace").decode("utf-8") if not x.isascii() else x
    if depth > 50:       # no event nests that deep
        return None
    if isinstance(x, dict):
        return {_scrub(k, depth + 1): _scrub(v, depth + 1) for k, v in x.items()}
    if isinstance(x, list):
        return [_scrub(v, depth + 1) for v in x]
    return x


def hello(body: dict, ip: str) -> dict:
    """A's side: a server uses one of our invitations."""
    body = _scrub(body)  # type: ignore[assignment]
    me = own_address()
    checked = False
    while True:
        out = _hello_locked(body, ip, me, checked)
        if out is not None:
            return out
        # the invitation is valid: resolve the sender's address WITHOUT the global lock (a slow DNS answer must not
        # stall every other peer), then run the whole check again
        try:
            _check_target(normalize(str(body["from"])))        # an address we could never answer (or refuse) is not stored
        except PeerError:
            with _lock:
                _fails.setdefault(ip, []).append(time.time())
            raise
        checked = True


def _hello_locked(body: dict, ip: str, me: str, checked: bool) -> dict | None:
    """One pass of `hello` under the lock; None = the address of the sender still has to be checked."""
    with _lock:
        if _rate(_fails, ip, HELLO_FAILS, 3600):
            raise PeerError(429, "blocked", "Too many wrong invitations")
        try:
            frm, to, nonce_b, proof = (normalize(str(body["from"])), str(body["to"]), str(body["nonce"])[:64], str(body["proof"]))
        except (KeyError, TypeError, PeerError):
            raise PeerError(400, "bad_request", "Bad request") from None
        doc = _load()
        now = time.time()
        found = None
        for inv in doc["invites"]:
            if inv["expires"] > now and _same(proof, _mac(_unb64(inv["code"]), "hello", frm, me, nonce_b)):
                found = inv
        if to != me or not found or frm == me:
            _fails.setdefault(ip, []).append(now)
            raise PeerError(403, "refused", "Unknown or expired invitation")
        old = doc["peers"].get(frm, {})
        if old.get("status") in ("accepted", "waiting", "request"):
            # The key of a contact is never replaced through an invitation: whoever got the invitation could
            # otherwise speak as that contact (and cut the real one off). Remove the contact first.
            raise PeerError(409, "already_connected", "Already connected with this address: remove it first")
        if not checked and not insecure():
            return None
        doc["invites"].remove(found)
        key0 = _unb64(found["code"])
        nonce_a = _b64(secrets.token_bytes(16))
        key = _unb64(_mac_b(key0, "key", me, frm, nonce_a, nonce_b))
        prof = _clean_profile(body.get("profile"))
        # a group member's address: the request may come from anybody holding the invitation, so the member keeps
        # its name in the groups (a real contact sends its profile once accepted)
        prof = prof | old if old.get("status") == "group" else old | prof
        doc["peers"][frm] = {**prof, "key": _b64(key), "status": "request",
                             "fingerprint": fingerprint(key), "since": now, "last_seen": now}
        _save(doc)
    return {"nonce": nonce_a, "proof": _mac(key0, "welcome", me, frm, nonce_a, nonce_b), "profile": _profile()}


def answer(address: str, accept: bool) -> dict:
    """A accepts (the `accept` event must reach B: a fake address fails here) or refuses a request."""
    address = normalize(address)
    with _lock:
        p = _peek()["peers"].get(address)
    if not p or p.get("status") != "request":
        raise PeerError(404, "not_found", "No request from this address")
    if not accept:
        _deliver_now(address, {"type": "refuse"})
        forget(address)
        return {"ok": True}
    _deliver_now(address, {"type": "accept", "profile": _profile()}, raise_on_error=True)
    with _lock:
        doc = _load()
        cur = doc["peers"].get(address)
        if not cur or cur.get("status") != "request":      # a bye / refusal / forget came in while the accept was going out
            raise PeerError(409, "gone", "This request is gone")
        cur["status"] = "accepted"
        _save(doc)
    return {"ok": True}


def forget(address: str) -> None:
    """Remove a contact (or a request): its key is deleted, nothing more is accepted from it."""
    address = normalize(address)
    with _lock:
        doc = _load()
        p = _drop_link(doc, address)
        _save(doc)
    if p and p.get("status") == "accepted":
        with contextlib.suppress(PeerError):
            _deliver_now(address, {"type": "bye"}, key=_unb64(p["key"]))


def _drop_link(doc: dict, address: str) -> dict | None:
    """The contact link with an address goes (caller holds the lock and saves). Shared groups stay: it becomes a
    group member again, and only what goes to those groups stays in the outbox."""
    p = doc["peers"].pop(address, None)
    gk = (p or {}).get("group_keys") or {}
    doc["outbox"] = [o for o in doc["outbox"] if o["to"] != address or (o.get("chat") or "") in gk]
    if gk:
        doc["peers"][address] = {k: v for k, v in p.items() if k not in ("key", "fingerprint", "since")} | {"status": "group"}
    return p


# ---- signing --------------------------------------------------------------------------------------------------
def _key_ok(k: object) -> bytes | None:
    """A link or pair key: 32 bytes in url-safe base64, else None."""
    try:
        b = _unb64(str(k))
    except (ValueError, TypeError):
        return None
    return b if len(b) == 32 else None


PENDING = "~pending"                # scope of a link key not accepted yet: accept / refuse / bye only


def _scopes(p: dict) -> list[tuple[str, bytes]]:
    """(scope, key) a sender may sign with: "" = its contact link, PENDING = a link still waiting for an answer (whoever
    holds an invitation can make one under any address: it proves nothing yet), else the id of the one group the key
    is for. A contact's group keys are ignored: the group's creator made them and knows them."""
    out = []
    status = p.get("status")
    if p.get("key") and status in ("accepted", "waiting", "request") and _key_ok(p["key"]):
        out.append(("" if status == "accepted" else PENDING, _unb64(p["key"])))
    if status != "accepted":
        out += [(cid, k) for cid, k in ((cid, _key_ok(v)) for cid, v in (p.get("group_keys") or {}).items()) if k]
    return out


def _sign(key: bytes, method: str, path: str, frm: str, to: str, body: bytes) -> dict:
    ts, nonce = str(int(time.time())), _b64(secrets.token_bytes(12))
    sig = _mac(key, method, path, frm, to, ts, nonce, hashlib.sha256(body).hexdigest())
    return {"X-Team-From": frm, "X-Team-Time": ts, "X-Team-Nonce": nonce, "X-Team-Sig": sig}


def verify(method: str, path: str, headers: dict, body: bytes, ip: str) -> tuple[str, str]:
    """-> (the sender's address, scope: "" = signed with its contact key, else the group its key is limited to),
    or PeerError 401/403/429."""
    me = own_address()
    with _lock:
        if _rate(_hits, ip, INBOX_PER_MIN, 60):
            raise PeerError(429, "throttled", "Too many requests")
        _hits.setdefault(ip, []).append(time.time())
        try:
            frm = normalize(headers.get("x-team-from", ""))
            ts = int(headers.get("x-team-time", "0"))
        except (PeerError, ValueError):
            raise PeerError(401, "unsigned", "Unsigned request") from None
        nonce, sig = headers.get("x-team-nonce", "")[:64], headers.get("x-team-sig", "")
        now = time.time()
        if abs(now - ts) > CLOCK_SKEW or ts < int(_STARTED) or not nonce or not sig:
            raise PeerError(401, "stale", "Request too old or unsigned")
        for n, t in list(_nonces.items()):
            if now - t > NONCE_TTL:
                del _nonces[n]
        if f"{frm}|{nonce}" in _nonces:
            raise PeerError(401, "replay", "Request already seen")
        p = _peek()["peers"].get(frm)
        digest = hashlib.sha256(body).hexdigest()
        scope = next((s for s, k in _scopes(p or {})
                      if _same(sig, _mac(k, method, path, frm, me, str(ts), nonce, digest))), None)
        if scope is None:
            raise PeerError(403, "unknown", "Unknown sender")
        _nonces[f"{frm}|{nonce}"] = now
        return frm, scope


SEEN_WRITE_S = 30                                          # last_seen is written at most this often per peer
ONLINE_S = 300                                             # seen within this = online
PRESENCE_EVERY = 120                                       # the user's own presence goes out at most this often
_presence_sent = [0.0]
_batches = threading.BoundedSemaphore(4)                   # batches of passing signals in flight; more are dropped
SIGNAL_TIMEOUT = 4.0


def touch(address: str) -> None:
    """The peer just talked to us (presence). Written at most every SEEN_WRITE_S; coming back online refreshes the UI."""
    global _peeked
    now = time.time()
    with _lock:
        p = _peek()["peers"].get(address)
        if not p or now - float(p.get("last_seen") or 0) < SEEN_WRITE_S:
            return
        doc = _load()
        p = doc["peers"].get(address)
        if not p or now - (last := float(p.get("last_seen") or 0)) < SEEN_WRITE_S:
            return
        p["last_seen"] = now
        config.keep_damaged(_path())
        config.write_json(_path(), doc, mode=0o600)
        _peeked = None
    if now - last >= ONLINE_S:
        bus.invalidate("team_live")


def receive(frm: str, event: dict, scope: str = "") -> dict:
    """An event from a verified sender: contact life here, chat events in team.apply_remote(). `scope`: the group a
    group key is limited to (see verify)."""
    from . import team
    event = _scrub(event)  # type: ignore[assignment]
    kind = event.get("type")
    if scope == PENDING:
        if kind not in ("accept", "refuse", "bye"):
            raise PeerError(403, "forbidden", "Not a contact yet")
    elif scope and (kind not in ("message", "vote", "react", "pin", "typing", "read", "edit", "delete", "leave", "profile") or str(event.get("chat") or "") != scope):
        raise PeerError(403, "forbidden", "A group key only works in its own group")
    with _lock:
        doc = _load() if kind in ("accept", "refuse", "bye", "profile") else _peek()   # the others only read
        p = doc["peers"].get(frm) or {}
        if kind == "accept":
            if p.get("status") != "waiting":
                raise PeerError(409, "unexpected", "No pending request")
            p.update(_clean_profile(event.get("profile")), status="accepted", last_seen=time.time())
            _save(doc)
            return {"ok": True}
        if kind in ("refuse", "bye"):
            if p.get("status") in ("waiting", "accepted", "request"):
                _drop_link(doc, frm)
                _save(doc)
            return {"ok": True}
        if kind == "profile" and scope:       # a group member: only its photo version (the group's creator holds
            if scope in (p.get("group_keys") or {}):   # this pair key too; the bytes come from the member's server)
                photo = _clean_profile(event.get("profile"))["photo"]
                if p.get("photo", "") != photo:
                    p["photo"] = photo
                    _save(doc)
            return {"ok": True}
        if kind == "profile" and p.get("status") == "accepted":
            p.update(_clean_profile(event.get("profile")))
            _save(doc)
            return {"ok": True}
        if kind == "presence" and p.get("status") != "accepted":   # "my Harness is open": last_seen (contacts only)
            raise PeerError(403, "forbidden", "Not a contact")
    touch(frm)
    if kind != "presence":
        team.apply_remote(frm, p.get("status") == "accepted" and not scope, event)
    return {"ok": True}


GROUP_PEERS_MAX = 500                                      # people known only through groups, at most


def add_group_peers(chat: str, members: list[tuple[str, str | None, dict]]) -> None:
    """Members of a group we are in, [(address, key, profile)], one write: we may talk with each about that chat only.
    A contact (or a pending request) keeps its own link key: a key handed by the group's creator would let the creator
    speak as it. A key that is not 32 bytes is skipped; a known person's name is not changed (one group's creator
    cannot rename them for the others; only a missing photo is filled)."""
    with _lock:
        doc = _load()
        known = sum(1 for p in doc["peers"].values() if p.get("status") == "group")
        changed = False
        for address, key, profile in members:
            if not _key_ok(key):
                continue
            p = doc["peers"].get(address)
            if p is None:
                if known >= GROUP_PEERS_MAX:
                    continue
                known += 1
                p = doc["peers"][address] = {"status": "group", **_clean_profile(profile)}
            if p.get("status") != "group":
                continue
            p.setdefault("group_keys", {})[chat] = key
            changed = True
        for address, _key, profile in members:  # a member known before (another group, or before 2.0.0a132): the
            p = doc["peers"].get(address)       # creator's copy of its photo, only when we have none (its own
            photo = _clean_profile(profile)["photo"] if isinstance(profile, dict) else ""   # updates come first)
            if p and p.get("status") == "group" and chat in (p.get("group_keys") or {}) and photo and not p.get("photo"):
                p["photo"] = photo
                changed = True
        if changed:
            _save(doc)


def _drop_key(doc: dict, address: str, chat: str) -> bool:
    """The key of an address for a group goes; a peer with no group left is forgotten. -> something changed."""
    p = doc["peers"].get(address)
    if not p or chat not in (p.get("group_keys") or {}):
        return False
    p["group_keys"].pop(chat)
    if p.get("status") == "group" and not p["group_keys"]:
        doc["peers"].pop(address)
    return True


def drop_chat_keys(chat: str) -> None:
    """We are out of a group: every key for it goes."""
    with _lock:
        doc = _load()
        if sum(_drop_key(doc, a, chat) for a in list(doc["peers"])):
            _save(doc)


def new_pair_key() -> str:
    return _b64(secrets.token_bytes(32))


# ---- delivery -------------------------------------------------------------------------------------------------
def _key_to(address: str, chat: str | None) -> bytes:
    with _lock:
        p = _peek()["peers"].get(address) or {}
    if p.get("status") == "accepted":
        return _unb64(p["key"])
    gk = (p.get("group_keys") or {}).get(chat or "")
    if gk:                          # a group member with a request not answered yet: its group still uses the pair key
        return _unb64(gk)
    if p.get("status") in ("waiting", "request") and p.get("key"):
        return _unb64(p["key"])
    raise PeerError(404, "no_key", "Not connected with " + address)


ANSWER_MAX = 64 * 1024                                     # a peer's answer to hello / inbox is a few bytes


def _request(method: str, url: str, timeout: float, **kw) -> httpx.Response:
    """A call to a peer whose answer is capped in size (ANSWER_MAX) and in total time (not only per read)."""
    end = time.monotonic() + timeout
    with _http().stream(method, url, timeout=timeout, follow_redirects=False, **kw) as r:
        data = bytearray()
        for chunk in r.iter_bytes():
            data += chunk
            if len(data) > ANSWER_MAX:
                raise httpx.ReadError("answer too large", request=r.request)
            if time.monotonic() > end:
                raise httpx.ReadTimeout("answer too slow", request=r.request)
        return httpx.Response(r.status_code, content=bytes(data), request=r.request)


def _post(address: str, event: dict, key: bytes, timeout: float = TIMEOUT) -> httpx.Response:
    me = own_address()
    path = "/api/team-peer/inbox"
    body = json.dumps(event, separators=(",", ":")).encode()
    headers = _sign(key, "POST", path, me, address, body) | {"Content-Type": "application/json"}
    return _request("POST", address + path, timeout, content=body, headers=headers)


def _deliver_now(address: str, event: dict, raise_on_error: bool = False, key: bytes | None = None,
                 timeout: float = TIMEOUT) -> bool | None:
    """True = delivered, False = to retry, None = never deliverable (no key any more)."""
    try:
        r = _post(_check_target(address), event, key or _key_to(address, event.get("chat")), timeout)
        if r.status_code == 200:
            return True
        if (r.status_code in (400, 413) or (r.status_code == 403 and event.get("type") == "profile")
                or (r.status_code in (403, 404) and event.get("type") in NEWER_KINDS)) and not raise_on_error:
            # malformed, a photo for a group member whose server predates it, or an event kind an older server
            # refuses (400 from a contact, 403 through a group key, 404 for a chat it lacks): retrying changes nothing
            log.info("team: %s refused an event for good (%s)", address, r.status_code)
            return None                        # never deliverable: dropped from the outbox
        err = f"{address} answered {r.status_code}"
    except httpx.HTTPError as e:
        err = f"{address} does not answer ({type(e).__name__})"
    except PeerError as e:                     # no key any more, or the address does not resolve right now
        if raise_on_error:
            raise
        return None if e.code == "no_key" else False
    if raise_on_error:
        raise PeerError(502, "unreachable", err)
    return False


def signal(address: str, event: dict) -> None:
    """A passing event ("is writing", "read", "online"): one try now, never queued nor retried."""
    try:
        _deliver_now(address, event, timeout=SIGNAL_TIMEOUT)
    except Exception:                          # best effort: a signal that does not arrive is no loss
        log.debug("team signal to %s failed", address, exc_info=True)


def signal_all(addresses: list[str], event: dict) -> None:
    """The same passing event to several people: one thread, 8 at a time. At most 4 batches in flight (a burst
    while servers do not answer): the next ones are dropped."""
    if not addresses or not _batches.acquire(blocking=False):
        return

    def run() -> None:
        try:
            with ThreadPoolExecutor(max_workers=min(8, len(addresses))) as pool:
                list(pool.map(lambda a: signal(a, event), addresses))
        finally:
            _batches.release()
    threading.Thread(target=run, daemon=True).start()


def presence() -> None:
    """The user has Harness open: tell the contacts, at most every PRESENCE_EVERY s."""
    now = time.time()
    with _lock:
        if now - _presence_sent[0] < PRESENCE_EVERY or not readiness()["ok"]:
            return
        _presence_sent[0] = now
        addrs = [a for a, p in _peek()["peers"].items() if p.get("status") == "accepted"]
    signal_all(addrs, {"type": "presence"})


def share_profile() -> None:
    """The user changed their name, emoji, color or photo: every contact gets it, and the members of our groups who
    are not contacts get the photo version, through one of their group keys (queued like a message; a newer change
    replaces one still waiting)."""
    profile = _profile()
    now = time.time()
    with _lock:                                # one write of peers.json, even for hundreds of group members
        doc = _load()
        addrs = [a for a, p in doc["peers"].items() if p.get("status") == "accepted"]
        members = [(a, next(iter(p["group_keys"]))) for a, p in doc["peers"].items()
                   if p.get("status") != "accepted" and p.get("group_keys")]
        doc["outbox"] = [o for o in doc["outbox"] if (o.get("event") or {}).get("type") != "profile"]
        _queue(doc, addrs, {"type": "profile", "profile": profile}, None, now)
        for a, chat in members:
            _queue(doc, [a], {"type": "profile", "chat": chat, "profile": {"photo": profile["photo"]}}, None, now)
        config.write_json(_path(), doc, mode=0o600)
    if addrs or members:
        _wake.set()


def has_link(address: str, chat: str) -> bool:
    """We can talk with this address about this chat (a contact, or a key of that group)."""
    with _lock:
        p = _peek()["peers"].get(address) or {}
    return p.get("status") == "accepted" or chat in (p.get("group_keys") or {})


def drop_group_key(address: str, chat: str) -> None:
    """A member left a group (or was removed)."""
    with _lock:
        doc = _load()
        if _drop_key(doc, address, chat):
            _save(doc)


def unshare_file(fid: str) -> None:
    with _lock:
        doc = _load()
        if doc["files"].pop(fid, None):
            config.write_json(_path(), doc, mode=0o600)


def send(addresses: list[str], event: dict, msg: str | None = None) -> None:
    """Queue an event for each address (delivered by the worker, retried for OUTBOX_DAYS)."""
    if not addresses:
        return
    with _lock:
        doc = _load()
        _queue(doc, addresses, event, msg, time.time())
        config.write_json(_path(), doc, mode=0o600)
    _wake.set()


def _queue(doc: dict, addresses: list[str], event: dict, msg: str | None, now: float) -> None:
    for a in addresses:
        doc["outbox"].append({"id": _b64(secrets.token_bytes(8)), "to": a, "event": event, "tries": 0, "next": now,
                              "created": now, "chat": event.get("chat"), "msg": msg})


def _run_outbox() -> None:
    while True:
        _wake.wait(5)
        _wake.clear()
        try:
            from . import team
            team.notice_outside_writes()
            if readiness()["ok"]:
                _outbox_round()
        except Exception:                      # never let the worker die
            log.exception("team outbox")


def _outbox_round() -> None:
    """One pass over the due events. A failed address waits for its next try, the others still go."""
    from . import team
    now = time.time()
    with _lock:
        due = [o for o in _peek()["outbox"] if o["next"] <= now]
    down: set[str] = set()                     # failed this round: its other events wait
    for o in due:
        if o["to"] in down:
            continue
        try:
            ok = _deliver_now(o["to"], o["event"])
        except Exception:                      # one bad entry never stops the others
            log.exception("team outbox entry %s", o.get("id"))
            ok = False
        if ok is False:
            down.add(o["to"])
        with _lock:
            doc = _load()
            cur = next((x for x in doc["outbox"] if x["id"] == o["id"]), None)
            if cur is None:
                continue
            if ok is not False or now - cur["created"] > OUTBOX_DAYS * 86400:
                doc["outbox"].remove(cur)      # delivered, never deliverable (None) or too old
            else:
                cur["tries"] += 1
                cur["next"] = now + RETRY[min(cur["tries"] - 1, len(RETRY) - 1)]
            config.write_json(_path(), doc, mode=0o600)
        if ok and o.get("msg"):
            team.delivered(o["chat"], o["msg"], pid(o["to"]))


def start() -> None:
    global _worker
    if _worker is None or not _worker.is_alive():
        _worker = threading.Thread(target=_run_outbox, name="team-outbox", daemon=True)
        _worker.start()


# ---- files ----------------------------------------------------------------------------------------------------
def share_file(path: str, chat: str, meta: dict) -> str:
    fid = _b64(secrets.token_bytes(12))
    with _lock:
        doc = _load()
        doc["files"][fid] = {"path": path, "chat": chat, "name": meta["name"], "size": meta["size"], "mime": meta["mime"]}
        config.write_json(_path(), doc, mode=0o600)
    return fid


def file_for(frm: str, fid: str, scope: str = "") -> dict:
    """A file we shared, asked by a verified member of its chat (with a group key: a file of that group only)."""
    from . import team
    with _lock:
        f = _peek()["files"].get(fid)
    if not f or (scope and f["chat"] != scope) or not team.is_member(f["chat"], pid(frm)) or not Path(f["path"]).is_file():
        raise PeerError(404, "not_found", "No such file")
    return f


def photo_for(frm: str, scope: str) -> tuple[Path, str]:
    """Our photo, asked by a contact or a member of a group we share (never by a request not answered yet)."""
    found = profile_photo.own()
    if scope == PENDING or not found:
        raise PeerError(404, "not_found", "No photo")
    return found


PHOTO_DEADLINE = 20                                     # seconds for the whole photo, not per read


def _photo_peer(person: str, version: str) -> tuple[str, dict] | None:
    with _lock:
        hit = next(((a, p) for a, p in _peek()["peers"].items() if pid(a) == person), None)
    return hit if hit and _known(hit[1]) and str(hit[1].get("photo") or "") == version else None


def announces_photo(person: str, version: str) -> bool:
    """This person is known here and announced this version of its photo."""
    return _photo_peer(person, version) is not None


def fetch_photo(person: str, version: str) -> bytes | None:
    """A person's photo from its server: signed GET with its contact key, else a group key. None on any failure."""
    hit = _photo_peer(person, version)
    if not hit:
        return None
    address, p = hit
    if p.get("status") == "accepted":
        key = _key_ok(p.get("key"))
    else:
        key = next((k for k in (_key_ok(v) for v in (p.get("group_keys") or {}).values()) if k), None)
    if not key:
        return None
    path = "/api/team-peer/photo"
    try:
        headers = _sign(key, "GET", path, own_address(), address, b"")
        with _http().stream("GET", _check_target(address) + path, headers=headers, timeout=20, follow_redirects=False) as r:
            if r.status_code != 200:
                return None
            data = bytearray()
            end = time.monotonic() + PHOTO_DEADLINE
            for chunk in r.iter_bytes():                # each network read: checked as it comes, never 64 KB later
                data += chunk
                if len(data) > profile_photo.PHOTO_MAX or time.monotonic() > end:
                    return None
            return bytes(data)
    except (httpx.HTTPError, PeerError, OSError):
        return None


FETCH_DEADLINE = 30 * 60                                   # a download that takes longer is dropped
FETCH_GRACE, FETCH_MIN_RATE = 60, 16 << 10                 # after a minute, under 16 KB/s on average: dropped too


def fetch_file(address: str, fid: str, dest: Path, max_bytes: int, chat: str, reserve: int = 0) -> bool:
    """Download a file of a member (signed GET) into `dest`, at most max_bytes, leaving `reserve` bytes free on the
    disk, within FETCH_DEADLINE. False on any failure (nothing left behind but `dest` as the caller made it)."""
    from .uploads import free_bytes
    path = f"/api/team-peer/files/{fid}"
    tmp = dest.with_name(f"{dest.name}.{os.urandom(4).hex()}.part")   # its own name: a received file called X.part stays
    start = time.monotonic()
    end = start + FETCH_DEADLINE
    try:
        headers = _sign(_key_to(address, chat), "GET", path, own_address(), address, b"")
        with _http().stream("GET", _check_target(address) + path, headers=headers, timeout=60, follow_redirects=False) as r:
            if r.status_code != 200:
                return False
            n = checked = 0
            with open(tmp, "xb") as out:
                for chunk in r.iter_bytes():            # each network read: a drip of bytes is checked as it comes
                    n += len(chunk)
                    now = time.monotonic()
                    if (max_bytes and n > max_bytes) or now > end or n < (now - start - FETCH_GRACE) * FETCH_MIN_RATE:
                        raise OSError("too large or too slow")       # a slow sender must not hold a download slot
                    if n - checked >= 32 << 20 or checked == 0:  # the disk, now and every 32 MB
                        checked = n
                        if free_bytes(dest.parent) - len(chunk) < reserve:
                            raise OSError("disk full")
                    out.write(chunk)
            tmp.replace(dest)
            return True
    except (httpx.HTTPError, PeerError, OSError):
        tmp.unlink(missing_ok=True)
        return False
