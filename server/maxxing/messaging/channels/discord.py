"""Discord: a bot of the user's own application (Developer Portal), connected through the Gateway WebSocket.

Receiving = the Gateway (no public address needed): IDENTIFY with the GUILDS, GUILD_MESSAGES, DIRECT_MESSAGES and
MESSAGE_CONTENT intents, heartbeats, RESUME after a cut (session_id, last sequence, resume_gateway_url), exponential
backoff. A close the user must fix (4004 bad token, 4014 Message Content intent off...) stops the retries until the
next start and shows in health(). Sending = the REST API (works on a fresh adapter, without start()), with Discord's
rate limits respected (429 retry_after, buckets emptied by X-RateLimit-Remaining: 0).

Mapping: a DM channel or a guild channel = `chat`; a Discord thread = `thread` with `chat` = its parent channel (the
core opens one per session in threads mode, hung from the session's first message). Slash commands (/new /sessions
/open /stop /status /help, registered once per application) arrive as interactions: acknowledged at once with a short
ephemeral echo, then handed to the core as the text "/<name> <args>". Buttons are message components; a tap is acked
with a deferred update (type 6) and goes to core.button().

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
from pathlib import Path
from typing import Any
from urllib.parse import quote

import httpx

from .. import net, store
from ..base import Button, Caps, Channel, ChannelError, Field, FileIn, Incoming, Sent

log = logging.getLogger("maxxing.messaging")

CID = "discord"
GATEWAY_QUERY = "?v=10&encoding=json"

# Gateway intents: GUILDS, GUILD_MESSAGES, DIRECT_MESSAGES, MESSAGE_CONTENT (privileged: on in the Developer Portal)
INTENTS = (1 << 0) | (1 << 9) | (1 << 12) | (1 << 15)
# Invite permissions: view channels, send messages, send in threads, create public threads, manage threads, read
# message history, attach files, add reactions, use application commands.
PERMISSIONS = ((1 << 10) | (1 << 11) | (1 << 38) | (1 << 35) | (1 << 34) | (1 << 16) | (1 << 15) | (1 << 6)
               | (1 << 31))
APP_FLAG_CONTENT = (1 << 18) | (1 << 19)      # GATEWAY_MESSAGE_CONTENT (verified bots) | _LIMITED (under 100 servers)
IS_VOICE_MESSAGE = 1 << 13
SUPPRESS_NOTIFICATIONS = 1 << 12
EPHEMERAL = 1 << 6
THREAD_TYPES = (10, 11, 12)                   # announcement / public / private thread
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


class DiscordChannel(Channel):
    id = CID
    name = "Discord"
    docs = "messaging.md#discord"
    caps = Caps(threads=True, edit=True, buttons=5, button_chars=80, reply=True, typing=True, max_chars=2000,
                max_file_mb=10, voice_out=False, markdown="markdown")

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

    # ---- setup -------------------------------------------------------------------------------
    @classmethod
    def fields(cls) -> list[Field]:
        return [Field("token", "Bot token", secret=True, kind="password", placeholder="MTEx…",
                      help="Developer Portal -> your application -> Bot -> Reset Token. Turn on Message Content "
                           "Intent on the same page.")]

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
                "Open the invite link to add the bot to your server (or DM the bot)",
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

    async def _api(self, method: str, path: str, *, token: str | None = None, auth: bool = True, **kw: Any) -> Any:
        """One REST call (kw: json / data / files): waits for an empty bucket, retries a 429 after retry_after (3
        times, never past MAX_RETRY_WAIT), maps errors to ChannelError (Discord's messages never hold the token)."""
        headers = {}
        if auth:
            tok = _clean_token(token if token is not None else self._token or store.secret(CID, "token"))
            if not tok:
                raise ChannelError("Discord is not set up (no bot token).", "missing")
            headers["Authorization"] = f"Bot {tok}"
        bucket = _bucket(method, path)
        wait = self._limits.get(bucket, 0) - time.monotonic()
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
            r = await net.request(c, method, api_base() + path, who="Discord", tries=4, max_wait=MAX_RETRY_WAIT,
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
        raise ChannelError(msg if msg.startswith("Discord") else f"Discord: {msg}", code)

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
                if c.get("id") is not None:
                    self._kinds[str(c["id"])] = int(c.get("type") or 0)
        elif t in ("THREAD_CREATE", "THREAD_UPDATE"):
            self._note_thread(d)
        elif t == "THREAD_DELETE":
            self._threads.pop(str(d.get("id")), None)
        elif t == "MESSAGE_CREATE":
            self._order.run(str(d.get("channel_id") or ""), self._on_message(d), "discord-message")
        elif t == "INTERACTION_CREATE":
            self.core.spawn(self._on_interaction(d), "discord-interaction")

    def _note_thread(self, th: dict) -> None:
        if th.get("id") is not None and th.get("parent_id") is not None:
            self._threads[str(th["id"])] = str(th["parent_id"])
            self._kinds[str(th["id"])] = int(th.get("type") or 11)

    async def _kind(self, channel_id: str) -> int:
        """The channel's type (asked once; a failure is not cached); a thread's parent is noted on the way."""
        if channel_id not in self._kinds:
            c = await self._api("GET", f"/channels/{channel_id}")
            self._kinds[channel_id] = kind = int(c.get("type") or 0)
            if c.get("parent_id") and kind in THREAD_TYPES:
                self._threads[channel_id] = str(c["parent_id"])
        return self._kinds[channel_id]

    async def _where(self, channel_id: str, guild_id: str, channel: dict | None = None) -> tuple[str, str | None]:
        """(chat, thread) of a channel: a thread is (its parent, itself). Unknown guild channels are asked once."""
        if channel and channel.get("parent_id") and int(channel.get("type") or 0) in THREAD_TYPES:
            self._note_thread(channel)
        if guild_id and channel_id not in self._threads:
            with contextlib.suppress(Exception):    # treated as a plain channel this time, asked again next time
                await self._kind(channel_id)
        if channel_id in self._threads:
            return self._threads[channel_id], channel_id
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
        mentioned = not guild or (bool(self._me) and (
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

    async def _on_interaction(self, d: dict) -> None:
        kind = int(d.get("type") or 0)
        iid, itoken = str(d.get("id") or ""), str(d.get("token") or "")
        user = (d.get("member") or {}).get("user") or d.get("user") or {}
        uid = str(user.get("id") or "")
        guild = str(d.get("guild_id") or "")
        data = d.get("data") or {}
        if kind == 1:                                   # PING (only on HTTP interactions; answered anyway)
            await self._callback(iid, itoken, {"type": 1})
            return
        if kind not in (2, 3):
            return
        if kind == 2:                                   # APPLICATION_COMMAND
            args = " ".join(str(o.get("value")) for o in data.get("options") or [] if o.get("value") not in (None, ""))
            text = f"/{data.get('name') or ''} {args}".strip()
            ack = {"type": 4, "data": {"content": f"`{text[:1900]}`", "flags": EPHEMERAL, "allowed_mentions": QUIET}}
        else:                                           # MESSAGE_COMPONENT
            ack = {"type": 6}
        await self._callback(iid, itoken, ack)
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
        """POST a message into the thread (else the chat); a thread deleted on Discord (404 Unknown Channel) ->
        into its parent channel instead of losing the message."""
        while True:
            kw: dict[str, Any] = {"data": {"payload_json": json.dumps(body)}, "files": files} if files \
                else {"json": body}
            try:
                m = await self._api("POST", f"/channels/{thread or chat}/messages", **kw)
                return Sent(str(m.get("id") or ""), chat, thread)
            except ChannelError as e:
                if not thread or thread == chat or e.code != "not_found":
                    raise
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

    async def new_thread(self, chat: str, title: str, first: Sent | None = None) -> str | None:
        """A public thread hung from the session's first message (guild text / announcement channels only)."""
        if first is None or not first.msg_id:
            return None
        try:
            if await self._kind(chat) not in (0, 5):    # DMs, forums, voice text... stay in the main conversation
                return None
        except ChannelError:
            return None
        th = await self._api("POST", f"/channels/{chat}/messages/{first.msg_id}/threads",
                             json={"name": (title or "Harness")[:100], "auto_archive_duration": 10080})
        tid = str(th.get("id") or "")
        if tid:
            self._threads[tid], self._kinds[tid] = chat, 11
        return tid or None

    async def rename_thread(self, chat: str, thread: str, title: str) -> None:
        await self._api("PATCH", f"/channels/{thread}", json={"name": (title or "Harness")[:100]})

    async def react(self, chat: str, msg_id: str, emoji: str) -> None:
        await self._api("PUT", f"/channels/{chat}/messages/{msg_id}/reactions/{quote(emoji, safe='')}/@me")


ADAPTER = DiscordChannel
