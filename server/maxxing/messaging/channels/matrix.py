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
import os
import random
import re
import time
from collections import OrderedDict
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlsplit

import httpx

from .. import store
from ..base import Button, Caps, Channel, ChannelError, Field, FileIn, Incoming, Sent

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

TIMELINE_TYPES = ["m.room.message", "m.reaction", "m.room.member", "m.room.encryption", "m.room.encrypted"]
STATE_TYPES = ["m.room.member", "m.room.encryption"]
E2EE_NOTICE = ("Harness Maxxing cannot read end-to-end encrypted rooms, so this room is ignored. Create a new room "
               "with encryption turned off (Element: + -> New room -> untick \"Enable end-to-end encryption\"; it "
               "cannot be turned off later), invite me there and write to me in it.")
_USER_ID = re.compile(r"^@[^:\s]+:[^\s/]+$")
_MXC = re.compile(r"^mxc://([A-Za-z0-9.\-:\[\]]+)/([A-Za-z0-9_\-]+)$")
_KEYCAP = re.compile("^([0-9])\ufe0f?\u20e3$")
_VARIANTS = re.compile("[\ufe0f\U0001F3FB-\U0001F3FF]")
_PRE = re.compile(r"(<pre>.*?</pre>)", re.S)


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


class MatrixChannel(Channel):
    id = CID
    name = "Matrix"
    docs = "messaging.md#matrix"
    # max_chars: an event is 65536 bytes at most, and carries the text twice (body + formatted_body), up to 3 bytes
    # per character (CJK) or 5 (a line break as <br/>): 8000 keeps a long answer in Chinese under the limit
    caps = Caps(threads=True, edit=True, buttons=0, reply=True, typing=True, max_chars=8000, max_file_mb=50,
                voice_out=True, markdown="html")

    def __init__(self, core: Any):
        super().__init__(core)
        self._http: httpx.AsyncClient | None = None
        self._task: asyncio.Task | None = None
        self._stopping = False
        self._synced = False
        self._error = ""
        self._seen_at = 0.0
        self._base = ""
        self._txn = 0
        self.me = ""
        self.my_name = ""
        self._rooms: dict[str, dict] = {}             # room -> {"count": int | None, "enc": bool, "names": {}}
        self._mine: OrderedDict[str, str] = OrderedDict()   # event id -> msgtype of the messages we sent
        self._seen: OrderedDict[str, None] = OrderedDict()
        self._thread_last: dict[tuple[str, str], str] = {}
        self._locks: dict[str, asyncio.Lock] = {}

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
        store.set_secret(CID, "token", token)
        store.set_secret(CID, "password", None)
        values["homeserver"] = hs

        def keep(d: dict) -> None:
            if d.get("account") != who:
                for k in ("since", "e2ee"):
                    d.pop(k, None)
            d.update({"account": who, "hs": hs, "base": base, "device_id": device})
        store.change(CID, keep)
        name = ""
        with contextlib.suppress(ChannelError):
            name = str((await self._call("GET", f"/_matrix/client/v3/profile/{quote(who, safe='')}/displayname",
                                         base=base, token=token)).get("displayname") or "")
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
            data = r.json() if r.status_code == 200 else {}
        except (httpx.HTTPError, ValueError):
            return hs
        got = data.get("m.homeserver") if isinstance(data, dict) else None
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
                await asyncio.to_thread(store.change, CID, lambda d: d.update({"hs": hs, "base": self._base}))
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
        to = httpx.Timeout(timeout or 30.0, connect=10.0)
        for attempt in range(RATE_TRIES):
            try:
                resp = await self._client().request(method, url, json=body, params=params, content=content,
                                                    headers=hdrs, timeout=to)
            except httpx.HTTPError as e:
                raise ChannelError(f"Matrix homeserver unreachable ({type(e).__name__})", "network") from None
            try:
                data = resp.json()
            except ValueError:
                data = None
            if not isinstance(data, dict):
                data = {}
            if resp.status_code == 429 or data.get("errcode") == "M_LIMIT_EXCEEDED":
                try:
                    wait = float(data.get("retry_after_ms") or 0) / 1000 or float(resp.headers.get("Retry-After") or 1)
                except ValueError:
                    wait = 1.0
                if attempt < RATE_TRIES - 1 and wait <= RATE_WAIT_MAX:
                    await _sleep(max(wait, 0.1))
                    continue
                err = ChannelError("Matrix: rate limited", "M_LIMIT_EXCEEDED")
                err.retry_after = wait                    # type: ignore[attr-defined] - the sync loop waits that long
                raise err
            if resp.status_code >= 400 or data.get("errcode"):
                code = str(data.get("errcode") or f"http_{resp.status_code}")
                raise ChannelError(f"Matrix: {str(data.get('error') or code)[:300]}", code)
            self._seen_at = time.time()
            return data
        raise ChannelError("Matrix: rate limited", "M_LIMIT_EXCEEDED")              # pragma: no cover

    def _txn_id(self) -> str:
        self._txn += 1
        return f"hm{time.time_ns()}{self._txn}"

    async def _put_event(self, room: str, etype: str, content: dict) -> str:
        data = await self._call("PUT", f"/_matrix/client/v3/rooms/{quote(room, safe='')}/send/{etype}/{self._txn_id()}",
                                body=content)
        return str(data.get("event_id") or "")

    def _remember(self, d: OrderedDict, key: str, value: Any = None) -> None:
        d[key] = value
        d.move_to_end(key)
        while len(d) > KEEP:
            d.popitem(last=False)

    # ---- lifecycle ---------------------------------------------------------------------------
    async def start(self) -> None:
        self._stopping = False
        spawn = getattr(self.core, "spawn", None)
        self._task = spawn(self._run(), "msg-matrix") if spawn else asyncio.ensure_future(self._run())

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

    def health(self) -> dict:
        return {"ok": self._synced and not self._error, "error": self._error, "seen": self._seen_at}

    async def identify(self) -> None:
        me = await self._call("GET", "/_matrix/client/v3/account/whoami")
        self.me = str(me.get("user_id") or "")
        with contextlib.suppress(ChannelError):
            self.my_name = str((await self._call(
                "GET", f"/_matrix/client/v3/profile/{quote(self.me, safe='')}/displayname")).get("displayname") or "")

    async def sync_once(self) -> dict:
        """One /sync (the first one after setup: no wait, only where the history ends)."""
        since = (await asyncio.to_thread(store.load, CID)).get("since")
        params: dict[str, Any] = {"filter": _filter(50 if since else 1), "timeout": SYNC_TIMEOUT_MS if since else 0}
        if since:
            params["since"] = since
        data = await self._call("GET", "/_matrix/client/v3/sync", params=params,
                                timeout=SYNC_TIMEOUT_MS / 1000 + 30)
        nb = str(data.get("next_batch") or "")
        if nb and nb != since:
            await asyncio.to_thread(store.change, CID, lambda d: d.__setitem__("since", nb))
        self._synced, self._error = True, ""
        return {"data": data, "first": not since}

    async def _run(self) -> None:
        """Sync, hand over, sync again: never raises (except cancellation); a refused token stops it."""
        delay = 1.0
        while not self._stopping:
            try:
                if not self.me:
                    await self.identify()
                got = await self.sync_once()
                spawn = getattr(self.core, "spawn", None)
                coro = self.handle_sync(got["data"], first=got["first"])
                if spawn:
                    spawn(coro, "msg-matrix-in")
                else:
                    asyncio.ensure_future(coro)
                delay = 1.0
                continue
            except asyncio.CancelledError:
                raise
            except ChannelError as e:
                self._synced = False
                if e.code in ("M_UNKNOWN_TOKEN", "M_USER_DEACTIVATED", "not_configured"):
                    self._error = _friendly(e.code, str(e)) + " (Settings -> Messaging -> Matrix)"
                    log.warning("messaging matrix: %s", self._error)
                    return
                self._error = str(e)
                log.info("messaging matrix: %s", self._error)
                wait = float(getattr(e, "retry_after", 0) or 0)
                if wait > delay:                           # the homeserver asked for a longer pause
                    delay = min(wait, 3600.0)
            except Exception as e:  # noqa: BLE001 - DNS, TLS, a bad answer...: try again
                self._synced = False
                self._error = f"connection lost ({type(e).__name__})"
                log.info("messaging matrix: %s", self._error)
            if self._stopping:
                break
            await _sleep(delay + random.uniform(0, delay / 4))
            delay = min(delay * 2, BACKOFF_MAX)

    # ---- incoming ----------------------------------------------------------------------------
    def _room(self, room: str) -> dict:
        return self._rooms.setdefault(room, {"count": None, "enc": False, "names": {}})

    async def handle_sync(self, data: dict, first: bool = False) -> None:
        """One /sync answer: invites, room state, then each room's events in order (never raises)."""
        try:
            if not self.me:
                await self.identify()
            rooms = data.get("rooms") if isinstance(data.get("rooms"), dict) else {}
            for room, r in (rooms.get("invite") or {}).items():
                with contextlib.suppress(Exception):
                    await self._invite(room, r if isinstance(r, dict) else {})
            jobs = [self._joined(room, r, first) for room, r in (rooms.get("join") or {}).items() if isinstance(r, dict)]
            for res in await asyncio.gather(*jobs, return_exceptions=True):
                if isinstance(res, Exception):
                    log.warning("messaging matrix: room not handled (%s)", type(res).__name__)
            for room in (rooms.get("leave") or {}):
                self._rooms.pop(room, None)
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
        path = f"/_matrix/client/v3/rooms/{quote(room, safe='')}/" + ("join" if ok else "leave")
        await self._call("POST", path, body={})
        log.info("messaging matrix: invite %s", "accepted" if ok else "declined")

    async def _joined(self, room: str, r: dict, first: bool) -> None:
        lock = self._locks.setdefault(room, asyncio.Lock())
        async with lock:
            info = self._room(room)
            summary = r.get("summary") or {}
            if isinstance(summary.get("m.joined_member_count"), int):
                info["count"] = summary["m.joined_member_count"]
            enc_now = False
            for ev in ((r.get("state") or {}).get("events") or []):
                if isinstance(ev, dict):
                    enc_now |= self._state(room, ev, summary)
            timeline = ((r.get("timeline") or {}).get("events")) or []
            for ev in timeline:
                if isinstance(ev, dict) and "state_key" in ev:
                    enc_now |= self._state(room, ev, summary)
            if first:
                return
            if enc_now or any(isinstance(e, dict) and e.get("type") == "m.room.encrypted" for e in timeline):
                await self._e2ee_notice(room)
            if info["enc"]:
                return
            for ev in timeline:
                if not isinstance(ev, dict) or "state_key" in ev:
                    continue
                eid = str(ev.get("event_id") or "")
                if not eid or eid in self._seen:
                    continue
                self._remember(self._seen, eid)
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
            c = ev.get("content") or {}
            uid = str(ev.get("state_key") or "")
            if c.get("displayname"):
                info["names"][uid] = str(c["displayname"])
            if not isinstance(summary.get("m.joined_member_count"), int):
                info["count"] = None                       # asked again when needed
        return False

    async def _e2ee_notice(self, room: str) -> None:
        done = (await asyncio.to_thread(store.load, CID)).get("e2ee") or []
        self._room(room)["enc"] = True
        if room in done:
            return

        def note(d: dict) -> None:
            d["e2ee"] = ((d.get("e2ee") or []) + [room])[-E2EE_KEEP:]
        await asyncio.to_thread(store.change, CID, note)
        self._room(room)["enc"] = True
        with contextlib.suppress(ChannelError):
            await self._put_event(room, "m.room.message", {"msgtype": "m.notice", "body": E2EE_NOTICE,
                                                           "m.mentions": {}})

    async def _members(self, room: str) -> int:
        info = self._room(room)
        if info["count"] is None:
            try:
                got = await self._call("GET", f"/_matrix/client/v3/rooms/{quote(room, safe='')}/joined_members")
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
            self._thread_last[(room, thread)] = eid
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
        count = await self._members(room)
        private = count == 2
        info = self._room(room)
        mentions = c.get("m.mentions") if isinstance(c.get("m.mentions"), dict) else {}
        mentioned = private or self.me in (mentions.get("user_ids") or [])
        if self.me and (self.me in body or self.me in fbody):
            mentioned = True
            body = body.replace(self.me, "")
        name = self.my_name or info["names"].get(self.me, "")
        if name:
            pat = re.compile(rf"(?<!\w){re.escape(name)}(?!\w)", re.I)
            if pat.search(body):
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
                got = await self._call("GET", f"/_matrix/client/v3/rooms/{quote(room, safe='')}/event/"
                                              f"{quote(target, safe='')}")
            except ChannelError:
                return
            if got.get("sender") != self.me:
                return
        sender = str(ev.get("sender") or "")
        await self.core.receive(self, Incoming(chat=room, user=sender, text=n, msg_id=str(ev.get("event_id") or ""),
                                               user_name=self._room(room)["names"].get(sender, ""),
                                               private=await self._members(room) == 2, mentioned=True))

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
            self._remember(self._mine, eid, content.get("msgtype"))
            if thread:
                self._thread_last[(room, thread)] = eid
        return Sent(eid, room, thread)

    async def send(self, chat: str, text: str, *, thread: str | None = None, reply_to: str | None = None,
                   buttons: list[list[Button]] | None = None, silent: bool = False,
                   incoming: Incoming | None = None) -> Sent | None:
        """`text` is the HTML of format.py: formatted_body + a plain body; silent = m.notice (no ping)."""
        content: dict[str, Any] = {"msgtype": "m.notice" if silent else "m.text", "body": _plain(text) or " ",
                                   "format": "org.matrix.custom.html", "formatted_body": _formatted(text)}
        if silent:
            content["m.mentions"] = {}
        return await self._post(chat, content, thread, reply_to)

    async def edit(self, sent: Sent, text: str, buttons: list[list[Button]] | None = None) -> bool:
        new = {"msgtype": self._mine.get(sent.msg_id) or "m.text", "body": _plain(text) or " ",
               "format": "org.matrix.custom.html", "formatted_body": _formatted(text)}
        content = {**new, "body": "* " + new["body"], "formatted_body": "* " + new["formatted_body"],
                   "m.new_content": new, "m.relates_to": {"rel_type": "m.replace", "event_id": sent.msg_id}}
        try:
            await self._put_event(sent.chat, "m.room.message", content)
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
        return await self._post(chat, content, thread, reply_to)

    async def download(self, f: FileIn, dest: Path) -> Path:
        """Authenticated media (/_matrix/client/v1/media/download), the legacy /_matrix/media/v3 path on servers
        without it."""
        m = _MXC.match(str(f.ref or ""))
        if not m:
            raise ChannelError("not a Matrix media address", "bad_url")
        if f.size and f.size > DOWNLOAD_MAX:
            raise ChannelError("file is too big", "too_big")
        srv, media = quote(m.group(1), safe=""), m.group(2)
        base = await self.base()
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = dest.with_name(dest.name + ".part")
        try:
            for path in (f"/_matrix/client/v1/media/download/{srv}/{media}", f"/_matrix/media/v3/download/{srv}/{media}"):
                async with self._client().stream("GET", base + path, headers={"Authorization": f"Bearer {self._token()}"},
                                                 follow_redirects=True, timeout=httpx.Timeout(300.0, connect=10.0)) as r:
                    if r.status_code in (400, 404, 405) and "/client/v1/" in path:
                        continue                         # a server without authenticated media
                    if r.status_code != 200:
                        raise ChannelError(f"Matrix download failed (HTTP {r.status_code})", f"http_{r.status_code}")
                    size = 0
                    with open(tmp, "wb") as out:
                        async for chunk in r.aiter_bytes():
                            size += len(chunk)
                            if size > DOWNLOAD_MAX:
                                raise ChannelError("file is too big", "too_big")
                            out.write(chunk)
                os.replace(tmp, dest)
                return dest
        except httpx.HTTPError as e:
            raise ChannelError(f"Matrix download failed ({type(e).__name__})", "network") from None
        finally:
            tmp.unlink(missing_ok=True)
        raise ChannelError("Matrix download failed", "not_found")                # pragma: no cover

    async def typing(self, chat: str, thread: str | None = None) -> None:
        me = self.me or str((await self._call("GET", "/_matrix/client/v3/account/whoami")).get("user_id") or "")
        self.me = me
        await self._call("PUT", f"/_matrix/client/v3/rooms/{quote(chat, safe='')}/typing/{quote(me, safe='')}",
                         body={"typing": True, "timeout": 5000})

    async def new_thread(self, chat: str, title: str, first: Sent | None = None) -> str | None:
        """A Matrix thread hangs from an event: the session's first message."""
        return first.msg_id if first is not None and first.msg_id else None

    async def react(self, chat: str, msg_id: str, emoji: str) -> None:
        try:
            await self._put_event(chat, "m.reaction", {"m.relates_to": {"rel_type": "m.annotation",
                                                                         "event_id": msg_id, "key": emoji}})
        except ChannelError as e:
            log.info("messaging matrix: reaction refused (%s)", e.code)


ADAPTER = MatrixChannel
