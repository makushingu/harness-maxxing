"""LINE through the Messaging API (a Messaging API channel of a LINE Official Account).

LINE calls the server: every event is POSTed to the public webhook /api/messaging/hook/line, signed with the channel
secret (X-Line-Signature = base64 HMAC-SHA256 of the raw body). The answer is sent at once (LINE gives up on slow
webhooks and redelivers); the events are handled in a task, redeliveries dropped by webhookEventId.

Sending: each incoming message and postback carries a reply token (single use, about a minute). The first answer to a
message goes through the REPLY API with it - free. Anything else (the next parts of a long answer, a late answer, alerts
and reports) goes through the PUSH API, which counts against the monthly message quota of the Official Account's plan;
when the quota is used up LINE refuses (429) and the user gets a clear ChannelError. Push calls carry an
X-Line-Retry-Key so a retry after a network error never sends twice.

Buttons are quick replies (postback actions, up to 13, labels of 20 characters) under the last message. Answers quote
the message they answer (quoteToken). LINE has no edits, no threads, and sends media only from public HTTPS URLs:
files and audio answers are not sent in this version (caps.max_file_mb = 0, voice_out False). Incoming images,
videos, audio (voice messages) and files are downloaded from the content API.
"""
from __future__ import annotations

import asyncio
import base64
import contextlib
import hashlib
import hmac
import json
import logging
import mimetypes
import os
import re
import time
import uuid
from pathlib import Path
from typing import Any
from urllib.parse import quote

import httpx

from .. import net, store
from ..base import Button, Caps, Channel, ChannelError, Field, FileIn, Incoming, Sent

log = logging.getLogger("maxxing.messaging")

CID = "line"
API_DEFAULT = "https://api.line.me"
DATA_API_DEFAULT = "https://api-data.line.me"
TEXT_MAX = 5000                    # a text message
MESSAGES_MAX = 5                   # messages in one reply or push
QUICK_MAX = 13                     # quick reply items
LABEL_MAX = 20                     # quick reply label
DATA_MAX = 300                     # postback data / displayText
REPLY_TTL = 50.0                   # a reply token is valid about a minute: used only when younger than this
SEEN_KEEP = 1000                   # webhook event ids remembered (redeliveries)
QUOTES_KEEP = 2000                 # message id -> quoteToken remembered
LOADING_SECONDS = 20               # the loading animation (5..60, a multiple of 5); a message sent stops it
TYPING_EVERY = 15.0
TRANSCODE_WAIT = 2.0               # video / audio being prepared by LINE (HTTP 202): polled this often...
TRANSCODE_TRIES = 30               # ...at most this many times
DOWNLOAD_MAX = 300 * 1024 * 1024
RETRY_WAIT = 1.0                   # a push is tried again once after this (same X-Line-Retry-Key)
QUOTA_EVERY = 600.0                # the quota is read again at most this often (after pushes)
NAMES_KEEP = 500
UNREACHABLE = ("did not answer", "unreachable")
_ID = re.compile(r"[A-Za-z0-9_-]{1,80}")

QUOTA_MESSAGE = ("LINE refused the message: the monthly message limit of your LINE Official Account plan is reached. "
                 "Answers to your messages still go through (free replies) when they come within a minute; upgrade "
                 "the plan in the LINE Official Account Manager or wait for next month for the rest.")
QUOTA_NOTE = ("The first answer to each of your messages is a free reply. Everything else (the next parts of a long "
              "answer, answers that take more than a minute, alerts and reports) is a push message, counted against "
              "the monthly limit of your LINE Official Account plan.")
NOT_READY = "LINE is still preparing the file: try again later"
_EXT = {"image/jpeg": ".jpg", "image/png": ".png", "image/gif": ".gif", "image/webp": ".webp", "video/mp4": ".mp4",
        "audio/x-m4a": ".m4a", "audio/m4a": ".m4a", "audio/mp4": ".m4a", "audio/aac": ".aac", "audio/mpeg": ".mp3",
        "application/pdf": ".pdf", "text/plain": ".txt"}


def _api_base() -> str:
    return (os.environ.get("MAXXING_LINE_API") or API_DEFAULT).rstrip("/")


def _data_base() -> str:
    return (os.environ.get("MAXXING_LINE_DATA_API") or DATA_API_DEFAULT).rstrip("/")


def _ext(mime: str) -> str:
    m = (mime or "").split(";")[0].strip().lower()
    return _EXT.get(m) or mimetypes.guess_extension(m) or ""


def signature(secret: str, body: bytes) -> str:
    return base64.b64encode(hmac.new(secret.encode(), body, hashlib.sha256).digest()).decode()


def _cut_mention(text: str, index: int, length: int) -> str:
    """Remove text[index:index+length] when it is the mention ("@Bot"). LINE counts in UTF-16 code units: the same as
    Python characters unless the text has emojis before the mention, so both readings are tried."""
    if index < 0 or length <= 0:
        return text
    if text[index:index + length].startswith("@"):
        return text[:index] + text[index + length:]
    u = text.encode("utf-16-le")
    if u[2 * index:2 * (index + length)].decode("utf-16-le", "ignore").startswith("@"):
        return (u[:2 * index] + u[2 * (index + length):]).decode("utf-16-le", "ignore")
    return text


def _fit(text: str, n: int) -> str:
    """At most `n` UTF-16 code units (how LINE counts: an emoji outside the BMP is 2), never half an emoji."""
    if len(text) * 2 <= n:
        return text
    u = text.encode("utf-16-le")
    return text if len(u) <= 2 * n else u[:2 * n].decode("utf-16-le", "ignore")


def _parts(text: str, n: int) -> list[str]:
    """`text` in pieces of at most `n` UTF-16 code units each (the core cuts in characters: a text rich in emojis
    can be twice as long for LINE), never half an emoji."""
    if len(text) * 2 <= n:
        return [text]
    out, cur, used = [], [], 0
    for c in text:
        k = 2 if ord(c) > 0xFFFF else 1
        if used + k > n:
            out.append("".join(cur))
            cur, used = [], 0
        cur.append(c)
        used += k
    return [*out, "".join(cur)] if cur else out


def _source(ev: dict) -> tuple[str, str, str]:
    """(source type, sender, conversation) of an event; conversation "" when unknown."""
    src = ev.get("source") if isinstance(ev.get("source"), dict) else {}
    kind = str(src.get("type") or "")
    user = str(src.get("userId") or "")
    chat = {"user": user, "group": str(src.get("groupId") or ""), "room": str(src.get("roomId") or "")}.get(kind, "")
    return kind, user, chat


def _bot(info: dict) -> dict:
    return {"name": str(info.get("displayName") or "LINE"), "basic_id": str(info.get("basicId") or ""),
            "user_id": str(info.get("userId") or "")}


def _usage(quota: Any) -> dict | None:
    return {"used": quota.get("used"), "limit": quota.get("limit")} if isinstance(quota, dict) and quota else None


class LineChannel(Channel):
    id = CID
    name = "LINE"
    caps = Caps(threads=False, edit=False, buttons=QUICK_MAX, button_chars=LABEL_MAX, reply=True, typing=True,
                max_chars=4900, max_file_mb=0, voice_out=False, markdown="plain")
    webhook = True
    docs = "messaging.md#line"

    def __init__(self, core: Any):
        super().__init__(core)
        self.transport: httpx.AsyncBaseTransport | None = None     # tests: httpx.MockTransport
        self._http: httpx.AsyncClient | None = None
        self._http_for: Any = None
        self._error = ""
        self._seen = 0.0
        self._events = net.Lru(SEEN_KEEP)
        self._quotes = net.Lru(QUOTES_KEEP)
        self._names = net.Lru(NAMES_KEEP)
        self._typed: dict[str, float] = {}
        self._quota_at = 0.0
        self._saved: dict | None = None             # the app's state file (bot, quota), read once
        self._serial = net.Serial(self.spawn)       # one conversation's events reach the core in order

    # ---- setup -------------------------------------------------------------------------------
    @classmethod
    def fields(cls) -> list[Field]:
        return [
            Field("token", "Channel access token", secret=True, kind="password",
                  help="LINE Developers console -> your Messaging API channel -> Messaging API tab -> Channel access "
                       "token (long-lived) -> Issue."),
            Field("channel_secret", "Channel secret", secret=True, kind="password",
                  help="Basic settings tab -> Channel secret (checks that webhook calls come from LINE)."),
        ]

    async def check(self, values: dict[str, str]) -> dict:
        token = (values.get("token") or "").strip()
        secret = (values.get("channel_secret") or "").strip()
        if not token:
            raise ChannelError("The channel access token is required", "missing")
        if not re.fullmatch(r"[0-9a-fA-F]{32}", secret):
            raise ChannelError("The channel secret is the 32 characters of Basic settings -> Channel secret", "bad_secret")
        try:
            bot = _bot(await self._api("GET", "/v2/bot/info", token=token))
            quota = await self._read_quota(token)
        finally:
            await self.stop()                       # a throwaway instance (the API checks before saving)
        await self._keep(bot=bot, quota=quota)
        return {"name": bot["name"], "basic_id": bot["basic_id"], "quota": quota}

    def setup_info(self) -> dict:
        from ..core import hook_url
        url = hook_url(CID)
        state = self._state()
        bot = state.get("bot") if isinstance(state.get("bot"), dict) else {}
        steps = [
            ("LINE Official Account Manager (manager.line.biz): create a LINE Official Account, then Settings -> "
             "Messaging API -> Enable Messaging API and choose (or create) a provider. Since 2024 Messaging API "
             "channels are made this way, not directly in the LINE Developers console."),
            ("LINE Developers console (developers.line.biz) -> the provider -> the new channel: copy the Channel "
             "secret (Basic settings) and issue a Channel access token (long-lived, Messaging API tab)."),
            "Fill the form here and save.",
            ("Messaging API tab -> Webhook settings: paste the address below as Webhook URL, Update, Verify, then turn "
             "\"Use webhook\" on."),
            ("Official Account Manager -> Settings -> Response settings: turn off \"Auto-reply messages\" and "
             "\"Greeting messages\" (otherwise LINE answers on its own)."),
            ("Add the account as a friend (link or QR code below), then send it the link code of Settings -> "
             "Messaging. In a group, mention the account to talk to it."),
        ]
        info: dict[str, Any] = {"webhook_url": url, "steps": steps, "quota_note": QUOTA_NOTE}
        if not url:
            info["webhook_note"] = ("This server has no public HTTPS address (Settings -> public URL): LINE only calls "
                                    "an https:// webhook reachable from the internet.")
        if bot.get("name"):
            info["bot"] = bot["name"]
        if bot.get("basic_id"):
            link = f"https://line.me/R/ti/p/{quote(bot['basic_id'], safe='@')}"
            info.update(basic_id=bot["basic_id"], add_friend_url=link, qr=link)
        if quota := _usage(state.get("quota")):
            info["quota"] = quota
        return info

    # ---- lifecycle ---------------------------------------------------------------------------
    async def start(self) -> None:
        self._quota_at = 0.0
        if await asyncio.to_thread(store.secret, CID, "token"):
            self.spawn(self._refresh(), "line-info")

    async def stop(self) -> None:
        if self._http is not None:
            await self._http.aclose()
            self._http = None

    def health(self) -> dict:
        out: dict[str, Any] = {"ok": not self._error, "error": self._error, "seen": self._seen}
        if quota := _usage(self._state().get("quota")):
            out["quota"] = quota
        return out

    def _state(self) -> dict:
        if self._saved is None:
            self._saved = store.load(CID)
        return self._saved

    async def _keep(self, **values: Any) -> None:
        """Into the app's state file (and the copy in memory)."""
        self._state().update(values)
        await asyncio.to_thread(store.change, CID, lambda d: d.update(values))

    async def _refresh(self) -> None:
        """The bot's name / basic id and the quota, kept in the app's state for setup_info (never raises)."""
        try:
            await self._keep(bot=_bot(await self._api("GET", "/v2/bot/info")))
        except Exception as e:  # noqa: BLE001
            log.info("line: bot info not read: %s", e)
        await self._refresh_quota()

    async def _refresh_quota(self) -> None:
        self._quota_at = time.monotonic()
        try:
            quota = await self._read_quota()
        except Exception as e:  # noqa: BLE001
            log.info("line: quota not read: %s", e)
            return
        await self._keep(quota=quota)

    async def _read_quota(self, token: str | None = None) -> dict:
        """{"limit": messages a month or None (no limit), "used": this month, "at": epoch}."""
        q, used = await asyncio.gather(self._api("GET", "/v2/bot/message/quota", token=token),
                                       self._api("GET", "/v2/bot/message/quota/consumption", token=token))
        limit = int(q.get("value") or 0) if q.get("type") == "limited" else None
        return {"limit": limit, "used": int(used.get("totalUsage") or 0), "at": time.time()}

    # ---- the API -----------------------------------------------------------------------------
    def _token(self) -> str:
        tok = store.secret(CID, "token")
        if not tok:
            raise ChannelError("LINE is not set up (no channel access token)", "not_configured")
        return tok

    def _client(self) -> httpx.AsyncClient:
        """One client (its connections kept) per transport."""
        if self._http is None or self._http.is_closed or self._http_for is not self.transport:
            self._http, self._http_for = httpx.AsyncClient(timeout=30, transport=self.transport), self.transport
        return self._http

    def _refusal(self, status: int, body: Any) -> ChannelError:
        body = body if isinstance(body, dict) else {}
        msg = str(body.get("message") or f"HTTP {status}")
        details = [str(d.get("message") or "") for d in body.get("details") or [] if isinstance(d, dict)]
        low = msg.lower()
        if status == 429 and "monthly limit" in low:
            return ChannelError(QUOTA_MESSAGE, "quota")
        if status == 401:
            return ChannelError("LINE refused the channel access token (wrong, expired or revoked): issue a new one "
                                "and set LINE up again.", "auth")
        if "reply token" in low:
            return ChannelError("LINE refused the reply token (expired or already used)", "reply_token")
        if status == 429:
            return ChannelError("LINE: too many requests, try again in a moment", "rate_limit")
        extra = f" ({'; '.join(d for d in details if d)[:200]})" if any(details) else ""
        return ChannelError(f"LINE refused: {msg[:300]}{extra}", "refused")

    async def _api(self, method: str, path: str, *, token: str | None = None, retry_key: str | None = None,
                   **kw: Any) -> dict:
        """One Messaging API call; ChannelError with LINE's reason (never the token). With `retry_key` (push), one retry
        after a network error or a 5xx with the same key: LINE answers 409 when the first one went through. No wait on
        a 429: it is the monthly quota or a burst, retrying at once does not help."""
        headers = {"Authorization": f"Bearer {token or self._token()}"}
        if retry_key:
            headers["X-Line-Retry-Key"] = retry_key
        tries = 2 if retry_key else 1
        for attempt in range(tries):
            if attempt:
                await asyncio.sleep(RETRY_WAIT)
            last = attempt == tries - 1
            try:
                r = await net.request(self._client(), method, f"{_api_base()}{path}", who="LINE", tries=1,
                                      unreachable=UNREACHABLE, headers=headers, **kw)
            except ChannelError:
                if last:
                    raise
                continue
            if last or r.status_code < 500:
                break
        if retry_key and r.status_code == 409 and r.headers.get("x-line-accepted-request-id"):
            self._seen = time.time()
            return {}                                       # the first try was accepted: nothing sent twice
        body = net.json_of(r, {})
        if r.status_code >= 400:
            raise self._refusal(r.status_code, body)
        self._seen = time.time()
        return body if isinstance(body, dict) else {}

    # ---- webhook -----------------------------------------------------------------------------
    async def on_webhook(self, method: str, headers: dict[str, str], query: dict[str, str],
                         body: bytes) -> tuple[int, Any]:
        if method != "POST":
            return 405, {"error": "method_not_allowed"}
        secret = await asyncio.to_thread(store.secret, CID, "channel_secret")
        sig = (headers.get("x-line-signature") or "").strip()
        if not secret or not sig or not hmac.compare_digest(sig.encode(), signature(secret, body).encode()):
            return 401, {"error": "bad_signature"}
        try:
            payload = json.loads(body or b"{}")
        except ValueError:
            return 400, {"error": "bad_json"}
        self._seen = time.time()
        # handled after the answer; LINE posts each event on its own (three photos sent at once = three webhooks):
        # one conversation's events go to the core in order, else each one races to open its own session.
        # "Verify" in the console sends no events: just the 200
        for e in (payload.get("events") if isinstance(payload, dict) else None) or []:
            if isinstance(e, dict) and self._events.first(str(e.get("webhookEventId") or "")):
                self._serial.run(_source(e)[2], self._handle(e, time.time()), "line-webhook")
        return 200, {"ok": True}

    async def _handle(self, ev: dict, at: float = 0.0) -> None:
        """`at`: when the webhook came (a reply token's age counts from then, not from the end of the wait for the
        chat's earlier events)."""
        try:
            kind = ev.get("type")
            if kind == "message":
                inc = self._map(ev, at)
                if inc is not None:
                    await self._who(inc)
                    await self.core.receive(self, inc)
            elif kind == "postback":
                inc = self._base(ev, at)
                data = str((ev.get("postback") or {}).get("data") or "")
                if inc is not None and data:
                    await self.core.button(self, inc.chat, inc.user, data, incoming=inc)
            # follow / unfollow / join / leave / memberJoined...: nothing (the owner then sends the link code)
        except Exception:                      # one event never drops the others
            log.exception("line: event %s not handled", ev.get("type"))

    def _base(self, ev: dict, at: float = 0.0) -> Incoming | None:
        """The conversation, the sender and the reply token of an event."""
        kind, user, chat = _source(ev)
        if not chat:
            return None
        inc = Incoming(chat=chat, user=user, private=kind == "user", mentioned=kind == "user")
        tok = str(ev.get("replyToken") or "")
        if tok:
            inc.extra.update(reply_token=tok, reply_at=at or time.time())
        return inc

    def _map(self, ev: dict, at: float = 0.0) -> Incoming | None:
        m = ev.get("message") if isinstance(ev.get("message"), dict) else {}
        inc = self._base(ev, at)
        kind = m.get("type")
        if inc is None or kind not in ("text", "image", "video", "audio", "file", "location"):
            return None                                    # stickers and the rest: nothing to act on
        inc.msg_id = str(m.get("id") or "")
        inc.reply_to = str(m.get("quotedMessageId") or "") or None
        qt = str(m.get("quoteToken") or "")
        if qt and inc.msg_id:
            inc.extra["quote_token"] = qt
            self._quotes.put(inc.msg_id, qt)
        if kind == "text":
            text = str(m.get("text") or "")
            mention = m.get("mention") if isinstance(m.get("mention"), dict) else {}
            me = str((self._state().get("bot") or {}).get("user_id") or "")
            selfs = [x for x in mention.get("mentionees") or [] if isinstance(x, dict)
                     and (x.get("isSelf") is True or (me and str(x.get("userId") or "") == me))]
            if selfs:
                inc.mentioned = True
                for x in sorted(selfs, key=lambda x: int(x.get("index") or 0), reverse=True):
                    text = _cut_mention(text, int(x.get("index") or 0), int(x.get("length") or 0))
            inc.text = text.strip()
        elif kind == "location":
            parts = [str(m.get(k) or "") for k in ("title", "address")]
            inc.text = "📍 " + " · ".join(p for p in parts if p) + f" ({m.get('latitude')}, {m.get('longitude')})"
        else:
            inc.files.append(FileIn(ref=inc.msg_id, name=str(m.get("fileName") or "") if kind == "file" else "",
                                    size=int(m.get("fileSize") or 0), voice=kind == "audio"))
        return inc

    async def _who(self, inc: Incoming) -> None:
        """The sender's display name and language (1:1 chats, once per user and process; errors ignored)."""
        if not inc.private or not inc.user:
            return
        got = self._names.get(inc.user)
        if got is None:
            try:
                p = await self._api("GET", f"/v2/bot/profile/{quote(inc.user, safe='')}")
                got = (str(p.get("displayName") or ""), str(p.get("language") or "")[:2])
            except ChannelError:
                got = ("", "")
            self._names.put(inc.user, got)
        inc.user_name, inc.lang = got

    # ---- sending -----------------------------------------------------------------------------
    @staticmethod
    def _take_token(incoming: Incoming | None, chat: str) -> str:
        """The reply token of the message being answered when still usable; marked used (single use)."""
        if incoming is None or incoming.chat != chat:
            return ""
        ex = incoming.extra
        tok = ex.get("reply_token") or ""
        if not tok or ex.get("reply_used") or time.time() - float(ex.get("reply_at") or 0) > REPLY_TTL:
            return ""
        ex["reply_used"] = True
        return str(tok)

    @staticmethod
    def _quick(buttons: list[list[Button]] | None) -> list[dict]:
        items: list[dict] = []
        for b in [b for row in buttons or [] for b in row][:QUICK_MAX]:
            label = _fit((b.label or "…").strip(), LABEL_MAX) or "…"
            if b.data:
                items.append({"type": "action", "action": {"type": "postback", "label": label,
                                                           "data": b.data[:DATA_MAX],
                                                           "displayText": (b.label or label)[:DATA_MAX]}})
            elif b.url.startswith("https://"):
                items.append({"type": "action", "action": {"type": "uri", "label": label, "uri": b.url}})
        return items

    def _sent(self, got: dict, chat: str) -> Sent:
        msgs = [m for m in got.get("sentMessages") or [] if isinstance(m, dict)]
        for m in msgs:
            if m.get("id") and m.get("quoteToken"):
                self._quotes.put(str(m["id"]), str(m["quoteToken"]))
        self._error = ""
        return Sent(str(msgs[0].get("id") or "") if msgs else "", chat)

    async def send(self, chat: str, text: str, *, thread: str | None = None, reply_to: str | None = None,
                   buttons: list[list[Button]] | None = None, silent: bool = False,
                   incoming: Incoming | None = None) -> Sent | None:
        msgs: list[dict[str, Any]] = [{"type": "text", "text": t} for t in _parts(text or "…", TEXT_MAX)[:MESSAGES_MAX]]
        msg = msgs[0]
        qt = self._quotes.get(str(reply_to)) if reply_to else None
        if not qt and incoming is not None and reply_to and reply_to == incoming.msg_id:
            qt = incoming.extra.get("quote_token")
        if qt:
            msg["quoteToken"] = qt
        if items := self._quick(buttons):
            msgs[-1]["quickReply"] = {"items": items}
        if tok := self._take_token(incoming, chat):
            try:
                got = await self._api("POST", "/v2/bot/message/reply",
                                      json={"replyToken": tok, "messages": msgs, "notificationDisabled": silent})
                return self._sent(got, chat)
            except ChannelError as e:
                if e.code != "reply_token":
                    raise
                log.info("line: reply token refused, pushing instead")
        try:
            got = await self._api("POST", "/v2/bot/message/push", retry_key=str(uuid.uuid4()),
                                  json={"to": chat, "messages": msgs, "notificationDisabled": silent})
        except ChannelError as e:
            if e.code in ("quota", "auth"):
                self._error = str(e)
            raise
        if time.monotonic() - self._quota_at > QUOTA_EVERY:
            self._quota_at = time.monotonic()
            self.spawn(self._refresh_quota(), "line-quota")
        return self._sent(got, chat)

    async def send_file(self, chat: str, path: Path, caption: str = "", *, thread: str | None = None,
                        voice: bool = False, reply_to: str | None = None) -> Sent | None:
        """LINE only sends media from public HTTPS URLs (originalContentUrl): not in this version."""
        return None

    async def typing(self, chat: str, thread: str | None = None) -> None:
        """The loading animation: one-to-one chats only (user ids start with U)."""
        if not chat.startswith("U"):
            return
        now = time.monotonic()
        if now - self._typed.get(chat, -TYPING_EVERY) < TYPING_EVERY:
            return
        self._typed[chat] = now
        with contextlib.suppress(ChannelError):
            await self._api("POST", "/v2/bot/chat/loading/start",
                            json={"chatId": chat, "loadingSeconds": LOADING_SECONDS})

    async def download(self, f: FileIn, dest: Path) -> Path:
        mid = str(f.ref or "")
        if not _ID.fullmatch(mid):
            raise ChannelError("LINE: bad message id", "bad_ref")
        url = f"{_data_base()}/v2/bot/message/{mid}/content"
        auth = {"Authorization": f"Bearer {self._token()}"}
        c = self._client()
        try:
            for tries in range(3):
                async with net.stream(c, url, headers=auth, who="LINE") as r:
                    if r.status_code != 202:                # 202: a video / audio LINE is still preparing
                        if r.status_code >= 400:
                            raise ChannelError(f"LINE refused the file download (HTTP {r.status_code})", "refused")
                        if not f.name:
                            dest = dest.with_name(dest.name + _ext(r.headers.get("content-type") or ""))
                        await net.save(r, dest, DOWNLOAD_MAX, "The file is too big")
                        self._seen = time.time()
                        return dest
                if tries < 2:
                    await self._transcoded(c, mid, auth)
        except httpx.HTTPError as e:
            raise ChannelError(f"LINE did not answer ({type(e).__name__})", "unreachable") from None
        raise ChannelError(NOT_READY, "not_ready")

    async def _transcoded(self, c: httpx.AsyncClient, mid: str, auth: dict) -> None:
        """Wait until LINE says the content is ready (bounded); ChannelError when it failed."""
        for _ in range(TRANSCODE_TRIES):
            await asyncio.sleep(TRANSCODE_WAIT)
            body = net.json_of(await c.get(f"{_data_base()}/v2/bot/message/{mid}/content/transcoding", headers=auth))
            status = str(body.get("status") or "") if isinstance(body, dict) else ""
            if status == "succeeded":
                return
            if status == "failed":
                raise ChannelError("LINE could not prepare the file", "failed")
        raise ChannelError(NOT_READY, "not_ready")


ADAPTER = LineChannel
