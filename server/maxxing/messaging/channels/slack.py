"""Slack: a bot of the user's own Slack app, connected over Socket Mode (no public URL needed).

The user creates the app "From a manifest" (setup_info() gives it ready to paste), installs it to the workspace and
pastes two tokens: the bot token (xoxb-, the Web API: send, edit, files, reactions) and an app-level token (xapp-,
scope connections:write: opens the Socket Mode WebSocket). Every Socket Mode envelope is acknowledged at once (Slack
re-sends what is not acked within 3 s), then handled in the background:
- events_api: `message` (DMs, channels, private channels) and `app_mention` -> core.receive. Slack sends both for a
  message that mentions the bot in a channel: the second one (same ts) is dropped.
- slash_commands: `/harness sessions` -> the core command `/sessions` (plain text after /harness goes to Claude).
- interactive block_actions: a tap on one of our buttons -> core.button.
Threads: Slack's are the replies to a message (thread_ts). A session's thread is the reply chain of its first message
(new_thread), and a message written in any thread carries the parent's ts as reply_to, so it continues the session
that parent message belongs to.

The Web API base is `MAXXING_SLACK_API` (tests point it at a mock). Tokens never appear in errors or logs.
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import random
import re
import time
from collections import OrderedDict
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx

from .. import store
from ..base import Button, Caps, Channel, ChannelError, Field, FileIn, Incoming, Sent

log = logging.getLogger("maxxing.messaging")

CID = "slack"
SECTION_MAX = 3000                 # longest mrkdwn text of one section block
DOWNLOAD_MAX = 200 * 1024 * 1024
SEEN_KEEP = 2000                   # message ts remembered to drop the duplicate message / app_mention pair
BACKOFF_MAX = 120.0
FATAL_BACKOFF = 600.0              # bad / revoked tokens: retry rarely (the user fixes them in Settings)
FATAL = {"invalid_auth", "not_authed", "account_inactive", "token_revoked", "token_expired", "not_allowed_token_type",
         "missing_scope", "link_disabled"}
_transport: httpx.AsyncBaseTransport | None = None   # tests: httpx.MockTransport
_sleep = asyncio.sleep                                # tests: no real waits

# Slack reactions are names, the core speaks emoji
EMOJI = {"👀": "eyes", "✅": "white_check_mark", "⚠️": "warning", "❌": "x", "👍": "+1", "⏳": "hourglass_flowing_sand",
         "🚨": "rotating_light", "⛔": "no_entry", "🎙️": "studio_microphone"}
SCOPES = ["app_mentions:read", "chat:write", "im:history", "im:read", "im:write", "channels:history", "groups:history",
          "files:read", "files:write", "reactions:write", "users:read", "commands"]
EVENTS = ["message.im", "app_mention", "message.channels", "message.groups"]
SLASH = "/harness"


def api_base() -> str:
    """Slack Web API base URL (overridable for tests)."""
    return os.environ.get("MAXXING_SLACK_API", "https://slack.com/api").rstrip("/")


def manifest() -> dict:
    """The app manifest pasted in api.slack.com/apps -> Create New App -> From a manifest."""
    return {
        "display_information": {"name": "Harness Maxxing",
                                "description": "Your Harness Maxxing server: talk to Claude Code sessions from Slack.",
                                "background_color": "#111827"},
        "features": {
            "app_home": {"home_tab_enabled": False, "messages_tab_enabled": True,
                         "messages_tab_read_only_enabled": False},
            "bot_user": {"display_name": "Harness Maxxing", "always_online": True},
            "slash_commands": [{"command": SLASH, "description": "Sessions of Harness Maxxing",
                                "usage_hint": "new | sessions | open N | stop | status | help",
                                "should_escape": False}],
        },
        "oauth_config": {"scopes": {"bot": list(SCOPES)}},
        "settings": {
            "event_subscriptions": {"bot_events": list(EVENTS)},
            "interactivity": {"is_enabled": True},
            "org_deploy_enabled": False,
            "socket_mode_enabled": True,
            "token_rotation_enabled": False,
        },
    }


def _yaml(data: dict) -> str:
    try:
        import yaml
        return yaml.safe_dump(data, sort_keys=False, allow_unicode=True)
    except ImportError:                                  # pragma: no cover - pyyaml is a dependency
        return json.dumps(data, indent=2)


def _clean_text(text: str) -> str:
    """Slack's message text -> what Claude reads: links written out, &amp; &lt; &gt; unescaped."""
    text = re.sub(r"<((?:https?|mailto):[^|>]+)\|([^>]+)>", r"\2 (\1)", text or "")
    text = re.sub(r"<((?:https?|mailto):[^>]+)>", r"\1", text)
    return text.replace("&lt;", "<").replace("&gt;", ">").replace("&amp;", "&")


def _sections(text: str) -> list[dict]:
    """mrkdwn text in section blocks of at most SECTION_MAX characters (cut at a line break when possible)."""
    out: list[dict] = []
    rest = text or " "
    while rest:
        part = rest[:SECTION_MAX]
        if len(rest) > SECTION_MAX:
            cut = part.rfind("\n")
            part = part[:cut] if cut > SECTION_MAX // 2 else part
        out.append({"type": "section", "text": {"type": "mrkdwn", "text": part or " "}})
        rest = rest[len(part):].lstrip("\n") if len(rest) > len(part) else ""
    return out


def _blocks(text: str, buttons: list[list[Button]] | None) -> list[dict]:
    blocks = _sections(text)
    for r, row in enumerate(buttons or []):
        elems = []
        for k, b in enumerate(row[:SlackChannel.caps.buttons]):
            e: dict[str, Any] = {"type": "button", "action_id": f"hm_{r}_{k}",
                                 "text": {"type": "plain_text", "text": (b.label or "…")[:75], "emoji": True}}
            if b.url:
                e["url"] = b.url
            if b.data:
                e["value"] = b.data[:2000]
            if b.style in ("primary", "danger"):
                e["style"] = b.style
            elems.append(e)
        if elems:
            blocks.append({"type": "actions", "block_id": f"hm_row_{r}", "elements": elems})
    return blocks


def _allowed_host(url: str) -> bool:
    """The bot token only goes to Slack (and to the mock API of the tests)."""
    host = (urlsplit(url).hostname or "").lower()
    api = (urlsplit(api_base()).hostname or "").lower()
    return host == api or host == "slack.com" or host.endswith((".slack.com", ".slack-edge.com", ".slack-files.com"))


def _friendly(err: str, which: str) -> str:
    if err in ("invalid_auth", "not_authed", "account_inactive", "token_revoked", "token_expired"):
        return (f"Slack refused the {which} ({err}): copy it again from api.slack.com/apps"
                + (" -> OAuth & Permissions (reinstall the app if it was changed)." if which == "bot token"
                   else " -> Basic Information -> App-Level Tokens."))
    if err == "not_allowed_token_type":
        return f"This is not a {which} ({err})."
    if err == "missing_scope":
        return f"The {which} lacks a scope ({err}): " + ("the app-level token needs connections:write."
                                                          if which == "app-level token"
                                                          else "create the app from the manifest and reinstall it.")
    return f"Slack: {err}"


class SlackChannel(Channel):
    id = CID
    name = "Slack"
    docs = "messaging.md#slack"
    caps = Caps(threads=True, edit=True, buttons=5, button_chars=75, reply=False, typing=False, max_chars=3500,
                max_file_mb=100, voice_out=False, markdown="slack")

    def __init__(self, core: Any):
        super().__init__(core)
        self._http: httpx.AsyncClient | None = None
        self._task: asyncio.Task | None = None
        self._stopping = False
        self._connected = False
        self._error = ""
        self._seen_at = 0.0
        self._seen: OrderedDict[str, float] = OrderedDict()
        self._names: dict[str, str] = {}
        self.bot_user = ""
        self.bot_id = ""
        self.team = ""

    # ---- setup -------------------------------------------------------------------------------
    @classmethod
    def fields(cls) -> list[Field]:
        return [
            Field("bot_token", "Bot token", secret=True, kind="password", placeholder="xoxb-…",
                  help="api.slack.com/apps -> your app -> OAuth & Permissions -> Bot User OAuth Token "
                       "(after Install to Workspace)."),
            Field("app_token", "App-level token", secret=True, kind="password", placeholder="xapp-…",
                  help="Basic Information -> App-Level Tokens -> Generate, with the scope connections:write "
                       "(Socket Mode: no public address needed)."),
        ]

    async def check(self, values: dict[str, str]) -> dict:
        bot = (values.get("bot_token") or "").strip()
        app = (values.get("app_token") or "").strip()
        if not bot.startswith("xoxb-"):
            raise ChannelError("The bot token starts with xoxb- (OAuth & Permissions -> Bot User OAuth Token). "
                               + ("This one is the app-level token." if bot.startswith("xapp-") else ""), "bad_token")
        if not app.startswith("xapp-"):
            raise ChannelError("The app-level token starts with xapp- (Basic Information -> App-Level Tokens, "
                               "scope connections:write).", "bad_token")
        try:
            me = await self.call("auth.test", token=bot)
        except ChannelError as e:
            raise ChannelError(_friendly(e.code, "bot token"), e.code) from None
        try:
            await self.call("apps.connections.open", token=app)
        except ChannelError as e:
            if e.code == "network":
                raise
            raise ChannelError(_friendly(e.code, "app-level token")
                               + (" Is Socket Mode on (Settings -> Socket Mode)?" if e.code not in FATAL else ""),
                               e.code) from None
        user, team = str(me.get("user") or "bot"), str(me.get("team") or "")
        return {"name": f"{user} ({team})" if team else user, "team": team, "user_id": me.get("user_id"),
                "bot_id": me.get("bot_id")}

    def setup_info(self) -> dict:
        m = manifest()
        return {
            "manifest": _yaml(m),
            "manifest_json": json.dumps(m, indent=2),
            "steps": [
                "Open api.slack.com/apps -> Create New App -> From a manifest, pick your workspace.",
                "Paste the manifest below (YAML or JSON tab), then Create.",
                "Install App -> Install to Workspace, allow. Copy the Bot User OAuth Token (xoxb-…).",
                ("Basic Information -> App-Level Tokens -> Generate Token and Scopes: add connections:write, "
                 "copy the token (xapp-…)."),
                ("Paste both tokens here and save, then send the link code to the bot in a direct message "
                 "(Slack sidebar -> Apps -> Harness Maxxing)."),
                "In a channel: /invite @Harness Maxxing, then mention it (@Harness Maxxing …) or use /harness.",
            ],
        }

    # ---- Web API -----------------------------------------------------------------------------
    def _client(self) -> httpx.AsyncClient:
        if self._http is None or self._http.is_closed:
            self._http = httpx.AsyncClient(transport=_transport, timeout=httpx.Timeout(30.0, connect=10.0))
        return self._http

    def _token(self, kind: str = "bot_token") -> str:
        tok = store.secret(CID, kind)
        if not tok:
            raise ChannelError(f"Slack is not set up (no {kind.replace('_', ' ')})", "not_configured")
        return tok

    async def call(self, method: str, token: str | None = None, form: bool = False, **params: Any) -> dict:
        """One Web API method. ok:false -> ChannelError(code = Slack's error); a 429 waits Retry-After (twice at
        most, 30 s at most each); network errors -> code "network"."""
        token = token or self._token()
        params = {k: v for k, v in params.items() if v is not None}
        headers = {"Authorization": f"Bearer {token}"}
        for attempt in range(3):
            try:
                if form:
                    data = {k: (json.dumps(v) if isinstance(v, (dict, list)) else
                                ("true" if v is True else "false" if v is False else str(v))) for k, v in params.items()}
                    resp = await self._client().post(f"{api_base()}/{method}", data=data, headers=headers)
                else:
                    resp = await self._client().post(f"{api_base()}/{method}", json=params,
                                                     headers={**headers, "Content-Type": "application/json; charset=utf-8"})
            except httpx.HTTPError as e:
                raise ChannelError(f"Slack unreachable ({type(e).__name__})", "network") from None
            if resp.status_code == 429 and attempt < 2:
                try:
                    wait = float(resp.headers.get("Retry-After") or 1)
                except ValueError:
                    wait = 1.0
                if wait <= 30:
                    await _sleep(wait)
                    continue
            try:
                data = resp.json()
            except ValueError:
                raise ChannelError(f"Slack: HTTP {resp.status_code} (not JSON)", f"http_{resp.status_code}") from None
            if not isinstance(data, dict) or not data.get("ok"):
                err = str((data or {}).get("error") if isinstance(data, dict) else "") or f"http_{resp.status_code}"
                raise ChannelError(f"Slack: {err}", err)
            self._seen_at = time.time()
            return data
        raise ChannelError("Slack: ratelimited", "ratelimited")                        # pragma: no cover

    # ---- lifecycle ---------------------------------------------------------------------------
    async def start(self) -> None:
        self._stopping = False
        spawn = getattr(self.core, "spawn", None)
        self._task = spawn(self._run(), "msg-slack") if spawn else asyncio.ensure_future(self._run())

    async def stop(self) -> None:
        self._stopping = True
        if self._task is not None and not self._task.done():
            self._task.cancel()
            with contextlib.suppress(BaseException):
                await self._task
        self._task = None
        self._connected = False
        if self._http is not None:
            with contextlib.suppress(Exception):
                await self._http.aclose()
            self._http = None

    def health(self) -> dict:
        return {"ok": self._connected and not self._error, "error": self._error, "seen": self._seen_at}

    async def _identify(self) -> None:
        me = await self.call("auth.test")
        self.bot_user, self.bot_id, self.team = str(me.get("user_id") or ""), str(me.get("bot_id") or ""), \
            str(me.get("team") or "")

    async def _run(self) -> None:
        """Connect, read, reconnect: never raises (except cancellation)."""
        from websockets.asyncio.client import connect
        delay = 1.0
        while not self._stopping:
            again = fatal = False
            try:
                if not self.bot_user:
                    await self._identify()
                url = str((await self.call("apps.connections.open", token=self._token("app_token"))).get("url") or "")
                if not url.startswith(("wss://", "ws://")):
                    raise ChannelError("Slack: no Socket Mode URL", "no_url")
                async with connect(url, open_timeout=15, ping_interval=20, ping_timeout=20,
                                   max_size=8 * 1024 * 1024) as ws:
                    async for raw in ws:
                        if await self._frame(ws, raw) == "reconnect":
                            again = True
                            break
                delay = 1.0
            except asyncio.CancelledError:
                raise
            except ChannelError as e:
                self._error = (f"Slack refused the connection ({e.code}): check both tokens and Socket Mode in "
                               "Settings -> Messaging -> Slack") if e.code in FATAL else str(e)
                if e.code in FATAL:
                    delay, fatal = FATAL_BACKOFF, True
                log.warning("messaging slack: %s", self._error)
            except Exception as e:  # noqa: BLE001 - the WebSocket dropped, DNS, TLS...: try again
                self._error = f"connection lost ({type(e).__name__})"
                log.info("messaging slack: %s", self._error)
            if self._connected and not fatal:
                delay = 1.0                                # it worked (hello) then dropped: no backoff left over
            self._connected = False
            if self._stopping:
                break
            if again:
                continue
            await _sleep(delay + random.uniform(0, delay / 4))
            delay = min(max(delay * 2, 1.0), max(BACKOFF_MAX, delay))

    async def _frame(self, ws: Any, raw: Any) -> str:
        """One Socket Mode frame: ack first (Slack re-sends after 3 s), then handle it in the background."""
        try:
            env = json.loads(raw)
        except (ValueError, TypeError):
            return ""
        if not isinstance(env, dict):
            return ""
        kind = env.get("type")
        self._seen_at = time.time()
        if kind == "hello":
            self._connected, self._error = True, ""
            return ""
        if kind == "disconnect":
            if env.get("reason") == "link_disabled":
                raise ChannelError("Slack: Socket Mode was turned off for this app", "link_disabled")
            return "reconnect"
        if env.get("envelope_id"):
            await ws.send(json.dumps({"envelope_id": env["envelope_id"]}))
        spawn = getattr(self.core, "spawn", None)
        coro = self.dispatch(env)
        if spawn:
            spawn(coro, "msg-slack-in")
        else:
            asyncio.ensure_future(coro)
        return ""

    # ---- incoming ----------------------------------------------------------------------------
    def _first_time(self, key: str) -> bool:
        if key in self._seen:
            return False
        self._seen[key] = time.time()
        while len(self._seen) > SEEN_KEEP:
            self._seen.popitem(last=False)
        return True

    async def dispatch(self, env: dict) -> None:
        """One acknowledged envelope -> the core (never raises)."""
        try:
            kind = env.get("type")
            payload = env.get("payload") if isinstance(env.get("payload"), dict) else {}
            if kind == "events_api":
                ev = payload.get("event") if isinstance(payload.get("event"), dict) else {}
                if not self.bot_user:
                    auths = payload.get("authorizations") or []
                    if auths and isinstance(auths[0], dict):
                        self.bot_user = str(auths[0].get("user_id") or "")
                inc = await self.incoming(ev)
                if inc is not None:
                    await self.core.receive(self, inc)
            elif kind == "slash_commands":
                inc = await self.slash(payload)
                if inc is not None:
                    await self.core.receive(self, inc)
            elif kind == "interactive" and payload.get("type") == "block_actions":
                await self.action(payload)
        except Exception:  # noqa: BLE001
            log.exception("messaging slack: envelope not handled")

    async def _user_name(self, uid: str) -> str:
        if uid in self._names:
            return self._names[uid]
        name = ""
        with contextlib.suppress(ChannelError):
            u = (await self.call("users.info", user=uid)).get("user") or {}
            prof = u.get("profile") or {}
            name = str(prof.get("display_name") or prof.get("real_name") or u.get("real_name") or u.get("name") or "")
        self._names[uid] = name
        return name

    async def incoming(self, ev: dict) -> Incoming | None:
        """A `message` or `app_mention` event -> Incoming (None: not for us)."""
        etype = ev.get("type")
        if etype not in ("message", "app_mention"):
            return None
        sub = ev.get("subtype")
        if sub not in (None, "file_share", "thread_broadcast"):
            return None                                   # edits, deletions, joins, bot messages...
        user = str(ev.get("user") or "")
        if not user or ev.get("bot_id") or (self.bot_user and user == self.bot_user):
            return None
        chat, ts = str(ev.get("channel") or ""), str(ev.get("ts") or "")
        if not chat or not ts or not self._first_time(f"{chat}|{ts}"):
            return None
        private = ev.get("channel_type") == "im" or (etype == "message" and chat.startswith("D")
                                                     and not ev.get("channel_type"))
        raw = str(ev.get("text") or "")
        mention = re.compile(rf"<@{re.escape(self.bot_user)}(?:\|[^>]*)?>") if self.bot_user else None
        mentioned = private or etype == "app_mention" or bool(mention and mention.search(raw))
        if mention:
            raw = mention.sub("", raw)
        elif etype == "app_mention":
            raw = re.sub(r"^\s*<@[A-Z0-9]+(?:\|[^>]*)?>", "", raw)
        thread_ts = str(ev.get("thread_ts") or "")
        parent = thread_ts if thread_ts and thread_ts != ts else None
        files = []
        for f in ev.get("files") or []:
            if not isinstance(f, dict) or f.get("mode") == "tombstone":
                continue
            url = f.get("url_private_download") or f.get("url_private")
            if not url:
                continue
            mime = str(f.get("mimetype") or "")
            files.append(FileIn(ref=url, name=str(f.get("name") or ""), mime=mime, size=int(f.get("size") or 0),
                                voice=f.get("subtype") == "slack_audio" or mime.startswith("audio/")))
        return Incoming(chat=chat, user=user, text=_clean_text(raw).strip(), msg_id=ts,
                        user_name=await self._user_name(user), thread=parent, reply_to=parent, files=files,
                        private=private, mentioned=mentioned)

    async def slash(self, p: dict) -> Incoming | None:
        """/harness <text>: a core command when the first word is one (/harness sessions -> /sessions), else the
        text itself (a message to Claude); bare /harness = /help."""
        from ..core import COMMANDS
        chat, user = str(p.get("channel_id") or ""), str(p.get("user_id") or "")
        if not chat or not user:
            return None
        text = (p.get("text") or "").strip()
        first, _, rest = text.partition(" ")
        if not text:
            text = "/help"
        elif first.lower().lstrip("/") in COMMANDS:
            text = f"/{first.lower().lstrip('/')} {rest.strip()}".strip()
        return Incoming(chat=chat, user=user, text=_clean_text(text), user_name=str(p.get("user_name") or ""),
                        private=chat.startswith("D"), mentioned=True)

    async def action(self, p: dict) -> None:
        """A tap on a button of ours (link buttons carry no value: nothing to do)."""
        acts = p.get("actions") or []
        act = acts[0] if acts and isinstance(acts[0], dict) else {}
        value = str(act.get("value") or "")
        user = str((p.get("user") or {}).get("id") or "")
        cont = p.get("container") or {}
        msg = p.get("message") or {}
        chat = str((p.get("channel") or {}).get("id") or cont.get("channel_id") or "")
        ts = str(msg.get("ts") or cont.get("message_ts") or "")
        if not value or not user or not chat:
            return
        thread = msg.get("thread_ts") or cont.get("thread_ts")
        await self.core.button(self, chat, user, value, sent=Sent(ts, chat, str(thread) if thread else None),
                               incoming=None)

    # ---- sending -----------------------------------------------------------------------------
    async def send(self, chat: str, text: str, *, thread: str | None = None, reply_to: str | None = None,
                   buttons: list[list[Button]] | None = None, silent: bool = False,
                   incoming: Incoming | None = None) -> Sent | None:
        """chat.postMessage. Slack has no quote-reply (reply_to is ignored: threads instead) and no silent send."""
        params: dict[str, Any] = {"channel": chat, "text": text or " ", "thread_ts": thread,
                                  "unfurl_links": False, "unfurl_media": False}
        if buttons:
            params["blocks"] = _blocks(text, buttons)
        data = await self.call("chat.postMessage", **params)
        return Sent(str(data.get("ts") or ""), str(data.get("channel") or chat), thread)

    async def edit(self, sent: Sent, text: str, buttons: list[list[Button]] | None = None) -> bool:
        """chat.update; the blocks are always sent so that buttons=None removes the old ones."""
        try:
            await self.call("chat.update", channel=sent.chat, ts=sent.msg_id, text=text or " ",
                            blocks=_blocks(text, buttons))
        except ChannelError as e:
            log.info("messaging slack: edit refused (%s)", e.code)
            return False
        return True

    async def send_file(self, chat: str, path: Path, caption: str = "", *, thread: str | None = None,
                        voice: bool = False, reply_to: str | None = None) -> Sent | None:
        """files.getUploadURLExternal -> POST the bytes -> files.completeUploadExternal (shares it in the chat)."""
        size = path.stat().st_size
        if size > self.caps.max_file_mb * 1024 * 1024:
            raise ChannelError(f"{path.name} is too big for Slack ({self.caps.max_file_mb} MB at most)", "too_big")
        got = await self.call("files.getUploadURLExternal", form=True, filename=path.name, length=size)
        url, fid = str(got.get("upload_url") or ""), str(got.get("file_id") or "")
        if not url or not fid:
            raise ChannelError("Slack: no upload address", "no_upload_url")

        async def chunks():
            with open(path, "rb") as f:
                while chunk := await asyncio.to_thread(f.read, 1024 * 1024):
                    yield chunk
        try:
            r = await self._client().post(url, content=chunks(), headers={"Content-Length": str(size)},
                                          timeout=httpx.Timeout(300.0, connect=10.0))
        except httpx.HTTPError as e:
            raise ChannelError(f"Slack upload failed ({type(e).__name__})", "network") from None
        if r.status_code != 200:
            raise ChannelError(f"Slack upload failed (HTTP {r.status_code})", f"http_{r.status_code}")
        await self.call("files.completeUploadExternal", form=True, files=[{"id": fid, "title": path.name}],
                        channel_id=chat, thread_ts=thread, initial_comment=caption or None)
        return Sent(fid, chat, thread)

    async def download(self, f: FileIn, dest: Path) -> Path:
        """GET url_private_download with the bot token (Slack only). An HTML answer is Slack's sign-in page: the
        token cannot read files (scope files:read missing, or a file the bot does not see)."""
        url = str(f.ref or "")
        if not url.startswith(("https://", api_base())) or not _allowed_host(url):
            raise ChannelError("not a Slack file address", "bad_url")
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = dest.with_name(dest.name + ".part")
        try:
            async with self._client().stream("GET", url, headers={"Authorization": f"Bearer {self._token()}"},
                                             follow_redirects=True,
                                             timeout=httpx.Timeout(300.0, connect=10.0)) as r:
                if r.status_code != 200:
                    raise ChannelError(f"Slack download failed (HTTP {r.status_code})", f"http_{r.status_code}")
                if "text/html" in (r.headers.get("content-type") or "").lower():
                    raise ChannelError("Slack answered with a sign-in page: the app needs the files:read scope "
                                       "(reinstall it from the manifest)", "html")
                size = 0
                with open(tmp, "wb") as out:
                    async for chunk in r.aiter_bytes():
                        size += len(chunk)
                        if size > DOWNLOAD_MAX:
                            raise ChannelError("file is too big", "too_big")
                        out.write(chunk)
            os.replace(tmp, dest)
        except httpx.HTTPError as e:
            raise ChannelError(f"Slack download failed ({type(e).__name__})", "network") from None
        finally:
            tmp.unlink(missing_ok=True)
        return dest

    async def new_thread(self, chat: str, title: str, first: Sent | None = None) -> str | None:
        """A Slack thread is the reply chain of a message: the session's first message."""
        return first.msg_id if first is not None and first.msg_id else None

    async def react(self, chat: str, msg_id: str, emoji: str) -> None:
        name = EMOJI.get(emoji) or emoji.strip(":")
        try:
            await self.call("reactions.add", channel=chat, timestamp=msg_id, name=name)
        except ChannelError as e:
            if e.code != "already_reacted":
                log.info("messaging slack: reaction refused (%s)", e.code)


ADAPTER = SlackChannel
