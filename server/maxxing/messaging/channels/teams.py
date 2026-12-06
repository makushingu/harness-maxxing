"""Microsoft Teams through the Bot Framework (an Azure Bot resource on a single-tenant app registration).

Teams calls the server: every activity is POSTed to the public webhook /api/messaging/hook/teams (the "messaging
endpoint" of the Azure Bot) with a JWT signed by the Bot Framework. It is checked here without any new dependency:
the OpenID keys of login.botframework.com (cached a day, refreshed on an unknown key id) and RSA PKCS#1 v1.5 SHA-256
verified with Python integers. The answer is sent at once (Teams retries slow webhooks); the work runs in a task.

Sending goes the other way: POST {serviceUrl}/v3/conversations/{id}/activities with a token of the app (client
credentials on the bot's tenant, cached until shortly before it expires). The serviceUrl depends on the tenant's region
and only comes with the incoming activities, so it is kept per conversation in the app's state: Harness can only write
to a conversation that wrote to it first (or where the bot was added).

Threads: in a Teams channel each post is a thread; the conversation id of a reply ends with ";messageid=<root>". The
root is the session's thread, the bare channel id the chat. Personal chats and group chats have no threads.

Session places (modes threads / mirror of sync.py), setup option "places":
- "posts" (default, nothing more to allow): one post per session in ONE team channel (caps.rooms False). The link is
  made in the personal chat, which has no threads, so `space()` is the option "channel" (a channel link or id) or the
  last team channel where an owner wrote to the bot (kept by `_remember`). The post is the thread: renaming / closing
  the session edits its first message (PUT activity), the bot cannot delete posts. Replies in a post arrive without a
  mention thanks to the RSC permission ChannelMessage.Read.Group of the app package.
- "channels": a standard channel per session in that team (caps.rooms True), with the chat layout (a flat
  conversation, no posts). The Bot Framework token cannot create channels: Microsoft Graph does, with an application
  token of the SAME app registration (client credentials, scope graph .default) and the resource-specific consent
  (RSC) permissions Channel.Create.Group, ChannelSettings.ReadWrite.Group and Channel.Delete.Group declared in the app
  package - granted by the team owner when the app is added / updated in the team, no tenant-wide admin consent.
  Graph wants the team's Microsoft 365 group id: channelData.team.aadGroupId, else GET {serviceUrl}/v3/teams/{id}.
  The bot, installed in the team, is a member of every standard channel: it writes with POST
  {serviceUrl}/v3/conversations/{channel id}/activities. `space()` = "team:<group id>"; a place is a channel id.
  Private channels are not used: bots get no message activities there (still in preview), so a standard channel is
  only as private as its team - use a team of your own. A team holds 1000 channels, deleted ones included for 30
  days (closing a session deletes its channel): caps.max_threads stays at 50. Deleting a channel by hand sends a
  conversationUpdate "channelDeleted" -> sync.place_gone.

Buttons are one Adaptive Card with Action.Submit buttons (data {"hm": <core data>}), which Teams sends back as a
message activity with a `value`. Sending files needs the file consent flow (personal chats) or Graph (channels): not
in this version (caps.max_file_mb = 0).
"""
from __future__ import annotations

import asyncio
import base64
import functools
import hashlib
import hmac
import html
import json
import logging
import os
import re
import struct
import time
import zipfile
import zlib
from io import BytesIO
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlparse

import httpx

from .. import net, store
from ..base import Button, Caps, Channel, ChannelError, Field, FileIn, Incoming, Sent

log = logging.getLogger("maxxing.messaging")

CID = "teams"
LOGIN = "https://login.microsoftonline.com"
OPENID = "https://login.botframework.com/v1/.well-known/openidconfiguration"
SCOPE = "https://api.botframework.com/.default"
ISSUER = "https://api.botframework.com"
LEEWAY = 300                       # clock skew accepted on exp / nbf (seconds)
KEYS_TTL = 24 * 3600               # the Bot Framework rotates its keys; Microsoft advises a daily refresh
KEYS_RETRY = 300                   # an unknown key id refreshes the keys at most this often (no refetch flood)
TOKEN_MARGIN = 300                 # a token is renewed this long before it expires
SERVICE_KEEP = 500                 # conversations whose serviceUrl is remembered
MAX_DOWNLOAD = 200 * 1024 * 1024
FILE_INFO = "application/vnd.microsoft.teams.file.download.info"
CARD = "application/vnd.microsoft.card.adaptive"
# The bot token may only go to Bot Framework / Teams hosts (inline images); anything else is downloaded without it.
# (".smba.trafficmanager.net", not ".trafficmanager.net": any Azure customer can create <name>.trafficmanager.net.)
TOKEN_HOSTS = (".botframework.com", ".smba.trafficmanager.net", ".skype.com", ".teams.microsoft.com")
SEEN_KEEP = 500                    # activity ids remembered: a redelivered activity is handled once
COMMANDS = [("new", "Start a new session (optionally: its first message)"),
            ("sessions", "List the recent sessions"),
            ("open", "Continue session N of the list"),
            ("stop", "Stop the running turn"),
            ("status", "State of the current session"),
            ("help", "What I can do")]
# DER DigestInfo of SHA-256 (RFC 8017 9.2 note 1): what an RS256 signature wraps around the digest.
_SHA256_INFO = bytes.fromhex("3031300d060960864801650304020105000420")
_AADSTS = [("AADSTS7000215", "Wrong client secret: copy the secret's Value (not its ID) from Certificates & secrets", "bad_secret"),
           ("AADSTS7000222", "This client secret expired: create a new one in Certificates & secrets", "bad_secret"),
           ("AADSTS700016", "This app id is not registered in this tenant: check the Microsoft App ID and the tenant id", "bad_app"),
           ("AADSTS90002", "Wrong tenant id: this tenant does not exist", "bad_tenant"),
           ("AADSTS900023", "Wrong tenant id: use the Directory (tenant) ID of the app registration", "bad_tenant"),
           ("AADSTS90013", "Wrong tenant id", "bad_tenant"),
           ("AADSTS700023", "The app is multi-tenant: use the tenant id of the app registration (single tenant)", "bad_tenant"),
           ("AADSTS50034", "Wrong tenant id", "bad_tenant")]
GRAPH = "https://graph.microsoft.com/v1.0"
GRAPH_SCOPE = "https://graph.microsoft.com/.default"
PLACES = ("posts", "channels")     # setup option "places": a post per session in one channel / a channel per session
TEAM = "team:"                     # space key of the "channels" kind: "team:<Microsoft 365 group id>"
MAX_CHANNELS = 50                  # session channels kept (a team holds 1000 channels, deleted ones count 30 days)
CHANNEL_NAME = 50                  # longest channel name (Graph)
ROOMS_REFRESH = 30.0               # the channel places are read again from the state at most this often on a miss
# RSC permissions of the app package (granted by the team owner when the app is added or updated in a team)
RSC_MESSAGES = ["ChannelMessage.Read.Group"]
RSC_CHANNELS = ["Channel.Create.Group", "ChannelSettings.ReadWrite.Group", "Channel.Delete.Group"]
NO_SPACE = "Teams: add the bot to a team and mention it once in the channel where sessions should go."
FORBIDDEN = ("Teams: this app may not manage the channels of this team. Download the Teams app package again "
             "(Settings -> Messaging), update the app in Teams (Apps -> Manage your apps) and, as an owner of the team, "
             "accept its permissions (Channel.Create.Group, ChannelSettings.ReadWrite.Group, Channel.Delete.Group); "
             "your admin may have to allow resource-specific consent for apps.")
_BAD_NAME = re.compile(r"""[~#%&*{}+/\\:<>?|'",\x00-\x1f\x80-\x9f]""")
_CHANNEL_ID = re.compile(r"19:[\w.-]+@thread\.[a-z0-9]+", re.IGNORECASE)
_GROUP_ID = re.compile(r"groupId=([0-9a-fA-F-]{36})")
_WORDS = {c for c, _ in COMMANDS}
_AT = re.compile(r"<at[^>]*>(.*?)</at>", re.S | re.I)

# Process-wide caches: the setup check, the running adapter and a sends-only adapter share them.
_tokens: dict[tuple[str, str, str], tuple[str, float]] = {}
_keys: dict[str, Any] = {"at": 0.0, "tried": 0.0, "keys": {}}


def _login_base() -> str:
    return (os.environ.get("MAXXING_TEAMS_LOGIN") or LOGIN).rstrip("/")


def _openid_url() -> str:
    return os.environ.get("MAXXING_TEAMS_OPENID") or OPENID


def _graph_base() -> str:
    return (os.environ.get("MAXXING_TEAMS_GRAPH") or GRAPH).rstrip("/")


def _places(options: dict | None = None) -> str:
    """The setup option "places" (posts by default: no permission beyond the app package)."""
    opts = store.settings(CID)["options"] if options is None else options
    v = str((opts or {}).get("places") or "").strip().lower()
    return v if v in PLACES else PLACES[0]


def parse_channel(value: str) -> tuple[str, str]:
    """A channel link ("Get link to channel": .../l/channel/19%3a...%40thread.tacv2/Name?groupId=<guid>&...) or a bare
    channel id -> (channel id, team group id or "")."""
    from urllib.parse import unquote
    v = unquote(str(value or "").strip())
    m = _CHANNEL_ID.search(v)
    g = _GROUP_ID.search(v)
    return (m.group(0) if m else ""), (g.group(1).lower() if g else "")


def channel_name(title: str, suffix: str = "") -> str:
    """A session title as a Teams channel name: no ~ # % & * { } + / \\ : < > ? | ' " , nor "..", not starting with
    "_" / "." nor ending with ".", at most 50 characters ("project/topic · title" -> "project - topic · title")."""
    t = _BAD_NAME.sub(" ", str(title or "").replace("/", " - ").replace("..", "."))
    t = " ".join(t.split()).lstrip("_.").rstrip(".").strip()
    t = (t or "session")[: CHANNEL_NAME - len(suffix)].rstrip(" .") + suffix
    return t


class _ModeCaps:
    """`caps` follow the option "places" (caps.rooms in "channels"). Read on the class (api/messaging.py does
    `cls.caps`), it gives the default (posts). A plain descriptor without __set__: tests may still assign `ch.caps`."""

    def __get__(self, obj: Any, owner: Any = None) -> Caps:
        rooms = obj is not None and _places() == "channels"
        return Caps(threads=True, rooms=rooms, max_threads=MAX_CHANNELS, edit=True, buttons=5, button_chars=60,
                    reply=True, typing=True, max_chars=12000, max_file_mb=0, voice_out=False, markdown="markdown")


# ---- JWT / RSA ------------------------------------------------------------------------------------
def _b64url(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def _int(s: str) -> int:
    return int.from_bytes(_b64url(s), "big")


@functools.lru_cache(maxsize=32)
def _rsa_key(n: str, e: str) -> tuple[int, int]:
    """A JWK's (n, e) as integers, decoded once per key (not on every webhook call)."""
    return _int(n), _int(e)


def rsa_verify(n: int, e: int, message: bytes, signature: bytes) -> bool:
    """RSASSA-PKCS1-v1_5 with SHA-256 (RFC 8017 8.2.2): s^e mod n must be the exact padded DigestInfo of the
    message. The whole encoded block is rebuilt and compared in constant time (no parsing of the decrypted block, so
    no Bleichenbacher-style lenient-padding forgeries)."""
    k = (n.bit_length() + 7) // 8
    t = _SHA256_INFO + hashlib.sha256(message).digest()
    if len(signature) != k or k < len(t) + 11:
        return False
    s = int.from_bytes(signature, "big")
    if s >= n:
        return False
    em = pow(s, e, n).to_bytes(k, "big")
    expected = b"\x00\x01" + b"\xff" * (k - len(t) - 3) + b"\x00" + t
    return hmac.compare_digest(em, expected)


class AuthError(Exception):
    """The request is not from the Bot Framework (401)."""


def verify_jwt(token: str, keys: dict[str, dict], app_id: str, *, service_url: str = "", channel_id: str = "",
               now: float | None = None) -> dict:
    """Check a Bot Framework token: RS256 signature by one of `keys` (kid -> JWK), issuer, audience = our app id,
    exp / nbf (5 min leeway), the key's endorsements (the channel it may sign for) and the serviceUrl claim."""
    try:
        h64, p64, s64 = token.split(".")
        header = json.loads(_b64url(h64))
        claims = json.loads(_b64url(p64))
        sig = _b64url(s64)
    except (ValueError, TypeError) as e:
        raise AuthError("malformed token") from e
    if not isinstance(header, dict) or not isinstance(claims, dict):
        raise AuthError("malformed token")
    if header.get("alg") != "RS256":
        raise AuthError("unexpected algorithm")
    jwk = keys.get(str(header.get("kid") or ""))
    if not jwk:
        raise AuthError("unknown key")
    try:
        n, e = _rsa_key(jwk["n"], jwk["e"])
    except (KeyError, ValueError, TypeError) as ex:
        raise AuthError("bad key") from ex
    if not rsa_verify(n, e, f"{h64}.{p64}".encode(), sig):
        raise AuthError("bad signature")
    endorsements = jwk.get("endorsements")
    if isinstance(endorsements, list) and channel_id and channel_id not in endorsements:
        raise AuthError("key not endorsed for this channel")
    if claims.get("iss") != ISSUER:
        raise AuthError("wrong issuer")
    aud = claims.get("aud")
    if not app_id or not (aud == app_id or (isinstance(aud, list) and app_id in aud)):
        raise AuthError("wrong audience")
    t = time.time() if now is None else now
    try:
        exp = float(claims["exp"])
        nbf = float(claims.get("nbf") or 0)
    except (KeyError, ValueError, TypeError) as ex:
        raise AuthError("no expiry") from ex
    if t > exp + LEEWAY:
        raise AuthError("expired")
    if nbf and t + LEEWAY < nbf:
        raise AuthError("not yet valid")
    claim_url = claims.get("serviceUrl") or claims.get("serviceurl")
    # no claim = no proof: a serviceUrl that the token does not vouch for would receive the bot's token on replies
    if service_url and str(claim_url or "").rstrip("/") != service_url.rstrip("/"):
        raise AuthError("serviceUrl mismatch")
    return claims


# ---- the Teams app package ------------------------------------------------------------------------
def _png(w: int, h: int, pixel) -> bytes:
    """A minimal RGBA PNG (no dependency): `pixel(x, y)` -> (r, g, b, a)."""
    raw = b"".join(b"\x00" + b"".join(bytes(pixel(x, y)) for x in range(w)) for y in range(h))

    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 6, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw, 9)) + chunk(b"IEND", b""))


def _in_h(x: int, y: int, size: int) -> bool:
    """An "H" mark filling the middle of a size x size square."""
    u, v = x * 32 // size, y * 32 // size                  # draw on a 32-unit grid
    if not 7 <= v <= 24:
        return False
    return 8 <= u <= 12 or 19 <= u <= 23 or (8 <= u <= 23 and 14 <= v <= 17)


def icons() -> tuple[bytes, bytes]:
    """(color 192x192, outline 32x32 white on transparent) - the two icons a Teams app package needs."""
    accent = (37, 99, 235, 255)
    color = _png(192, 192, lambda x, y: (255, 255, 255, 255) if _in_h(x, y, 192) else accent)
    outline = _png(32, 32, lambda x, y: (255, 255, 255, 255) if _in_h(x, y, 32) else (0, 0, 0, 0))
    return color, outline


def manifest(app_id: str, site: str = "", channels: bool = False) -> dict:
    """The Teams app manifest (schema 1.17) of the bot: personal, team and group chat scopes, files accepted.
    Resource-specific consent (RSC, granted by the team owner on install): every message of the team's channels
    (a reply in a session's post or channel needs no mention) and, with `channels` (option places = channels), the
    management of the team's channels through Graph."""
    site = site if site.startswith("https://") else "https://harness-maxxing.com"
    scopes = ["personal", "team", "groupChat"]
    rsc = RSC_MESSAGES + (RSC_CHANNELS if channels else [])
    return {
        "$schema": "https://developer.microsoft.com/en-us/json-schemas/teams/v1.17/MicrosoftTeams.schema.json",
        "manifestVersion": "1.17",
        "version": "1.0.0",
        "id": app_id,
        "developer": {"name": "Harness Maxxing", "websiteUrl": site, "privacyUrl": site, "termsOfUseUrl": site},
        "name": {"short": "Harness Maxxing", "full": "Harness Maxxing"},
        "description": {"short": "Talk to your Harness Maxxing sessions from Teams",
                        "full": "Start and continue Claude Code sessions of your Harness Maxxing server, get its "
                                "answers, alerts and approvals in Microsoft Teams."},
        "icons": {"color": "color.png", "outline": "outline.png"},
        "accentColor": "#2563EB",
        "bots": [{
            "botId": app_id,
            "scopes": scopes,
            "supportsFiles": True,
            "isNotificationOnly": False,
            "commandLists": [{"scopes": scopes,
                              "commands": [{"title": c, "description": d} for c, d in COMMANDS]}],
        }],
        "permissions": ["identity", "messageTeamMembers"],
        "validDomains": [urlparse(site).hostname] if urlparse(site).hostname else [],
        # RSC needs the app registration here; the resource is a free string (Microsoft's own samples use this one)
        "webApplicationInfo": {"id": app_id, "resource": "https://RscBasedStoreApp"},
        "authorization": {"permissions": {"resourceSpecific": [{"name": n, "type": "Application"} for n in rsc]}},
    }


def manifest_zip(app_id: str, site: str = "", channels: bool = False) -> bytes:
    """The app package to upload in Teams (Apps -> Manage your apps -> Upload an app): manifest.json + 2 icons."""
    if not app_id:
        raise ChannelError("Set the Microsoft App ID first", "missing")
    color, outline = icons()
    buf = BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("manifest.json", json.dumps(manifest(app_id, site, channels), indent=2))
        z.writestr("color.png", color)
        z.writestr("outline.png", outline)
    return buf.getvalue()


# ---- the adapter ----------------------------------------------------------------------------------
class TeamsChannel(Channel):
    id = CID
    name = "Microsoft Teams"
    docs = "messaging.md#teams"
    webhook = True
    caps = _ModeCaps()                                     # type: ignore[assignment]
    transport: httpx.AsyncBaseTransport | None = None     # tests: an httpx.MockTransport (never the real network)

    def __init__(self, core):
        super().__init__(core)
        self._client: httpx.AsyncClient | None = None
        self._error = ""
        self._seen = 0.0
        self._ids = net.Lru(SEEN_KEEP)                     # redelivered activities
        self._conv = net.Lru(SERVICE_KEEP)                 # chat -> {url, type, tenant}, as stored
        self._bot = ""
        self._space: dict = {}                             # the last team channel an owner wrote in (as stored)
        self._rooms: dict[str, str] = {}                   # channel id -> space key, of the "channels" places
        self._rooms_at = 0.0
        self._teams: dict[str, dict] = {}                  # group id -> {url, chat}, as stored

    @property
    def place_kind(self) -> str:                           # type: ignore[override]
        return _places()

    # ---- setup -------------------------------------------------------------------------------
    @classmethod
    def fields(cls) -> list[Field]:
        return [
            Field("app_id", "Microsoft App ID", placeholder="00000000-0000-0000-0000-000000000000",
                  help="Azure Bot -> Configuration -> Microsoft App ID (the app registration's Application (client) ID)"),
            Field("app_password", "Client secret", secret=True, kind="password",
                  help="App registration -> Certificates & secrets -> New client secret: copy its Value"),
            Field("tenant_id", "Tenant ID", placeholder="00000000-0000-0000-0000-000000000000",
                  help="App registration -> Overview -> Directory (tenant) ID"),
            Field("places", "Session places", kind="select", options=list(PLACES), required=False,
                  help=("Modes threads / mirror. posts: a post per session in one team channel (nothing more to "
                        "allow). channels: a channel per session in that team (the team owner accepts the channel "
                        "permissions of the app package; best in a team of your own: its members see the channels)")),
            Field("channel", "Channel for the sessions", required=False,
                  placeholder="https://teams.microsoft.com/l/channel/19%3a...%40thread.tacv2/...?groupId=...",
                  help=("Optional: the channel's link (... next to the channel -> Get link to channel). Empty: the "
                        "last team channel where you mentioned the bot")),
        ]

    def _creds(self, values: dict[str, str] | None = None) -> tuple[str, str, str]:
        if values is None:
            values = {**(store.settings(CID)["options"] or {}), "app_password": store.secret(CID, "app_password")}
        return str(values.get("app_id") or "").strip().lower(), str(values.get("app_password") or ""), \
            str(values.get("tenant_id") or "").strip()

    @staticmethod
    def _app_id() -> str:
        """The app id alone (no read of the Keys vault): every webhook call needs it."""
        return str((store.settings(CID)["options"] or {}).get("app_id") or "").strip().lower()

    async def check(self, values: dict[str, str]) -> dict:
        app_id, password, tenant = self._creds(values)
        if not re.fullmatch(r"[0-9a-fA-F-]{36}", app_id):
            raise ChannelError("The Microsoft App ID is a GUID (00000000-0000-0000-0000-000000000000)", "bad_app")
        if not re.fullmatch(r"[\w.-]{1,100}", tenant):
            raise ChannelError("The tenant id is the Directory (tenant) ID of the app registration", "bad_tenant")
        try:
            await self._token(app_id, password, tenant, fresh=True)
        finally:
            await self.stop()
        out: dict[str, Any] = {"name": "Microsoft Teams bot", "app_id": app_id}
        from ..core import hook_url
        if not hook_url(CID):
            out["warning"] = "This server has no public HTTPS address: Teams cannot reach it yet."
        return out

    def setup_info(self) -> dict:
        from ..core import hook_url, public_url
        url = hook_url(CID)
        app_id = self._app_id()
        steps = [
            ("Azure portal -> Create a resource -> Azure Bot. Type of App: Single Tenant, Creation type: Create new "
             "Microsoft App ID (multi-tenant bots can no longer be created)."),
            ("Open the bot's app registration (Configuration -> Manage Password): Certificates & secrets -> New client "
             "secret, copy its Value. Copy the Application (client) ID and the Directory (tenant) ID from Overview."),
            "Azure Bot -> Configuration -> Messaging endpoint: paste the address below, Apply.",
            "Azure Bot -> Channels -> Microsoft Teams -> accept the terms, Apply.",
            "Fill the form here (App ID, secret, tenant ID) and save.",
            ("Download the Teams app package (manifest + icons) and upload it in Teams: Apps -> Manage your apps -> "
             "Upload an app -> Upload a custom app (your admin may have to allow custom apps, or publish it in the "
             "Teams admin center)."),
            "Open the bot in Teams (personal chat) and send it the link code of Settings -> Messaging.",
            ("Modes threads / mirror: add the app to a team (best: a team of your own) and mention the bot once in "
             "the channel where the sessions should go. Option places = channels: download the package again after "
             "choosing it and update the app in Teams, accepting its channel permissions as the team owner."),
        ]
        info: dict[str, Any] = {"webhook_url": url, "steps": steps, "manifest_file": "harness-maxxing-teams.zip"}
        if not url:
            info["webhook_error"] = ("This server has no public HTTPS address (Settings -> public URL): Teams only "
                                     "calls an https:// messaging endpoint reachable from the internet.")
        if app_id:
            info["manifest"] = json.dumps(manifest(app_id, public_url(), _places() == "channels"), indent=2)
        return info

    def manifest_zip(self) -> bytes:
        """The app package for this bot (a route of api/messaging.py can offer it as a download)."""
        from ..core import public_url
        return manifest_zip(self._app_id(), public_url(), _places() == "channels")

    # ---- lifecycle ---------------------------------------------------------------------------
    async def start(self) -> None:
        """Nothing to connect: Teams calls the webhook."""
        from ..core import hook_url
        if not hook_url(CID):
            self._error = "no public HTTPS address: Teams cannot reach this server"

    async def stop(self) -> None:
        c, self._client = self._client, None
        if c is not None:
            await c.aclose()

    def health(self) -> dict:
        return {"ok": not self._error, "error": self._error, "seen": self._seen}

    def _http(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(timeout=httpx.Timeout(20.0, connect=10.0), transport=self.transport,
                                             follow_redirects=False)
        return self._client

    # ---- outgoing auth -----------------------------------------------------------------------
    async def _token(self, app_id: str = "", password: str = "", tenant: str = "", fresh: bool = False,
                     scope: str = SCOPE) -> str:
        """An access token of the app for the Bot Connector (or Graph: `scope`) by client credentials, cached until
        TOKEN_MARGIN before it expires. The key holds a hash of the secret: a new secret never reuses the old token."""
        if not app_id:
            app_id, password, tenant = self._creds()
        if not (app_id and password and tenant):
            raise ChannelError("Microsoft Teams is not set up (App ID, secret, tenant)", "not_configured")
        key = (tenant, app_id, hashlib.sha256(password.encode()).hexdigest()) + ((scope,) if scope != SCOPE else ())
        got = _tokens.get(key)
        if got and not fresh and time.time() < got[1] - TOKEN_MARGIN:
            return got[0]
        r = await net.request(self._http(), "POST", f"{_login_base()}/{quote(tenant, safe='')}/oauth2/v2.0/token",
                              who="Microsoft sign-in", unreachable=("did not answer", "unreachable"), data={
                "grant_type": "client_credentials", "client_id": app_id, "client_secret": password, "scope": scope})
        data = net.json_of(r)
        data = data if isinstance(data, dict) else {}
        if r.status_code != 200 or not data.get("access_token"):
            desc = str(data.get("error_description") or data.get("error") or f"HTTP {r.status_code}")
            for code, msg, kind in _AADSTS:
                if code in desc:
                    raise ChannelError(msg, kind)
            if data.get("error") == "invalid_client":
                raise ChannelError("Wrong App ID or client secret", "bad_secret")
            raise ChannelError(f"Microsoft refused the credentials: {desc.splitlines()[0][:200]}", "refused")
        token = str(data["access_token"])
        _tokens[key] = (token, time.time() + float(data.get("expires_in") or 3600))
        return token

    # ---- incoming auth -----------------------------------------------------------------------
    async def _signing_keys(self, kid: str) -> dict[str, dict]:
        now = time.time()
        # stale keys are refetched at most every KEYS_RETRY too (Microsoft down: no outgoing request per webhook)
        stale = now - _keys["at"] > KEYS_TTL and (not _keys["keys"] or now - _keys["tried"] > KEYS_RETRY)
        unknown = kid not in _keys["keys"] and now - _keys["tried"] > KEYS_RETRY
        if stale or unknown:
            _keys["tried"] = now
            try:
                conf = (await self._http().get(_openid_url())).json()
                jwks = (await self._http().get(str(conf["jwks_uri"]))).json()
                found = {str(k["kid"]): k for k in jwks.get("keys") or [] if isinstance(k, dict) and k.get("kid")
                         and k.get("kty") == "RSA"}
            except Exception as e:  # noqa: BLE001 - keep the keys we have
                log.warning("teams: signing keys not fetched: %s", type(e).__name__)
                found = {}
            if found:
                _keys.update(at=now, keys=found)
        return _keys["keys"]

    async def _authenticate(self, headers: dict[str, str], activity: dict) -> dict:
        auth = headers.get("authorization") or ""
        if not auth.lower().startswith("bearer "):
            raise AuthError("no token")
        token = auth[7:].strip()
        try:
            kid = str(json.loads(_b64url(token.split(".")[0])).get("kid") or "")
        except Exception as e:
            raise AuthError("malformed token") from e
        keys = await self._signing_keys(kid)
        claims = verify_jwt(token, keys, self._app_id(), service_url=str(activity.get("serviceUrl") or ""),
                            channel_id=str(activity.get("channelId") or ""))
        # the same Azure Bot also serves Web Chat / Direct Line, whose clients choose their own `from` (the owner's id)
        if activity.get("channelId") != "msteams":
            raise AuthError("not a Teams activity")
        return claims

    # ---- webhook -----------------------------------------------------------------------------
    async def on_webhook(self, method: str, headers: dict[str, str], query: dict[str, str], body: bytes) -> tuple[int, Any]:
        if method != "POST":
            return 405, {"error": "method"}
        try:
            activity = json.loads(body or b"{}")
        except ValueError:
            activity = None
        if not isinstance(activity, dict):
            return 400, {"error": "bad_json"}
        try:
            await self._authenticate(headers, activity)
        except AuthError as e:
            log.warning("teams: webhook refused (%s)", e)
            return 401, {"error": "unauthorized"}
        self._seen = time.time()
        kind = activity.get("type")
        await self._remember(activity)
        if kind in ("message", "invoke") and activity.get("id") and \
                not self._ids.first(f"{(activity.get('conversation') or {}).get('id')}|{activity['id']}"):
            return 200, {}                                  # redelivered (Bot Framework retries slow answers)
        if kind == "invoke":
            if activity.get("name") == "adaptiveCard/action":
                self.core.spawn(self._handle(activity), "teams-invoke")
                return 200, {"statusCode": 200, "type": "application/vnd.microsoft.activity.message", "value": "✓"}
            return 200, {}
        if kind == "message":
            await self._note_space(activity)
            self.core.spawn(self._handle(activity), "teams-message")
        elif kind == "conversationUpdate":
            await self._channel_event(activity)
        return 200, {}

    async def _note_space(self, activity: dict) -> None:
        """An owner wrote in a team channel (not a session's channel): that channel is where the session places go
        (posts), its team where their channels are made (channels). Kept in the state when it changes."""
        conv = activity.get("conversation") or {}
        url = str(activity.get("serviceUrl") or "")
        if conv.get("conversationType") != "channel" or not url.startswith("https://"):
            return
        chat, _, user = _who(activity)
        if not chat or not user or user not in store.settings(CID)["owners"] or await self._room_of(chat):
            return
        team = (activity.get("channelData") or {}).get("team") or {}
        entry = {"chat": chat, "url": url, "team": str(team.get("id") or ""),
                 "group": str(team.get("aadGroupId") or "").lower()}
        if not entry["group"] and self._space.get("team") == entry["team"]:
            entry["group"] = self._space.get("group") or ""   # resolved earlier for that team (message activities
            #                                                    usually come without aadGroupId)
        if not self._space:
            self._space = (await asyncio.to_thread(store.load, CID)).get("space") or {}
        if self._space == entry:
            return
        self._space = entry
        await asyncio.to_thread(store.change, CID, lambda d: d.__setitem__("space", dict(entry)))

    async def _channel_event(self, activity: dict) -> None:
        """A channel of a session deleted by hand: forgotten, and a new one opened for the open session."""
        data = activity.get("channelData") or {}
        if data.get("eventType") != "channelDeleted":
            return
        cid = str((data.get("channel") or {}).get("id") or "")
        if not cid or not await self._room_of(cid):
            return
        self._rooms.pop(cid, None)
        sync = getattr(self.core, "sync", None)
        if sync is not None:
            self.spawn(sync.place_gone(CID, cid), "teams-place-gone")

    async def _remember(self, activity: dict) -> None:
        """Keep the serviceUrl, the kind of the conversation and the bot's own id: sends need them later."""
        url = str(activity.get("serviceUrl") or "")
        conv = activity.get("conversation") or {}
        chat, _ = _split_conv(str(conv.get("id") or ""))
        if not (url.startswith("https://") and chat):
            return
        bot = str((activity.get("recipient") or {}).get("id") or "")
        tenant = str(conv.get("tenantId") or ((activity.get("channelData") or {}).get("tenant") or {}).get("id") or "")
        entry = {"url": url, "type": str(conv.get("conversationType") or ""), "tenant": tenant}
        if self._conv.get(chat) == entry and (not bot or self._bot == bot):
            return                                          # known: no thread hop, no disk write per message
        self._conv.put(chat, entry)
        self._bot = bot or self._bot
        home = store.settings(CID)["home"]

        def fn(d: dict) -> None:
            c = d.setdefault("conv", {})
            c.pop(chat, None)
            c[chat] = entry
            for k in [k for k in c if k != home][: max(0, len(c) - SERVICE_KEEP)]:
                del c[k]                                    # never the home: alerts go there
            if bot:
                d["bot"] = bot
        await asyncio.to_thread(store.change, CID, fn)

    async def _room_of(self, chat: str) -> str:
        """The space key ("team:<group>") when `chat` is the channel of a session place ("channels"), else ""."""
        if not chat.startswith("19:"):
            return ""
        if chat not in self._rooms and time.monotonic() - self._rooms_at > ROOMS_REFRESH:
            self._rooms_at = time.monotonic()
            d = await asyncio.to_thread(store.load, CID)
            places = list(store.threads(CID, d).values()) + [t for t in (d.get("specials") or {}).values()
                                                               if isinstance(t, dict)]
            self._rooms = {str(t["thread"]): str(t["chat"]) for t in places
                           if str(t.get("chat") or "").startswith(TEAM) and t.get("thread")}
        return self._rooms.get(chat, "")

    async def _where(self, activity: dict) -> tuple[str, str | None, str, bool]:
        """(chat, thread, user, in a place of the "channels" kind) of an activity: a session's channel is the place
        itself (chat = its space, thread = the channel), whatever post / message of it the activity is in."""
        chat, thread, user = _who(activity)
        space = await self._room_of(chat)
        return (space, chat, user, True) if space else (chat, thread, user, False)

    async def _handle(self, activity: dict) -> None:
        chat, thread, user, _ = await self._where(activity)
        value = activity.get("value")
        if activity.get("type") == "invoke":
            value = ((value or {}).get("action") or {}).get("data") if isinstance(value, dict) else None
        if isinstance(value, dict) and isinstance(value.get("hm"), str):
            reply = str(activity.get("replyToId") or "")
            if chat and user:
                await self.core.button(self, chat, user, value["hm"], sent=Sent(reply, chat, thread) if reply else None)
            return
        inc = self.incoming(activity)
        if inc is not None:
            space = await self._room_of(inc.chat)
            if space:                                       # a session's own channel: no mention needed there
                inc.chat, inc.thread, inc.mentioned, inc.private = space, inc.chat, True, False
            await self.core.receive(self, inc)

    def incoming(self, activity: dict) -> Incoming | None:
        """A Bot Framework message activity -> Incoming (None when it is not one Harness reads)."""
        chat, thread, user = _who(activity)
        if not chat or not user:
            return None
        conv = activity.get("conversation") or {}
        private = conv.get("conversationType") == "personal"
        bot = activity.get("recipient") or {}
        bot_id = str(bot.get("id") or "")
        app_id = self._app_id()
        text = str(activity.get("text") or "")
        mentioned = private
        for ent in activity.get("entities") or []:
            if not isinstance(ent, dict) or ent.get("type") != "mention":
                continue
            who = str((ent.get("mentioned") or {}).get("id") or "")
            if who and (who == bot_id or (app_id and who.endswith(app_id))):
                mentioned = True
                if ent.get("text"):
                    text = text.replace(str(ent["text"]), "")
        text = _AT.sub(lambda m: m.group(1), text).replace("&nbsp;", " ")
        text = html.unescape(text) if "&" in text else text
        # the bot's command menu (manifest commandLists) sends the bare title ("sessions", "open 2"): the core's command
        first, _, rest = text.strip().partition(" ")
        rest = rest.strip()
        if first.lower() in _WORDS and (not rest or first == "new" or (first.lower() == "open" and rest.isdigit())):
            text = f"/{first.lower()} {rest}".strip()
        files: list[FileIn] = []
        for a in activity.get("attachments") or []:
            if not isinstance(a, dict):
                continue
            ct = str(a.get("contentType") or "")
            content = a.get("content") if isinstance(a.get("content"), dict) else {}
            if ct == FILE_INFO and content.get("downloadUrl"):
                ft = str(content.get("fileType") or "")
                files.append(FileIn(ref=str(content["downloadUrl"]), name=str(a.get("name") or ""),
                                    mime=ft if "/" in ft else ""))
            elif ct.startswith("image/") and a.get("contentUrl"):
                files.append(FileIn(ref=str(a["contentUrl"]), name=str(a.get("name") or ""), mime=ct))
        return Incoming(chat=chat, user=user, text=text.strip(), msg_id=str(activity.get("id") or ""),
                        user_name=str((activity.get("from") or {}).get("name") or ""),
                        thread=thread, reply_to=str(activity.get("replyToId") or "") or None, files=files,
                        private=private, mentioned=mentioned, lang=str(activity.get("locale") or "")[:2].lower())

    # ---- sending -----------------------------------------------------------------------------
    async def _conv_of(self, chat: str) -> dict:
        """What _remember kept for `chat` (memory first: a sends-only adapter reads the disk once per chat)."""
        if chat not in self._conv:
            got = ((await asyncio.to_thread(store.load, CID)).get("conv") or {}).get(chat)
            if not got:
                return {}
            self._conv.put(chat, got)
        return self._conv[chat]

    async def _keep_conv(self, chat: str, entry: dict) -> None:
        """Remember the serviceUrl of a conversation Teams never wrote from (a channel made here, the option
        "channel"): the same as the team's, the address of the tenant's region."""
        if self._conv.get(chat) == entry:
            return
        self._conv.put(chat, entry)

        def fn(d: dict) -> None:
            c = d.setdefault("conv", {})
            c.pop(chat, None)
            c[chat] = entry
        await asyncio.to_thread(store.change, CID, fn)

    async def _conv_url(self, chat: str, thread: str | None) -> str:
        if chat.startswith(TEAM):                           # a session's channel: the channel is the conversation
            if not thread:
                raise ChannelError("Teams: no channel given", "thread_gone")
            chat, thread = thread, None
        url = str((await self._conv_of(chat)).get("url") or "")
        if not url:
            raise ChannelError("Teams has not written from this conversation yet (its service address is unknown): "
                               "send a message to the bot first", "unknown_conversation")
        conv = f"{chat};messageid={thread}" if thread else chat
        return f"{url.rstrip('/')}/v3/conversations/{quote(conv, safe='')}/activities"

    async def _call(self, method: str, url: str, payload: dict | None) -> dict:
        """One Bot Connector call (a 429 waits Retry-After); a refusal is kept for health()."""
        token = await self._token()
        body = {"json": payload} if payload is not None else {}
        try:
            r = await net.request(self._http(), method, url, who="Teams", unreachable=("did not answer", "unreachable"),
                                  headers={"Authorization": f"Bearer {token}"}, **body)
        except ChannelError as e:
            self._error = str(e)
            raise
        out = net.json_of(r, {})
        out = out if isinstance(out, dict) else {}
        if r.status_code >= 400:
            err = out.get("error")
            code = str(err.get("code") or "") if isinstance(err, dict) else ""
            err = (err.get("message") or "") if isinstance(err, dict) else ""
            self._error = f"Teams refused ({r.status_code}): {str(err)[:200]}".rstrip(": ")
            if r.status_code == 401:
                _tokens.clear()                             # a revoked secret / app: sign in again next time
            # the conversation (a deleted channel) or the post is gone, or the bot left it: kept apart for send()
            gone = r.status_code == 404 or code in ("ConversationNotFound", "BotNotInConversationRoster")
            if r.status_code == 403 and not gone:
                _tokens.clear()
            raise ChannelError(self._error, "not_found" if gone else "refused")
        self._error, self._seen = "", time.time()
        return out

    def _activity(self, text: str, buttons: list[list[Button]] | None) -> dict:
        if not buttons:
            return {"type": "message", "text": text, "textFormat": "markdown", "attachments": []}
        actions = []
        for row in buttons:
            for b in row:
                label = b.label[: self.caps.button_chars]
                if b.url:
                    actions.append({"type": "Action.OpenUrl", "title": label, "url": b.url})
                elif b.data:
                    a: dict[str, Any] = {"type": "Action.Submit", "title": label, "data": {"hm": b.data}}
                    style = {"primary": "positive", "danger": "destructive"}.get(b.style)
                    if style:
                        a["style"] = style
                    actions.append(a)
        body: list[dict] = [{"type": "TextBlock", "text": text, "wrap": True}]
        if actions:
            body.append({"type": "ActionSet", "actions": actions})
        card = {"type": "AdaptiveCard", "$schema": "http://adaptivecards.io/schemas/adaptive-card.json",
                "version": "1.4", "body": body}
        return {"type": "message", "attachments": [{"contentType": CARD, "content": card}]}

    async def send(self, chat: str, text: str, *, thread: str | None = None, reply_to: str | None = None,
                   buttons: list[list[Button]] | None = None, silent: bool = False,
                   incoming: Incoming | None = None) -> Sent | None:
        url = await self._conv_url(chat, thread)
        payload = self._activity(text, buttons)
        # a session's channel (chat layout): a plain message of the channel, never a reply under one post
        target = None if chat.startswith(TEAM) else (reply_to or thread)
        if target:
            url += f"/{quote(str(target), safe='')}"
            payload["replyToId"] = str(target)
        try:
            out = await self._call("POST", url, payload)
        except ChannelError as e:
            if thread and e.code == "not_found":            # the session's post / channel was deleted: reopened
                raise ChannelError(str(e), "thread_gone") from None
            raise
        return Sent(str(out.get("id") or ""), chat, thread)

    async def edit(self, sent: Sent, text: str, buttons: list[list[Button]] | None = None) -> bool:
        if not sent.msg_id:
            return False
        url = f"{await self._conv_url(sent.chat, sent.thread)}/{quote(sent.msg_id, safe='')}"
        payload = {**self._activity(text, buttons), "id": sent.msg_id}
        try:
            await self._call("PUT", url, payload)
        except ChannelError as e:
            log.info("teams: edit refused: %s", e)
            return False
        return True

    async def typing(self, chat: str, thread: str | None = None) -> None:
        await self._call("POST", await self._conv_url(chat, thread), {"type": "typing"})

    async def send_file(self, chat: str, path: Path, caption: str = "", *, thread: str | None = None,
                        voice: bool = False, reply_to: str | None = None) -> Sent | None:
        """Not in this version: Teams needs a file consent card (personal chats) or Graph + SharePoint (channels)."""
        return None

    # ---- session places ----------------------------------------------------------------------
    async def space(self, home: str) -> str:
        """posts: the channel of the option "channel", else the last team channel where an owner wrote to the bot.
        channels: "team:<Microsoft 365 group id>" of that channel's team."""
        opt_chat, opt_group = parse_channel(str((store.settings(CID)["options"] or {}).get("channel") or ""))
        if not self._space:
            self._space = (await asyncio.to_thread(store.load, CID)).get("space") or {}
        sp = self._space
        chat = opt_chat or str(sp.get("chat") or "")
        if not chat:
            raise ChannelError(NO_SPACE, "no_space")
        conv = await self._conv_of(chat)
        url = str(conv.get("url") or sp.get("url") or (await self._conv_of(home)).get("url") or "")
        if not url:
            raise ChannelError(NO_SPACE, "no_space")
        if not conv.get("url"):                              # the option's channel never wrote: same region address
            await self._keep_conv(chat, {"url": url, "type": "channel", "tenant": str(conv.get("tenant") or "")})
        if _places() != "channels":
            return chat
        group = opt_group or (str(sp.get("group") or "") if not opt_chat or sp.get("chat") == opt_chat else "")
        if not group:
            team = str(sp.get("team") or "") if not opt_chat or sp.get("chat") == opt_chat else ""
            if not team:
                raise ChannelError("Teams: use the channel's link (with its groupId) in the option \"Channel for the "
                                   "sessions\", or mention the bot once in that channel.", "no_space")
            # message activities seldom carry the team's group id: the Bot Connector gives it (TeamDetails)
            out = await self._call("GET", f"{url.rstrip('/')}/v3/teams/{quote(team, safe='')}", None)
            group = str(out.get("aadGroupId") or "").lower()
            if not group:
                raise ChannelError(NO_SPACE, "no_space")
            if sp.get("team") == team:
                entry = {**sp, "group": group}
                self._space = entry
                await asyncio.to_thread(store.change, CID, lambda d: d.__setitem__("space", dict(entry)))
        team_entry = {"url": url, "chat": chat}
        if self._teams.get(group) != team_entry:            # where the team's channels get their serviceUrl from
            self._teams[group] = team_entry
            await asyncio.to_thread(store.change, CID,
                                    lambda d: d.setdefault("teams", {}).__setitem__(group, dict(team_entry)))
        return TEAM + group

    async def _graph(self, method: str, path: str, payload: dict | None = None) -> dict:
        """One Microsoft Graph call with the app's own token (client credentials, RSC permissions of the team).
        403 -> "forbidden" (the channel permissions were not accepted), 404 -> "not_found"."""
        token = await self._token(scope=GRAPH_SCOPE)
        kw: dict[str, Any] = {"headers": {"Authorization": f"Bearer {token}"}}
        if payload is not None:
            kw["json"] = payload
        r = await net.request(self._http(), method, f"{_graph_base()}{path}", who="Microsoft Graph",
                              unreachable=("did not answer", "unreachable"), **kw)
        out = net.json_of(r, {})
        out = out if isinstance(out, dict) else {}
        if r.status_code < 400:
            return out
        err = out.get("error") if isinstance(out.get("error"), dict) else {}
        msg = str(err.get("message") or f"HTTP {r.status_code}")[:200]
        if r.status_code == 401:
            _tokens.clear()
        if r.status_code in (401, 403):
            raise ChannelError(FORBIDDEN, "forbidden")
        if r.status_code == 404:
            raise ChannelError(f"Teams: channel not found ({msg})", "not_found")
        if r.status_code == 429:
            raise ChannelError("Microsoft Graph: too many requests, later", "rate_limited")
        if r.status_code in (400, 409) and ("exist" in msg.lower() or "duplicate" in msg.lower()):
            raise ChannelError(f"Teams: {msg}", "name_taken")
        raise ChannelError(f"Microsoft Graph refused ({r.status_code}): {msg}", "refused")

    @staticmethod
    def _group(space: str) -> str:
        return quote(space[len(TEAM):], safe="")

    async def _remember_post(self, root: str, **meta: str) -> None:
        """The title / description of a session's post (posts): its first message is rewritten on rename / close."""
        def fn(d: dict) -> None:
            posts = d.setdefault("posts", {})
            posts[root] = {**(posts.get(root) or {}), **meta}
            for k in list(posts)[: max(0, len(posts) - 4 * MAX_CHANNELS)]:
                del posts[k]
        await asyncio.to_thread(store.change, CID, fn)

    async def new_thread(self, chat: str, title: str, first: Sent | None = None, *, about: str = "") -> str | None:
        """channels: a standard channel with the chat layout in the space's team. posts: the first message of the
        place (posted in the channel by the sync) is its thread; personal and group chats have none."""
        if chat.startswith(TEAM):
            body = {"displayName": channel_name(title), "description": about[:1024], "membershipType": "standard",
                    "layoutType": "chat"}
            for k in range(4):                              # a name is unique in a team, deleted channels included
                try:
                    out = await self._graph("POST", f"/teams/{self._group(chat)}/channels", body)
                    break
                except ChannelError as e:
                    if e.code != "name_taken" or k == 3:
                        raise
                    body["displayName"] = channel_name(title, f" ({k + 2})")
            channel = str(out.get("id") or "")
            if not channel:
                return None
            team = ((await asyncio.to_thread(store.load, CID)).get("teams") or {}).get(chat[len(TEAM):]) or {}
            if team.get("url"):
                await self._keep_conv(channel, {"url": team["url"], "type": "channel", "tenant": ""})
            self._rooms[channel] = chat
            return channel
        if first is None or not first.msg_id:
            return None
        if (await self._conv_of(chat)).get("type") != "channel":
            return None
        await self._remember_post(first.msg_id, title=title, about=about)
        return first.msg_id

    async def _post_text(self, root: str, title: str, closed: bool = False) -> str | None:
        """The new text of a session's first message; None when the post was not started by the bot (a user's post
        that became a session: Teams refuses to edit it)."""
        meta = ((await asyncio.to_thread(store.load, CID)).get("posts") or {}).get(root)
        if not isinstance(meta, dict):
            return None
        if closed:
            return f"📦 **{meta.get('title') or title or '…'}** (archived)"
        about = str(meta.get("about") or "")
        return f"**{title}**" + (f"\n\n{about}" if about else "")

    async def rename_thread(self, chat: str, thread: str, title: str) -> None:
        if chat.startswith(TEAM):
            name = channel_name(title)
            for k in range(3):
                try:
                    await self._graph("PATCH", f"/teams/{self._group(chat)}/channels/{quote(thread, safe='')}",
                                      {"displayName": name})
                    return
                except ChannelError as e:
                    if e.code == "not_found":
                        raise ChannelError(str(e), "thread_gone") from None
                    if e.code != "name_taken" or k == 2:
                        raise
                    name = channel_name(title, f" ({k + 2})")
            return
        text = await self._post_text(thread, title)
        if text is None:
            return
        url = f"{await self._conv_url(chat, thread)}/{quote(thread, safe='')}"
        try:
            await self._call("PUT", url, {**self._activity(text, None), "id": thread})
        except ChannelError as e:
            raise ChannelError(str(e), "thread_gone" if e.code == "not_found" else e.code) from None
        await self._remember_post(thread, title=title)

    async def close_thread(self, chat: str, thread: str) -> None:
        """channels: the channel is deleted (restorable 30 days in Teams). posts: the bot cannot delete a post, its
        first message becomes "📦 title (archived)". A place already gone is not an error."""
        if chat.startswith(TEAM):
            self._rooms.pop(thread, None)
            try:
                await self._graph("DELETE", f"/teams/{self._group(chat)}/channels/{quote(thread, safe='')}")
            except ChannelError as e:
                if e.code != "not_found":
                    raise
            return
        text = await self._post_text(thread, "", True)
        if text is None:
            return
        try:
            url = f"{await self._conv_url(chat, thread)}/{quote(thread, safe='')}"
            await self._call("PUT", url, {**self._activity(text, None), "id": thread})
        except ChannelError as e:
            if e.code not in ("not_found", "unknown_conversation"):
                raise
        await asyncio.to_thread(store.change, CID, lambda d: (d.get("posts") or {}).pop(thread, None))

    async def download(self, f: FileIn, dest: Path) -> Path:
        """downloadUrl (a pre-signed SharePoint address) is fetched as is; an inline image (contentUrl) needs the bot
        token, which is only ever sent to Bot Framework / Teams hosts over https."""
        url = str(f.ref or "")
        p = urlparse(url)
        if p.scheme != "https" or not p.hostname:
            raise ChannelError("unsupported file address", "unsupported")
        host = p.hostname.lower()
        token = any(host.endswith(h) or host == h.lstrip(".") for h in TOKEN_HOSTS)
        headers = {"Authorization": f"Bearer {await self._token()}"} if token else None
        # redirects: https only; the token is dropped as soon as one leaves the first host
        return await net.download(self._http(), url, dest, who="Teams", max_bytes=MAX_DOWNLOAD, headers=headers,
                                  hops=lambda u: u.startswith("https://"), too_big="file too big",
                                  unreachable=("file not downloaded", "unreachable"))


def _split_conv(conv_id: str) -> tuple[str, str | None]:
    """'19:x@thread.tacv2;messageid=123' -> ('19:x@thread.tacv2', '123'); other ids are left whole."""
    base, sep, root = conv_id.partition(";messageid=")
    return (base, root or None) if sep else (conv_id, None)


def _who(activity: dict) -> tuple[str, str | None, str]:
    """(chat, thread, sender's stable id) of an activity."""
    frm = activity.get("from") or {}
    chat, thread = _split_conv(str((activity.get("conversation") or {}).get("id") or ""))
    return chat, thread, str(frm.get("aadObjectId") or frm.get("id") or "")


ADAPTER = TeamsChannel
