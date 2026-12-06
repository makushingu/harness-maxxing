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
import collections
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

from .. import store
from ..base import Button, Caps, Channel, ChannelError, Field, FileIn, Incoming, Sent

log = logging.getLogger("maxxing.messaging")

CID = "line"
API_DEFAULT = "https://api.line.me"
DATA_API_DEFAULT = "https://api-data.line.me"
TEXT_MAX = 5000                    # a text message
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
_ID = re.compile(r"[A-Za-z0-9_-]{1,80}")

QUOTA_MESSAGE = ("LINE refused the message: the monthly message limit of your LINE Official Account plan is reached. "
                 "Answers to your messages still go through (free replies) when they come within a minute; upgrade "
                 "the plan in the LINE Official Account Manager or wait for next month for the rest.")
QUOTA_NOTE = ("The first answer to each of your messages is a free reply. Everything else (the next parts of a long "
              "answer, answers that take more than a minute, alerts and reports) is a push message, counted against "
              "the monthly limit of your LINE Official Account plan.")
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


def _remember(d: collections.OrderedDict, key: str, value: Any, keep: int) -> None:
    d.pop(key, None)
    d[key] = value
    while len(d) > keep:
        d.popitem(last=False)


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
        self._error = ""
        self._seen = 0.0
        self._events: collections.OrderedDict[str, None] = collections.OrderedDict()
        self._quotes: collections.OrderedDict[str, str] = collections.OrderedDict()
        self._names: collections.OrderedDict[str, tuple[str, str]] = collections.OrderedDict()
        self._typed: dict[str, float] = {}
        self._quota_at = 0.0
        self._inbox: asyncio.Future | None = None   # the last webhook handed to the core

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
        info = await self._api("GET", "/v2/bot/info", token=token)
        bot = {"name": str(info.get("displayName") or "LINE"), "basic_id": str(info.get("basicId") or ""),
               "user_id": str(info.get("userId") or "")}
        quota = await self._read_quota(token)
        await asyncio.to_thread(store.change, CID, lambda d: d.update(bot=bot, quota=quota))
        return {"name": bot["name"], "basic_id": bot["basic_id"], "quota": quota}

    def setup_info(self) -> dict:
        from ..core import hook_url
        url = hook_url(CID)
        state = store.load(CID)
        bot = state.get("bot") if isinstance(state.get("bot"), dict) else {}
        quota = state.get("quota") if isinstance(state.get("quota"), dict) else {}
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
        if quota:
            info["quota"] = {"used": quota.get("used"), "limit": quota.get("limit")}
        return info

    # ---- lifecycle ---------------------------------------------------------------------------
    async def start(self) -> None:
        self._quota_at = 0.0
        if await asyncio.to_thread(store.secret, CID, "token"):
            self.core.spawn(self._refresh(), "line-info")

    def health(self) -> dict:
        out: dict[str, Any] = {"ok": not self._error, "error": self._error, "seen": self._seen}
        quota = store.load(CID).get("quota")
        if isinstance(quota, dict):
            out["quota"] = {"used": quota.get("used"), "limit": quota.get("limit")}
        return out

    async def _refresh(self) -> None:
        """The bot's name / basic id and the quota, kept in the app's state for setup_info (never raises)."""
        try:
            info = await self._api("GET", "/v2/bot/info")
            bot = {"name": str(info.get("displayName") or "LINE"), "basic_id": str(info.get("basicId") or ""),
                   "user_id": str(info.get("userId") or "")}
            await asyncio.to_thread(store.change, CID, lambda d: d.__setitem__("bot", bot))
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
        await asyncio.to_thread(store.change, CID, lambda d: d.__setitem__("quota", quota))

    async def _read_quota(self, token: str | None = None) -> dict:
        """{"limit": messages a month or None (no limit), "used": this month, "at": epoch}."""
        q = await self._api("GET", "/v2/bot/message/quota", token=token)
        used = await self._api("GET", "/v2/bot/message/quota/consumption", token=token)
        limit = int(q.get("value") or 0) if q.get("type") == "limited" else None
        return {"limit": limit, "used": int(used.get("totalUsage") or 0), "at": time.time()}

    # ---- the API -----------------------------------------------------------------------------
    def _token(self) -> str:
        tok = store.secret(CID, "token")
        if not tok:
            raise ChannelError("LINE is not set up (no channel access token)", "not_configured")
        return tok

    def _client(self, timeout: float = 30) -> httpx.AsyncClient:
        return httpx.AsyncClient(timeout=timeout, transport=self.transport, follow_redirects=True)

    def _refusal(self, status: int, body: Any) -> ChannelError:
        msg = str((body or {}).get("message") or f"HTTP {status}") if isinstance(body, dict) else f"HTTP {status}"
        details = [str(d.get("message") or "") for d in (body or {}).get("details") or [] if isinstance(d, dict)] \
            if isinstance(body, dict) else []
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
        after a network error or a 5xx with the same key: LINE answers 409 when the first one went through."""
        tok = token or self._token()
        headers = {"Authorization": f"Bearer {tok}"}
        if retry_key:
            headers["X-Line-Retry-Key"] = retry_key
        r: httpx.Response | None = None
        for attempt in range(2 if retry_key else 1):
            try:
                async with self._client() as c:
                    r = await c.request(method, f"{_api_base()}{path}", headers=headers, **kw)
            except httpx.HTTPError as e:
                if attempt == 0 and retry_key:
                    await asyncio.sleep(RETRY_WAIT)
                    continue
                raise ChannelError(f"LINE did not answer ({type(e).__name__})", "unreachable") from None
            if r.status_code >= 500 and attempt == 0 and retry_key:
                await asyncio.sleep(RETRY_WAIT)
                continue
            break
        assert r is not None
        if retry_key and r.status_code == 409 and r.headers.get("x-line-accepted-request-id"):
            self._seen = time.time()
            return {}                                       # the first try was accepted: nothing sent twice
        try:
            body = r.json() if r.content else {}
        except ValueError:
            body = {}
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
        events = [e for e in (payload.get("events") if isinstance(payload, dict) else None) or []
                  if isinstance(e, dict) and self._fresh(e)]
        if events:                                         # "Verify" in the console sends no events: just the 200
            self._inbox = self.core.spawn(self._dispatch(events, self._inbox), "line-webhook")
        return 200, {"ok": True}

    def _fresh(self, ev: dict) -> bool:
        eid = str(ev.get("webhookEventId") or "")
        if not eid:
            return True
        if eid in self._events:
            return False
        _remember(self._events, eid, None, SEEN_KEEP)
        return True

    async def _dispatch(self, events: list[dict], prev: asyncio.Future | None = None) -> None:
        """After the previous webhook's events (LINE posts each event on its own: three photos sent at once must reach
        the core in order, else each one races to open its own session)."""
        if prev is not None and not prev.done():
            await asyncio.wait([prev])
        for ev in events:
            try:
                kind = ev.get("type")
                if kind == "message":
                    inc = self._map(ev)
                    if inc is not None:
                        await self._who(inc)
                        await self.core.receive(self, inc)
                elif kind == "postback":
                    inc = self._base(ev)
                    data = str((ev.get("postback") or {}).get("data") or "")
                    if inc is not None and data:
                        await self.core.button(self, inc.chat, inc.user, data, incoming=inc)
                # follow / unfollow / join / leave / memberJoined...: nothing (the owner then sends the link code)
            except Exception:                      # one event never drops the others
                log.exception("line: event %s not handled", ev.get("type"))

    def _base(self, ev: dict) -> Incoming | None:
        """The conversation, the sender and the reply token of an event."""
        src = ev.get("source") if isinstance(ev.get("source"), dict) else {}
        kind = src.get("type")
        user = str(src.get("userId") or "")
        chat = {"user": user, "group": str(src.get("groupId") or ""), "room": str(src.get("roomId") or "")}.get(kind or "")
        if not chat:
            return None
        inc = Incoming(chat=chat, user=user, private=kind == "user", mentioned=kind == "user")
        tok = str(ev.get("replyToken") or "")
        if tok:
            inc.extra.update(reply_token=tok, reply_at=time.time())
        return inc

    def _map(self, ev: dict) -> Incoming | None:
        m = ev.get("message") if isinstance(ev.get("message"), dict) else {}
        inc = self._base(ev)
        kind = m.get("type")
        if inc is None or kind not in ("text", "image", "video", "audio", "file", "location"):
            return None                                    # stickers and the rest: nothing to act on
        inc.msg_id = str(m.get("id") or "")
        inc.reply_to = str(m.get("quotedMessageId") or "") or None
        qt = str(m.get("quoteToken") or "")
        if qt and inc.msg_id:
            inc.extra["quote_token"] = qt
            _remember(self._quotes, inc.msg_id, qt, QUOTES_KEEP)
        if kind == "text":
            text = str(m.get("text") or "")
            mention = m.get("mention") if isinstance(m.get("mention"), dict) else {}
            me = str((store.load(CID).get("bot") or {}).get("user_id") or "")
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
            _remember(self._names, inc.user, got, NAMES_KEEP)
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

    def _quick(self, buttons: list[list[Button]] | None) -> list[dict]:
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
        msg_id = str(msgs[0].get("id") or "") if msgs else ""
        for m in msgs:
            if m.get("id") and m.get("quoteToken"):
                _remember(self._quotes, str(m["id"]), str(m["quoteToken"]), QUOTES_KEEP)
        self._error = ""
        return Sent(msg_id, chat)

    async def send(self, chat: str, text: str, *, thread: str | None = None, reply_to: str | None = None,
                   buttons: list[list[Button]] | None = None, silent: bool = False,
                   incoming: Incoming | None = None) -> Sent | None:
        msg: dict[str, Any] = {"type": "text", "text": _fit(text or "…", TEXT_MAX)}
        qt = self._quotes.get(str(reply_to)) if reply_to else None
        if not qt and incoming is not None and reply_to and reply_to == incoming.msg_id:
            qt = incoming.extra.get("quote_token")
        if qt:
            msg["quoteToken"] = qt
        items = self._quick(buttons)
        if items:
            msg["quickReply"] = {"items": items}
        tok = self._take_token(incoming, chat)
        if tok:
            try:
                got = await self._api("POST", "/v2/bot/message/reply",
                                      json={"replyToken": tok, "messages": [msg], "notificationDisabled": silent})
                return self._sent(got, chat)
            except ChannelError as e:
                if e.code != "reply_token":
                    raise
                log.info("line: reply token refused, pushing instead")
        try:
            got = await self._api("POST", "/v2/bot/message/push", retry_key=str(uuid.uuid4()),
                                  json={"to": chat, "messages": [msg], "notificationDisabled": silent})
        except ChannelError as e:
            if e.code in ("quota", "auth"):
                self._error = str(e)
            raise
        if time.monotonic() - self._quota_at > QUOTA_EVERY:
            self._quota_at = time.monotonic()
            self.core.spawn(self._refresh_quota(), "line-quota")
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
        out_path = dest
        try:
            async with self._client(timeout=120) as c:
                for tries in range(3):
                    async with c.stream("GET", url, headers=auth) as r:
                        if r.status_code == 202:            # a video / audio LINE is still preparing
                            if tries >= 2:
                                raise ChannelError("LINE is still preparing the file: try again later", "not_ready")
                            await self._transcoded(c, mid, auth)
                            continue
                        if r.status_code >= 400:
                            raise ChannelError(f"LINE refused the file download (HTTP {r.status_code})", "refused")
                        if not f.name:
                            out_path = dest.with_name(dest.name + _ext(r.headers.get("content-type") or ""))
                        n = 0
                        with out_path.open("wb") as out:
                            async for chunk in r.aiter_bytes():
                                n += len(chunk)
                                if n > DOWNLOAD_MAX:
                                    raise ChannelError("The file is too big", "too_big")
                                out.write(chunk)
                        break
        except httpx.HTTPError as e:
            out_path.unlink(missing_ok=True)
            raise ChannelError(f"LINE did not answer ({type(e).__name__})", "unreachable") from None
        except BaseException:
            out_path.unlink(missing_ok=True)
            raise
        self._seen = time.time()
        return out_path

    async def _transcoded(self, c: httpx.AsyncClient, mid: str, auth: dict) -> None:
        """Wait until LINE says the content is ready (bounded); ChannelError when it failed."""
        for _ in range(TRANSCODE_TRIES):
            await asyncio.sleep(TRANSCODE_WAIT)
            r = await c.get(f"{_data_base()}/v2/bot/message/{mid}/content/transcoding", headers=auth)
            status = ""
            with contextlib.suppress(ValueError):
                status = str((r.json() or {}).get("status") or "")
            if status == "succeeded":
                return
            if status == "failed":
                raise ChannelError("LINE could not prepare the file", "failed")
        raise ChannelError("LINE is still preparing the file: try again later", "not_ready")


ADAPTER = LineChannel
