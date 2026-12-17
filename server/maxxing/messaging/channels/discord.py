"""Discord: a bot of the user's own application (Developer Portal), connected through the Gateway WebSocket.

Receiving = the Gateway (no public address needed): IDENTIFY with the GUILDS, GUILD_MESSAGES, DIRECT_MESSAGES and
MESSAGE_CONTENT intents, heartbeats, RESUME after a cut (session_id, last sequence, resume_gateway_url), exponential
backoff. A close the user must fix (4004 bad token, 4014 Message Content intent off...) stops the retries until the
next start and shows in health(). Sending = the REST API (works on a fresh adapter, without start()), with Discord's
rate limits respected (429 retry_after, buckets emptied by X-RateLimit-Remaining: 0).

Mapping: a DM channel or a guild channel = `chat`; a Discord thread = `thread` with `chat` = its parent channel. Slash
commands (/new /sessions /open /stop /status /close /help, registered once per application) arrive as interactions:
acknowledged at once with a short ephemeral echo, then handed to the core as the text "/<name> <args>". Buttons are
message components; a tap is acked with a deferred update (type 6) and goes to core.button().

Session places (modes "threads" / "mirror", sync.py), option "places":
- "channels" (default, like Telegram's topics): one text channel per session in a private "Harness Maxxing" category
  of the server (option "server", else the only server the bot is in). The category is created when missing (its id
  kept in the state, checked again, found again by its name when lost); @everyone is denied View Channel on it AND on
  each channel (a channel created through the API does not sync its category's overwrites), the bot and the owners
  are allowed in. `space()` = the category id, a place = a channel id (Incoming chat=category, thread=channel). A
  channel the owner creates by hand in the category becomes the place of a new session. Closing = DELETE the channel.
  Discord allows 50 channels per category: 45 sessions at most, room left for the report channels.
- "forum": one post per session in a forum channel "harness-maxxing" of that category (space = the forum id, a
  place = a post). A forum post is created with its first message (POST /channels/{forum}/threads): caps.rooms is
  True (a forum takes no message of its own to hang a thread from), the post opens on the session's title and topic
  and the sync posts its intro inside. Closing = archive + lock (the history stays readable, no limit is reached:
  archived posts do not count among the active threads).
- "threads": a public thread per session in a server text channel (option "channel", else the home conversation),
  hung from the session's intro message; closing = archive + lock. Discord has no threads in DMs: refused clearly.
A place deleted on Discord (CHANNEL_DELETE / THREAD_DELETE, or a send refused 404 Unknown Channel) goes to
sync.place_gone (reopened while the session is open). The bot needs "Manage Channels" (invite_url): an existing
installation without it gets a "forbidden" error carrying the invite link to open again.

The token is only ever sent in the Authorization header to the API: never logged, never sent to the CDN (downloads).
"""
from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import logging
import mimetypes
import os
import random
import re
import time
import unicodedata
from pathlib import Path
from typing import Any, Awaitable
from urllib.parse import quote

import httpx

from .. import net, store
from ..base import Button, Caps, Channel, ChannelError, Field, FileIn, Incoming, Sent, without_project

log = logging.getLogger("maxxing.messaging")

CID = "discord"
GATEWAY_QUERY = "?v=10&encoding=json"

# Gateway intents: GUILDS, GUILD_MESSAGES, DIRECT_MESSAGES, MESSAGE_CONTENT (privileged: on in the Developer Portal)
INTENTS = (1 << 0) | (1 << 9) | (1 << 12) | (1 << 15)
VIEW_CHANNEL, SEND_MESSAGES, READ_HISTORY, ATTACH_FILES = 1 << 10, 1 << 11, 1 << 16, 1 << 15
ADD_REACTIONS, EMBED_LINKS, USE_COMMANDS, SEND_IN_THREADS = 1 << 6, 1 << 14, 1 << 31, 1 << 38
MANAGE_CHANNELS, MANAGE_THREADS, CREATE_PUBLIC_THREADS = 1 << 4, 1 << 34, 1 << 35
# Invite permissions: view channels, send messages, send in threads, create public threads, manage threads (rename,
# archive and lock the session threads / forum posts), read message history, attach files, add reactions, use
# application commands, manage channels (create / rename / delete the session channels and their category).
# Not Manage Roles: the overwrites are given when a channel is created, and Discord lets a bot set there any
# permission it has itself in the server - only editing the overwrites of an existing channel needs Manage Roles.
PERMISSIONS = (VIEW_CHANNEL | SEND_MESSAGES | SEND_IN_THREADS | CREATE_PUBLIC_THREADS | MANAGE_THREADS | READ_HISTORY
               | ATTACH_FILES | ADD_REACTIONS | USE_COMMANDS | MANAGE_CHANNELS)
# What the owners and the bot get in the private places (overwrites of type member)
PLACE_ALLOW = (VIEW_CHANNEL | SEND_MESSAGES | SEND_IN_THREADS | READ_HISTORY | ATTACH_FILES | ADD_REACTIONS
               | EMBED_LINKS | USE_COMMANDS)
APP_FLAG_CONTENT = (1 << 18) | (1 << 19)      # GATEWAY_MESSAGE_CONTENT (verified bots) | _LIMITED (under 100 servers)
IS_VOICE_MESSAGE = 1 << 13
SUPPRESS_NOTIFICATIONS = 1 << 12
EPHEMERAL = 1 << 6
THREAD_TYPES = (10, 11, 12)                   # announcement / public / private thread
TEXT, CATEGORY, FORUM = 0, 4, 15              # channel types
PLACES = ("channels", "forum", "threads")     # option "places"; the first is the default
CATEGORY_NAME = "Harness Maxxing"
FORUM_NAME = "harness-maxxing"
SPACE_CHECK_EVERY = 120.0                     # the category / forum is asked again at most this often
RENAME_WAIT = 5.0                             # a rename refused for longer (2 per 10 min per channel) is not waited
ARCHIVED = 50083                              # Discord error code: "Thread is archived"
MESSAGE_TYPES = (0, 19)                       # DEFAULT, REPLY (joins, pins, slash command echoes... are ignored)
MAX_RETRY_WAIT = 60.0
BACKOFF_MAX = 120.0
DOWNLOAD_MAX = 200 * 1024 * 1024
QUIET = {"parse": []}                         # allowed_mentions: never ping anyone
BAD_TOKEN = "Discord refused the bot token: copy it again from the Developer Portal (Bot -> Reset Token)."

# Close codes: the user has to fix something (no retry until restart) / the session cannot be resumed.
FATAL_CLOSES = {
    4004: ("bad_token", BAD_TOKEN),
    4010: ("error", "Discord: invalid shard."),
    4011: ("error", "Discord: this bot is in too many servers for one connection (sharding required)."),
    4012: ("error", "Discord: invalid gateway version."),
    4013: ("error", "Discord: invalid intents."),
    4014: ("intents", "Discord refused the Message Content intent: turn on \"Message Content Intent\" in the "
                      "Developer Portal (your application -> Bot -> Privileged Gateway Intents), then restart "
                      "Discord in Settings -> Messaging."),
}
FRESH_CLOSES = {4007, 4009}                   # invalid seq / session timed out: identify again

COMMANDS: list[dict] = [
    {"name": "new", "description": "Start a new session (optional: its first message)",
     "options": [{"type": 3, "name": "text", "description": "First message or title", "required": False}]},
    {"name": "sessions", "description": "The recent sessions"},
    {"name": "open", "description": "Continue session number n of /sessions",
     "options": [{"type": 4, "name": "n", "description": "Number in /sessions", "required": True, "min_value": 1}]},
    {"name": "stop", "description": "Stop the running turn"},
    {"name": "status", "description": "The current session"},
    {"name": "close", "description": "Archive the session and close its channel"},
    {"name": "help", "description": "What this bot can do"},
]
for _c in COMMANDS:
    _c.update(type=1, contexts=[0, 1], integration_types=[0])   # chat input, in servers and in DMs with the bot
_COMMANDS_DIGEST = hashlib.sha256(json.dumps(COMMANDS, sort_keys=True).encode()).hexdigest()[:16]

_TRANSPORT: httpx.AsyncBaseTransport | None = None              # tests: an httpx.MockTransport
_sleep = asyncio.sleep                                          # tests: no real waits on rate limits
_Fatal = net.Fatal                                              # a close the user must fix: no more retries


def api_base() -> str:
    return os.environ.get("MAXXING_DISCORD_API", "https://discord.com/api/v10").rstrip("/")


def invite_url(app_id: str) -> str:
    return (f"https://discord.com/oauth2/authorize?client_id={app_id}&scope=bot+applications.commands"
            f"&permissions={PERMISSIONS}") if app_id else ""


def _new_client() -> httpx.AsyncClient:
    return httpx.AsyncClient(timeout=httpx.Timeout(30.0, connect=10.0), transport=_TRANSPORT,
                             headers={"User-Agent": "DiscordBot (https://harness-maxxing.com, 1) HarnessMaxxing"})


def _clean_token(token: str | None) -> str:
    """The token as pasted (Settings stores it as typed: "Bot MTEx…" too) -> the bare token."""
    return re.sub(r"^Bot\s+", "", (token or "").strip())


def _bucket(method: str, path: str) -> str:
    return method + " " + re.sub(r"/(messages|reactions)/[^/]+", r"/\1/:id", path)


def _message(text: str, reply_to: str | None = None) -> dict[str, Any]:
    body: dict[str, Any] = {"content": text[:2000], "allowed_mentions": QUIET}
    if reply_to:
        body["message_reference"] = {"message_id": str(reply_to), "fail_if_not_exists": False}
    return body


def _components(buttons: list[list[Button]] | None) -> list[dict]:
    """Rows of buttons -> action rows (max 5 x 5; custom_id max 100 chars, label max 80)."""
    rows = []
    for row in (buttons or [])[:5]:
        comps = []
        for b in row[:5]:
            label = (b.label or "…")[:80]
            if b.url:
                comps.append({"type": 2, "style": 5, "label": label, "url": b.url})
            elif b.data:
                comps.append({"type": 2, "style": {"primary": 1, "danger": 4}.get(b.style, 2), "label": label,
                              "custom_id": b.data[:100]})
        if comps:
            rows.append({"type": 1, "components": comps})
    return rows


def _name(user: dict) -> str:
    return str(user.get("global_name") or user.get("username") or "")


def channel_name(title: str, grouped: bool = False) -> str:
    """A text channel name from a place title: Discord lowercases and refuses spaces, so "🛒 acme/blog · Plan" ->
    "acme-blog-plan" (letters of every script kept, the rest one dash, 100 characters at most). `grouped`: the channel
    sits in its project's category, the project is not repeated ("blog-plan")."""
    if grouped:
        title = without_project(title)
    s = re.sub(r"[\W_]+", "-", unicodedata.normalize("NFKC", title or "").lower())
    return s.strip("-")[:100].strip("-") or "session"


def _caps(places: str) -> Caps:
    return Caps(threads=True, rooms=places != "threads", max_threads=45 if places == "channels" else 50, edit=True,
                buttons=5, button_chars=80, reply=True, typing=True, max_chars=2000, max_file_mb=10, voice_out=False,
                markdown="markdown")


class _PlacesCaps:
    """`caps` follow the option "places" (rooms for channels / forum posts, threads of a channel otherwise). Read on the
    class (api/messaging.py does `cls.caps`), it gives the default's. No __set__: tests may still assign `ch.caps`."""

    def __get__(self, obj: Any, owner: Any = None) -> Caps:
        return _caps(obj.places if obj is not None else PLACES[0])


class DiscordChannel(Channel):
    id = CID
    name = "Discord"
    docs = "messaging.md#discord"
    caps = _PlacesCaps()                                   # type: ignore[assignment]

    @property
    def groups(self) -> bool:                             # type: ignore[override]
        """Places "channels": a category per project (forum posts and threads have no categories)."""
        return self.places == "channels"

    def __init__(self, core: Any):
        super().__init__(core)
        self._http: httpx.AsyncClient | None = None
        self._task: asyncio.Task | None = None
        self._ws: Any = None
        self._stopping = False
        self._ok = False
        self._error = ""
        self._seen = 0.0
        self._token = ""                                # the running connection's token (no vault read per call)
        self._session_id = ""
        self._resume_url = ""
        self._seq: int | None = None
        self._acked = True
        self._me = ""                                   # the bot's user id (READY)
        self._app = ""                                  # the application id
        self._threads: dict[str, str] = {}              # thread channel id -> parent channel id
        self._kinds: dict[str, int] = {}                # channel id -> channel type (GET /channels, cached)
        self._limits: dict[str, float] = {}             # rate limit bucket -> monotonic time it opens again
        self._order = net.Serial(self.spawn)            # messages of one channel reach the core in order
        self._parents: dict[str, str] = {}              # guild channel id -> its category / forum (places)
        self._spaces: set[str] | None = None            # ids of our category and forum (None: not read from the state)
        self._names: dict[str, str] = {}                # channel id -> its name (gateway, our creates / renames)
        self._groups: dict[str, str] | None = None      # project -> its category id (places["groups"]; None: unread)
        self._space: tuple[str, str, str, float] | None = None   # (places, server option, space id, checked at)
        self._ctx: dict[str, Any] = {}                  # guild + overwrites of the last space(): new channels get them
        self._closing: set[str] = set()                 # places deleted by us: their CHANNEL_DELETE is no news

    @property
    def places(self) -> str:
        p = str((store.settings(CID)["options"] or {}).get("places") or PLACES[0])
        return p if p in PLACES else PLACES[0]

    @property
    def place_kind(self) -> str:                           # type: ignore[override]
        return self.places

    # ---- setup -------------------------------------------------------------------------------
    @classmethod
    def fields(cls) -> list[Field]:
        return [Field("token", "Bot token", secret=True, kind="password", placeholder="MTEx…",
                      help="Developer Portal -> your application -> Bot -> Reset Token. Turn on Message Content "
                           "Intent on the same page."),
                Field("places", "Session places", required=False, kind="select", options=list(PLACES),
                      help="Modes threads / mirror: channels = one private channel per session in a \"Harness "
                           "Maxxing\" category of your server; forum = one post per session in a private forum; "
                           "threads = one thread per session in a server channel."),
                Field("server", "Server id", required=False, placeholder="123456789012345678",
                      help="Only when the bot is in several servers: the one where the session channels go "
                           "(Discord: right-click the server -> Copy Server ID, with Developer Mode on)."),
                Field("channel", "Thread channel id", required=False, placeholder="123456789012345678",
                      help="Places \"threads\" only: the server text channel the session threads open in.")]

    async def check(self, values: dict[str, str]) -> dict:
        """The token works (GET /users/@me) and its application is known (invite link, slash commands)."""
        token = _clean_token(values.get("token"))
        if not token:
            raise ChannelError("The bot token is required.", "missing")
        me, app = await asyncio.gather(self._api("GET", "/users/@me", token=token),
                                       self._api("GET", "/oauth2/applications/@me", token=token))
        app_id, name = str(app.get("id") or ""), str(me.get("username") or "")
        await asyncio.to_thread(store.change, CID, lambda d: d.update(app_id=app_id, bot_id=str(me.get("id") or ""),
                                                                      bot_name=name))
        out: dict[str, Any] = {"name": name, "app_id": app_id, "invite_url": invite_url(app_id)}
        if not int(app.get("flags") or 0) & APP_FLAG_CONTENT:
            out["warning"] = FATAL_CLOSES[4014][1]
        return out

    def setup_info(self) -> dict:
        app_id = str(store.load(CID).get("app_id") or "")
        return {
            "app_id": app_id,
            "invite_url": invite_url(app_id),
            "intent": "Turn on \"Message Content Intent\" (Developer Portal -> your application -> Bot -> Privileged "
                      "Gateway Intents): without it Discord refuses the connection.",
            "steps": [
                "https://discord.com/developers/applications -> New Application",
                "Bot -> Reset Token -> paste it here",
                "Bot -> Privileged Gateway Intents -> Message Content Intent: on",
                ("Open the invite link to add the bot to your server: it creates a private \"Harness Maxxing\" "
                 "category there for the session channels (permission Manage Channels)"),
            ],
        }

    # ---- HTTP --------------------------------------------------------------------------------
    @contextlib.asynccontextmanager
    async def _client(self):
        """The running adapter's client; a short-lived one for a sends-only adapter (never left open)."""
        if self._http is not None:
            yield self._http
        else:
            async with _new_client() as c:
                yield c

    async def _api(self, method: str, path: str, *, token: str | None = None, auth: bool = True,
                   max_wait: float = MAX_RETRY_WAIT, **kw: Any) -> Any:
        """One REST call (kw: json / data / files): waits for an empty bucket, retries a 429 after retry_after (3
        times, never past `max_wait`), maps errors to ChannelError (Discord's messages never hold the token; the
        ChannelError carries Discord's own error code as `.discord`)."""
        headers = {}
        if auth:
            tok = _clean_token(token if token is not None else self._token or store.secret(CID, "token"))
            if not tok:
                raise ChannelError("Discord is not set up (no bot token).", "missing")
            headers["Authorization"] = f"Bot {tok}"
        bucket = _bucket(method, path)
        wait = self._limits.get(bucket, 0) - time.monotonic()
        if wait > max_wait and max_wait < MAX_RETRY_WAIT:   # a short-wait call (renames): refused, not waited
            raise ChannelError(f"Discord: rate limited, try again in {int(wait) + 1} s.", "rate_limited")
        if wait > 0:
            await _sleep(min(wait, MAX_RETRY_WAIT))

        def limited(r: httpx.Response) -> float | None:
            if r.headers.get("x-ratelimit-remaining") == "0":
                with contextlib.suppress(ValueError):
                    self._limits[bucket] = time.monotonic() + float(r.headers.get("x-ratelimit-reset-after") or 0)
            if r.status_code != 429:
                return None
            body = net.json_of(r)
            try:
                retry = float((body if isinstance(body, dict) else {}).get("retry_after")
                              or r.headers.get("retry-after") or 1)
            except (ValueError, TypeError):
                retry = 1.0
            log.info("discord: rate limited on %s, retry in %.1fs", bucket, retry)
            return retry
        async with self._client() as c:
            r = await net.request(c, method, api_base() + path, who="Discord", tries=4, max_wait=max_wait,
                                  limited=limited, sleep=_sleep, headers=headers, **kw)
        body = net.json_of(r)
        if r.status_code < 300:
            return body if body is not None else {}
        code = {401: "bad_token", 403: "forbidden", 404: "not_found", 429: "rate_limited"}.get(r.status_code, "error")
        msg = str(body.get("message") or "") if isinstance(body, dict) else ""
        msg = msg or f"HTTP {r.status_code}"
        if r.status_code == 401:
            msg = BAD_TOKEN
        elif r.status_code == 403:
            msg = f"Discord: missing permission ({msg}). Invite the bot again with the invite link of Settings."
        err = ChannelError(msg if msg.startswith("Discord") else f"Discord: {msg}", code)
        err.discord = int(body.get("code") or 0) if isinstance(body, dict) and str(body.get("code") or "").isdigit() \
            else 0                                      # type: ignore[attr-defined]
        raise err

    async def _app_id(self) -> str:
        if not self._app:
            self._app = str((await asyncio.to_thread(store.load, CID)).get("app_id") or "")
        if not self._app:
            self._app = str((await self._api("GET", "/oauth2/applications/@me")).get("id") or "")
            if self._app:
                app_id = self._app
                await asyncio.to_thread(store.change, CID, lambda d: d.__setitem__("app_id", app_id))
        return self._app

    # ---- lifecycle ---------------------------------------------------------------------------
    async def start(self) -> None:
        self._stopping = False
        self._http = _new_client()
        self._task = asyncio.get_running_loop().create_task(self._run(), name="discord-gateway")

    async def stop(self) -> None:
        self._stopping = True
        t, self._task = self._task, None
        if t is not None and not t.done():
            t.cancel()
            with contextlib.suppress(BaseException):
                await t
        ws, self._ws = self._ws, None
        http, self._http = self._http, None
        for close in (ws and ws.close, http and http.aclose):
            if close:
                with contextlib.suppress(Exception):
                    await close()
        self._ok, self._token = False, ""

    def health(self) -> dict:
        return {"ok": self._ok and not self._error, "error": self._error, "seen": self._seen}

    async def _run(self) -> None:
        """Connect, and reconnect with exponential backoff until stopped or a close the user must fix."""
        def on_error(e: BaseException) -> bool:
            self._ok = False
            if isinstance(e, (net.Fatal, ChannelError)):
                self._error = str(e)
                if isinstance(e, net.Fatal):
                    log.warning("discord: gateway stopped: %s", e)
                return getattr(e, "code", "") == "bad_token"
            self._error = f"Discord unreachable: {type(e).__name__}"
            log.info("discord: gateway cut: %s", e)
            return False
        await net.reconnect(self._connect, stopping=lambda: self._stopping, on_error=on_error,
                            backoff=net.Backoff(first=min(1.0, BACKOFF_MAX), cap=BACKOFF_MAX))

    async def _connect(self) -> None:
        from websockets.asyncio.client import connect
        from websockets.exceptions import ConnectionClosed

        token = self._token = _clean_token(store.secret(CID, "token"))
        if not token:
            raise _Fatal("Discord is not set up (no bot token).")
        url = self._resume_url if self._session_id and self._resume_url else \
            str((await self._api("GET", "/gateway/bot")).get("url") or "wss://gateway.discord.gg")
        url = url.split("?")[0].rstrip("/") + "/" + GATEWAY_QUERY
        hb: asyncio.Task | None = None
        try:
            async with connect(url, max_size=2 ** 24, open_timeout=20, close_timeout=5,
                               ping_interval=None) as ws:
                self._ws = ws
                hello = json.loads(await asyncio.wait_for(ws.recv(), 30))
                if hello.get("op") != 10:
                    raise ConnectionError("no HELLO")
                interval = float((hello.get("d") or {}).get("heartbeat_interval") or 41250) / 1000
                self._acked = True
                hb = asyncio.ensure_future(self._heartbeat(ws, interval))
                if self._session_id and self._seq is not None:
                    await ws.send(json.dumps({"op": 6, "d": {"token": token, "session_id": self._session_id,
                                                             "seq": self._seq}}))
                else:
                    await ws.send(json.dumps({"op": 2, "d": {
                        "token": token, "intents": INTENTS,
                        "properties": {"os": "linux", "browser": "harness-maxxing", "device": "harness-maxxing"}}}))
                async for raw in ws:
                    if not await self._frame(ws, json.loads(raw)):
                        await ws.close(4000, "reconnect")
                        break
                rcvd = getattr(ws.protocol, "close_rcvd", None)   # a clean end of `async for` hides the code
                if rcvd is not None:
                    self._closed(rcvd.code)
        except ConnectionClosed as e:
            self._closed(e.rcvd.code if e.rcvd is not None else None)
        finally:
            self._ws = None
            self._ok = False
            if hb is not None:
                hb.cancel()

    def _forget_session(self) -> None:
        self._session_id, self._resume_url, self._seq = "", "", None

    def _closed(self, code: int | None) -> None:
        """What a close code means: raise _Fatal (user action needed), forget the session (identify again), or keep
        it (resume)."""
        if code in FATAL_CLOSES:
            self._session_id, self._seq = "", None
            raise _Fatal(FATAL_CLOSES[code][1])
        if code in FRESH_CLOSES:
            self._forget_session()
        log.info("discord: gateway closed (%s), reconnecting", code)

    async def _beat(self, ws: Any) -> None:
        await ws.send(json.dumps({"op": 1, "d": self._seq}))

    async def _heartbeat(self, ws: Any, interval: float) -> None:
        """Every `interval` (the first after a random part of it); no ACK since the last one = a zombie connection:
        closed so the loop resumes."""
        await asyncio.sleep(interval * random.random())
        while self._acked:
            self._acked = False
            await self._beat(ws)
            await asyncio.sleep(interval)
        log.info("discord: no heartbeat ACK, reconnecting")
        with contextlib.suppress(Exception):
            await ws.close(4000, "zombie")

    async def _frame(self, ws: Any, msg: dict) -> bool:
        """One gateway frame. False: close and reconnect (resume or identify, as decided here)."""
        self._seen = time.time()
        op = msg.get("op")
        if msg.get("s") is not None:
            self._seq = msg["s"]
        if op == 0:
            self.dispatch(str(msg.get("t") or ""), msg.get("d") or {})
        elif op == 1:
            await self._beat(ws)
        elif op == 11:
            self._acked = True
        elif op == 7:
            return False
        elif op == 9:
            if not msg.get("d"):
                self._forget_session()
            await asyncio.sleep(1 + 4 * random.random())
            return False
        return True

    # ---- gateway events ----------------------------------------------------------------------
    def dispatch(self, t: str, d: dict) -> None:
        """A dispatch event (never blocks the gateway loop: messages and interactions run in tasks)."""
        if t == "READY":
            self._session_id = str(d.get("session_id") or "")
            self._resume_url = str(d.get("resume_gateway_url") or "")
            self._me = str((d.get("user") or {}).get("id") or "")
            self._ok, self._error = True, ""
            self.core.spawn(self._register_commands(str((d.get("application") or {}).get("id") or "")),
                            "discord-commands")
        elif t == "RESUMED":
            self._ok, self._error = True, ""
        elif t in ("GUILD_CREATE", "THREAD_LIST_SYNC"):
            for th in d.get("threads") or []:
                self._note_thread(th)
            for c in d.get("channels") or []:
                self._note_channel(c)
        elif t in ("THREAD_CREATE", "THREAD_UPDATE"):
            self._note_thread(d)
        elif t in ("CHANNEL_CREATE", "CHANNEL_UPDATE"):
            self._note_channel(d)
        elif t in ("THREAD_DELETE", "CHANNEL_DELETE"):
            self._gone(str(d.get("id") or ""))
        elif t == "MESSAGE_CREATE":
            self._order.run(str(d.get("channel_id") or ""), self._on_message(d), "discord-message")
        elif t == "INTERACTION_CREATE":
            # acknowledged at once (Discord gives 3 s), handled in the channel's order: a /new before a message
            # reaches the core before it
            ack = self.spawn(self._ack(d), "discord-ack")
            self._order.run(str(d.get("channel_id") or ""), self._on_interaction(d, ack), "discord-interaction")

    def _note_thread(self, th: dict) -> None:
        if th.get("id") is not None and th.get("parent_id") is not None:
            self._threads[str(th["id"])] = str(th["parent_id"])
            self._kinds[str(th["id"])] = int(th.get("type") or 11)

    def _note_channel(self, c: dict) -> None:
        """A guild channel's type and parent (a category, a forum): how a message there is mapped to a place."""
        if c.get("id") is None:
            return
        kind = int(c.get("type") or 0)
        if kind in THREAD_TYPES:
            self._note_thread(c)
            return
        cid = str(c["id"])
        self._kinds[cid] = kind
        if c.get("name") is not None:
            self._names[cid] = str(c["name"])
        if c.get("parent_id"):
            self._parents[cid] = str(c["parent_id"])
        else:
            self._parents.pop(cid, None)

    def _gone(self, channel_id: str) -> None:
        """A channel or thread was deleted on Discord: forgotten; one of our places -> the sync opens it again while its
        session is open (place_gone ignores ids that are not places); our category / forum -> found again or created
        on the next pass."""
        if not channel_id:
            return
        self._threads.pop(channel_id, None)
        self._kinds.pop(channel_id, None)
        self._parents.pop(channel_id, None)
        if channel_id in self._closing:                 # deleted by close_thread: the sync already knows
            self._closing.discard(channel_id)
            return
        if channel_id in self._space_ids():
            self._spaces.discard(channel_id)            # type: ignore[union-attr]
            self._space = None
            return
        if channel_id in self._group_ids():             # a project's category: made again when a place needs it
            self._forget_group(channel_id)
            return
        sync = getattr(self.core, "sync", None)
        if sync is not None:
            self.spawn(sync.place_gone(CID, channel_id), "discord-place-gone")

    def _group_map(self) -> dict[str, str]:
        if self._groups is None:
            g = (store.load(CID).get("places") or {}).get("groups")
            self._groups = {str(k): str(v) for k, v in g.items() if v} if isinstance(g, dict) else {}
        return self._groups

    def _group_ids(self) -> set[str]:
        return set(self._group_map().values())

    def _forget_group(self, cat: str) -> None:
        names = [k for k, v in self._group_map().items() if v == cat]
        for k in names:
            self._group_map().pop(k, None)

        def fn(d: dict) -> None:
            g = (d.get("places") or {}).get("groups")
            if isinstance(g, dict):
                for k in names:
                    g.pop(k, None)
        if names:
            store.change(CID, fn)

    def _space_ids(self) -> set[str]:
        """Our category and forum (read once from the state: messages in their channels are places)."""
        if self._spaces is None:
            saved = store.load(CID).get("places") or {}
            self._spaces = {str(v) for k, v in saved.items() if k in ("category", "forum") and v}
        return self._spaces

    async def _kind(self, channel_id: str) -> int:
        """The channel's type (asked once; a failure is not cached); a thread's parent is noted on the way."""
        if channel_id not in self._kinds:
            c = await self._api("GET", f"/channels/{channel_id}")
            self._note_channel({**c, "id": channel_id, "type": int(c.get("type") or 0)})
        return self._kinds[channel_id]

    async def _where(self, channel_id: str, guild_id: str, channel: dict | None = None) -> tuple[str, str | None]:
        """(chat, thread) of a channel: a thread (a forum post too) is (its parent, itself); a channel of our category
        is (the category, itself). Unknown guild channels are asked once."""
        if channel and channel.get("id") is not None:
            self._note_channel(channel)
        if guild_id and channel_id not in self._threads:
            with contextlib.suppress(Exception):    # treated as a plain channel this time, asked again next time
                await self._kind(channel_id)
        if channel_id in self._threads:
            return self._threads[channel_id], channel_id
        parent = self._parents.get(channel_id)
        if parent and parent in self._space_ids():
            return parent, channel_id
        if parent and parent in self._group_ids():      # a session channel in its project's category
            cat = str((store.load(CID).get("places") or {}).get("category") or "")
            if cat:
                return cat, channel_id
        return channel_id, None

    async def to_incoming(self, d: dict) -> Incoming | None:
        """A MESSAGE_CREATE -> Incoming (None: a bot, ourselves, a system message)."""
        author = d.get("author") or {}
        uid = str(author.get("id") or "")
        if not uid or author.get("bot") or uid == self._me or int(d.get("type") or 0) not in MESSAGE_TYPES:
            return None
        guild = str(d.get("guild_id") or "")
        chat, thread = await self._where(str(d.get("channel_id") or ""), guild)
        if not guild:
            self._kinds.setdefault(chat, 1)
        ref = d.get("referenced_message") if isinstance(d.get("referenced_message"), dict) else None
        mref = d.get("message_reference") or {}
        reply_to = str(mref.get("message_id")) if mref.get("message_id") and not mref.get("type") else None
        mentioned = not guild or (thread is not None and chat in self._space_ids()) or (bool(self._me) and (
            any(str(u.get("id")) == self._me for u in d.get("mentions") or [])
            or (ref is not None and str((ref.get("author") or {}).get("id")) == self._me)))
        text = str(d.get("content") or "")
        if self._me:
            text = re.sub(rf"<@!?{self._me}>", "", text)
        voice_msg = bool(int(d.get("flags") or 0) & IS_VOICE_MESSAGE)
        files = []
        for a in d.get("attachments") or []:
            mime = str(a.get("content_type") or "")
            files.append(FileIn(ref=str(a.get("url") or ""), name=str(a.get("filename") or ""), mime=mime,
                                size=int(a.get("size") or 0),
                                voice=voice_msg or (mime.startswith("audio/ogg") and bool(a.get("waveform")))))
        return Incoming(chat=chat, user=uid, text=text.strip(), msg_id=str(d.get("id") or ""),
                        user_name=_name(author), thread=thread, reply_to=reply_to,
                        quote=str((ref or {}).get("content") or "") if reply_to else "",
                        files=files, private=not guild, mentioned=mentioned, extra={"guild": guild})

    async def _on_message(self, d: dict) -> None:
        inc = await self.to_incoming(d)
        if inc is not None:
            await self.core.receive(self, inc)

    @staticmethod
    def _command_text(d: dict) -> str:
        data = d.get("data") or {}
        args = " ".join(str(o.get("value")) for o in data.get("options") or [] if o.get("value") not in (None, ""))
        return f"/{data.get('name') or ''} {args}".strip()

    async def _ack(self, d: dict) -> None:
        """The answer Discord waits for within 3 s: a PING's pong, the command shown back, a button's silent OK."""
        kind = int(d.get("type") or 0)
        iid, itoken = str(d.get("id") or ""), str(d.get("token") or "")
        if kind == 1:                                   # PING (only on HTTP interactions; answered anyway)
            await self._callback(iid, itoken, {"type": 1})
        elif kind == 2:                                 # APPLICATION_COMMAND
            await self._callback(iid, itoken, {"type": 4, "data": {"content": f"`{self._command_text(d)[:1900]}`",
                                                                   "flags": EPHEMERAL, "allowed_mentions": QUIET}})
        elif kind == 3:                                 # MESSAGE_COMPONENT
            await self._callback(iid, itoken, {"type": 6})

    async def _on_interaction(self, d: dict, acked: Awaitable[Any] | None = None) -> None:
        """`acked`: the acknowledgement already on its way (awaited here: a follow-up needs it), else sent here."""
        kind = int(d.get("type") or 0)
        itoken = str(d.get("token") or "")
        user = (d.get("member") or {}).get("user") or d.get("user") or {}
        uid = str(user.get("id") or "")
        guild = str(d.get("guild_id") or "")
        data = d.get("data") or {}
        await (acked if acked is not None else self._ack(d))
        if kind not in (2, 3):
            return
        text = self._command_text(d) if kind == 2 else ""
        iid = str(d.get("id") or "")
        chat, thread = await self._where(str(d.get("channel_id") or ""), guild, d.get("channel"))
        if kind == 2:
            await self.core.receive(self, Incoming(
                chat=chat, user=uid, text=text, thread=thread, private=not guild, mentioned=True,
                user_name=_name(user), lang=str(d.get("locale") or "")[:2], extra={"guild": guild, "interaction": iid}))
            return
        msg_id = str((d.get("message") or {}).get("id") or "")
        res = await self.core.button(self, chat, uid, str(data.get("custom_id") or ""),
                                     sent=Sent(msg_id, chat, thread), incoming=None)
        if res and (res == "⛔" or len(res) > 2):
            with contextlib.suppress(Exception):
                await self._api("POST", f"/webhooks/{await self._app_id()}/{itoken}", auth=False,
                                json={"content": res[:2000], "flags": EPHEMERAL, "allowed_mentions": QUIET})

    async def _callback(self, iid: str, itoken: str, body: dict) -> None:
        try:
            await self._api("POST", f"/interactions/{iid}/{itoken}/callback", json=body, auth=False)
        except Exception as e:  # noqa: BLE001 - Discord shows "interaction failed"; the work goes on
            log.info("discord: interaction not acknowledged: %s", e)

    async def _register_commands(self, app_id: str = "") -> None:
        """PUT the slash commands once per application (a hash in the state: a new list is sent again)."""
        try:
            if app_id:
                self._app = app_id
            app_id = await self._app_id()
            if not app_id:
                return
            mark = f"{app_id}:{_COMMANDS_DIGEST}"
            if (await asyncio.to_thread(store.load, CID)).get("commands") == mark:
                return
            await self._api("PUT", f"/applications/{app_id}/commands", json=COMMANDS)
            await asyncio.to_thread(store.change, CID, lambda d: d.update(commands=mark, app_id=app_id))
        except Exception as e:  # noqa: BLE001 - typed commands work anyway
            log.warning("discord: slash commands not registered: %s", e)

    # ---- sending -----------------------------------------------------------------------------
    async def send(self, chat: str, text: str, *, thread: str | None = None, reply_to: str | None = None,
                   buttons: list[list[Button]] | None = None, silent: bool = False,
                   incoming: Incoming | None = None) -> Sent | None:
        body = _message(text, reply_to)
        rows = _components(buttons)
        if rows:
            body["components"] = rows
        if silent:
            body["flags"] = SUPPRESS_NOTIFICATIONS
        return await self._post(chat, thread, body)

    async def _post(self, chat: str, thread: str | None, body: dict, files: dict | None = None) -> Sent:
        """POST a message into the thread (else the chat). A session place deleted on Discord (404 Unknown Channel) ->
        ChannelError "thread_gone" (the core opens a new place); another thread deleted -> into its parent channel
        instead of losing the message (never into a category or a forum: no messages there). An archived thread is
        unarchived first (a forum post or thread idle for a week)."""
        unarchived = False
        while True:
            kw: dict[str, Any] = {"data": {"payload_json": json.dumps(body)}, "files": files} if files \
                else {"json": body}
            try:
                m = await self._api("POST", f"/channels/{thread or chat}/messages", **kw)
                return Sent(str(m.get("id") or ""), chat, thread)
            except ChannelError as e:
                if thread and not unarchived and getattr(e, "discord", 0) == ARCHIVED:
                    unarchived = True
                    await self._api("PATCH", f"/channels/{thread}", json={"archived": False})
                    continue
                if not thread or thread == chat or e.code != "not_found":
                    raise
                if chat in self._space_ids() or await asyncio.to_thread(store.place_of, CID, thread):
                    self._gone_quietly(thread)
                    raise ChannelError("Discord: this session's place was deleted.", "thread_gone") from None
            log.info("discord: thread %s gone, writing in its channel", thread)
            self._threads.pop(thread, None)
            body = {k: v for k, v in body.items() if k != "message_reference"}
            thread = None

    async def edit(self, sent: Sent, text: str, buttons: list[list[Button]] | None = None) -> bool:
        try:
            await self._api("PATCH", f"/channels/{sent.thread or sent.chat}/messages/{sent.msg_id}",
                            json={**_message(text), "components": _components(buttons)})
        except ChannelError as e:
            log.info("discord: edit refused: %s", e)
            return False
        return True

    async def send_file(self, chat: str, path: Path, caption: str = "", *, thread: str | None = None,
                        voice: bool = False, reply_to: str | None = None) -> Sent | None:
        path, cap = Path(path), self.caps.max_file_mb * 1024 * 1024

        def read() -> tuple[int, bytes]:              # one thread hop; a file too big is never read
            size = path.stat().st_size
            return size, (path.read_bytes() if size <= cap else b"")
        size, content = await asyncio.to_thread(read)
        if size > cap:
            raise ChannelError(f"{path.name} is too big for Discord ({size // (1024 * 1024)} MB, max "
                               f"{self.caps.max_file_mb} MB).", "too_big")
        body = {**_message(caption, reply_to), "attachments": [{"id": 0, "filename": path.name}]}
        mime = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        return await self._post(chat, thread, body, files={"files[0]": (path.name, content, mime)})

    async def download(self, f: FileIn, dest: Path) -> Path:
        """An attachment from Discord's CDN (signed URL: no token sent)."""
        url = str(f.ref or "")
        if not url.startswith(("https://", "http://")):
            raise ChannelError("Discord: no address for this file.", "error")
        async with self._client() as c:
            return await net.download(c, url, dest, who="Discord", max_bytes=DOWNLOAD_MAX,
                                      too_big="Discord: file too big.")

    async def typing(self, chat: str, thread: str | None = None) -> None:
        with contextlib.suppress(ChannelError):
            await self._api("POST", f"/channels/{thread or chat}/typing")

    def _gone_quietly(self, channel_id: str) -> None:
        self._threads.pop(channel_id, None)
        self._kinds.pop(channel_id, None)
        self._parents.pop(channel_id, None)

    # ---- session places ----------------------------------------------------------------------
    def _forbidden(self, e: ChannelError, what: str) -> ChannelError:
        """A 403 while managing places: the permission to add (an installation invited before Manage Channels)."""
        if e.code != "forbidden":
            return e
        link = invite_url(self._app or str(store.load(CID).get("app_id") or ""))
        return ChannelError(f"Discord refused to {what} (missing permission \"Manage Channels\" or \"Manage "
                            f"Threads\"). Open the invite link again to give the bot its permissions"
                            + (f": {link}" if link else " (Settings -> Messaging -> Discord)") + ".", "forbidden")

    async def _call(self, what: str, method: str, path: str, **kw: Any) -> Any:
        try:
            return await self._api(method, path, **kw)
        except ChannelError as e:
            raise self._forbidden(e, what) from None

    async def _guild(self) -> tuple[str, str]:
        """(id, name) of the server of the places: option "server", else the only server the bot is in."""
        want = str((store.settings(CID)["options"] or {}).get("server") or "").strip()
        guilds = await self._api("GET", "/users/@me/guilds")
        guilds = [g for g in guilds if isinstance(g, dict)] if isinstance(guilds, list) else []
        link = invite_url(await self._app_id())
        if want:
            for g in guilds:
                if str(g.get("id")) == want:
                    return want, str(g.get("name") or want)
            raise ChannelError(f"Discord: the bot is not in the server {want} (option Server). Add it with the invite "
                               f"link{': ' + link if link else ''}, or correct the server id.", "no_server")
        if not guilds:
            raise ChannelError("Discord: the bot is in no server, and session channels need one. Add it to your server "
                               f"with the invite link{': ' + link if link else ''} (a direct message has no channels "
                               "nor threads), or go back to mode simple.", "no_server")
        if len(guilds) > 1:
            names = ", ".join(f"{g.get('name') or '?'} ({g.get('id')})" for g in guilds[:10])
            raise ChannelError(f"Discord: the bot is in several servers ({names}): put the id of the one to use in "
                               "the Server field (Settings -> Messaging -> Discord).", "no_server")
        return str(guilds[0].get("id")), str(guilds[0].get("name") or "")

    async def _bot_id(self) -> str:
        if not self._me:
            self._me = str(store.load(CID).get("bot_id") or "") or \
                str((await self._api("GET", "/users/@me")).get("id") or "")
        return self._me

    async def _overwrites(self, guild: str, guild_name: str) -> list[dict]:
        """Private: @everyone (its role id = the server id) may not see; the bot and the owners who are members of the
        server may. No owner in the server -> a clear error (nobody could read the places)."""
        members = []
        for owner in store.settings(CID)["owners"]:
            try:
                await self._api("GET", f"/guilds/{guild}/members/{owner}")
                members.append(owner)
            except ChannelError as e:
                if e.code != "not_found":
                    raise
        if not members:
            raise ChannelError(f"Discord: your account is not a member of the server {guild_name or guild}, where the "
                               "session channels go: join it (or put another server id in the Server field), then "
                               "try again.", "not_member")
        ow = [{"id": guild, "type": 0, "allow": "0", "deny": str(VIEW_CHANNEL)}]
        for uid in dict.fromkeys([await self._bot_id(), *members]):
            if uid:
                ow.append({"id": uid, "type": 1, "allow": str(PLACE_ALLOW), "deny": "0"})
        return ow

    async def _find(self, saved: str, guild: str, kind: int, name: str, parent: str, listing: list | None,
                    body: dict, what: str) -> tuple[str, list | None]:
        """Our category / forum: the id kept (checked), else one of that name found in the server, else created."""
        if saved:
            try:
                c = await self._api("GET", f"/channels/{saved}")
                if int(c.get("type") or 0) == kind and str(c.get("guild_id") or guild) == guild \
                        and (not parent or str(c.get("parent_id") or "") == parent):
                    return saved, listing
            except ChannelError as e:
                if e.code != "not_found":
                    raise
        if listing is None:
            listing = await self._api("GET", f"/guilds/{guild}/channels")
            listing = listing if isinstance(listing, list) else []
        for c in listing:
            if isinstance(c, dict) and int(c.get("type") or 0) == kind and \
                    str(c.get("name") or "").lower() == name.lower() and \
                    (not parent or str(c.get("parent_id") or "") == parent):
                return str(c["id"]), listing
        c = await self._call(what, "POST", f"/guilds/{guild}/channels", json=body)
        return str(c.get("id") or ""), listing

    async def space(self, home: str) -> str:
        """The key of the places: the "Harness Maxxing" category (channels), its forum (forum), or the text channel the
        threads hang in (threads). Checked again every SPACE_CHECK_EVERY seconds."""
        places = self.places
        opts = store.settings(CID)["options"] or {}
        if places == "threads":
            target = str(opts.get("channel") or "").strip() or home
            try:
                kind = await self._kind(target)
            except ChannelError as e:
                if e.code != "not_found":
                    raise
                kind = -1
            if kind not in (TEXT, 5):
                raise ChannelError("Discord has no threads in a direct message: put a server text channel id in the "
                                   "Thread channel field, or choose places \"channels\" or \"forum\" (Settings -> "
                                   "Messaging -> Discord).", "unsupported")
            return target
        server = str(opts.get("server") or "").strip()
        got = self._space
        if got and got[:2] == (places, server) and time.monotonic() - got[3] < SPACE_CHECK_EVERY and self._ctx:
            return got[2]
        guild, guild_name = await self._guild()
        ow = await self._overwrites(guild, guild_name)
        saved = (await asyncio.to_thread(store.load, CID)).get("places") or {}
        if saved.get("guild") != guild:
            saved = {}
        cat, listing = await self._find(str(saved.get("category") or ""), guild, CATEGORY, CATEGORY_NAME, "", None,
                                        {"name": CATEGORY_NAME, "type": CATEGORY, "permission_overwrites": ow},
                                        "create the \"Harness Maxxing\" category")
        key, forum = cat, str(saved.get("forum") or "")
        if places == "forum":
            try:
                forum, _ = await self._find(forum, guild, FORUM, FORUM_NAME, cat, listing,
                                            {"name": FORUM_NAME, "type": FORUM, "parent_id": cat,
                                             "permission_overwrites": ow, "topic": "Harness Maxxing sessions"},
                                            "create the session forum")
            except ChannelError as e:
                if e.code in ("forbidden", "rate_limited", "network"):
                    raise
                raise ChannelError(f"Discord refused to create a forum channel ({e}): choose places \"channels\" "
                                   "(Settings -> Messaging -> Discord).", "unsupported") from None
            key = forum
        new = {"guild": guild, "category": cat, "forum": forum}
        if new != {k: saved.get(k, "") for k in new}:
            groups = saved.get("groups") if isinstance(saved.get("groups"), dict) else {}   # {} for another server
            await asyncio.to_thread(store.change, CID, lambda d: d.__setitem__("places", {**new, "groups": groups}))
            self._groups = None
        self._spaces = {v for v in (cat, forum) if v}
        if forum:
            self._kinds[forum], self._parents[forum] = FORUM, cat
        self._ctx = {"guild": guild, "overwrites": ow, "category": cat}
        self._space = (places, server, key, time.monotonic())
        return key

    async def new_thread(self, chat: str, title: str, first: Sent | None = None, *, about: str = "",
                         group: str = "") -> str | None:
        """Open a session's place in `chat` (= space()): a private channel - in the category of its project `group`
        (the "Harness Maxxing" category for the report places) -, a post of the forum, or a public thread hung from
        the session's first message (server text / announcement channels only)."""
        places = self.places
        if places == "channels":
            if self._ctx.get("category") != chat:
                await self.space("")
            parent = await self._group_category(group) if group else chat
            body = {"name": channel_name(title, bool(group)), "type": TEXT, "parent_id": parent,
                    "topic": (about or "")[:1024], "permission_overwrites": self._ctx["overwrites"]}
            c = await self._call("create a session channel", "POST", f"/guilds/{self._ctx['guild']}/channels",
                                 json=body)
            cid = str(c.get("id") or "")
            if cid:
                self._kinds[cid], self._parents[cid], self._names[cid] = TEXT, parent, body["name"]
            return cid or None
        if places == "forum":
            # a forum post is created with its first message: the title and the topic (the intro follows inside)
            head = f"**{(title or 'Harness')[:200]}**" + (f"\n{about}" if about else "")
            th = await self._call("create a forum post", "POST", f"/channels/{chat}/threads",
                                  json={"name": (title or "Harness")[:100], "auto_archive_duration": 10080,
                                        "message": {"content": head[:2000], "allowed_mentions": QUIET}})
            tid = str(th.get("id") or "")
            if tid:
                self._threads[tid], self._kinds[tid] = chat, 11
            return tid or None
        if first is None or not first.msg_id:
            return None
        try:
            if await self._kind(chat) not in (TEXT, 5):     # DMs, forums, voice text...: no thread hung there
                return None
        except ChannelError:
            return None
        th = await self._call("create a thread", "POST", f"/channels/{chat}/messages/{first.msg_id}/threads",
                              json={"name": (title or "Harness")[:100], "auto_archive_duration": 10080})
        tid = str(th.get("id") or "")
        if tid:
            self._threads[tid], self._kinds[tid] = chat, 11
        return tid or None

    async def _group_category(self, group: str) -> str:
        """The private category of project `group`: the one kept (still there), else made, with the overwrites of
        the "Harness Maxxing" category (never one of the server's found by name: it is ours to delete when empty)."""
        cat = self._group_map().get(group, "")
        if cat:
            if cat in self._kinds:                      # known from the gateway (deleted -> _gone forgot it)
                if self._kinds[cat] == CATEGORY:
                    return cat
            else:
                try:
                    if await self._kind(cat) == CATEGORY:
                        return cat
                except ChannelError as e:
                    if e.code != "not_found":
                        raise
            self._forget_group(cat)
        if not self._ctx:
            await self.space("")
        c = await self._call(f"create the category \"{group[:40]}\"", "POST", f"/guilds/{self._ctx['guild']}/channels",
                             json={"name": group[:100], "type": CATEGORY,
                                   "permission_overwrites": self._ctx["overwrites"]})
        cat = str(c.get("id") or "")
        if not cat:
            raise ChannelError("Discord did not create the project category.", "error")
        self._kinds[cat] = CATEGORY
        self._group_map()[group] = cat

        def fn(d: dict) -> None:
            d.setdefault("places", {}).setdefault("groups", {})[group] = cat
        await asyncio.to_thread(store.change, CID, fn)
        return cat

    async def regroup(self, chat: str, thread: str, group: str) -> bool:
        """A session channel goes to its project's category (a channel of an older version, in "Harness Maxxing"; a
        renamed project). Moved, never made again: its history stays; it keeps its own overwrites."""
        if self.places != "channels":
            return False
        try:
            if await self._kind(thread) != TEXT:
                return False
        except ChannelError as e:
            if e.code == "not_found":
                return False
            raise
        mine = self._parents.get(thread, "")
        target = await self._group_category(group) if group else chat
        if mine == target or (mine and mine != chat and mine not in self._group_ids()):
            return False                                # there, or moved by hand out of our categories: left there
        await self._call("move a session channel to its project", "PATCH", f"/channels/{thread}",
                         json={"parent_id": target})
        self._parents[thread] = target
        return True

    def named(self, thread: str, title: str) -> bool:
        """A session channel in a project category is named without the project; unknown name -> True."""
        cur = self._names.get(thread)
        if cur is None or self._kinds.get(thread) != TEXT:
            return True
        return cur == channel_name(title, self._parents.get(thread, "") in self._group_ids())

    async def tidy_groups(self, chat: str, used: set[str]) -> None:
        """The project categories we made that no longer hold a session channel and no open session uses: deleted
        (a category only - never a channel)."""
        if self.places != "channels":
            return
        for group, cat in list(self._group_map().items()):
            if group in used or any(p == cat for p in self._parents.values()):
                continue
            try:
                await self._call("delete an empty project category", "DELETE", f"/channels/{cat}")
            except ChannelError as e:
                if e.code != "not_found":
                    raise
            self._closing.add(cat)                      # its deletion event is ours
            self._forget_group(cat)
            self._kinds.pop(cat, None)

    async def rename_thread(self, chat: str, thread: str, title: str) -> None:
        """A channel takes a channel name, a thread / post the title as is. Discord allows 2 renames of a channel per
        10 minutes: a longer wait is refused at once ("rate_limited": the pass goes on, the next one retries)."""
        kind = self._kinds.get(thread)                  # unknown (a restart): a place of the category is a channel
        if kind is None:
            cat = self._ctx.get("category") or str((store.load(CID).get("places") or {}).get("category") or "")
            kind = TEXT if cat and chat == cat else 11
        grouped = self._parents.get(thread, "") in self._group_ids()
        name = channel_name(title, grouped) if kind == TEXT else (title or "Harness")[:100]
        try:
            await self._call("rename a session place", "PATCH", f"/channels/{thread}", json={"name": name},
                             max_wait=RENAME_WAIT)
            self._names[thread] = name
        except ChannelError as e:
            if e.code == "not_found":
                raise ChannelError("Discord: this session's place was deleted.", "thread_gone") from None
            raise

    async def close_thread(self, chat: str, thread: str) -> None:
        """A session channel is deleted (only a text channel of the category `chat`: never another channel); a thread
        or forum post is archived and locked - its history stays readable, nobody writes there any more."""
        try:
            kind = await self._kind(thread)
        except ChannelError as e:
            if e.code == "not_found":
                return
            raise
        if kind in THREAD_TYPES:
            try:
                await self._call("archive a session thread", "PATCH", f"/channels/{thread}",
                                 json={"archived": True, "locked": True})
            except ChannelError as e:
                if e.code == "not_found":
                    return
                if e.code != "forbidden":
                    raise
                # locking needs Manage Threads; archiving a thread of its own does not
                await self._api("PATCH", f"/channels/{thread}", json={"archived": True})
            return
        if kind != TEXT or (self._parents.get(thread) != chat and self._parents.get(thread) not in self._group_ids()):
            log.info("discord: %s is not a session channel of %s, left as is", thread, chat)
            return
        self._closing.add(thread)
        try:
            await self._call("delete a session channel", "DELETE", f"/channels/{thread}")
        except ChannelError as e:
            self._closing.discard(thread)
            if e.code != "not_found":
                raise
        self._gone_quietly(thread)

    def place_link(self, chat: str, thread: str) -> str:
        return f"<#{thread}>" if thread else ""

    async def react(self, chat: str, msg_id: str, emoji: str) -> None:
        await self._api("PUT", f"/channels/{chat}/messages/{msg_id}/reactions/{quote(emoji, safe='')}/@me")


ADAPTER = DiscordChannel
