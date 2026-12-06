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

from .. import store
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
DM_TYPES = (1, 3)
MESSAGE_TYPES = (0, 19)                       # DEFAULT, REPLY (joins, pins, slash command echoes... are ignored)
MAX_RETRY_WAIT = 60.0
BACKOFF_MAX = 120.0
DOWNLOAD_MAX = 200 * 1024 * 1024

# Close codes: the user has to fix something (no retry until restart) / the session cannot be resumed.
FATAL_CLOSES = {
    4004: ("bad_token", "Discord refused the bot token: copy it again from the Developer Portal (Bot -> Reset Token)."),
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

_TRANSPORT: httpx.AsyncBaseTransport | None = None              # tests: an httpx.MockTransport
_sleep = asyncio.sleep                                          # tests: no real waits on rate limits


def api_base() -> str:
    return os.environ.get("MAXXING_DISCORD_API", "https://discord.com/api/v10").rstrip("/")


def invite_url(app_id: str) -> str:
    return (f"https://discord.com/oauth2/authorize?client_id={app_id}&scope=bot+applications.commands"
            f"&permissions={PERMISSIONS}")


def _new_client() -> httpx.AsyncClient:
    return httpx.AsyncClient(timeout=httpx.Timeout(30.0, connect=10.0), transport=_TRANSPORT,
                             headers={"User-Agent": "DiscordBot (https://harness-maxxing.com, 1) HarnessMaxxing"})


def _clean_token(token: str | None) -> str:
    """The token as pasted (Settings stores it as typed: "Bot MTEx…" too) -> the bare token."""
    return re.sub(r"^Bot\s+", "", (token or "").strip())


class _Fatal(Exception):
    """The connection cannot work until the user fixes something: no more retries."""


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
        self._session_id = ""
        self._resume_url = ""
        self._seq: int | None = None
        self._acked = True
        self._me = ""                                   # the bot's user id (READY)
        self._threads: dict[str, str] = {}              # thread channel id -> parent channel id
        self._kinds: dict[str, int] = {}                # channel id -> channel type (GET /channels, cached)
        self._limits: dict[str, float] = {}             # rate limit bucket -> monotonic time it opens again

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
        me = await self._api("GET", "/users/@me", token=token)
        app = await self._api("GET", "/oauth2/applications/@me", token=token)
        app_id = str(app.get("id") or "")
        name = str(me.get("username") or "")
        await asyncio.to_thread(store.change, CID, lambda d: d.update(app_id=app_id, bot_id=str(me.get("id") or ""),
                                                                      bot_name=name))
        out: dict[str, Any] = {"name": name, "app_id": app_id, "invite_url": invite_url(app_id) if app_id else ""}
        if not int(app.get("flags") or 0) & APP_FLAG_CONTENT:
            out["warning"] = FATAL_CLOSES[4014][1]
        return out

    def setup_info(self) -> dict:
        app_id = str(store.load(CID).get("app_id") or "")
        return {
            "app_id": app_id,
            "invite_url": invite_url(app_id) if app_id else "",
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
    @staticmethod
    def _bucket(method: str, path: str) -> str:
        return method + " " + re.sub(r"/(messages|reactions)/[^/]+", r"/\1/:id", path)

    async def _api(self, method: str, path: str, *, token: str | None = None, json_body: Any = None,
                   data: dict | None = None, files: dict | None = None, auth: bool = True) -> Any:
        if self._http is not None:
            return await self._call(self._http, method, path, token, json_body, data, files, auth)
        async with _new_client() as c:
            return await self._call(c, method, path, token, json_body, data, files, auth)

    async def _call(self, c: httpx.AsyncClient, method: str, path: str, token: str | None, json_body: Any,
                    data: dict | None, files: dict | None, auth: bool) -> Any:
        """One REST call: waits for an empty bucket, retries a 429 after retry_after (3 times), maps errors to
        ChannelError (the token never appears: Discord's messages do not contain it)."""
        headers = {}
        if auth:
            tok = _clean_token(token if token is not None else store.secret(CID, "token"))
            if not tok:
                raise ChannelError("Discord is not set up (no bot token).", "missing")
            headers["Authorization"] = f"Bot {tok}"
        bucket = self._bucket(method, path)
        for attempt in range(4):
            wait = self._limits.get(bucket, 0) - time.monotonic()
            if wait > 0:
                await _sleep(min(wait, MAX_RETRY_WAIT))
            r = await c.request(method, api_base() + path, headers=headers, json=json_body, data=data, files=files)
            if r.headers.get("x-ratelimit-remaining") == "0":
                with contextlib.suppress(ValueError):
                    self._limits[bucket] = time.monotonic() + float(r.headers.get("x-ratelimit-reset-after") or 0)
            if r.status_code == 429 and attempt < 3:
                try:
                    retry = float((r.json() or {}).get("retry_after") or r.headers.get("retry-after") or 1)
                except (ValueError, AttributeError):
                    retry = 1.0
                if retry > MAX_RETRY_WAIT:
                    break
                log.info("discord: rate limited on %s, retry in %.1fs", bucket, retry)
                await _sleep(retry)
                continue
            break
        if r.status_code == 204 or (r.status_code < 300 and not r.content):
            return {}
        try:
            body = r.json()
        except ValueError:
            body = None
        if r.status_code < 300:
            return body if body is not None else {}
        msg = str((body or {}).get("message") or f"HTTP {r.status_code}") if isinstance(body, dict) else \
            f"HTTP {r.status_code}"
        code = {401: "bad_token", 403: "forbidden", 404: "not_found", 429: "rate_limited"}.get(r.status_code, "error")
        if r.status_code == 401:
            msg = "Discord refused the bot token: copy it again from the Developer Portal (Bot -> Reset Token)."
        elif r.status_code == 403:
            msg = f"Discord: missing permission ({msg}). Invite the bot again with the invite link of Settings."
        raise ChannelError(msg if msg.startswith("Discord") else f"Discord: {msg}", code)

    async def _app_id(self) -> str:
        app_id = str(store.load(CID).get("app_id") or "")
        if not app_id:
            app = await self._api("GET", "/oauth2/applications/@me")
            app_id = str(app.get("id") or "")
            if app_id:
                await asyncio.to_thread(store.change, CID, lambda d: d.__setitem__("app_id", app_id))
        return app_id

    # ---- lifecycle ---------------------------------------------------------------------------
    async def start(self) -> None:
        self._stopping = False
        self._http = _new_client()
        self._task = asyncio.ensure_future(self._run())
        self._task.set_name("discord-gateway")

    async def stop(self) -> None:
        self._stopping = True
        t, self._task = self._task, None
        if t is not None and not t.done():
            t.cancel()
            with contextlib.suppress(BaseException):
                await t
        ws, self._ws = self._ws, None
        if ws is not None:
            with contextlib.suppress(Exception):
                await ws.close()
        http, self._http = self._http, None
        if http is not None:
            with contextlib.suppress(Exception):
                await http.aclose()
        self._ok = False

    def health(self) -> dict:
        return {"ok": self._ok and not self._error, "error": self._error, "seen": self._seen}

    async def _run(self) -> None:
        """Connect, and reconnect with exponential backoff until stopped or a close the user must fix."""
        backoff = 1.0
        while not self._stopping:
            began = time.monotonic()
            try:
                await self._connect()
            except asyncio.CancelledError:
                raise
            except _Fatal as e:
                self._ok, self._error = False, str(e)
                log.warning("discord: gateway stopped: %s", e)
                return
            except ChannelError as e:
                self._ok, self._error = False, str(e)
                if e.code == "bad_token":
                    return
            except Exception as e:  # noqa: BLE001 - network, Discord down: retry later, never crash the server
                self._ok = False
                self._error = f"Discord unreachable: {type(e).__name__}"
                log.info("discord: gateway cut: %s", e)
            if self._stopping:
                return
            if time.monotonic() - began > 60:
                backoff = 1.0
            await asyncio.sleep(backoff + random.random())
            backoff = min(backoff * 2, BACKOFF_MAX)

    async def _connect(self) -> None:
        from websockets.asyncio.client import connect
        from websockets.exceptions import ConnectionClosed

        token = _clean_token(store.secret(CID, "token"))
        if not token:
            raise _Fatal("Discord is not set up (no bot token).")
        if self._session_id and self._resume_url:
            url = self._resume_url
        else:
            url = str((await self._api("GET", "/gateway/bot")).get("url") or "wss://gateway.discord.gg")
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

    def _closed(self, code: int | None) -> None:
        """What a close code means: raise _Fatal (user action needed), forget the session (identify again), or keep
        it (resume)."""
        if code in FATAL_CLOSES:
            self._session_id, self._seq = "", None
            raise _Fatal(FATAL_CLOSES[code][1])
        if code in FRESH_CLOSES:
            self._session_id, self._resume_url, self._seq = "", "", None
        log.info("discord: gateway closed (%s), reconnecting", code)

    async def _heartbeat(self, ws: Any, interval: float) -> None:
        """Every `interval` (the first after a random part of it); no ACK since the last one = a zombie connection:
        closed so the loop resumes."""
        await asyncio.sleep(interval * random.random())
        while True:
            if not self._acked:
                log.info("discord: no heartbeat ACK, reconnecting")
                with contextlib.suppress(Exception):
                    await ws.close(4000, "zombie")
                return
            self._acked = False
            await ws.send(json.dumps({"op": 1, "d": self._seq}))
            await asyncio.sleep(interval)

    async def _frame(self, ws: Any, msg: dict) -> bool:
        """One gateway frame. False: close and reconnect (resume or identify, as decided here)."""
        self._seen = time.time()
        op = msg.get("op")
        if msg.get("s") is not None:
            self._seq = msg["s"]
        if op == 0:
            self.dispatch(str(msg.get("t") or ""), msg.get("d") or {})
        elif op == 1:
            await ws.send(json.dumps({"op": 1, "d": self._seq}))
        elif op == 11:
            self._acked = True
        elif op == 7:
            return False
        elif op == 9:
            if not msg.get("d"):
                self._session_id, self._resume_url, self._seq = "", "", None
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
        elif t == "GUILD_CREATE":
            for th in d.get("threads") or []:
                self._note_thread(th)
            for c in d.get("channels") or []:
                if c.get("id") is not None:
                    self._kinds[str(c["id"])] = int(c.get("type") or 0)
        elif t in ("THREAD_CREATE", "THREAD_UPDATE"):
            self._note_thread(d)
        elif t == "THREAD_DELETE":
            self._threads.pop(str(d.get("id")), None)
        elif t == "THREAD_LIST_SYNC":
            for th in d.get("threads") or []:
                self._note_thread(th)
        elif t == "MESSAGE_CREATE":
            self.core.spawn(self._on_message(d), "discord-message")
        elif t == "INTERACTION_CREATE":
            self.core.spawn(self._on_interaction(d), "discord-interaction")

    def _note_thread(self, th: dict) -> None:
        if th.get("id") is not None and th.get("parent_id") is not None:
            self._threads[str(th["id"])] = str(th["parent_id"])
            self._kinds[str(th["id"])] = int(th.get("type") or 11)

    async def _where(self, channel_id: str, guild_id: str, channel: dict | None = None) -> tuple[str, str | None]:
        """(chat, thread) of a channel: a thread is (its parent, itself). Unknown guild channels are asked once."""
        if channel and channel.get("parent_id") and int(channel.get("type") or 0) in THREAD_TYPES:
            self._note_thread(channel)
        if channel_id in self._threads:
            return self._threads[channel_id], channel_id
        if guild_id and channel_id not in self._kinds:
            try:
                c = await self._api("GET", f"/channels/{channel_id}")
            except Exception:  # noqa: BLE001 - treated as a plain channel this time, asked again next time
                return channel_id, None
            self._kinds[channel_id] = int(c.get("type") or 0)
            if c.get("parent_id") and self._kinds[channel_id] in THREAD_TYPES:
                self._threads[channel_id] = str(c["parent_id"])
                return str(c["parent_id"]), channel_id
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
        files = []
        for a in d.get("attachments") or []:
            mime = str(a.get("content_type") or "")
            voice = bool(int(d.get("flags") or 0) & IS_VOICE_MESSAGE) or (mime.startswith("audio/ogg")
                                                                          and bool(a.get("waveform")))
            files.append(FileIn(ref=str(a.get("url") or ""), name=str(a.get("filename") or ""), mime=mime,
                                size=int(a.get("size") or 0), voice=voice))
        return Incoming(chat=chat, user=uid, text=text.strip(), msg_id=str(d.get("id") or ""),
                        user_name=str(author.get("global_name") or author.get("username") or ""), thread=thread,
                        reply_to=reply_to, quote=str((ref or {}).get("content") or "") if reply_to else "",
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
        if kind == 2:                                   # APPLICATION_COMMAND
            name = str(data.get("name") or "")
            args = " ".join(str(o.get("value")) for o in data.get("options") or [] if o.get("value") not in (None, ""))
            text = f"/{name} {args}".strip()
            await self._callback(iid, itoken, {"type": 4, "data": {"content": f"`{text[:1900]}`", "flags": EPHEMERAL,
                                                                   "allowed_mentions": {"parse": []}}})
            chat, thread = await self._where(str(d.get("channel_id") or ""), guild, d.get("channel"))
            await self.core.receive(self, Incoming(
                chat=chat, user=uid, text=text, thread=thread, private=not guild, mentioned=True,
                user_name=str(user.get("global_name") or user.get("username") or ""), lang=str(d.get("locale") or "")[:2],
                extra={"guild": guild, "interaction": iid}))
        elif kind == 3:                                 # MESSAGE_COMPONENT
            await self._callback(iid, itoken, {"type": 6})
            chat, thread = await self._where(str(d.get("channel_id") or ""), guild, d.get("channel"))
            msg_id = str((d.get("message") or {}).get("id") or "")
            res = await self.core.button(self, chat, uid, str(data.get("custom_id") or ""),
                                         sent=Sent(msg_id, chat, thread), incoming=None)
            if res and (res == "⛔" or len(res) > 2):
                await self._followup(itoken, res)
        elif kind == 1:                                 # PING (only on HTTP interactions; answered anyway)
            await self._callback(iid, itoken, {"type": 1})

    async def _callback(self, iid: str, itoken: str, body: dict) -> None:
        try:
            await self._api("POST", f"/interactions/{iid}/{itoken}/callback", json_body=body, auth=False)
        except Exception as e:  # noqa: BLE001 - Discord shows "interaction failed"; the work goes on
            log.info("discord: interaction not acknowledged: %s", e)

    async def _followup(self, itoken: str, text: str) -> None:
        with contextlib.suppress(Exception):
            app_id = await self._app_id()
            await self._api("POST", f"/webhooks/{app_id}/{itoken}", auth=False,
                            json_body={"content": text[:2000], "flags": EPHEMERAL, "allowed_mentions": {"parse": []}})

    async def _register_commands(self, app_id: str = "") -> None:
        """PUT the slash commands once per application (a hash in the state: a new list is sent again)."""
        try:
            app_id = app_id or await self._app_id()
            if not app_id:
                return
            digest = hashlib.sha256(json.dumps(COMMANDS, sort_keys=True).encode()).hexdigest()[:16]
            st = await asyncio.to_thread(store.load, CID)
            if st.get("commands") == f"{app_id}:{digest}":
                return
            await self._api("PUT", f"/applications/{app_id}/commands", json_body=COMMANDS)
            await asyncio.to_thread(store.change, CID, lambda d: d.update(commands=f"{app_id}:{digest}",
                                                                          app_id=app_id))
        except Exception as e:  # noqa: BLE001 - typed commands work anyway
            log.warning("discord: slash commands not registered: %s", e)

    # ---- sending -----------------------------------------------------------------------------
    async def send(self, chat: str, text: str, *, thread: str | None = None, reply_to: str | None = None,
                   buttons: list[list[Button]] | None = None, silent: bool = False,
                   incoming: Incoming | None = None) -> Sent | None:
        body: dict[str, Any] = {"content": text[:2000], "allowed_mentions": {"parse": []}}
        if reply_to:
            body["message_reference"] = {"message_id": str(reply_to), "fail_if_not_exists": False}
        rows = _components(buttons)
        if rows:
            body["components"] = rows
        if silent:
            body["flags"] = SUPPRESS_NOTIFICATIONS
        m, thread = await self._post(chat, thread, json_body=body)
        return Sent(str(m.get("id") or ""), chat, thread)

    async def _post(self, chat: str, thread: str | None, **kw: Any) -> tuple[dict, str | None]:
        """POST a message into the thread (else the chat); a thread deleted on Discord (404 Unknown Channel) ->
        into its parent channel instead of losing the message."""
        try:
            return await self._api("POST", f"/channels/{thread or chat}/messages", **kw), thread
        except ChannelError as e:
            if not thread or thread == chat or e.code != "not_found":
                raise
        log.info("discord: thread %s gone, writing in its channel", thread)
        self._threads.pop(thread, None)
        if "json_body" in kw:
            kw["json_body"] = {k: v for k, v in kw["json_body"].items() if k != "message_reference"}
        else:
            payload = json.loads(kw["data"]["payload_json"])
            payload.pop("message_reference", None)
            kw["data"] = {"payload_json": json.dumps(payload)}
        return await self._api("POST", f"/channels/{chat}/messages", **kw), None

    async def edit(self, sent: Sent, text: str, buttons: list[list[Button]] | None = None) -> bool:
        try:
            await self._api("PATCH", f"/channels/{sent.thread or sent.chat}/messages/{sent.msg_id}",
                            json_body={"content": text[:2000], "components": _components(buttons),
                                       "allowed_mentions": {"parse": []}})
        except (ChannelError, httpx.HTTPError) as e:
            log.info("discord: edit refused: %s", e)
            return False
        return True

    async def send_file(self, chat: str, path: Path, caption: str = "", *, thread: str | None = None,
                        voice: bool = False, reply_to: str | None = None) -> Sent | None:
        path = Path(path)
        size = await asyncio.to_thread(lambda: path.stat().st_size)
        if size > self.caps.max_file_mb * 1024 * 1024:
            raise ChannelError(f"{path.name} is too big for Discord ({size // (1024 * 1024)} MB, max "
                               f"{self.caps.max_file_mb} MB).", "too_big")
        payload: dict[str, Any] = {"content": caption[:2000], "allowed_mentions": {"parse": []},
                                   "attachments": [{"id": 0, "filename": path.name}]}
        if reply_to:
            payload["message_reference"] = {"message_id": str(reply_to), "fail_if_not_exists": False}
        content = await asyncio.to_thread(path.read_bytes)
        mime = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        m, thread = await self._post(chat, thread, data={"payload_json": json.dumps(payload)},
                                     files={"files[0]": (path.name, content, mime)})
        return Sent(str(m.get("id") or ""), chat, thread)

    async def download(self, f: FileIn, dest: Path) -> Path:
        """An attachment from Discord's CDN (signed URL: no token sent)."""
        url = str(f.ref or "")
        if not url.startswith(("https://", "http://")):
            raise ChannelError("Discord: no address for this file.", "error")
        total = 0
        async with _new_client() as c:
            async with c.stream("GET", url, follow_redirects=True) as r:
                if r.status_code >= 300:
                    raise ChannelError(f"Discord: file not downloaded (HTTP {r.status_code}).", "error")
                with dest.open("wb") as out:
                    async for chunk in r.aiter_bytes():
                        total += len(chunk)
                        if total > DOWNLOAD_MAX:
                            raise ChannelError("Discord: file too big.", "too_big")
                        out.write(chunk)
        return dest

    async def typing(self, chat: str, thread: str | None = None) -> None:
        with contextlib.suppress(ChannelError):
            await self._api("POST", f"/channels/{thread or chat}/typing")

    async def _kind(self, channel_id: str) -> int:
        if channel_id not in self._kinds:
            c = await self._api("GET", f"/channels/{channel_id}")
            self._kinds[channel_id] = int(c.get("type") or 0)
        return self._kinds[channel_id]

    async def new_thread(self, chat: str, title: str, first: Sent | None = None) -> str | None:
        """A public thread hung from the session's first message (guild text / announcement channels only)."""
        if first is None or not first.msg_id:
            return None
        try:
            kind = await self._kind(chat)
        except ChannelError:
            return None
        if kind not in (0, 5):                      # DMs, forums, voice text... stay in the main conversation
            return None
        th = await self._api("POST", f"/channels/{chat}/messages/{first.msg_id}/threads",
                             json_body={"name": (title or "Harness")[:100], "auto_archive_duration": 10080})
        tid = str(th.get("id") or "")
        if not tid:
            return None
        self._threads[tid] = chat
        self._kinds[tid] = 11
        return tid

    async def rename_thread(self, chat: str, thread: str, title: str) -> None:
        await self._api("PATCH", f"/channels/{thread}", json_body={"name": (title or "Harness")[:100]})

    async def react(self, chat: str, msg_id: str, emoji: str) -> None:
        await self._api("PUT", f"/channels/{chat}/messages/{msg_id}/reactions/{quote(emoji, safe='')}/@me")


ADAPTER = DiscordChannel
