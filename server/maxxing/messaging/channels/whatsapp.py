"""WhatsApp, two ways to connect (setup field "mode"):

- "cloud" (default, recommended): the official WhatsApp Cloud API of Meta. A business phone number of a Meta app sends
  and receives; Meta calls the public webhook /api/messaging/hook/whatsapp (signed with the app secret: X-Hub-Signature-256)
  and the server answers through graph.facebook.com. Needs a public HTTPS address. The owner links with the code of
  Settings, like the other apps. Meta only lets a business write first inside 24 h after the user's last message
  (error 131047): Harness answers, it never starts a conversation after that window (templates are out of scope).
- "web": the user's own number as a linked device (QR code, like WhatsApp Web), through a small Node bridge running
  Baileys (unofficial: WhatsApp may ban numbers that use it). The conversation with Harness is the "Message yourself"
  chat of the linked account: it is the owner, no link code; every other chat is ignored (privacy: Harness never writes
  to the user's contacts from their own number). The bridge (channels/whatsapp_web) is installed on demand under <state>/messaging/whatsapp-web.
"""
from __future__ import annotations

import asyncio
import collections
import contextlib
import hashlib
import hmac
import json
import logging
import mimetypes
import os
import re
import secrets
import shutil
import time
from pathlib import Path
from typing import Any

import httpx

from ... import bus, config
from .. import store
from ..base import Button, Caps, Channel, ChannelError, Field, FileIn, Incoming, Sent

log = logging.getLogger("maxxing.messaging")

CID = "whatsapp"
MODES = ("cloud", "web")
API_DEFAULT = "https://graph.facebook.com/v21.0"
TEXT_MAX = 4096                    # Cloud API: a text body
BODY_MAX = 1024                    # Cloud API: the body of an interactive message
CAPTION_MAX = 1024
BUTTONS_MAX = 3                    # reply buttons per interactive message
TITLE_MAX = 20
BUTTON_ID_MAX = 256
UPLOAD_MAX = 100 * 1024 * 1024     # documents; Meta refuses smaller limits for images / audio itself
DOWNLOAD_MAX = 100 * 1024 * 1024
TYPING_EVERY = 20.0                # the Cloud API indicator lasts 25 s (or until the answer): no need to repeat it more
SEEN_KEEP = 500                    # message ids remembered (Meta retries a webhook it did not get a 200 for)
NODE_MIN = 20                      # Baileys 6.7 needs Node.js 20+
WEB_STATE_DIR = ("messaging", "whatsapp-web")
BRIDGE_SRC = Path(__file__).with_name("whatsapp_web")
BACKOFF_MAX = 300.0
HISTORY_SKIP = 600                 # web: messages older than this (history sync, catch-up) are not acted upon
CALL_TIMEOUT = 60.0
WINDOW_ERROR = 131047              # "re-engagement message": more than 24 h since the user's last message

WINDOW_MESSAGE = ("WhatsApp refused the message: more than 24 hours passed since your last message to this number. "
                  "Write anything to the WhatsApp number first, then Harness can answer again.")
WEB_WARNING = ("Unofficial connection: Harness links to your own WhatsApp account as a linked device (like WhatsApp "
               "Web), through the open source Baileys library. WhatsApp does not allow this and may ban the number. "
               "Use a number you can afford to lose, or the official Cloud API mode.")
_EXT = {"audio/ogg": ".ogg", "audio/opus": ".ogg", "audio/mpeg": ".mp3", "audio/mp4": ".m4a", "audio/aac": ".aac",
        "audio/amr": ".amr", "image/jpeg": ".jpg", "image/png": ".png", "image/webp": ".webp", "video/mp4": ".mp4",
        "video/3gpp": ".3gp", "application/pdf": ".pdf", "text/plain": ".txt"}
CLOUD_AUDIO = ("audio/aac", "audio/amr", "audio/mpeg", "audio/mp4", "audio/ogg")   # what Meta plays; else a document


def _api_base() -> str:
    return (os.environ.get("MAXXING_WHATSAPP_API") or API_DEFAULT).rstrip("/")


def _caps(mode: str) -> Caps:
    return Caps(threads=False, edit=False, buttons=BUTTONS_MAX if mode == "cloud" else 0, button_chars=TITLE_MAX,
                reply=True, typing=True, max_chars=4000, max_file_mb=16, voice_out=True, markdown="whatsapp")


class _ModeCaps:
    """`caps` follow the mode of the instance (buttons in cloud mode only). Read on the class (api/messaging.py does
    `cls.caps`), it gives the cloud defaults. A plain descriptor without __set__: tests may still assign `ch.caps`."""

    def __get__(self, obj: Any, owner: Any = None) -> Caps:
        return _caps(getattr(obj, "mode", "cloud") if obj is not None else "cloud")


def _ext(mime: str) -> str:
    m = (mime or "").split(";")[0].strip().lower()
    return _EXT.get(m) or mimetypes.guess_extension(m) or ""


def _jid_user(jid: str | None) -> str:
    """"33612345678:12@s.whatsapp.net" -> "33612345678"."""
    return (jid or "").split("@")[0].split(":")[0]


def _title(label: str, used: set[str]) -> str:
    """A reply button title: ≤ 20 characters and unique in its message (Meta refuses duplicates)."""
    base = (label or "").strip() or "…"
    t = base[:TITLE_MAX]
    k = 2
    while t in used:
        suffix = f" {k}"
        t = base[: TITLE_MAX - len(suffix)] + suffix
        k += 1
    used.add(t)
    return t


def web_dir() -> Path:
    return config.state_dir(*WEB_STATE_DIR)


def _node() -> str | None:
    found = shutil.which("node")
    if found:
        return found
    return "/usr/local/bin/node" if Path("/usr/local/bin/node").is_file() else None


async def _run(*args: str, cwd: Path | None = None, timeout: float = 30) -> tuple[int, str, str]:
    proc = await asyncio.create_subprocess_exec(*args, cwd=str(cwd) if cwd else None, stdout=asyncio.subprocess.PIPE,
                                                stderr=asyncio.subprocess.PIPE, env=_child_env())
    try:
        out, err = await asyncio.wait_for(proc.communicate(), timeout)
    except TimeoutError:
        with contextlib.suppress(ProcessLookupError):
            proc.kill()
        raise ChannelError(f"{Path(args[0]).name} did not finish in {int(timeout)} s", "timeout") from None
    except BaseException:                                  # cancelled (the app stopped): no npm left behind
        with contextlib.suppress(ProcessLookupError):
            proc.kill()
        raise
    return proc.returncode or 0, out.decode(errors="replace"), err.decode(errors="replace")


def _child_env() -> dict[str, str]:
    """The bridge and npm get a minimal environment: none of the server's keys or settings."""
    env = {k: v for k, v in os.environ.items() if k in ("PATH", "HOME", "LANG", "LC_ALL", "TMPDIR", "USER")}
    node = _node()
    if node:
        env["PATH"] = f"{Path(node).parent}:{env.get('PATH') or '/usr/bin:/bin'}"
    env["NODE_ENV"] = "production"
    return env


async def node_check() -> str:
    """The node binary, or ChannelError when Node.js 20+ is missing."""
    node = _node()
    if not node:
        raise ChannelError(f"The QR code mode needs Node.js {NODE_MIN} or newer on the server (node not found).",
                           "no_node")
    rc, out, _ = await _run(node, "--version", timeout=15)
    m = re.match(r"v?(\d+)", out.strip())
    if rc != 0 or not m or int(m.group(1)) < NODE_MIN:
        raise ChannelError(f"The QR code mode needs Node.js {NODE_MIN} or newer on the server "
                           f"(found {out.strip() or 'none'}).", "no_node")
    return node


def installed() -> bool:
    d = web_dir()
    try:
        return ((d / "node_modules" / "@whiskeysockets" / "baileys" / "package.json").is_file()
                and (d / "package-lock.json").read_bytes() == (BRIDGE_SRC / "package-lock.json").read_bytes())
    except OSError:
        return False


class WhatsAppChannel(Channel):
    id = CID
    name = "WhatsApp"
    caps = _ModeCaps()                                     # type: ignore[assignment]
    webhook = True                                         # cloud mode; the web mode answers 404 there
    docs = "messaging.md#whatsapp"

    def __init__(self, core: Any):
        super().__init__(core)
        opts = store.settings(CID)["options"] or {}
        mode = str(opts.get("mode") or "cloud")
        self.mode = mode if mode in MODES else "cloud"
        self.transport: httpx.AsyncBaseTransport | None = None     # tests: httpx.MockTransport
        self._error = ""
        self._seen = 0.0
        self._ids: collections.OrderedDict[str, None] = collections.OrderedDict()
        self._last_in: dict[str, str] = {}                 # chat -> last incoming message id (read receipt, typing)
        self._typed: dict[str, float] = {}
        self._chat_locks: dict[str, asyncio.Lock] = {}    # one chat's messages reach the core one by one, in order
        # web mode
        self._state = "stopped"
        self._qr = ""
        self._me_user = ""
        self._me_jid = ""
        self._lid_user = ""
        self._first_ready = 0.0
        self._proc: Any = None
        self._task: asyncio.Task | None = None
        self._stopping = False
        self._calls: dict[int, asyncio.Future] = {}
        self._n = 0
        self._own: collections.OrderedDict[str, None] = collections.OrderedDict()
        self._stderr: collections.deque[str] = collections.deque(maxlen=3)

    # ---- setup -------------------------------------------------------------------------------
    @classmethod
    def fields(cls) -> list[Field]:
        return [
            Field("mode", "Connection", kind="select", options=list(MODES), placeholder="cloud",
                  help="cloud = official WhatsApp Cloud API of Meta (recommended, needs a public HTTPS address). "
                       "web = your own number as a linked device by QR code (unofficial: the number may be banned)."),
            Field("phone_id", "Phone number ID", required=False, placeholder="123456789012345",
                  help="Cloud API: Meta developer app -> WhatsApp -> API Setup -> Phone number ID."),
            Field("token", "Access token", secret=True, required=False, kind="password",
                  help="Cloud API: a permanent token of a System User (Business settings -> System users) with "
                       "whatsapp_business_messaging and whatsapp_business_management."),
            Field("app_secret", "App secret", secret=True, required=False, kind="password",
                  help="Cloud API: App settings -> Basic -> App secret (checks that webhook calls come from Meta)."),
            Field("verify_token", "Webhook verify token", secret=True, required=False, kind="password",
                  help="Cloud API: leave empty, Harness makes one and shows it below."),
        ]

    async def check(self, values: dict[str, str]) -> dict:
        mode = (values.get("mode") or "cloud").strip()
        if mode not in MODES:
            raise ChannelError(f"Unknown connection {mode!r} (cloud or web)", "bad_mode")
        if mode == "web":
            await node_check()
            if not installed():
                if not shutil.which("npm") and not (Path(_node() or "/x").parent / "npm").is_file():
                    raise ChannelError("The QR code mode needs npm (it comes with Node.js) to install its bridge.",
                                       "no_npm")
                if not shutil.which("git"):
                    raise ChannelError("The QR code mode needs git on the server to install its bridge "
                                       "(apt install git).", "no_git")
            return {"name": "WhatsApp (QR code)", "mode": "web"}
        for key, label in (("phone_id", "Phone number ID"), ("token", "Access token"), ("app_secret", "App secret")):
            if not (values.get(key) or "").strip():
                raise ChannelError(f"{label} is required for the Cloud API", "missing")
        phone_id = values["phone_id"].strip()
        if not re.fullmatch(r"\d{5,30}", phone_id):
            raise ChannelError("The phone number ID is the long number of API Setup, not the phone number", "bad_phone_id")
        got = await self._api("GET", phone_id, params={"fields": "display_phone_number,verified_name"},
                              token=values["token"].strip())
        return {"name": got.get("verified_name") or got.get("display_phone_number") or "WhatsApp",
                "phone": got.get("display_phone_number") or "", "mode": "cloud"}

    def _verify_token(self, create: bool) -> str:
        tok = store.secret(CID, "verify_token")
        if not tok and create:
            tok = secrets.token_urlsafe(24)
            store.set_secret(CID, "verify_token", tok)
        return tok

    def setup_info(self) -> dict:
        if self.mode == "web":
            state = self._state
            if state == "stopped" and not installed():
                state = "not_installed"
            return {"mode": "web", "state": state, "qr": self._qr if state == "waiting_qr" else "",
                    "me": self._me_user, "warning": WEB_WARNING, "error": self._error,
                    "steps": ["On your phone: WhatsApp -> Settings -> Linked devices -> Link a device.",
                              "Scan this QR code.",
                              ("Write to Harness in the \"Message yourself\" chat (your own name at the top of "
                               "the chat list).")]}
        from ..core import hook_url
        url = hook_url(CID)
        st = store.settings(CID)
        tok = self._verify_token(create=bool(st["enabled"] or st["options"]))
        info: dict[str, Any] = {"mode": "cloud", "webhook_url": url, "verify_token": tok, "subscribe": ["messages"]}
        if not url:
            info["webhook_note"] = ("This server has no public HTTPS address: Meta cannot call it. Give it a domain "
                                    "(public_url) first, or use the QR code mode.")
        return info

    # ---- lifecycle ---------------------------------------------------------------------------
    async def start(self) -> None:
        self._stopping = False
        if self.mode == "cloud":
            await asyncio.to_thread(self._verify_token, True)
            return
        self._state = "starting"
        self._task = self.core.spawn(self._web_loop(), "whatsapp-web")

    async def stop(self) -> None:
        self._stopping = True
        await self._kill()
        if self._task is not None and not self._task.done() and self._task is not asyncio.current_task():
            self._task.cancel()
        self._state = "stopped"

    def health(self) -> dict:
        if self.mode == "web":
            return {"ok": self._state == "connected", "error": self._error, "seen": self._seen, "state": self._state}
        return {"ok": not self._error, "error": self._error, "seen": self._seen}

    # ---- Cloud API ---------------------------------------------------------------------------
    def _token(self) -> str:
        tok = store.secret(CID, "token")
        if not tok:
            raise ChannelError("WhatsApp is not set up (no access token)", "not_configured")
        return tok

    def _phone_id(self) -> str:
        pid = str((store.settings(CID)["options"] or {}).get("phone_id") or "")
        if not pid:
            raise ChannelError("WhatsApp is not set up (no phone number ID)", "not_configured")
        return pid

    def _client(self, timeout: float = 30) -> httpx.AsyncClient:
        return httpx.AsyncClient(timeout=timeout, transport=self.transport, follow_redirects=True)

    def _refusal(self, status: int, body: Any) -> ChannelError:
        err = body.get("error") if isinstance(body, dict) else None
        err = err if isinstance(err, dict) else {}
        code = err.get("code")
        if code == WINDOW_ERROR:
            return ChannelError(WINDOW_MESSAGE, "window")
        if code == 190 or status == 401:
            return ChannelError("WhatsApp refused the access token (expired or revoked): make a permanent System "
                                "User token and set it up again.", "auth")
        details = ((err.get("error_data") or {}).get("details") if isinstance(err.get("error_data"), dict) else "") or ""
        msg = str(err.get("message") or f"HTTP {status}")[:300]
        return ChannelError(f"WhatsApp refused: {msg}{f' ({details[:200]})' if details else ''}", "refused")

    async def _api(self, method: str, path: str, *, token: str | None = None, **kw: Any) -> dict:
        """One Graph API call; ChannelError with the platform's reason (never the token, never the URL)."""
        tok = token or self._token()
        try:
            async with self._client() as c:
                r = await c.request(method, f"{_api_base()}/{path.lstrip('/')}",
                                    headers={"Authorization": f"Bearer {tok}"}, **kw)
        except httpx.HTTPError as e:
            raise ChannelError(f"WhatsApp did not answer ({type(e).__name__})", "unreachable") from None
        try:
            body = r.json()
        except ValueError:
            body = {}
        if r.status_code >= 400 or (isinstance(body, dict) and "error" in body):
            raise self._refusal(r.status_code, body)
        self._seen = time.time()
        return body if isinstance(body, dict) else {}

    async def _message(self, chat: str, payload: dict, reply_to: str | None) -> Sent:
        body = {"messaging_product": "whatsapp", "recipient_type": "individual", "to": chat, **payload}
        if reply_to:
            body["context"] = {"message_id": reply_to}
        try:
            got = await self._api("POST", f"{self._phone_id()}/messages", json=body)
        except ChannelError as e:
            if e.code in ("window", "auth"):
                self._error = str(e)                       # Settings and the doctor show why answers stop
            raise
        msgs = got.get("messages") or [{}]
        self._error = ""
        return Sent(str(msgs[0].get("id") or ""), chat)

    async def _send_cloud(self, chat: str, text: str, reply_to: str | None,
                          buttons: list[list[Button]] | None) -> Sent:
        text = (text or "…")[:TEXT_MAX]
        flat = [b for row in buttons or [] for b in row if b.data][:BUTTONS_MAX]
        if not flat:
            return await self._message(chat, {"type": "text", "text": {"body": text, "preview_url": False}}, reply_to)
        first: Sent | None = None
        if len(text) > BODY_MAX:
            # the body of an interactive message is short: the text alone first, the buttons under it
            first = await self._message(chat, {"type": "text", "text": {"body": text, "preview_url": False}}, reply_to)
            text, reply_to = "👆", None
        used: set[str] = set()
        inter = {"type": "button", "body": {"text": text},
                 "action": {"buttons": [{"type": "reply", "reply": {"id": b.data[:BUTTON_ID_MAX],
                                                                    "title": _title(b.label, used)}}
                                        for b in flat]}}
        sent = await self._message(chat, {"type": "interactive", "interactive": inter}, reply_to)
        return first or sent

    async def _upload(self, path: Path, mime: str) -> str:
        size = path.stat().st_size
        if size > UPLOAD_MAX:
            raise ChannelError(f"{path.name} is too big for WhatsApp ({size // 1048576} MB)", "too_big")
        data = await asyncio.to_thread(path.read_bytes)
        got = await self._api("POST", f"{self._phone_id()}/media", data={"messaging_product": "whatsapp", "type": mime},
                              files={"file": (path.name, data, mime)})
        mid = str(got.get("id") or "")
        if not mid:
            raise ChannelError("WhatsApp did not accept the file", "refused")
        return mid

    async def _send_file_cloud(self, chat: str, path: Path, caption: str, voice: bool,
                               reply_to: str | None) -> Sent:
        mime = "audio/ogg" if voice else (mimetypes.guess_type(path.name)[0] or "application/octet-stream").lower()
        media = await self._upload(path, mime)
        caption = caption[:CAPTION_MAX]
        if voice or mime in CLOUD_AUDIO:
            sent = await self._message(chat, {"type": "audio", "audio": {"id": media}}, reply_to)
            if caption:                                    # audio messages take no caption
                await self._message(chat, {"type": "text", "text": {"body": caption, "preview_url": False}}, None)
            return sent
        if mime in ("image/jpeg", "image/png"):
            kind, obj = "image", {"id": media}
        elif mime in ("video/mp4", "video/3gpp"):
            kind, obj = "video", {"id": media}
        else:
            kind, obj = "document", {"id": media, "filename": path.name}
        if caption:
            obj["caption"] = caption
        return await self._message(chat, {"type": kind, kind: obj}, reply_to)

    async def _download_cloud(self, f: FileIn, dest: Path) -> Path:
        meta = await self._api("GET", str(f.ref))
        url = meta.get("url")
        if not url:
            raise ChannelError("WhatsApp did not give the file", "refused")
        mime = meta.get("mime_type") or f.mime
        if not f.name:
            dest = dest.with_name(dest.name + _ext(mime))
        try:
            n = 0
            async with self._client(timeout=120) as c, \
                    c.stream("GET", url, headers={"Authorization": f"Bearer {self._token()}"}) as r:
                if r.status_code >= 400:
                    raise ChannelError(f"WhatsApp refused the file download (HTTP {r.status_code})", "refused")
                with dest.open("wb") as out:
                    async for chunk in r.aiter_bytes():
                        n += len(chunk)
                        if n > DOWNLOAD_MAX:
                            raise ChannelError("The file is too big", "too_big")
                        out.write(chunk)
        except httpx.HTTPError as e:
            dest.unlink(missing_ok=True)
            raise ChannelError(f"WhatsApp did not answer ({type(e).__name__})", "unreachable") from None
        except BaseException:
            dest.unlink(missing_ok=True)
            raise
        self._seen = time.time()
        return dest

    # ---- Cloud API webhook -------------------------------------------------------------------
    async def on_webhook(self, method: str, headers: dict[str, str], query: dict[str, str],
                         body: bytes) -> tuple[int, Any]:
        if self.mode != "cloud":
            return 404, {"error": "no_webhook"}
        if method == "GET":
            tok = await asyncio.to_thread(self._verify_token, False)
            given = query.get("hub.verify_token") or ""
            if query.get("hub.mode") == "subscribe" and tok and hmac.compare_digest(given.encode(), tok.encode()):
                return 200, str(query.get("hub.challenge") or "")
            return 403, {"error": "forbidden"}
        secret = await asyncio.to_thread(store.secret, CID, "app_secret")
        sig = headers.get("x-hub-signature-256") or ""
        expected = "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest() if secret else ""
        if not expected or not hmac.compare_digest(sig.strip().lower().encode(), expected.encode()):
            return 401, {"error": "bad_signature"}
        try:
            payload = json.loads(body or b"{}")
        except ValueError:
            return 400, {"error": "bad_json"}
        self._seen = time.time()
        work = self._parse(payload)
        if work:
            # Meta waits a few seconds for the 200 and retries otherwise: the core works after the answer
            self.core.spawn(self._dispatch(work), "whatsapp-webhook")
        return 200, {"ok": True}

    def _fresh(self, msg_id: str) -> bool:
        if not msg_id:
            return True
        if msg_id in self._ids:
            return False
        self._ids[msg_id] = None
        while len(self._ids) > SEEN_KEEP:
            self._ids.popitem(last=False)
        return True

    def _parse(self, payload: Any) -> list[tuple[Incoming, str | None]]:
        """Webhook payload -> [(Incoming, button data or None)]. Other phone numbers of the same app are skipped."""
        out: list[tuple[Incoming, str | None]] = []
        if not isinstance(payload, dict) or payload.get("object") not in (None, "whatsapp_business_account"):
            return out
        own_pid = str((store.settings(CID)["options"] or {}).get("phone_id") or "")
        for entry in payload.get("entry") or []:
            for change in (entry or {}).get("changes") or []:
                value = (change or {}).get("value") or {}
                if not isinstance(value, dict):
                    continue
                pid = str((value.get("metadata") or {}).get("phone_number_id") or "")
                if own_pid and pid and pid != own_pid:
                    continue
                self._statuses(value.get("statuses") or [])
                names = {str(c.get("wa_id")): str((c.get("profile") or {}).get("name") or "")
                         for c in value.get("contacts") or [] if isinstance(c, dict)}
                for m in value.get("messages") or []:
                    got = self._map(m, names) if isinstance(m, dict) else None
                    if got is not None:
                        out.append(got)
        return out

    def _statuses(self, statuses: list) -> None:
        """Only failures matter: the 24 h window refusal often comes here, after Meta accepted the message."""
        for s in statuses:
            if not isinstance(s, dict) or s.get("status") != "failed":
                continue
            codes = [e.get("code") for e in s.get("errors") or [] if isinstance(e, dict)]
            self._error = WINDOW_MESSAGE if WINDOW_ERROR in codes else f"WhatsApp did not deliver a message (code {codes[:1]})"
            log.warning("whatsapp: message not delivered (%s)", codes[:3])

    def _map(self, m: dict, names: dict[str, str]) -> tuple[Incoming, str | None] | None:
        kind = m.get("type") or ""
        msg_id = str(m.get("id") or "")
        sender = str(m.get("from") or "")
        if not sender or kind in ("reaction", "system", "ephemeral") or not self._fresh(msg_id):
            return None
        ctx = m.get("context") if isinstance(m.get("context"), dict) else {}
        inc = Incoming(chat=sender, user=sender, msg_id=msg_id, user_name=names.get(sender, ""),
                       reply_to=str(ctx.get("id")) if ctx.get("id") else None, private=True)
        self._last_in[sender] = msg_id
        self._typed.pop(sender, None)                     # a new message: read mark + typing at once
        data: str | None = None
        if kind == "text":
            inc.text = str((m.get("text") or {}).get("body") or "")
        elif kind in ("image", "document", "audio", "video", "sticker"):
            media = m.get(kind) or {}
            inc.text = str(media.get("caption") or "")
            inc.files.append(FileIn(ref=str(media.get("id") or ""), name=str(media.get("filename") or ""),
                                    mime=str(media.get("mime_type") or ""),
                                    voice=kind == "audio" and bool(media.get("voice"))))
        elif kind == "interactive":
            inter = m.get("interactive") or {}
            reply = inter.get("button_reply") or inter.get("list_reply") or {}
            data = str(reply.get("id") or "") or None
            inc.text = str(reply.get("title") or "")
        elif kind == "button":                            # a quick reply of a template
            inc.text = str((m.get("button") or {}).get("text") or "")
        return inc, data

    async def _dispatch(self, work: list[tuple[Incoming, str | None]]) -> None:
        for inc, data in work:
            await self._deliver(inc, data)

    async def _deliver(self, inc: Incoming, data: str | None = None) -> None:
        """To the core, one message of a chat at a time: Meta sends each message in its own webhook call (3 photos =
        3 calls) and the bridge each in its own line; handled side by side they made several new sessions for one
        conversation and lost their order."""
        lock = self._chat_locks.setdefault(inc.chat, asyncio.Lock())
        async with lock:
            if data:
                with contextlib.suppress(Exception):
                    await self.core.button(self, inc.chat, inc.user, data, incoming=inc)
            else:
                await self.core.receive(self, inc)

    # ---- sending (both modes) ----------------------------------------------------------------
    async def send(self, chat: str, text: str, *, thread: str | None = None, reply_to: str | None = None,
                   buttons: list[list[Button]] | None = None, silent: bool = False,
                   incoming: Incoming | None = None) -> Sent | None:
        if self.mode == "web":
            res = await self._call({"cmd": "send", "to": chat, "text": text, "quoted": reply_to or ""})
            return self._sent(res, chat)
        return await self._send_cloud(chat, text, reply_to, buttons)

    async def send_file(self, chat: str, path: Path, caption: str = "", *, thread: str | None = None,
                        voice: bool = False, reply_to: str | None = None) -> Sent | None:
        path = Path(path)
        if self.mode == "web":
            mime = "audio/ogg" if voice else (mimetypes.guess_type(path.name)[0] or "application/octet-stream")
            res = await self._call({"cmd": "send_file", "to": chat, "path": str(path), "mime": mime, "name": path.name,
                                    "caption": caption[:CAPTION_MAX], "voice": voice, "quoted": reply_to or ""},
                                   timeout=180)
            return self._sent(res, chat)
        return await self._send_file_cloud(chat, path, caption, voice, reply_to)

    async def download(self, f: FileIn, dest: Path) -> Path:
        if self.mode == "web":
            if f.size > DOWNLOAD_MAX:                      # the bridge holds a file in memory in one piece
                raise ChannelError("The file is too big", "too_big")
            if not f.name:
                dest = dest.with_name(dest.name + _ext(f.mime))
            try:
                res = await self._call({"cmd": "download", "msg": str(f.ref), "path": str(dest)}, timeout=180)
            except BaseException:
                dest.unlink(missing_ok=True)
                raise
            return Path(res.get("path") or dest)
        return await self._download_cloud(f, dest)

    async def typing(self, chat: str, thread: str | None = None) -> None:
        now = time.monotonic()
        if now - self._typed.get(chat, -TYPING_EVERY) < TYPING_EVERY:
            return
        self._typed[chat] = now
        if self.mode == "web":
            if self._state == "connected":
                await self._call({"cmd": "typing", "to": chat}, timeout=10)
            return
        msg_id = self._last_in.get(chat)
        if not msg_id:
            return
        await self._api("POST", f"{self._phone_id()}/messages",
                        json={"messaging_product": "whatsapp", "status": "read", "message_id": msg_id,
                              "typing_indicator": {"type": "text"}})

    # ---- QR code mode: the Node bridge -------------------------------------------------------
    async def install(self) -> dict:
        """Install (or update) the bridge under <state>/messaging/whatsapp-web: bridge.mjs + `npm install`. Quick
        when already there. Called by start() in web mode; the API could also call it to show progress."""
        node = await node_check()
        d = web_dir()
        await asyncio.to_thread(shutil.copyfile, BRIDGE_SRC / "bridge.mjs", d / "bridge.mjs")
        if installed():
            return {"ok": True, "installed": False}
        npm = shutil.which("npm") or str(Path(node).parent / "npm")
        if not Path(npm).is_file():
            raise ChannelError("npm was not found (it comes with Node.js)", "no_npm")
        if not shutil.which("git"):
            raise ChannelError("The QR code mode needs git on the server to install its bridge (apt install git).",
                               "no_git")
        # deps.toml [whatsapp-web]: `npm ci` of the shipped lockfile (every package pinned with its integrity hash),
        # no install scripts
        for name in ("package.json", "package-lock.json"):
            await asyncio.to_thread(shutil.copyfile, BRIDGE_SRC / name, d / name)
        log.info("whatsapp: installing the QR code bridge in %s", d)
        rc, _, err = await _run(npm, "ci", "--omit=dev", "--ignore-scripts", "--no-audit", "--no-fund",
                                "--loglevel=error", cwd=d, timeout=900)
        if rc != 0 or not installed():
            (d / "package-lock.json").unlink(missing_ok=True)    # tried again at the next start
            tail = " ".join(err.strip().splitlines()[-3:])[:400]
            raise ChannelError(f"The WhatsApp bridge could not be installed (npm ci): {tail}", "install_failed")
        return {"ok": True, "installed": True}

    def forget(self) -> None:
        """The app is removed (Settings -> Messaging -> Remove): the linked-device login goes with it (the bridge's
        node_modules stay, deps.toml [whatsapp-web])."""
        shutil.rmtree(web_dir() / "auth", ignore_errors=True)

    def _auth_dir(self) -> Path:
        p = web_dir() / "auth"
        p.mkdir(parents=True, exist_ok=True)
        with contextlib.suppress(OSError):
            p.chmod(0o700)
        return p

    async def _spawn(self) -> Any:
        """The bridge process (tests replace this with a fake one)."""
        node = _node() or "node"
        d = web_dir()
        return await asyncio.create_subprocess_exec(node, str(d / "bridge.mjs"), str(self._auth_dir()), cwd=str(d),
                                                    stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                                                    stderr=asyncio.subprocess.PIPE, env=_child_env(), limit=2 ** 22)

    def _set_state(self, state: str, error: str | None = None) -> None:
        self._state = state
        if error is not None:
            self._error = error
        bus.invalidate("messaging")

    async def _web_loop(self) -> None:
        delay = 1.0
        while not self._stopping:
            try:
                if not installed():
                    self._set_state("installing")
                await self.install()
            except ChannelError as e:
                self._set_state("error", str(e))
                log.warning("whatsapp: %s", e)
                return                                     # fixed by the user, then Restart / setup again
            started = time.monotonic()
            try:
                reason = await self._bridge_once()
            except Exception as e:  # noqa: BLE001 - one bad line never ends the reconnect loop
                log.exception("whatsapp: QR code bridge failed")
                self._set_state("starting", f"The bridge failed: {type(e).__name__}")
                reason = "exited"
            if self._stopping:
                return
            if reason == "logged_out":
                # unlinked from the phone: forget the credentials, a new QR code at the next start
                await asyncio.to_thread(shutil.rmtree, web_dir() / "auth", True)
                self._qr = ""
                self._set_state("logged_out", "Unlinked from the phone: restart WhatsApp in Settings to get a new QR code")
                return
            if time.monotonic() - started > 120:
                delay = 1.0
            await asyncio.sleep(0.2 if reason == "restart" else delay)
            delay = min(delay * 2, BACKOFF_MAX)

    async def _bridge_once(self) -> str:
        """Run the bridge until it exits; returns why ("logged_out", "restart", "closed", "exited")."""
        try:
            proc = await self._spawn()
        except OSError as e:
            self._set_state("error", f"The bridge did not start: {e}")
            return "exited"
        self._proc = proc
        self._stderr.clear()
        reason = "exited"
        err_task = self.core.spawn(self._drain(proc), "whatsapp-web-stderr") if getattr(proc, "stderr", None) else None
        try:
            while True:
                line = await proc.stdout.readline()
                if not line:
                    break
                got = await self._on_line(line)
                if got:
                    reason = got
        finally:
            self._proc = None
            for fut in self._calls.values():
                if not fut.done():
                    fut.set_exception(ChannelError("WhatsApp (QR) is not connected", "not_connected"))
            self._calls.clear()
            await self._kill(proc)
            if err_task is not None:
                with contextlib.suppress(Exception):      # its last lines say why Node stopped
                    await asyncio.wait_for(err_task, 1)
            if self._state in ("connected", "starting", "waiting_qr", "installing") and not self._stopping:
                why = " ".join(self._stderr)[-300:] if reason == "exited" else ""
                self._set_state("starting", f"The bridge stopped: {why}" if why else None)
        return reason

    async def _drain(self, proc: Any) -> None:
        while True:
            line = await proc.stderr.readline()
            if not line:
                return
            text = line.decode(errors="replace").rstrip()[:300]
            if text:
                self._stderr.append(text)
            log.debug("whatsapp bridge: %s", text)

    async def _kill(self, proc: Any = None) -> None:
        proc = proc or self._proc
        if proc is None or getattr(proc, "returncode", 0) is not None:
            return
        with contextlib.suppress(Exception):
            proc.stdin.close()
        try:
            await asyncio.wait_for(proc.wait(), 3)
        except Exception:  # noqa: BLE001
            with contextlib.suppress(ProcessLookupError):
                proc.kill()

    async def _on_line(self, line: bytes) -> str | None:
        try:
            ev = json.loads(line)
        except ValueError:
            return None                                    # not ours (a library printing to stdout)
        return await self._on_event(ev) if isinstance(ev, dict) else None

    async def _on_event(self, ev: dict) -> str | None:
        kind = ev.get("type")
        if kind == "result":
            fut = self._calls.pop(int(ev.get("id") or 0), None)
            if fut is not None and not fut.done():
                fut.set_result(ev)
        elif kind == "qr":
            self._qr = str(ev.get("qr") or "")
            self._set_state("waiting_qr", "")
        elif kind == "ready":
            await self._ready(ev)
        elif kind == "message":
            inc = self._from_bridge(ev)
            if inc is not None:
                self._seen = time.time()
                self.core.spawn(self._deliver(inc), "whatsapp-web-in")
        elif kind == "closed":
            reason = str(ev.get("reason") or "closed")
            log.info("whatsapp: QR code connection closed (%s)", reason)
            if reason == "closed":                         # banned (403), opened elsewhere (440)...: say why
                self._error = (f"WhatsApp closed the connection (code {ev.get('code') or '?'}"
                               f"{': ' + str(ev.get('error'))[:200] if ev.get('error') else ''})")
            return reason
        elif kind == "log":
            log.info("whatsapp bridge: %s", str(ev.get("msg") or "")[:300])
        return None

    async def _ready(self, ev: dict) -> None:
        """Linked: the account itself is the owner, its "Message yourself" chat the conversation with Harness."""
        self._me_user = _jid_user(ev.get("me"))
        self._lid_user = _jid_user(ev.get("lid"))
        self._me_jid = f"{self._me_user}@s.whatsapp.net"
        self._qr = ""
        self._seen = time.time()
        self._first_ready = self._first_ready or time.time()
        if self._me_user:
            await asyncio.to_thread(store.update, CID, owners=[self._me_user], home=self._me_jid,
                                    home_name="Message yourself", enabled=True)
        self._set_state("connected", "")

    def _from_bridge(self, ev: dict) -> Incoming | None:
        """A bridge "message" event -> Incoming, or None: not the self chat (privacy), sent by Harness (loops), old."""
        msg_id = str(ev.get("id") or "")
        if not msg_id or ev.get("own") or msg_id in self._own or not self._me_user:
            return None
        ts = float(ev.get("ts") or 0)
        if ts and ts < max(self._first_ready - 60, time.time() - HISTORY_SKIP):
            return None
        chat = str(ev.get("chat") or "")
        server = chat.rpartition("@")[2]
        cu = _jid_user(chat)
        if server in ("s.whatsapp.net", "lid") and cu and cu in (self._me_user, self._lid_user):
            if not ev.get("from_me"):
                return None
            user, chat_out, name = self._me_user, self._me_jid, "Me"
        else:
            return None
        if not self._fresh(msg_id):
            return None
        inc = Incoming(chat=chat_out, user=user, text=str(ev.get("text") or ""), msg_id=msg_id, user_name=name,
                       reply_to=str(ev.get("quoted") or "") or None, quote=str(ev.get("quoted_text") or ""),
                       private=True)
        media = ev.get("media")
        if isinstance(media, dict):
            inc.files.append(FileIn(ref=msg_id, name=str(media.get("name") or ""), mime=str(media.get("mime") or ""),
                                    size=int(media.get("size") or 0), voice=bool(media.get("voice"))))
        return inc

    async def _call(self, cmd: dict, timeout: float = CALL_TIMEOUT) -> dict:
        proc = self._proc
        if proc is None or self._state != "connected":
            raise ChannelError("WhatsApp (QR) is not connected", "not_connected")
        self._n += 1
        n = self._n
        fut: asyncio.Future = asyncio.get_running_loop().create_future()
        self._calls[n] = fut
        try:
            proc.stdin.write((json.dumps({**cmd, "id": n}) + "\n").encode())
            await proc.stdin.drain()
            res = await asyncio.wait_for(fut, timeout)
        except (BrokenPipeError, ConnectionResetError):
            raise ChannelError("WhatsApp (QR) is not connected", "not_connected") from None
        except TimeoutError:
            raise ChannelError("WhatsApp (QR) did not answer in time", "timeout") from None
        finally:
            self._calls.pop(n, None)
        if not res.get("ok"):
            raise ChannelError(f"WhatsApp (QR): {str(res.get('error') or 'refused')[:300]}", "refused")
        self._seen = time.time()
        return res

    def _sent(self, res: dict, chat: str) -> Sent:
        msg_id = str(res.get("msg_id") or "")
        if msg_id:
            self._own[msg_id] = None
            while len(self._own) > 2000:
                self._own.popitem(last=False)
        return Sent(msg_id, chat)


ADAPTER = WhatsAppChannel
