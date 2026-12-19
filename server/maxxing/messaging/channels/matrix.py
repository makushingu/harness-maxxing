"""Matrix: a bot account on any homeserver (matrix.org, the user's own Synapse / Conduit / Dendrite), over the
Client-Server API (/sync long polling: no public URL needed).

Setup: the homeserver (a bare domain is resolved through .well-known/matrix/client), the bot's user id and either an
access token or the account password. With a password, check() logs in once (device "Harness Maxxing"), keeps the
access token in the Keys vault and drops the password. /account/whoami confirms the account.

Receiving: /sync with a filter (room messages, reactions, members, encryption), `next_batch` kept in
<state>/messaging/matrix.json. The first sync after setup only remembers where the room history ends (no replay).
- invites: before the owner is linked, direct-message invites are joined (so the owner can send the link code); after
  linking, only invites sent by an owner. Other invites are declined.
- m.room.message -> core.receive: a room with 2 joined members is private; in a bigger room the bot answers when
  mentioned (m.mentions, its user id or display name). Reply fallbacks are stripped, m.thread gives the thread, files
  and voice notes (MSC3245) are fetched from the media repository (authenticated media, legacy fallback).
- no buttons on Matrix: the core writes a numbered choice; a reaction 1️⃣ 2️⃣… (or 👍 = 1, 👎 = 2) on a message of the
  bot answers it like the typed number.
- end-to-end encryption is not supported (it would need libolm / vodozemac): in an encrypted room the bot posts ONE
  notice asking for a room with encryption off, and ignores the room.

Session places (modes threads / mirror), option "places":
- "rooms" (default, caps.rooms): one room per session in a private space "Harness Maxxing" (an m.space room made once,
  its owners invited once). Each room: createRoom preset private_chat, name = the session label, topic = its project /
  topic and web link, NO encryption (a homeserver that forces it is detected: the room is dropped and a clear error
  says to pick "threads"), the owners invited AND join rule "restricted" to the space members (MSC3083, room v8+;
  `room_version` given when the server's default is older): Element lists the room in the space (suggested), so the
  owner joins it from the space or accepts the invite. The space key given to the core is the space's room id, the
  place id the session room's id ("!..."): send(chat=<space>, thread=<room>) posts in that room. Rename = m.room.name;
  close = the room leaves the space (m.space.child emptied), the owners are removed (Element keeps the room greyed
  with "Forget", its history readable), then the bot leaves and forgets it - no archived room lingers in the space.
  An owner leaving the room (after joining it), the bot kicked or the room deleted -> place_gone (a new room while
  the session is open). The space deleted / the bot out of it -> a new space, the places move there.
  Grouped by project (Channel.groups): a session room sits in a sub-space of the project ("🛒 acme", an m.space made
  on first use, child of "Harness Maxxing", owners invited), the report rooms in "Harness Maxxing" itself; the
  rooms stay restricted to the members of "Harness Maxxing". A room of an older version, or of a renamed project,
  moves (m.space.child / m.space.parent changed, never made again); an empty sub-space no session uses is left
  like a closed room. State: space.groups {project: sub-space}, space.parents {room: its space when not the main}.
- "threads" (caps.rooms off): one m.thread per session in the home room, hung from the intro message (place id = its
  event id "$..."). Rename / close = an edit (m.replace) of that root (title / "📦 ... (archived)"); the root redacted
  by the user (seen in /sync) -> place_gone.

The bot sends HTML (org.matrix.custom.html, the Telegram subset) with a plain body; replies use m.in_reply_to,
threads m.thread (with the reply fallback for clients without threads). M_LIMIT_EXCEEDED waits retry_after_ms (a few
times at most). The access token only goes to the homeserver and never appears in errors or logs.
"""
from __future__ import annotations

import asyncio
import contextlib
import html as htmllib
import json
import logging
import mimetypes
import re
import time
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlsplit

import httpx

from .. import net, store
from ..base import Button, Caps, Channel, ChannelError, Field, FileIn, Incoming, Sent, without_project

log = logging.getLogger("maxxing.messaging")

CID = "matrix"
DEVICE_NAME = "Harness Maxxing"
SYNC_TIMEOUT_MS = 30000
DOWNLOAD_MAX = 200 * 1024 * 1024
BACKOFF_MAX = 120.0
RATE_TRIES = 4                     # M_LIMIT_EXCEEDED: retries of one request
RATE_WAIT_MAX = 30.0               # longest wait asked by the server we accept
KEEP = 2000                        # event ids remembered (own messages, dedupe)
E2EE_KEEP = 500
_transport: httpx.AsyncBaseTransport | None = None   # tests: httpx.MockTransport
_sleep = asyncio.sleep                                # tests: no real waits

TIMELINE_TYPES = ["m.room.message", "m.reaction", "m.room.member", "m.room.encryption", "m.room.encrypted",
                  "m.room.redaction"]
STATE_TYPES = ["m.room.member", "m.room.encryption"]
E2EE_NOTICE = ("Harness Maxxing cannot read end-to-end encrypted rooms, so this room is ignored. Create a new room "
               "with encryption turned off (Element: + -> New room -> untick \"Enable end-to-end encryption\"; it "
               "cannot be turned off later), invite me there and write to me in it.")
PLACES = ("rooms", "threads")
SPACE_NAME = "Harness Maxxing"
E2EE_FORCED_FOR = 6 * 3600         # a homeserver that forces encryption: not tried again before (or a new setup)
E2EE_FORCED = ("Your Matrix homeserver turns end-to-end encryption on in every new private room, and the bot cannot "
               "read encrypted rooms: one room per session is not possible there. Choose \"threads\" in Settings -> "
               "Messaging -> Matrix -> Places (or, on your own Synapse, set encryption_enabled_by_default_for_room_type "
               "to off).")
GONE = ("M_FORBIDDEN", "M_NOT_FOUND", "http_404")    # in a room of ours: the bot is no longer in it / it is gone
_USER_ID = re.compile(r"^@[^:\s]+:[^\s/]+$")
_MXC = re.compile(r"^mxc://([A-Za-z0-9.\-:\[\]]+)/([A-Za-z0-9_\-]+)$")
_KEYCAP = re.compile("^([0-9])\ufe0f?\u20e3$")
_VARIANTS = re.compile("[\ufe0f\U0001F3FB-\U0001F3FF]")
_PRE = re.compile(r"(<pre>.*?</pre>)", re.S)
_FATAL = ("M_UNKNOWN_TOKEN", "M_USER_DEACTIVATED", "not_configured")


def _q(s: str) -> str:
    return quote(s, safe="")


def _filter(limit: int) -> str:
    """The /sync filter: room events we act on only, members loaded lazily, no presence / account data / receipts."""
    return json.dumps({
        "presence": {"not_types": ["*"]},
        "account_data": {"not_types": ["*"]},
        "room": {
            "timeline": {"types": TIMELINE_TYPES, "limit": limit, "lazy_load_members": True},
            "state": {"types": STATE_TYPES, "lazy_load_members": True},
            "ephemeral": {"not_types": ["*"]},
            "account_data": {"not_types": ["*"]},
        },
    }, separators=(",", ":"))


def _normalize(hs: str) -> str:
    hs = (hs or "").strip().rstrip("/")
    if hs and "://" not in hs:
        hs = "https://" + hs
    return hs


def _formatted(html: str) -> str:
    """The Telegram HTML subset -> Matrix formatted_body: line breaks as <br/> (outside <pre>)."""
    parts = _PRE.split(html or "")
    return "".join(p if p.startswith("<pre>") else p.replace("\n", "<br/>") for p in parts)


def _plain(html: str) -> str:
    """The plain `body` that goes with the HTML: tags removed, links written out, entities unescaped."""
    def link(m: re.Match) -> str:
        url, text = htmllib.unescape(m.group(1)), re.sub(r"<[^>]+>", "", m.group(2))
        return text if htmllib.unescape(text).strip() == url.strip() else f"{text} ({url})"
    text = re.sub(r"<br\s*/?>", "\n", html or "", flags=re.I)
    text = re.sub(r'<a\s+href="([^"]*)"[^>]*>(.*?)</a>', link, text, flags=re.S | re.I)
    text = re.sub(r"<[^>]+>", "", text)
    return htmllib.unescape(text)


def _html(msgtype: str, html: str) -> dict[str, Any]:
    return {"msgtype": msgtype, "body": _plain(html) or " ", "format": "org.matrix.custom.html",
            "formatted_body": _formatted(html)}


def _strip_fallback(body: str) -> tuple[str, str]:
    """A reply's body starts with the quoted message ("> " lines, a blank line): (text, quoted text)."""
    lines = (body or "").split("\n")
    k = 0
    while k < len(lines) and (lines[k].startswith("> ") or lines[k] == ">"):
        k += 1
    if not k or (k < len(lines) and lines[k].strip()):
        return body, ""
    quoted = "\n".join(ln[2:] for ln in lines[:k])
    quoted = re.sub(r"^\*?\s*<@[^>]+>\s*", "", quoted)
    return "\n".join(lines[k + 1:]), quoted


def _choice_of(key: str) -> str:
    """A reaction -> the number of a numbered choice ("" when it is not one)."""
    key = (key or "").strip()
    m = _KEYCAP.match(key)
    if m and m.group(1) != "0":
        return m.group(1)
    if key == "🔟":
        return "10"
    base = _VARIANTS.sub("", key)
    return {"👍": "1", "👎": "2"}.get(base, "")


def _friendly(code: str, msg: str) -> str:
    if code == "M_UNKNOWN_TOKEN":
        return "The homeserver refused the access token (expired or logged out): paste a new one or the password."
    if code == "M_FORBIDDEN" and "password" in msg.lower():
        return "Wrong user id or password."
    if code == "M_USER_DEACTIVATED":
        return "This Matrix account is deactivated."
    return f"Matrix: {msg or code}"


def _body(resp: httpx.Response) -> dict:
    data = net.json_of(resp, {})
    return data if isinstance(data, dict) else {}


def _rate_wait(resp: httpx.Response) -> float | None:
    """429 / M_LIMIT_EXCEEDED: the seconds the homeserver asks to wait (retry_after_ms, Retry-After), else None."""
    if resp.status_code < 400:
        return None
    data = _body(resp)
    if resp.status_code != 429 and data.get("errcode") != "M_LIMIT_EXCEEDED":
        return None
    try:
        wait = float(data.get("retry_after_ms") or 0) / 1000
    except (TypeError, ValueError):
        wait = 0.0
    return max(wait or net.retry_after(resp), 0.1)


def _caps(rooms: bool) -> Caps:
    # max_chars: an event is 65536 bytes at most, and carries the text twice (body + formatted_body), up to 3 bytes
    # per character (CJK) or 5 (a line break as <br/>): 8000 keeps a long answer in Chinese under the limit
    return Caps(threads=True, rooms=rooms, edit=True, buttons=0, reply=True, typing=True, max_chars=8000,
                max_file_mb=50, voice_out=True, markdown="html")


CAPS_ROOMS, CAPS_THREADS = _caps(True), _caps(False)


def _places() -> str:
    got = str((store.settings(CID)["options"] or {}).get("places") or "")
    return got if got in PLACES else PLACES[0]


class _PlaceCaps:
    """`caps` follow the "places" option (rooms or threads). Read on the class (api/messaging.py), the default (rooms).
    A plain descriptor without __set__: tests may still assign `ch.caps`."""

    def __get__(self, obj: Any, owner: Any = None) -> Caps:
        return CAPS_THREADS if obj is not None and _places() == "threads" else CAPS_ROOMS


def _is_room(place: str | None) -> bool:
    """A place of the "rooms" kind is a room id ("!..."); a thread is an event id ("$...")."""
    return bool(place) and str(place).startswith("!")


class MatrixChannel(Channel):
    id = CID
    name = "Matrix"
    docs = "messaging.md#matrix"
    caps = _PlaceCaps()                                    # type: ignore[assignment]

    @property
    def place_kind(self) -> str:                           # type: ignore[override]
        return _places()

    def __init__(self, core: Any):
        super().__init__(core)
        self._http: httpx.AsyncClient | None = None
        self._task: asyncio.Task | None = None
        self._stopping = False
        self._synced = False
        self._error = ""
        self._seen_at = 0.0
        self._base = ""
        self._since: str | None = None                # next_batch, read from the store once
        self._damaged = ""                            # matrix.json cannot be written (StateUnreadable)
        self._txn = 0
        self.me = ""
        self.my_name = ""
        self._rooms: dict[str, dict] = {}             # room -> {"count": int | None, "enc": bool, "names": {}}
        self._noticed: set[str] = set()               # encrypted rooms already handled (notice sent or known)
        self._mine = net.Lru(KEEP)                    # event id -> msgtype of the messages we sent
        self._seen = net.Lru(KEEP)
        self._thread_last = net.Lru(KEEP)             # (room, thread) -> last event
        self._order = net.Serial(self.spawn)          # each room's syncs handled in order
        self._place_rooms: dict[str, str] = {}        # session room -> its space (mode rooms; filled on demand)
        self._closing = net.Lru(KEEP)                 # rooms we close / drop ourselves: their "leave" is no news
        self._room_of = net.Lru(KEEP)                 # event id -> room (react() is given the space as chat)
        self._space_lock = asyncio.Lock()
        self._versions: tuple[str | None, bool] | None = None   # (room_version to ask, restricted possible)
        self._backoff = net.Backoff(cap=BACKOFF_MAX)

    # ---- setup -------------------------------------------------------------------------------
    @classmethod
    def fields(cls) -> list[Field]:
        return [
            Field("homeserver", "Homeserver", placeholder="https://matrix.org",
                  help="The address of the bot account's server (matrix.org, or your own: a bare domain works)."),
            Field("user_id", "Bot user id", placeholder="@harness-bot:matrix.org",
                  help="The full Matrix id of the account the bot uses (create a separate account for it)."),
            Field("token", "Access token", secret=True, kind="password", required=False, placeholder="syt_…",
                  help="Element (signed in as the bot): Settings -> Help & About -> Access token. Or leave it empty "
                       "and give the password."),
            Field("password", "Password", secret=True, kind="password", required=False,
                  help="Used once to sign in (device \"Harness Maxxing\"); only the resulting token is kept."),
            Field("places", "Places", kind="select", options=list(PLACES), required=False,
                  help="Modes threads / mirror: \"rooms\" = one room per session in a private space \"Harness "
                       "Maxxing\"; \"threads\" = one thread per session in your conversation with the bot."),
        ]

    async def check(self, values: dict[str, str]) -> dict:
        """Resolve the homeserver, sign in with the password when there is no (working) token, then whoami. The
        token of a password sign-in is written into `values` (the setup flow stores it) and into the vault; the
        password is dropped."""
        hs = _normalize(values.get("homeserver") or "")
        user = (values.get("user_id") or "").strip()
        token = (values.get("token") or "").strip()
        password = values.get("password") or ""
        try:
            ok = hs.startswith(("https://", "http://")) and bool(urlsplit(hs).hostname) and urlsplit(hs).port != 0
        except ValueError:                                 # "host:abc" (not a port) would end as a 502 "unreachable"
            ok = False
        if not ok:
            raise ChannelError("The homeserver is an address like https://matrix.org", "bad_homeserver")
        if not _USER_ID.match(user):
            raise ChannelError("The bot user id looks like @name:server (for example @harness-bot:matrix.org)",
                               "bad_user")
        if not token and not password:
            raise ChannelError("Give the bot's access token or its password", "missing")
        base = await self._discover(hs)
        try:
            await self._call("GET", "/_matrix/client/versions", base=base, auth=False)
        except ChannelError as e:
            if e.code == "network":
                raise
            raise ChannelError(f"{base} does not answer like a Matrix homeserver ({e.code})", "not_matrix") from None
        device = ""
        me: dict = {}
        if token:
            try:
                me = await self._call("GET", "/_matrix/client/v3/account/whoami", base=base, token=token)
            except ChannelError as e:
                if e.code != "M_UNKNOWN_TOKEN" or not password:
                    raise ChannelError(_friendly(e.code, str(e)), e.code) from None
                token = ""
        if not token:
            try:
                got = await self._call("POST", "/_matrix/client/v3/login", base=base, auth=False, body={
                    "type": "m.login.password", "identifier": {"type": "m.id.user", "user": user},
                    "password": password, "initial_device_display_name": DEVICE_NAME})
            except ChannelError as e:
                raise ChannelError(_friendly(e.code, str(e)), e.code) from None
            token, device = str(got.get("access_token") or ""), str(got.get("device_id") or "")
            if not token:
                raise ChannelError("Matrix: the sign-in gave no access token", "no_token")
            me = await self._call("GET", "/_matrix/client/v3/account/whoami", base=base, token=token)
        who = str(me.get("user_id") or "")
        if who.lower() != user.lower():
            raise ChannelError(f"This token belongs to {who or 'another account'}, not {user}", "wrong_user")
        device = device or str(me.get("device_id") or "")
        values["token"], values["password"] = token, ""     # stored by the setup flow (declared secret fields)
        values["homeserver"] = hs

        def keep(d: dict) -> None:
            if d.get("account") != who:
                for k in ("since", "e2ee", "space"):
                    d.pop(k, None)
            d.pop("e2ee_forced", None)                    # a new setup tries the rooms again
            d.update({"account": who, "hs": hs, "base": base, "device_id": device})

        def save() -> None:
            store.set_secret(CID, "token", token)
            store.set_secret(CID, "password", None)
            store.change(CID, keep)
        await asyncio.to_thread(save)
        self._since, self._base = None, ""
        name = await self._display_name(who, base=base, token=token)
        return {"name": f"{name} ({who})" if name else who, "user_id": who, "device_id": device, "homeserver": base}

    def setup_info(self) -> dict:
        return {"steps": [
            ("Create a separate Matrix account for the bot (app.element.io -> Create account, on matrix.org or your "
             "own server)."),
            ("Give its homeserver, its user id (@name:server) and its password (or an access token: Element -> "
             "Settings -> Help & About), then save."),
            ("From your own account, start a direct message with the bot (end-to-end encryption off) and send it the "
             "link code."),
            "In a group room: invite the bot (after linking, only your invites are accepted) and mention it.",
        ]}

    # ---- Client-Server API -------------------------------------------------------------------
    def _client(self) -> httpx.AsyncClient:
        if self._http is None or self._http.is_closed:
            self._http = httpx.AsyncClient(transport=_transport, timeout=httpx.Timeout(30.0, connect=10.0))
        return self._http

    def _token(self) -> str:
        tok = store.secret(CID, "token")
        if not tok:
            raise ChannelError("Matrix is not set up (no access token)", "not_configured")
        return tok

    async def _discover(self, hs: str) -> str:
        """.well-known/matrix/client of a bare server address (matrix.org -> matrix-client.matrix.org)."""
        parts = urlsplit(hs)
        if parts.path not in ("", "/"):
            return hs
        try:
            r = await self._client().get(f"{parts.scheme}://{parts.netloc}/.well-known/matrix/client",
                                         timeout=httpx.Timeout(10.0), follow_redirects=True)
        except httpx.HTTPError:
            return hs
        got = _body(r).get("m.homeserver") if r.status_code == 200 else None
        url = (got.get("base_url") if isinstance(got, dict) else "") or ""      # a malformed well-known: ignored
        url = str(url).strip().rstrip("/")
        if url.startswith("https://") or (url.startswith("http://") and parts.scheme == "http"):
            return url
        return hs

    async def base(self) -> str:
        if not self._base:
            st = await asyncio.to_thread(store.load, CID)
            hs = _normalize(store.settings(CID)["options"].get("homeserver") or "")
            if st.get("base") and st.get("hs") == hs:
                self._base = str(st["base"])
            elif hs:
                self._base = await self._discover(hs)
                await asyncio.to_thread(self._save, lambda d: d.update({"hs": hs, "base": self._base}))
            else:
                raise ChannelError("Matrix is not set up (no homeserver)", "not_configured")
        return self._base

    async def _call(self, method: str, path: str, *, body: Any = None, params: dict | None = None,
                    content: bytes | None = None, headers: dict | None = None, base: str | None = None,
                    token: str | None = None, auth: bool = True, timeout: float | None = None) -> dict:
        """One request. A Matrix error -> ChannelError(code = errcode); M_LIMIT_EXCEEDED / 429 waits retry_after_ms
        (RATE_TRIES times at most); network errors -> code "network"."""
        url = (base or await self.base()) + path
        hdrs = dict(headers or {})
        if auth:
            hdrs["Authorization"] = f"Bearer {token or self._token()}"
        resp = await net.request(self._client(), method, url, who="Matrix homeserver", tries=RATE_TRIES,
                                 max_wait=RATE_WAIT_MAX, limited=_rate_wait, sleep=_sleep, json=body, params=params,
                                 content=content, headers=hdrs, timeout=httpx.Timeout(timeout or 30.0, connect=10.0))
        wait = _rate_wait(resp)
        if wait is not None:
            err = ChannelError("Matrix: rate limited", "M_LIMIT_EXCEEDED")
            err.retry_after = wait                        # type: ignore[attr-defined] - the sync loop waits that long
            raise err
        data = _body(resp)
        if resp.status_code >= 400 or data.get("errcode"):
            code = str(data.get("errcode") or f"http_{resp.status_code}")
            raise ChannelError(f"Matrix: {str(data.get('error') or code)[:300]}", code)
        self._seen_at = time.time()
        return data

    def _txn_id(self) -> str:
        self._txn += 1
        return f"hm{time.time_ns()}{self._txn}"

    async def _put_event(self, room: str, etype: str, content: dict) -> str:
        data = await self._call("PUT", f"/_matrix/client/v3/rooms/{_q(room)}/send/{etype}/{self._txn_id()}",
                                body=content)
        return str(data.get("event_id") or "")

    async def _display_name(self, who: str, **kw: Any) -> str:
        with contextlib.suppress(ChannelError):
            return str((await self._call("GET", f"/_matrix/client/v3/profile/{_q(who)}/displayname", **kw))
                       .get("displayname") or "")
        return ""

    # ---- lifecycle ---------------------------------------------------------------------------
    async def start(self) -> None:
        self._stopping = False
        self._task = self.spawn(net.reconnect(self._once, stopping=lambda: self._stopping, backoff=self._backoff,
                                              on_error=self._failed, sleep=_sleep), "msg-matrix")

    async def stop(self) -> None:
        self._stopping = True
        if self._task is not None and not self._task.done():
            self._task.cancel()
            with contextlib.suppress(BaseException):
                await self._task
        self._task = None
        self._synced = False
        if self._http is not None:
            with contextlib.suppress(Exception):
                await self._http.aclose()
            self._http = None

    def _save(self, fn: Any) -> Any:
        """store.change that never stops receiving: with a damaged matrix.json (kept as it is) the values stay in
        memory, None is returned and the health names the file until a write works again."""
        try:
            out = store.change(CID, fn)
        except store.StateUnreadable as e:
            self._damaged = str(e)
            return None
        self._damaged = ""
        return out

    def health(self) -> dict:
        return {"ok": self._synced and not self._error, "error": self._error, "seen": self._seen_at}

    async def identify(self) -> None:
        me = await self._call("GET", "/_matrix/client/v3/account/whoami")
        self.me = str(me.get("user_id") or "")
        self.my_name = await self._display_name(self.me)

    async def sync_once(self) -> dict:
        """One /sync (the first one after setup: no wait, only where the history ends)."""
        if self._since is None:
            self._since = str((await asyncio.to_thread(store.load, CID)).get("since") or "")
        since = self._since
        params: dict[str, Any] = {"filter": _filter(50 if since else 1), "timeout": SYNC_TIMEOUT_MS if since else 0}
        if since:
            params["since"] = since
        data = await self._call("GET", "/_matrix/client/v3/sync", params=params,
                                timeout=SYNC_TIMEOUT_MS / 1000 + 30)
        nb = str(data.get("next_batch") or "")
        if nb and nb != since:
            await asyncio.to_thread(self._save, lambda d: d.__setitem__("since", nb))
            self._since = nb                              # kept in memory when matrix.json cannot be written
        self._synced, self._error = True, self._damaged
        return {"data": data, "first": not since}

    async def _once(self) -> str:
        """One sync, handed over in the background (rooms stay in order): the next sync starts at once."""
        if not self.me:
            await self.identify()
        got = await self.sync_once()
        self.spawn(self.handle_sync(got["data"], first=got["first"]), "msg-matrix-in")
        self._backoff.reset()
        return "again"

    def _failed(self, e: BaseException) -> bool:
        """The sync failed: True (stop) when the user must act (token refused...)."""
        self._synced = False
        code = getattr(e, "code", "")
        if isinstance(e, ChannelError) and code in _FATAL:
            self._error = _friendly(code, str(e)) + " (Settings -> Messaging -> Matrix)"
            log.warning("messaging matrix: %s", self._error)
            return True
        self._error = str(e) if isinstance(e, ChannelError) else f"connection lost ({type(e).__name__})"
        log.info("messaging matrix: %s", self._error)
        self._backoff.floor(min(float(getattr(e, "retry_after", 0) or 0), 3600.0))   # the homeserver's pause
        return False

    # ---- incoming ----------------------------------------------------------------------------
    def _room(self, room: str) -> dict:
        return self._rooms.setdefault(room, {"count": None, "enc": False, "names": {}})

    async def handle_sync(self, data: dict, first: bool = False) -> None:
        """One /sync answer: invites, room state, then each room's events in order (never raises)."""
        try:
            if not self.me:
                await self.identify()
            rooms = data.get("rooms") if isinstance(data.get("rooms"), dict) else {}
            jobs = [self._order.run(room, self._joined(room, r, first), "msg-matrix-room")
                    for room, r in (rooms.get("join") or {}).items() if isinstance(r, dict)]
            for room, r in (rooms.get("invite") or {}).items():
                with contextlib.suppress(Exception):
                    await self._invite(room, r if isinstance(r, dict) else {})
            for res in await asyncio.gather(*jobs, return_exceptions=True):
                if isinstance(res, Exception):
                    log.warning("messaging matrix: room not handled (%s)", type(res).__name__)
            for room in (rooms.get("leave") or {}):
                self._rooms.pop(room, None)
                self._noticed.discard(room)
                if not first:
                    with contextlib.suppress(Exception):
                        await self._left(room)
        except Exception:  # noqa: BLE001
            log.exception("messaging matrix: sync not handled")

    async def _invite(self, room: str, r: dict) -> None:
        events = ((r.get("invite_state") or {}).get("events")) or []
        inv = next((e for e in events if isinstance(e, dict) and e.get("type") == "m.room.member"
                    and e.get("state_key") == self.me and (e.get("content") or {}).get("membership") == "invite"), None)
        if inv is None:
            return
        sender = str(inv.get("sender") or "")
        owners = store.settings(CID)["owners"]
        ok = (sender in owners) if owners else bool((inv.get("content") or {}).get("is_direct"))
        path = f"/_matrix/client/v3/rooms/{_q(room)}/" + ("join" if ok else "leave")
        await self._call("POST", path, body={})
        log.info("messaging matrix: invite %s", "accepted" if ok else "declined")

    async def _joined(self, room: str, r: dict, first: bool) -> None:
        info = self._room(room)
        summary = r.get("summary") or {}
        if isinstance(summary.get("m.joined_member_count"), int):
            info["count"] = summary["m.joined_member_count"]
        timeline = [ev for ev in ((r.get("timeline") or {}).get("events")) or [] if isinstance(ev, dict)]
        enc_now = False
        for ev in [*((r.get("state") or {}).get("events") or []), *(e for e in timeline if "state_key" in e)]:
            if isinstance(ev, dict):
                enc_now |= self._state(room, ev, summary)
        if first:
            return
        for ev in timeline:                                # an owner leaving a session room (mode rooms)
            if ev.get("type") == "m.room.member" and "state_key" in ev:
                await self._member(room, ev)
        if room in self._closing:
            return
        if room not in self._noticed and (enc_now or any(e.get("type") == "m.room.encrypted" for e in timeline)):
            await self._e2ee_notice(room)
        if info["enc"]:
            return
        for ev in timeline:
            eid = str(ev.get("event_id") or "")
            if "state_key" in ev or not eid or not self._seen.first(eid):
                continue
            try:
                await self._event(room, ev)
            except Exception:  # noqa: BLE001 - one event never stops the others
                log.exception("messaging matrix: event not handled")

    def _state(self, room: str, ev: dict, summary: dict) -> bool:
        """A state event: encryption (True when it turns on), members (names, count)."""
        info = self._room(room)
        if ev.get("type") == "m.room.encryption":
            was, info["enc"] = info["enc"], True
            return not was
        if ev.get("type") == "m.room.member":
            c = ev.get("content")
            c = c if isinstance(c, dict) else {}
            uid = str(ev.get("state_key") or "")
            if c.get("displayname"):
                info["names"][uid] = str(c["displayname"])
            if not isinstance(summary.get("m.joined_member_count"), int):
                info["count"] = None                       # asked again when needed
        return False

    async def _e2ee_notice(self, room: str) -> None:
        """Once per room ever (the list of rooms told survives restarts)."""
        self._room(room)["enc"] = True
        self._noticed.add(room)

        def note(d: dict) -> bool:
            done = d.get("e2ee") or []
            if room in done:
                return False
            d["e2ee"] = (done + [room])[-E2EE_KEEP:]
            return True
        if not await asyncio.to_thread(self._save, note):  # matrix.json damaged: no notice (not one per sync)
            return
        with contextlib.suppress(ChannelError):
            await self._put_event(room, "m.room.message", {"msgtype": "m.notice", "body": E2EE_NOTICE,
                                                           "m.mentions": {}})

    async def _members(self, room: str) -> int:
        info = self._room(room)
        if info["count"] is None:
            try:
                got = await self._call("GET", f"/_matrix/client/v3/rooms/{_q(room)}/joined_members")
                joined = got.get("joined") or {}
                info["count"] = len(joined)
                for uid, m in joined.items():
                    if isinstance(m, dict) and m.get("display_name"):
                        info["names"].setdefault(uid, str(m["display_name"]))
            except ChannelError:
                return 0
        return int(info["count"] or 0)

    async def _event(self, room: str, ev: dict) -> None:
        sender = str(ev.get("sender") or "")
        if not sender or sender == self.me:
            return
        if ev.get("type") == "m.reaction":
            await self._reaction(room, ev)
            return
        if ev.get("type") == "m.room.redaction":
            await self._redaction(room, ev)
            return
        if ev.get("type") != "m.room.message":
            return
        inc = await self.incoming(room, ev)
        if inc is not None:
            await self.core.receive(self, inc)

    async def incoming(self, room: str, ev: dict) -> Incoming | None:
        """An m.room.message -> Incoming (None: an edit, a redacted or unsupported message)."""
        c = ev.get("content") if isinstance(ev.get("content"), dict) else {}
        rel = c.get("m.relates_to") if isinstance(c.get("m.relates_to"), dict) else {}
        if rel.get("rel_type") == "m.replace" or not c.get("msgtype"):
            return None
        sender, eid = str(ev.get("sender") or ""), str(ev.get("event_id") or "")
        reply = str((rel.get("m.in_reply_to") or {}).get("event_id") or "") or None
        thread = str(rel.get("event_id") or "") if rel.get("rel_type") == "m.thread" else None
        if thread and rel.get("is_falling_back"):
            reply = thread
        if thread:
            self._thread_last.put((room, thread), eid)
        body, fbody = str(c.get("body") or ""), str(c.get("formatted_body") or "")
        quoted = ""
        if reply and not rel.get("is_falling_back"):
            body, quoted = _strip_fallback(body)
            fbody = re.sub(r"<mx-reply>.*?</mx-reply>", "", fbody, flags=re.S)
        mtype = c.get("msgtype")
        files: list[FileIn] = []
        if mtype in ("m.image", "m.file", "m.audio", "m.video"):
            url = str(c.get("url") or "")
            if not _MXC.match(url):
                return None                              # an encrypted file (content.file) or nothing
            meta = c.get("info") if isinstance(c.get("info"), dict) else {}
            name = str(c.get("filename") or body or "")
            voice = mtype == "m.audio" and ("org.matrix.msc3245.voice" in c or "org.matrix.msc1767.audio" in c)
            files.append(FileIn(ref=url, name=name, mime=str(meta.get("mimetype") or ""),
                                size=int(meta.get("size") or 0), voice=voice))
            body = body if c.get("filename") and body != c.get("filename") else ""
        elif mtype not in ("m.text", "m.notice", "m.emote"):
            return None
        if eid:
            self._room_of.put(eid, room)
        space = await self._place_space(room)
        if space:                                          # a session room: its space + the room, no mention needed
            if mtype == "m.emote":
                body = f"* {body}"
            return Incoming(chat=space, user=sender, text=body.strip(), msg_id=eid,
                            user_name=self._room(room)["names"].get(sender, ""), thread=room,
                            reply_to=None if reply == thread else reply, quote=quoted, files=files, private=False,
                            mentioned=True)
        count = await self._members(room)
        private = count == 2
        info = self._room(room)
        mentions = c.get("m.mentions") if isinstance(c.get("m.mentions"), dict) else {}
        mentioned = private or self.me in (mentions.get("user_ids") or [])
        if self.me and (self.me in body or self.me in fbody):
            mentioned = True
            body = body.replace(self.me, "")
        name = self.my_name or info["names"].get(self.me, "")
        if name and re.search(rf"(?<!\w){re.escape(name)}(?!\w)", body, re.I):
            mentioned = True
            body = re.sub(rf"^\s*{re.escape(name)}\s*[:,]?\s*", "", body, flags=re.I)
        if mtype == "m.emote":
            body = f"* {body}"
        return Incoming(chat=room, user=sender, text=body.strip(), msg_id=eid,
                        user_name=info["names"].get(sender, ""), thread=thread, reply_to=reply, quote=quoted,
                        files=files, private=private, mentioned=mentioned)

    async def _reaction(self, room: str, ev: dict) -> None:
        """A numbered reaction on one of our messages answers the numbered choice."""
        rel = (ev.get("content") or {}).get("m.relates_to") or {}
        if rel.get("rel_type") != "m.annotation":
            return
        n = _choice_of(str(rel.get("key") or ""))
        target = str(rel.get("event_id") or "")
        if not n or not target:
            return
        if target not in self._mine:
            try:
                got = await self._call("GET", f"/_matrix/client/v3/rooms/{_q(room)}/event/{_q(target)}")
            except ChannelError:
                return
            if got.get("sender") != self.me:
                return
        sender = str(ev.get("sender") or "")
        space = await self._place_space(room)
        await self.core.receive(self, Incoming(
            chat=space or room, user=sender, text=n, msg_id=str(ev.get("event_id") or ""),
            user_name=self._room(room)["names"].get(sender, ""), thread=room if space else None,
            private=False if space else await self._members(room) == 2, mentioned=True))

    # ---- session places seen from /sync -------------------------------------------------------
    async def _place_space(self, room: str) -> str | None:
        """The space of a session room (mode rooms), None for any other room. Read from the core's store once, then
        cached (new_thread fills it too)."""
        if not _is_room(room):
            return None
        if room in self._place_rooms:
            return self._place_rooms[room]
        d = await asyncio.to_thread(store.load, CID)
        got = store.place_of(CID, room, d)
        if got is None:
            return None
        t = store.thread_of(CID, got[1], d) if got[0] == "session" else store.special(CID, got[1], d)
        space = str((t or {}).get("chat") or "")
        if space:
            self._place_rooms[room] = space
        return space or None

    def _place_gone(self, place: str) -> None:
        sync = getattr(self.core, "sync", None)
        if sync is not None:
            self.spawn(sync.place_gone(self.id, place), "msg-matrix-gone")

    async def _left(self, room: str) -> None:
        """The bot is out of a room (kicked, the room deleted, or it left): our space -> made again on next use; a
        session room -> place_gone. Rooms we closed ourselves are no news."""
        if room in self._closing:
            return
        st = await asyncio.to_thread(store.load, CID)
        if (st.get("space") or {}).get("room") == room:
            log.info("messaging matrix: the space is gone, a new one will be made")
            await asyncio.to_thread(store.change, CID, lambda d: d.pop("space", None))
            return
        if await self._place_space(room):
            self._place_rooms.pop(room, None)
            self._closing.put(room)
            self._place_gone(room)
            with contextlib.suppress(ChannelError):
                await self._call("POST", f"/_matrix/client/v3/rooms/{_q(room)}/forget", body={})

    async def _member(self, room: str, ev: dict) -> None:
        """An owner who had joined a session room left it (or was banned): the place is gone. A declined invite is
        not (prev membership "invite"): the owner may join from the space instead."""
        c = ev.get("content") if isinstance(ev.get("content"), dict) else {}
        prev = ((ev.get("unsigned") or {}).get("prev_content") or {}).get("membership")
        who = str(ev.get("state_key") or "")
        if c.get("membership") not in ("leave", "ban") or prev != "join" or room in self._closing:
            return
        owners = store.settings(CID)["owners"]
        if who not in owners or not await self._place_space(room):
            return
        try:
            joined = (await self._call("GET", f"/_matrix/client/v3/rooms/{_q(room)}/joined_members")).get("joined")
        except ChannelError:
            joined = {}
        if any(o in (joined or {}) for o in owners):      # another owner is still there
            return
        space = self._place_rooms.pop(room, "")
        self._closing.put(room)
        self._place_gone(room)
        with contextlib.suppress(ChannelError):           # the bot does not stay alone in it
            await self._drop_room(space, room, kick=[])

    async def _redaction(self, room: str, ev: dict) -> None:
        """Mode threads: the root of a session thread deleted by the user -> place_gone."""
        target = str(ev.get("redacts") or (ev.get("content") or {}).get("redacts") or "")
        if not target.startswith("$"):
            return
        d = await asyncio.to_thread(store.load, CID)
        got = store.place_of(CID, target, d)
        if got is None:
            return
        t = store.thread_of(CID, got[1], d) if got[0] == "session" else store.special(CID, got[1], d)
        if (t or {}).get("chat") == room:
            self._place_gone(target)

    # ---- sending -----------------------------------------------------------------------------
    def _relation(self, room: str, thread: str | None, reply_to: str | None) -> dict | None:
        if thread:
            last = reply_to or self._thread_last.get((room, thread)) or thread
            return {"rel_type": "m.thread", "event_id": thread, "is_falling_back": not reply_to,
                    "m.in_reply_to": {"event_id": last}}
        if reply_to:
            return {"m.in_reply_to": {"event_id": reply_to}}
        return None

    async def _post(self, room: str, content: dict, thread: str | None, reply_to: str | None) -> Sent:
        rel = self._relation(room, thread, reply_to)
        if rel:
            content["m.relates_to"] = rel
        eid = await self._put_event(room, "m.room.message", content)
        if eid:
            self._mine.put(eid, content.get("msgtype"))
            self._room_of.put(eid, room)
            if thread:
                self._thread_last.put((room, thread), eid)
        return Sent(eid, room, thread)

    async def send(self, chat: str, text: str, *, thread: str | None = None, reply_to: str | None = None,
                   buttons: list[list[Button]] | None = None, silent: bool = False,
                   incoming: Incoming | None = None) -> Sent | None:
        """`text` is the HTML of format.py: formatted_body + a plain body; silent = m.notice (no ping)."""
        content = _html("m.notice" if silent else "m.text", text)
        if silent:
            content["m.mentions"] = {}
        return await self._post_in(chat, content, thread, reply_to)

    async def _post_in(self, chat: str, content: dict, thread: str | None, reply_to: str | None) -> Sent:
        """Post in `chat` (thread = an m.thread root), or in a session room when `thread` is a room id: then the
        Sent keeps (space, room) for the core, and a room the bot is out of is "thread_gone"."""
        if not _is_room(thread):
            return await self._post(chat, content, thread, reply_to)
        room = str(thread)
        try:
            sent = await self._post(room, content, None, reply_to)
        except ChannelError as e:
            if e.code in GONE:
                raise ChannelError("Matrix: this session's room is gone", "thread_gone") from None
            raise
        return Sent(sent.msg_id, chat, room)

    async def edit(self, sent: Sent, text: str, buttons: list[list[Button]] | None = None) -> bool:
        new = _html(self._mine.get(sent.msg_id) or "m.text", text)
        content = {**new, "body": "* " + new["body"], "formatted_body": "* " + new["formatted_body"],
                   "m.new_content": new, "m.relates_to": {"rel_type": "m.replace", "event_id": sent.msg_id}}
        try:
            await self._put_event(str(sent.thread) if _is_room(sent.thread) else sent.chat, "m.room.message",
                                  content)
        except ChannelError as e:
            log.info("messaging matrix: edit refused (%s)", e.code)
            return False
        return True

    async def send_file(self, chat: str, path: Path, caption: str = "", *, thread: str | None = None,
                        voice: bool = False, reply_to: str | None = None) -> Sent | None:
        """Upload to the media repository, then an m.image / m.audio / m.video / m.file message."""
        size = path.stat().st_size
        if size > self.caps.max_file_mb * 1024 * 1024:
            raise ChannelError(f"{path.name} is too big for Matrix ({self.caps.max_file_mb} MB at most)", "too_big")
        mime = mimetypes.guess_type(path.name)[0] or ("audio/ogg" if voice else "application/octet-stream")
        data = await asyncio.to_thread(path.read_bytes)
        up = await self._call("POST", "/_matrix/media/v3/upload", params={"filename": path.name}, content=data,
                              headers={"Content-Type": mime}, timeout=300.0)
        uri = str(up.get("content_uri") or "")
        if not uri.startswith("mxc://"):
            raise ChannelError("Matrix: the upload gave no address", "no_upload_url")
        major = mime.split("/", 1)[0]
        mtype = "m.audio" if voice else {"image": "m.image", "audio": "m.audio", "video": "m.video"}.get(major, "m.file")
        content: dict[str, Any] = {"msgtype": mtype, "body": caption or path.name, "filename": path.name, "url": uri,
                                   "info": {"mimetype": mime, "size": size}}
        if voice:
            content["org.matrix.msc3245.voice"] = {}
            content["org.matrix.msc1767.audio"] = {}
        return await self._post_in(chat, content, thread, reply_to)

    async def download(self, f: FileIn, dest: Path) -> Path:
        """Authenticated media (/_matrix/client/v1/media/download), the legacy /_matrix/media/v3 path on servers
        without it."""
        m = _MXC.match(str(f.ref or ""))
        if not m:
            raise ChannelError("not a Matrix media address", "bad_url")
        if f.size and f.size > DOWNLOAD_MAX:
            raise ChannelError("file is too big", "too_big")
        tail = f"/download/{_q(m.group(1))}/{m.group(2)}"
        base, hdrs = await self.base(), {"Authorization": f"Bearer {self._token()}"}
        try:
            return await net.download(self._client(), f"{base}/_matrix/client/v1/media{tail}", dest, who="Matrix",
                                      max_bytes=DOWNLOAD_MAX, headers=hdrs)
        except ChannelError as e:
            if e.code not in ("http_400", "http_404", "http_405"):
                raise
        return await net.download(self._client(), f"{base}/_matrix/media/v3{tail}", dest, who="Matrix",  # old servers
                                  max_bytes=DOWNLOAD_MAX, headers=hdrs)

    async def typing(self, chat: str, thread: str | None = None) -> None:
        if not self.me:
            await self.identify()
        room = str(thread) if _is_room(thread) else chat
        await self._call("PUT", f"/_matrix/client/v3/rooms/{_q(room)}/typing/{_q(self.me)}",
                         body={"typing": True, "timeout": 5000})

    # ---- session places ----------------------------------------------------------------------
    async def _server(self) -> str:
        """The bot's server name: the `via` of space links and matrix.to links."""
        if not self.me:
            await self.identify()
        return self.me.split(":", 1)[1] if ":" in self.me else ""

    @staticmethod
    def _slow(e: ChannelError) -> ChannelError:
        """A homeserver limit the sync must stop on (and try again next pass)."""
        if e.code in ("M_LIMIT_EXCEEDED", "http_429"):
            return ChannelError("Matrix: rate limited", "rate_limited")
        return e

    async def _forced_e2ee(self) -> bool:
        st = await asyncio.to_thread(store.load, CID)
        return time.time() - float(st.get("e2ee_forced") or 0) < E2EE_FORCED_FOR

    async def _encrypted(self, room: str) -> bool:
        """The room has an m.room.encryption state (the homeserver turned it on by itself)."""
        try:
            got = await self._call("GET", f"/_matrix/client/v3/rooms/{_q(room)}/state/m.room.encryption/")
        except ChannelError:
            return False                                   # M_NOT_FOUND: no encryption
        return bool(got.get("algorithm"))

    async def _refuse_e2ee(self, room: str) -> ChannelError:
        """Encryption forced by the homeserver: the room is dropped, rooms are not tried again for a while."""
        log.warning("messaging matrix: the homeserver forces encryption, no room per session")
        self._closing.put(room)
        with contextlib.suppress(ChannelError):
            await self._call("POST", f"/_matrix/client/v3/rooms/{_q(room)}/leave", body={})
            await self._call("POST", f"/_matrix/client/v3/rooms/{_q(room)}/forget", body={})
        await asyncio.to_thread(store.change, CID, lambda d: d.update({"e2ee_forced": time.time()}))
        return ChannelError(E2EE_FORCED, "e2ee_forced")

    async def _room_version(self) -> tuple[str | None, bool]:
        """(room_version to ask for, restricted join possible). Restricted joins (MSC3083) need room v8+: the
        server's default when it is one, else the newest stable version that has them, else invite only."""
        if self._versions is None:
            try:
                got = (await self._call("GET", "/_matrix/client/v3/capabilities")).get("capabilities") or {}
            except ChannelError:
                got = {}
            rv = got.get("m.room_versions") if isinstance(got.get("m.room_versions"), dict) else {}
            default = str(rv.get("default") or "")
            stable = [v for v, st in (rv.get("available") or {}).items() if st == "stable" and str(v).isdigit()]
            if not default or (default.isdigit() and int(default) >= 8):
                self._versions = (None, True)          # unknown: tried, and asked again without on a refusal
            else:
                ok = sorted((v for v in stable if int(v) >= 8), key=int)
                self._versions = (ok[-1], True) if ok else (None, False)
        return self._versions

    async def space(self, home: str) -> str:
        """Mode threads: the home room. Mode rooms: the room id of the private space "Harness Maxxing", made once
        (owners invited once, a new owner invited when linked)."""
        if self.place_kind != "rooms":
            return home
        async with self._space_lock:
            if await self._forced_e2ee():
                raise ChannelError(E2EE_FORCED, "e2ee_forced")
            owners = store.settings(CID)["owners"]
            sp = dict((await asyncio.to_thread(store.load, CID)).get("space") or {})
            if not sp.get("room"):
                try:
                    got = await self._call("POST", "/_matrix/client/v3/createRoom", body={
                        "name": SPACE_NAME, "topic": "Your Harness Maxxing sessions, one room each",
                        "preset": "private_chat", "visibility": "private", "invite": owners,
                        "creation_content": {"type": "m.space"},
                        # only the bot adds rooms to it (as Element does for spaces)
                        "power_level_content_override": {"events_default": 100, "invite": 100}})
                except ChannelError as e:
                    raise self._forbidden(self._slow(e), "a space") from None
                room = str(got.get("room_id") or "")
                if not room:
                    raise ChannelError("Matrix: the homeserver made no space", "no_space")
                if await self._encrypted(room):
                    raise await self._refuse_e2ee(room)
                sp = {"room": room, "invited": list(owners)}
                await asyncio.to_thread(store.change, CID, lambda d: d.__setitem__("space", sp))
                log.info("messaging matrix: space made")
            missing = [o for o in owners if o not in (sp.get("invited") or [])]
            for o in missing:                              # an owner linked after the space was made
                with contextlib.suppress(ChannelError):
                    await self._call("POST", f"/_matrix/client/v3/rooms/{_q(sp['room'])}/invite", body={"user_id": o})
            if missing:
                done = sorted({*(sp.get("invited") or []), *owners})
                await asyncio.to_thread(store.change, CID,
                                        lambda d: (d.get("space") or {}).__setitem__("invited", done))
            return str(sp["room"])

    @staticmethod
    def _forbidden(e: ChannelError, what: str) -> ChannelError:
        if e.code == "M_FORBIDDEN":
            return ChannelError(f"The Matrix homeserver does not let the bot create {what} ({e}). Allow room "
                                f"creation for its account, or choose \"threads\" in Settings -> Messaging -> "
                                f"Matrix -> Places.", "forbidden")
        return e

    @property
    def groups(self) -> bool:                             # type: ignore[override]
        """Places "rooms": a sub-space per project (threads of the home room have no groups)."""
        return self.place_kind == "rooms"

    def _space_state(self) -> dict:
        sp = store.load(CID).get("space")
        return sp if isinstance(sp, dict) else {}

    async def _set_space_state(self, key: str, fn: Any) -> None:
        def change(d: dict) -> None:
            sp = d.get("space")
            if isinstance(sp, dict):
                fn(sp.setdefault(key, {}))
        await asyncio.to_thread(store.change, CID, change)

    async def _subspace(self, chat: str, group: str) -> str:
        """The sub-space of project `group` in the space `chat`: the one kept, else made (owners invited) and listed
        in `chat`."""
        sub = str((self._space_state().get("groups") or {}).get(group) or "")
        if sub:
            return sub
        via = await self._server()
        try:
            got = await self._call("POST", "/_matrix/client/v3/createRoom", body={
                "name": group[:255], "topic": "Harness Maxxing sessions of this project",
                "preset": "private_chat", "visibility": "private", "invite": store.settings(CID)["owners"],
                "creation_content": {"type": "m.space"},
                "initial_state": [{"type": "m.space.parent", "state_key": chat,
                                   "content": {"via": [via], "canonical": True}}],
                "power_level_content_override": {"events_default": 100, "invite": 100}})
        except ChannelError as e:
            raise self._forbidden(self._slow(e), "a space") from None
        sub = str(got.get("room_id") or "")
        if not sub:
            raise ChannelError("Matrix: the homeserver made no space", "no_space")
        await self._set_space_state("groups", lambda g: g.__setitem__(group, sub))
        try:
            await self._call("PUT", f"/_matrix/client/v3/rooms/{_q(chat)}/state/m.space.child/{_q(sub)}",
                             body={"via": [via], "suggested": True})
        except ChannelError as e:
            log.info("messaging matrix: project space not listed (%s)", e.code)
        return sub

    async def new_thread(self, chat: str, title: str, first: Sent | None = None, *, about: str = "",
                         group: str = "") -> str | None:
        """Mode threads: a Matrix thread hangs from an event, the session's first message. Mode rooms (no `first`):
        a private room in the space `chat` - in its project's sub-space `group` when given -, restricted to the
        members of `chat`, the owners invited."""
        if first is not None:
            return first.msg_id or None
        if not chat.startswith("!"):
            return None
        if await self._forced_e2ee():
            raise ChannelError(E2EE_FORCED, "e2ee_forced")
        via = await self._server()
        owners = store.settings(CID)["owners"]
        version, restricted = await self._room_version()
        parent = await self._subspace(chat, group) if group else chat
        body: dict[str, Any] = {
            "preset": "private_chat", "visibility": "private",
            "name": (without_project(title) if group else title)[:255], "invite": owners,
            "initial_state": [{"type": "m.space.parent", "state_key": parent,
                               "content": {"via": [via], "canonical": True}}]}
        if about:
            body["topic"] = about[:1000]
        if restricted:
            body["initial_state"].append({"type": "m.room.join_rules", "state_key": "", "content": {
                "join_rule": "restricted", "allow": [{"type": "m.room_membership", "room_id": chat}]}})
            if version:
                body["room_version"] = version
        try:
            got = await self._call("POST", "/_matrix/client/v3/createRoom", body=body)
        except ChannelError as e:
            e = self._slow(e)
            if e.code in ("rate_limited", "network", "M_FORBIDDEN") or not restricted:
                raise self._forbidden(e, "rooms") from None
            # an older server refusing the restricted join rule / the room version: invite only
            self._versions = (None, False)
            body["initial_state"] = body["initial_state"][:1]
            body.pop("room_version", None)
            try:
                got = await self._call("POST", "/_matrix/client/v3/createRoom", body=body)
            except ChannelError as e2:
                raise self._forbidden(self._slow(e2), "rooms") from None
        room = str(got.get("room_id") or "")
        if not room:
            return None
        if await self._encrypted(room):
            raise await self._refuse_e2ee(room)
        self._place_rooms[room] = chat
        if parent != chat:
            await self._set_space_state("parents", lambda p: p.__setitem__(room, parent))
        try:                                               # listed in the space (suggested: shown in its room list)
            await self._call("PUT", f"/_matrix/client/v3/rooms/{_q(parent)}/state/m.space.child/{_q(room)}",
                             body={"via": [via], "suggested": True})
        except ChannelError as e:
            if e.code in GONE:                             # the space is gone: a new one, this room is dropped
                await asyncio.to_thread(store.change, CID, lambda d: d.pop("space", None))
                self._place_rooms.pop(room, None)
                with contextlib.suppress(ChannelError):
                    await self._drop_room("", room, kick=owners)
                raise ChannelError("Matrix: the space was deleted, a new one is made", "network") from None
            log.info("messaging matrix: room not listed in the space (%s)", e.code)   # still reachable by invite
        return room

    async def regroup(self, chat: str, thread: str, group: str) -> bool:
        """A session room goes to its project's sub-space (a room of an older version, a renamed project): listed
        there, its canonical parent changed, out of the old space. The same room: its history stays."""
        if not self.groups or not _is_room(thread) or not chat.startswith("!"):
            return False
        old = str((self._space_state().get("parents") or {}).get(thread) or chat)
        new = await self._subspace(chat, group) if group else chat
        if old == new:
            return False
        via = await self._server()
        base = "/_matrix/client/v3/rooms/"
        for i, (method, path, body) in enumerate((
                ("PUT", f"{base}{_q(new)}/state/m.space.child/{_q(thread)}", {"via": [via], "suggested": True}),
                ("PUT", f"{base}{_q(thread)}/state/m.space.parent/{_q(new)}", {"via": [via], "canonical": True}),
                ("PUT", f"{base}{_q(thread)}/state/m.space.parent/{_q(old)}", {}),
                ("PUT", f"{base}{_q(old)}/state/m.space.child/{_q(thread)}", {}))):
            try:
                await self._call(method, path, body=body)
            except ChannelError as e:
                e = self._slow(e)
                if e.code in GONE:
                    raise ChannelError("Matrix: this session's room is gone", "thread_gone") from None
                if e.code in ("rate_limited", "network") or i == 0:   # not listed in its new space: not moved
                    raise e from None
                log.info("messaging matrix: room move step refused (%s)", e.code)

        def setp(p: dict) -> None:
            if new == chat:
                p.pop(thread, None)
            else:
                p[thread] = new
        await self._set_space_state("parents", setp)
        return True

    async def tidy_groups(self, chat: str, used: set[str]) -> None:
        """Project sub-spaces no room and no open session uses: left like a closed room (out of "Harness Maxxing",
        the owners removed, the bot leaves and forgets)."""
        if not self.groups:
            return
        st = self._space_state()
        inner = set((st.get("parents") or {}).values())
        for group, sub in list((st.get("groups") or {}).items()):
            if group in used or sub in inner:
                continue
            await self._drop_room(chat, sub, kick=store.settings(CID)["owners"])
            await self._set_space_state("groups", lambda g, k=group: g.pop(k, None))

    async def _drop_room(self, space: str, room: str, kick: list[str]) -> None:
        """Out of the space, `kick` removed, the bot leaves and forgets. Limits stop it (tried again); a room
        already gone is not an error."""
        self._closing.put(room)
        steps: list[tuple[str, str, dict]] = []
        if space:
            steps.append(("PUT", f"/rooms/{_q(space)}/state/m.space.child/{_q(room)}", {}))
        steps += [("POST", f"/rooms/{_q(room)}/kick", {"user_id": o, "reason": "Session closed"}) for o in kick]
        steps += [("POST", f"/rooms/{_q(room)}/leave", {}), ("POST", f"/rooms/{_q(room)}/forget", {})]
        for method, path, body in steps:
            try:
                await self._call(method, "/_matrix/client/v3" + path, body=body)
            except ChannelError as e:
                e = self._slow(e)
                if e.code in ("rate_limited", "network"):
                    raise e from None
                log.info("messaging matrix: room cleanup step refused (%s)", e.code)

    async def _root(self, room: str, root: str) -> tuple[str, str]:
        """Mode threads: (msgtype, current HTML) of a thread's root - its latest edit when the server says.
        A root deleted / unreadable -> thread_gone."""
        try:
            ev = await self._call("GET", f"/_matrix/client/v3/rooms/{_q(room)}/event/{_q(root)}")
        except ChannelError as e:
            if e.code in GONE:
                raise ChannelError("Matrix: this session's thread is gone", "thread_gone") from None
            raise self._slow(e) from None
        c = ev.get("content") if isinstance(ev.get("content"), dict) else {}
        unsigned = ev.get("unsigned") if isinstance(ev.get("unsigned"), dict) else {}
        if not c.get("msgtype") or unsigned.get("redacted_because"):
            raise ChannelError("Matrix: this session's thread is gone", "thread_gone")
        cur = c
        edit = ((unsigned.get("m.relations") or {}).get("m.replace") or {}) if isinstance(
            unsigned.get("m.relations"), dict) else {}
        if isinstance(edit, dict) and edit.get("event_id"):
            with contextlib.suppress(ChannelError):
                got = await self._call("GET", f"/_matrix/client/v3/rooms/{_q(room)}/event/{_q(edit['event_id'])}")
                new = (got.get("content") or {}).get("m.new_content")
                if isinstance(new, dict) and new.get("body"):
                    cur = new
        html = str(cur.get("formatted_body") or "") or htmllib.escape(str(cur.get("body") or ""))
        return str(c.get("msgtype") or "m.notice"), html

    async def _edit_root(self, room: str, root: str, head: Any) -> None:
        """Replace the first line of a thread's root (`head(old first line)` -> new one), the rest kept."""
        mtype, html = await self._root(room, root)
        first, sep, rest = html.partition("<br/>")
        new = _html(mtype, head(first) + sep + rest)
        content = {**new, "body": "* " + new["body"], "formatted_body": "* " + new["formatted_body"],
                   "m.new_content": new, "m.relates_to": {"rel_type": "m.replace", "event_id": root},
                   "m.mentions": {}}
        try:
            await self._put_event(room, "m.room.message", content)
        except ChannelError as e:
            if e.code in GONE:
                raise ChannelError("Matrix: this session's thread is gone", "thread_gone") from None
            raise self._slow(e) from None

    async def rename_thread(self, chat: str, thread: str, title: str) -> None:
        """Rooms: the room's name. Threads: the root's first line becomes the new title."""
        if _is_room(thread):
            if thread in (self._space_state().get("parents") or {}):   # in its project's space: no project
                title = without_project(title)
            try:
                await self._call("PUT", f"/_matrix/client/v3/rooms/{_q(thread)}/state/m.room.name/",
                                 body={"name": title[:255]})
            except ChannelError as e:
                if e.code in GONE:
                    raise ChannelError("Matrix: this session's room is gone", "thread_gone") from None
                raise self._slow(e) from None
            return
        await self._edit_root(chat, thread, lambda _old: f"🧵 <b>{htmllib.escape(title)}</b>")

    async def close_thread(self, chat: str, thread: str) -> None:
        """Rooms: out of the space, the owners removed, the bot leaves and forgets it (see the module docstring).
        Threads: the root marked "📦 ... (archived)". A place already gone is not an error."""
        if _is_room(thread):
            self._place_rooms.pop(thread, None)
            parent = str((self._space_state().get("parents") or {}).get(thread) or chat)
            await self._drop_room(parent if parent.startswith("!") else "", thread,
                                  kick=store.settings(CID)["owners"])
            if parent != chat:
                await self._set_space_state("parents", lambda p: p.pop(thread, None))
            return
        try:
            await self._edit_root(chat, thread, lambda old: "📦 " + re.sub(r"^\s*🧵\s*", "", old)
                                  + " <i>(archived)</i>")
        except ChannelError as e:
            if e.code != "thread_gone":
                raise

    def place_link(self, chat: str, thread: str) -> str:
        """A matrix.to link: the session room, or the thread's root in the home room."""
        via = self.me.split(":", 1)[1] if ":" in self.me else ""
        tail = f"?via={quote(via, safe='')}" if via else ""
        if _is_room(thread):
            return f"https://matrix.to/#/{quote(thread, safe='!')}{tail}"
        if chat and thread:
            return f"https://matrix.to/#/{quote(chat, safe='!')}/{quote(thread, safe='$')}{tail}"
        return ""

    async def react(self, chat: str, msg_id: str, emoji: str) -> None:
        chat = self._room_of.get(msg_id) or chat
        try:
            await self._put_event(chat, "m.reaction", {"m.relates_to": {"rel_type": "m.annotation",
                                                                         "event_id": msg_id, "key": emoji}})
        except ChannelError as e:
            log.info("messaging matrix: reaction refused (%s)", e.code)


ADAPTER = MatrixChannel
