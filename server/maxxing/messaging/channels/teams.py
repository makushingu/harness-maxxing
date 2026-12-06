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
_WORDS = {c for c, _ in COMMANDS}
_AT = re.compile(r"<at[^>]*>(.*?)</at>", re.S | re.I)

# Process-wide caches: the setup check, the running adapter and a sends-only adapter share them.
_tokens: dict[tuple[str, str, str], tuple[str, float]] = {}
_keys: dict[str, Any] = {"at": 0.0, "tried": 0.0, "keys": {}}


def _login_base() -> str:
    return (os.environ.get("MAXXING_TEAMS_LOGIN") or LOGIN).rstrip("/")


def _openid_url() -> str:
    return os.environ.get("MAXXING_TEAMS_OPENID") or OPENID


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


def manifest(app_id: str, site: str = "") -> dict:
    """The Teams app manifest (schema 1.17) of the bot: personal, team and group chat scopes, files accepted."""
    site = site if site.startswith("https://") else "https://harness-maxxing.com"
    scopes = ["personal", "team", "groupChat"]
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
    }


def manifest_zip(app_id: str, site: str = "") -> bytes:
    """The app package to upload in Teams (Apps -> Manage your apps -> Upload an app): manifest.json + 2 icons."""
    if not app_id:
        raise ChannelError("Set the Microsoft App ID first", "missing")
    color, outline = icons()
    buf = BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("manifest.json", json.dumps(manifest(app_id, site), indent=2))
        z.writestr("color.png", color)
        z.writestr("outline.png", outline)
    return buf.getvalue()


# ---- the adapter ----------------------------------------------------------------------------------
class TeamsChannel(Channel):
    id = CID
    name = "Microsoft Teams"
    docs = "messaging.md#teams"
    webhook = True
    caps = Caps(threads=True, edit=True, buttons=5, button_chars=60, reply=True, typing=True, max_chars=12000,
                max_file_mb=0, voice_out=False, markdown="markdown")
    transport: httpx.AsyncBaseTransport | None = None     # tests: an httpx.MockTransport (never the real network)

    def __init__(self, core):
        super().__init__(core)
        self._client: httpx.AsyncClient | None = None
        self._error = ""
        self._seen = 0.0
        self._ids = net.Lru(SEEN_KEEP)                     # redelivered activities
        self._conv = net.Lru(SERVICE_KEEP)                 # chat -> {url, type, tenant}, as stored
        self._bot = ""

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
        ]
        info: dict[str, Any] = {"webhook_url": url, "steps": steps, "manifest_file": "harness-maxxing-teams.zip"}
        if not url:
            info["webhook_error"] = ("This server has no public HTTPS address (Settings -> public URL): Teams only "
                                     "calls an https:// messaging endpoint reachable from the internet.")
        if app_id:
            info["manifest"] = json.dumps(manifest(app_id, public_url()), indent=2)
        return info

    def manifest_zip(self) -> bytes:
        """The app package for this bot (a route of api/messaging.py can offer it as a download)."""
        from ..core import public_url
        return manifest_zip(self._app_id(), public_url())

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
    async def _token(self, app_id: str = "", password: str = "", tenant: str = "", fresh: bool = False) -> str:
        """An access token of the app for the Bot Connector (client credentials), cached until TOKEN_MARGIN before
        it expires. The key holds a hash of the secret: a new secret never reuses the old token."""
        if not app_id:
            app_id, password, tenant = self._creds()
        if not (app_id and password and tenant):
            raise ChannelError("Microsoft Teams is not set up (App ID, secret, tenant)", "not_configured")
        key = (tenant, app_id, hashlib.sha256(password.encode()).hexdigest())
        got = _tokens.get(key)
        if got and not fresh and time.time() < got[1] - TOKEN_MARGIN:
            return got[0]
        r = await net.request(self._http(), "POST", f"{_login_base()}/{quote(tenant, safe='')}/oauth2/v2.0/token",
                              who="Microsoft sign-in", unreachable=("did not answer", "unreachable"), data={
                "grant_type": "client_credentials", "client_id": app_id, "client_secret": password, "scope": SCOPE})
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
            self.core.spawn(self._handle(activity), "teams-message")
        return 200, {}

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

    async def _handle(self, activity: dict) -> None:
        chat, thread, user = _who(activity)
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

    async def _conv_url(self, chat: str, thread: str | None) -> str:
        url = str((await self._conv_of(chat)).get("url") or "")
        if not url:
            raise ChannelError("Teams has not written from this conversation yet (its service address is unknown): "
                               "send a message to the bot first", "unknown_conversation")
        conv = f"{chat};messageid={thread}" if thread else chat
        return f"{url.rstrip('/')}/v3/conversations/{quote(conv, safe='')}/activities"

    async def _call(self, method: str, url: str, payload: dict) -> dict:
        """One Bot Connector call (a 429 waits Retry-After); a refusal is kept for health()."""
        token = await self._token()
        try:
            r = await net.request(self._http(), method, url, who="Teams", unreachable=("did not answer", "unreachable"),
                                  json=payload, headers={"Authorization": f"Bearer {token}"})
        except ChannelError as e:
            self._error = str(e)
            raise
        out = net.json_of(r, {})
        out = out if isinstance(out, dict) else {}
        if r.status_code >= 400:
            err = out.get("error")
            err = (err.get("message") or "") if isinstance(err, dict) else ""
            self._error = f"Teams refused ({r.status_code}): {str(err)[:200]}".rstrip(": ")
            if r.status_code in (401, 403):
                _tokens.clear()                             # a revoked secret / app: sign in again next time
            raise ChannelError(self._error, "refused")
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
        target = reply_to or thread
        if target:
            url += f"/{quote(str(target), safe='')}"
            payload["replyToId"] = str(target)
        out = await self._call("POST", url, payload)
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

    async def new_thread(self, chat: str, title: str, first: Sent | None = None) -> str | None:
        """In a channel the post itself is the thread; personal and group chats have none."""
        if first is None or not first.msg_id:
            return None
        return first.msg_id if (await self._conv_of(chat)).get("type") == "channel" else None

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
