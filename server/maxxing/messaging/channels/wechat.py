"""WeChat (personal WeChat): a bot identity ("…@im.bot") of Tencent's iLink Bot API, created by scanning a QR code.

Protocol learned from Tencent's own channel plugin, github.com/Tencent/openclaw-weixin (npm @tencent-weixin/
openclaw-weixin, MIT, docs/protocol.md) and from the Hermes Agent plugin github.com/NousResearch/hermes-official-plugins
/tree/main/weixin (MIT). Reimplemented here, no code copied:
- login: POST ilink/bot/get_bot_qrcode?bot_type=3 -> {qrcode, qrcode_img_content (what the phone scans)}, then long
  GET ilink/bot/get_qrcode_status?qrcode=… -> wait | scaned | scaned_but_redirect (poll redirect_host) |
  *need_verifycode (the phone shows digits: sent back as &verify_code=) | verify_code_blocked | expired (new QR code,
  3 at most) | binded_redirect (already bound) | confirmed {bot_token, ilink_bot_id, baseurl, ilink_user_id}.
  ilink_user_id is the WeChat user who scanned: Harness makes them the owner at once (no link code needed).
- receive: long POST ilink/bot/getupdates {get_updates_buf} -> {msgs, get_updates_buf (the cursor, kept in the state
  file), longpolling_timeout_ms}; ret/errcode -14 = the session expired (scan again).
- send: POST ilink/bot/sendmessage {msg: {to_user_id, client_id, message_type 2, message_state 2, context_token,
  item_list}}. Each incoming message carries a context_token for that user, echoed on replies (kept in the state
  file); without one iLink may still take the message, else the user must write to the bot first.
- typing: getconfig {ilink_user_id} -> typing_ticket, then sendtyping {status 1 | 2}.
- media: AES-128-ECB (PKCS#7) files on Tencent's CDN (novac2c.cdn.weixin.qq.com/c2c). Upload = getuploadurl, POST the
  ciphertext, read the x-encrypted-param header. `cryptography` is not a dependency: AES is implemented below in pure
  Python, a whole chunk of blocks at a time (~10 MB/s), so files are capped (MAX_SEND_MB out, DOWNLOAD_MAX in).
Voice notes come as SILK audio, which ffmpeg cannot read: WeChat's own transcript is used when there is one, else the
audio is given to Claude as a plain .silk file.

The API base is `MAXXING_WECHAT_API`, the CDN `MAXXING_WECHAT_CDN` (tests point them at a mock). The bot token never
appears in errors or logs and never goes to the CDN.
"""
from __future__ import annotations

import asyncio
import base64
import contextlib
import hashlib
import logging
import mimetypes
import os
import re
import secrets
import time
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlsplit

import httpx

from ... import __version__
from .. import net, store
from ..base import Caps, Channel, ChannelError, Field, FileIn, Incoming, Sent

log = logging.getLogger("maxxing.messaging")

CID = "wechat"
DEFAULT_API = "https://ilinkai.weixin.qq.com"
DEFAULT_CDN = "https://novac2c.cdn.weixin.qq.com/c2c"
CHANNEL_VERSION = "2.4.10/harness-maxxing"     # the iLink channel generation we speak (+ who we are)
APP_ID = "bot"
BOT_TYPE = "3"
POLL_MS = 35_000                   # getupdates / get_qrcode_status long poll
API_TIMEOUT = 15.0
QR_REFRESH_MAX = 3                 # new QR codes after an expiry before giving up
LOGIN_MAX = 15 * 60                # one QR login at most
EXPIRED = -14                      # ret / errcode: the bot session expired
LIMITED = -2                       # ret / errcode: frequency limit (or a stale conversation, see _stale)
BACKOFF_MAX = 60.0
EXPIRED_RETRY = 30 * 60            # an expired session is tried again this often (until a new scan)
TYPING_EVERY = 8.0
TICKET_TTL = 600.0
SEEN_KEEP = 2000
CTX_KEEP = 500                     # conversations whose context token is kept
MAX_SEND_MB = 20
DOWNLOAD_MAX = 25 * 1024 * 1024
ITEM_TEXT, ITEM_IMAGE, ITEM_VOICE, ITEM_FILE, ITEM_VIDEO = 1, 2, 3, 4, 5
MEDIA_IMAGE, MEDIA_VIDEO, MEDIA_FILE = 1, 2, 3
MEDIA = {ITEM_IMAGE: ("image_item", MEDIA_IMAGE, "image-{}.jpg", "image/jpeg"),     # item: key, upload type, name, mime
         ITEM_VIDEO: ("video_item", MEDIA_VIDEO, "video-{}.mp4", "video/mp4"), ITEM_FILE: ("file_item", MEDIA_FILE, "", "")}
CDN_HOSTS = {"novac2c.cdn.weixin.qq.com", "ilinkai.weixin.qq.com", "mmbiz.qpic.cn", "mmbiz.qlogo.cn",
             "wx.qlogo.cn", "thirdwx.qlogo.cn", "res.wx.qq.com"}
NOT_CONNECTED = "WeChat is not connected: scan the QR code in Settings -> Messaging -> WeChat"
_transport: httpx.AsyncBaseTransport | None = None   # tests: httpx.MockTransport
_sleep = asyncio.sleep                                # tests: no real waits

STEPS = [
    ("On your phone, open WeChat (a recent version: iOS 8.0.70 / Android 8.0.69 or newer) and scan this QR code "
     "with its scanner (+ -> Scan)."),
    "Confirm in WeChat. If WeChat shows a number, type it in the field above and save again.",
    ("Done: a new chat with the bot appears in WeChat. Write to it - it answers only you (the WeChat account that "
     "scanned)."),
]


def api_base() -> str:
    """iLink API base (overridable for tests)."""
    return (os.environ.get("MAXXING_WECHAT_API") or DEFAULT_API).rstrip("/")


def cdn_base() -> str:
    return (os.environ.get("MAXXING_WECHAT_CDN") or DEFAULT_CDN).rstrip("/")


def _version_int(v: str) -> int:
    parts = (re.findall(r"\d+", v.split("/", 1)[0]) + ["0", "0", "0"])[:3]
    return (int(parts[0]) & 255) << 16 | (int(parts[1]) & 255) << 8 | (int(parts[2]) & 255)


_CLIENT_VERSION = str(_version_int(CHANNEL_VERSION))


def _headers(token: str | None = None, json_body: bool = True) -> dict[str, str]:
    h = {"iLink-App-Id": APP_ID, "iLink-App-ClientVersion": _CLIENT_VERSION}
    if json_body:
        uin = str(int.from_bytes(secrets.token_bytes(4), "big")).encode()
        h.update({"Content-Type": "application/json", "AuthorizationType": "ilink_bot_token",
                  "X-WECHAT-UIN": base64.b64encode(uin).decode()})
    if token:
        h["Authorization"] = f"Bearer {token}"
    return h


def _base_info() -> dict:
    return {"channel_version": CHANNEL_VERSION, "bot_agent": f"HarnessMaxxing/{__version__}"}


def _mime(name: str) -> str:
    return mimetypes.guess_type(name)[0] or "application/octet-stream"


def _new_client() -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=_transport, timeout=httpx.Timeout(API_TIMEOUT, connect=10.0))


def _code(data: dict) -> tuple[int, int, str]:
    def num(v: Any) -> int:
        try:
            return int(v or 0)
        except (TypeError, ValueError):
            return 0
    return num(data.get("ret")), num(data.get("errcode")), str(data.get("errmsg") or data.get("msg") or "")


def _expired(data: dict) -> bool:
    return EXPIRED in _code(data)[:2]


def _stale(data: dict) -> bool:
    """iLink's -2 "unknown error" / "prepare failed": no open conversation with this user (not a rate limit)."""
    ret, errcode, msg = _code(data)
    return LIMITED in (ret, errcode) and msg.lower() in ("unknown error", "prepare failed")


def _allowed_cdn(url: str) -> bool:
    """Media are fetched from WeChat's CDN only (and from the mock CDN of the tests)."""
    try:
        parts = urlsplit(url)
    except ValueError:
        return False
    host = (parts.hostname or "").lower()
    mine = {(urlsplit(cdn_base()).hostname or "").lower(), (urlsplit(api_base()).hostname or "").lower()}
    return parts.scheme in ("http", "https") and (host in CDN_HOSTS or host in mine or host.endswith(".weixin.qq.com"))


def _invalidate() -> None:
    with contextlib.suppress(Exception):
        from ... import bus
        bus.invalidate("messaging")


def _save(fn: Any) -> Any:
    """Read-modify-write wechat.json (cursor, conversation tokens, expired). It holds no pairing (the token is in
    the Keys vault, the account in config.json): a damaged file (kept as it is, StateUnreadable) never stops
    receiving, the values stay in memory and None is returned."""
    with contextlib.suppress(store.StateUnreadable):
        return store.change(CID, fn)
    return None


def _feed(title: str, body: str, level: str) -> None:
    try:
        from ... import feed
        feed.system(title, body, level, "security")
    except Exception as e:  # noqa: BLE001 - the feed is a nicety
        log.debug("messaging wechat: feed note failed: %s", e)


# ---- AES-128-ECB (pure Python: `cryptography` is not a dependency) ---------------------------------------------
# Every block of a chunk at once: SubBytes is one bytes.translate, ShiftRows 16 strided slices, MixColumns big-int
# XORs and byte rotations inside each 4-byte column. The state is column-major (byte r + 4c = row r, column c).
def _gmul(a: int, b: int) -> int:
    r = 0
    while b:
        if b & 1:
            r ^= a
        a = ((a << 1) ^ 0x11B) if a & 0x80 else a << 1
        b >>= 1
    return r


def _mul(m: int, box: Any) -> bytes:
    return bytes(_gmul(s, m) for s in box)


_EXP = [1]
for _ in range(254):               # powers of the generator 3: 1/x = 3^-log(x)
    _EXP.append(_gmul(_EXP[-1], 3))
_RECIP = {_EXP[i]: _EXP[-i % 255] for i in range(255)}
_SBOX = [0x63 ^ q ^ ((q * 0x101) >> 7 ^ (q * 0x101) >> 6 ^ (q * 0x101) >> 5 ^ (q * 0x101) >> 4) & 0xFF
         for q in (_RECIP.get(x, 0) for x in range(256))]                   # the affine map of FIPS-197 5.1.1
_INV = sorted(range(256), key=_SBOX.__getitem__)
_SB, _SB2, _ISB = bytes(_SBOX), _mul(2, _SBOX), bytes(_INV)
_DEC = tuple(_mul(m, _INV) for m in (14, 11, 13, 9))           # InvMixColumns row 0, fused with InvSubBytes
_IMC = tuple(_mul(m, range(256)) for m in (14, 11, 13, 9))     # InvMixColumns alone (the decryption round keys)
_SHIFT = [k % 4 + 4 * ((k // 4 + k % 4) % 4) for k in range(16)]     # ShiftRows: byte k <- byte _SHIFT[k]
_UNSHIFT = [k % 4 + 4 * ((k // 4 - k % 4) % 4) for k in range(16)]
CHUNK = 1 << 14                    # bytes per pass: big enough to amortise, small enough to stay in cache


def _shift(b: bytes, src: list[int]) -> bytearray:
    out = bytearray(len(b))
    for k in range(16):
        out[k::16] = b[src[k]::16]
    return out


def _masks(n: int) -> tuple[int, int]:
    """Big-endian ints of n bytes selecting rows 0-2 / row 3 of every column (the rotations below)."""
    return int.from_bytes(b"\xff\xff\xff\x00" * (n // 4), "big"), int.from_bytes(b"\0\0\0\xff" * (n // 4), "big")


def _horner(y: list[int], hi: int, lo: int) -> int:
    """y0 ^ R1(y1) ^ R2(y2) ^ R3(y3), R1 = each byte takes the next row of its column."""
    acc = y[3]
    for v in (y[2], y[1], y[0]):
        acc = v ^ ((acc << 8) & hi | (acc >> 24) & lo)
    return acc


def _round_keys(key: bytes, decrypt: bool) -> list[bytes]:
    w = [int.from_bytes(key[i:i + 4], "big") for i in range(0, 16, 4)]
    rcon = 1
    for i in range(4, 44):
        t = w[i - 1]
        if i % 4 == 0:
            t = ((_SBOX[(t >> 16) & 255] << 24) | (_SBOX[(t >> 8) & 255] << 16) | (_SBOX[t & 255] << 8)
                 | _SBOX[t >> 24]) ^ (rcon << 24)
            rcon = _gmul(rcon, 2)
        w.append(w[i - 4] ^ t)
    ks = [b"".join(x.to_bytes(4, "big") for x in w[i:i + 4]) for i in range(0, 44, 4)]
    if not decrypt:
        return ks
    hi, lo = _masks(16)            # the equivalent inverse cipher: InvMixColumns on the middle round keys
    mid = [_horner([int.from_bytes(k.translate(t), "big") for t in _IMC], hi, lo).to_bytes(16, "big")
           for k in ks[9:0:-1]]
    return [ks[10], *mid, ks[0]]


def aes_ecb(data: bytes, key: bytes, decrypt: bool = False) -> bytes:
    """AES-128-ECB over whole 16-byte blocks (no padding here). Checked against FIPS-197 in the tests."""
    if len(key) != 16 or len(data) % 16:
        raise ValueError("AES-128-ECB needs a 16-byte key and whole blocks")
    ks = _round_keys(key, decrypt)
    src, box = (_UNSHIFT, _ISB) if decrypt else (_SHIFT, _SB)
    out, per_size = bytearray(), {}
    for off in range(0, len(data), CHUNK):
        b = data[off:off + CHUNK]
        n = len(b)
        if n not in per_size:      # masks and round keys as ints of this chunk's size (all chunks but the last)
            per_size[n] = (*_masks(n), [int.from_bytes(k * (n // 16), "big") for k in ks])
        hi, lo, K = per_size[n]
        x = int.from_bytes(b, "big") ^ K[0]
        for r in range(1, 10):
            s = _shift(x.to_bytes(n, "big"), src)
            if decrypt:
                y = [int.from_bytes(s.translate(t), "big") for t in _DEC]
            else:                  # MixColumns row 0 = 2a ^ 3b ^ c ^ d, 3b = 2b ^ b
                a, a2 = int.from_bytes(s.translate(_SB), "big"), int.from_bytes(s.translate(_SB2), "big")
                y = [a2, a2 ^ a, a, a]
            x = _horner(y, hi, lo) ^ K[r]
        out += (int.from_bytes(_shift(x.to_bytes(n, "big"), src).translate(box), "big") ^ K[10]).to_bytes(n, "big")
    return bytes(out)


def encrypt(plain: bytes, key: bytes) -> bytes:
    n = 16 - len(plain) % 16
    return aes_ecb(plain + bytes([n]) * n, key)


def decrypt(cipher: bytes, key: bytes) -> bytes:
    if len(cipher) % 16:
        raise ChannelError("WeChat: the file is damaged (not whole AES blocks)", "bad_media")
    out = aes_ecb(cipher, key, decrypt=True)
    if not out:
        return out
    n = out[-1]
    if not (1 <= n <= 16 and out.endswith(bytes([n]) * n)):     # PKCS#7 always pads: a wrong key or a damaged file
        raise ChannelError("WeChat: the file could not be decrypted (wrong key or damaged file)", "bad_media")
    return out[:-n]


def _media_key(ref: dict) -> bytes | None:
    """The AES key of an incoming file: image_item.aeskey (32 hex), else media.aes_key = base64 of 16 raw bytes or
    of 32 hex characters."""
    hexkey = str(ref.get("hex") or "")
    if re.fullmatch(r"[0-9a-fA-F]{32}", hexkey):
        return bytes.fromhex(hexkey)
    b64 = str(ref.get("key") or "")
    if not b64:
        return None
    try:
        raw = base64.b64decode(b64)
    except ValueError:
        raise ChannelError("WeChat: unreadable media key", "bad_media") from None
    if len(raw) == 16:
        return raw
    if len(raw) == 32 and re.fullmatch(rb"[0-9a-fA-F]{32}", raw):
        return bytes.fromhex(raw.decode())
    raise ChannelError("WeChat: unexpected media key", "bad_media")


# ---- the QR login (one per server: it outlives a restart of the adapter, e.g. after "save") ----------------------
class _Login:
    def __init__(self) -> None:
        self.state = "idle"        # idle | starting | waiting_scan | scanned | need_code | connected | expired | failed
        self.qr = ""               # qrcode_img_content: what the phone scans
        self.error = ""
        self.wrong_code = False
        self.code = ""             # digits typed in Settings, sent on the next status poll
        self.sent_code = ""
        self.task: asyncio.Task | None = None
        self.wake: asyncio.Event | None = None

    def active(self) -> bool:
        return self.task is not None and not self.task.done()

    def submit(self, code: str) -> bool:
        if self.state != "need_code" or code == self.sent_code:
            return False
        self.code = code
        if self.wake is not None:
            self.wake.set()
        return True


_login = _Login()


def _note(state: str, error: str = "") -> None:
    _login.state, _login.error = state, error
    _invalidate()


async def _login_flow(client: httpx.AsyncClient) -> bool:
    """Show a QR code, wait for the scan, store the credentials. True when WeChat is connected."""
    L = _login
    L.code = L.sent_code = ""
    L.wrong_code = False
    L.wake = asyncio.Event()
    _note("starting")
    old = await asyncio.to_thread(store.secret, CID, "token")

    async def new_qr() -> str:
        r = await net.request(client, "POST", f"{api_base()}/ilink/bot/get_bot_qrcode?bot_type={BOT_TYPE}",
                              who="WeChat", sleep=_sleep, json={"local_token_list": [old] if old else []},
                              headers=_headers(), timeout=API_TIMEOUT)
        data = net.json_of(r) if r.status_code == 200 else None
        data = data if isinstance(data, dict) else {}
        qrcode, img = str(data.get("qrcode") or ""), str(data.get("qrcode_img_content") or "")
        if not qrcode:
            raise ChannelError(f"WeChat gave no QR code (HTTP {r.status_code})", "no_qr")
        L.qr = img or qrcode
        L.code = L.sent_code = ""
        _note("waiting_scan")
        return qrcode

    try:
        qrcode = await new_qr()
        base = api_base()
        refreshes = 1
        deadline = time.monotonic() + LOGIN_MAX
        while time.monotonic() < deadline:
            if L.state == "need_code" and not L.code:
                L.wake.clear()
                with contextlib.suppress(asyncio.TimeoutError):
                    await asyncio.wait_for(L.wake.wait(), timeout=max(1.0, deadline - time.monotonic()))
                continue
            params = {"qrcode": qrcode}
            if L.code:
                params["verify_code"] = L.sent_code = L.code
                L.code = ""
            L.wake.clear()
            req = asyncio.ensure_future(client.get(f"{base}/ilink/bot/get_qrcode_status", params=params,
                                                   headers=_headers(json_body=False), timeout=POLL_MS / 1000 + 5))
            woke = asyncio.ensure_future(L.wake.wait())
            done, _ = await asyncio.wait({req, woke}, return_when=asyncio.FIRST_COMPLETED)
            woke.cancel()
            if req not in done:                            # digits typed meanwhile: poll again with them
                req.cancel()
                with contextlib.suppress(BaseException):
                    await req
                continue
            try:
                r = req.result()
                data = net.json_of(r) if r.status_code == 200 else None
            except httpx.HTTPError:
                data = None                                # a failed poll counts as "wait"
            if not isinstance(data, dict) or not data:
                await _sleep(1)
                continue
            status = str(data.get("status") or "wait")
            if "need_verifycode" in status:
                L.wrong_code = bool(L.sent_code)
                L.sent_code = ""
                _note("need_code")
            elif status in ("scaned", "scaned_but_redirect"):
                host = str(data.get("redirect_host") or "")
                if status == "scaned":
                    L.sent_code, L.wrong_code = "", False
                elif re.fullmatch(r"[A-Za-z0-9.-]+(:\d{1,5})?", host):
                    base = f"https://{host}"
                if L.state != "scanned":
                    _note("scanned")
            elif status in ("expired", "verify_code_blocked"):
                refreshes += 1
                if refreshes > QR_REFRESH_MAX:
                    _note("expired", "The QR code expired: press Restart (Settings -> Messaging -> WeChat) for a new "
                          "one" if status == "expired" else "Too many wrong numbers: wait a little, then press Restart")
                    return False
                qrcode = await new_qr()
                base = api_base()
            elif status == "binded_redirect":
                if old:                                    # already bound to this server: the token stays valid
                    await asyncio.to_thread(_save, lambda d: d.pop("expired", None))
                    _note("connected")
                    return True
                _note("failed", "This WeChat account is already bound to another bot: remove that bot in WeChat, "
                                "then press Restart")
                return False
            elif status == "confirmed":
                L.qr = ""
                return await _confirmed(data, base)
            await _sleep(1)
        _note("expired", "Nobody scanned the QR code in time: press Restart for a new one")
        return False
    except ChannelError as e:
        _note("failed", str(e))
        return False
    finally:
        L.qr = ""


async def _confirmed(data: dict, poll_base: str) -> bool:
    token, account = str(data.get("bot_token") or ""), str(data.get("ilink_bot_id") or "")
    if not token or not account:
        _note("failed", "WeChat confirmed the login without credentials: press Restart to try again")
        return False
    st = await asyncio.to_thread(store.settings, CID)
    if not st["enabled"]:
        _note("idle")                                      # WeChat was removed from Settings meanwhile
        return False
    base = str(data.get("baseurl") or "").rstrip("/")
    if not base.startswith("https://"):
        base = poll_base if poll_base.startswith("https://") else DEFAULT_API
    user = str(data.get("ilink_user_id") or "")
    prev = st["options"].get("account_id")

    def save() -> None:
        store.set_secret(CID, "token", token)
        owner = {"owners": [user], "home": user, "home_name": "WeChat"} if user else {}   # the scanner is the owner
        store.update(CID, options={"account_id": account, "base_url": base}, **owner)

        def reset(d: dict) -> None:
            d.pop("expired", None)
            drop = (("cursor", "ctx") if prev != account else ()) + (("link",) if user else ())
            for k in drop:                                 # another bot: its cursor and conversations are not ours
                d.pop(k, None)
        _save(reset)
    await asyncio.to_thread(save)
    log.info("messaging wechat: connected as %s", account)
    _note("connected")
    _feed("WeChat connected", account, "success")
    return True


class WeChatChannel(Channel):
    id = CID
    name = "WeChat"
    docs = "messaging.md#wechat"
    caps = Caps(threads=False, edit=False, buttons=0, reply=False, typing=True, max_chars=2000,
                max_file_mb=MAX_SEND_MB, voice_out=False, markdown="plain")

    def __init__(self, core: Any):
        super().__init__(core)
        self._http: httpx.AsyncClient | None = None
        self._task: asyncio.Task | None = None
        self._stopping = False
        self._state = "stopped"
        self._error = ""
        self._seen_at = 0.0
        self._seen = net.Lru(SEEN_KEEP)
        self._tickets: dict[str, tuple[str, float]] = {}
        self._typed = net.Throttle(TYPING_EVERY)
        self._inbox = net.Serial(self.spawn)
        self._ctx_kept: dict[str, str] = {}       # context tokens this adapter already saved (no rewrite)

    # ---- setup -------------------------------------------------------------------------------
    @classmethod
    def fields(cls) -> list[Field]:
        return [Field("verify_code", "Number shown in WeChat", required=False, placeholder="123456", keep=False,
                      help="Only when WeChat shows a number after the scan: type it here and save again.")]

    async def check(self, values: dict[str, str]) -> dict:
        """Nothing to type: the QR code appears once saved. Also takes the digits WeChat shows after a scan."""
        code = re.sub(r"\s+", "", values.get("verify_code") or "")
        if code and _login.state == "need_code":
            if not re.fullmatch(r"\d{2,12}", code):
                raise ChannelError("Type only the digits WeChat shows", "bad_code")
            _login.submit(code)
        return {"name": "WeChat", "state": self.setup_info()["state"]}

    def setup_info(self) -> dict:
        token = self._token()
        if _login.active() or (_login.state in ("expired", "failed") and not token):
            state, error = _login.state, _login.error
        elif store.load(CID).get("expired"):
            state, error = "expired", self._error or "The WeChat session expired: press Restart and scan again"
        elif token:
            state, error = self._state if self._task is not None else "connected", self._error
        else:
            state, error = "not_connected", ""
        info: dict[str, Any] = {"state": state, "qr": _login.qr if state in ("waiting_scan", "need_code") else "",
                                "error": error, "steps": list(STEPS), "account": self._account()}
        if state == "need_code":
            info["code_wrong"] = _login.wrong_code
        return info

    async def forget(self) -> None:
        """Settings -> Remove: a QR login still waiting stops (its account would be saved after the removal)."""
        if _login.active():
            _login.task.cancel()
            with contextlib.suppress(BaseException):
                await _login.task
        _note("idle", "")
        _login.qr = ""

    # ---- lifecycle ---------------------------------------------------------------------------
    async def start(self) -> None:
        self._stopping = False
        self._state = "connecting"
        self._task = self.spawn(self._run(), "msg-wechat")

    async def stop(self) -> None:
        self._stopping = True
        if self._task is not None and not self._task.done() and self._task is not asyncio.current_task():
            self._task.cancel()
            with contextlib.suppress(BaseException):
                await self._task
        if self._state == "connected" and self._token():
            with contextlib.suppress(Exception):
                await self._post("ilink/bot/msg/notifystop", {}, timeout=5)
        self._task = None
        self._state = "stopped"
        if self._http is not None:
            with contextlib.suppress(Exception):
                await self._http.aclose()
            self._http = None

    def health(self) -> dict:
        state = self.setup_info()["state"]
        return {"ok": state == "connected", "error": self._error or (_login.error if _login.active() else ""),
                "seen": self._seen_at, "state": state}

    async def _await_login(self) -> bool:
        if not _login.active():
            async def run() -> bool:
                async with _new_client() as client:
                    return await _login_flow(client)
            _login.task = self.spawn(run(), "msg-wechat-login")
        self._state = "login"
        return bool(await asyncio.shield(_login.task))

    async def _run(self) -> None:
        """Log in when needed, then long-poll: never raises (except cancellation)."""
        relogin = bool(await asyncio.to_thread(lambda: store.load(CID).get("expired")))
        try:
            while not self._stopping:
                if not self._token() or relogin:
                    ok = await self._await_login()
                    relogin = False
                    if not ok:
                        self._error = _login.error
                        if not self._token():
                            self._state = _login.state
                            return                     # Restart in Settings starts a new QR code
                    self._error = ""
                    if ok:                             # scanned: connected now, not after the first long poll (35 s)
                        self._state = "connected"
                    continue
                await self._poll()
        except asyncio.CancelledError:
            raise
        except Exception as e:
            log.exception("messaging wechat: receive loop stopped")
            self._error, self._state = f"stopped ({type(e).__name__})", "failed"

    # ---- iLink API ---------------------------------------------------------------------------
    def _client(self) -> httpx.AsyncClient:
        if self._http is None or self._http.is_closed:
            self._http = _new_client()
        return self._http

    def _token(self) -> str:
        return store.secret(CID, "token")

    def _need_token(self) -> str:
        token = self._token()
        if not token:
            raise ChannelError(NOT_CONNECTED, "not_configured")
        return token

    def _base(self) -> str:
        if os.environ.get("MAXXING_WECHAT_API"):
            return api_base()
        return str(store.settings(CID)["options"].get("base_url") or DEFAULT_API).rstrip("/")

    def _account(self) -> str:
        return str(store.settings(CID)["options"].get("account_id") or "")

    async def _post(self, path: str, payload: dict, timeout: float = API_TIMEOUT) -> dict:
        """One bot API call. Network errors -> ChannelError("network" | "timeout"); HTTP errors -> http_<status>.
        Not net.request: an empty long poll (a read timeout) must stay apart from a network error."""
        token = self._need_token()
        try:
            r = await self._client().post(f"{self._base()}/{path}", json={**payload, "base_info": _base_info()},
                                          headers=_headers(token), timeout=timeout)
        except httpx.TimeoutException as e:
            if not isinstance(e, httpx.ConnectTimeout):
                raise ChannelError("WeChat did not answer in time", "timeout") from None
            raise ChannelError("WeChat unreachable (ConnectTimeout)", "network") from None
        except httpx.HTTPError as e:
            raise ChannelError(f"WeChat unreachable ({type(e).__name__})", "network") from None
        if r.status_code >= 400:
            raise ChannelError(f"WeChat: HTTP {r.status_code}", f"http_{r.status_code}")
        try:
            data = r.json() if r.content.strip() else {}
        except (ValueError, RecursionError):              # a deeply nested body raises RecursionError
            raise ChannelError(f"WeChat: HTTP {r.status_code} (not JSON)", "bad_answer") from None
        return data if isinstance(data, dict) else {}

    # ---- receiving ---------------------------------------------------------------------------
    async def _poll(self) -> None:
        """Long-poll getupdates until stopped (an expired session is retried every EXPIRED_RETRY)."""
        cursor = str((await asyncio.to_thread(store.load, CID)).get("cursor") or "")
        wait_ms = POLL_MS
        fails = 0
        backoff = net.Backoff(2.0, BACKOFF_MAX, jitter=0)
        started = False
        while not self._stopping:
            if not started:
                with contextlib.suppress(ChannelError):
                    await self._post("ilink/bot/msg/notifystart", {}, timeout=10)
                started = True
            try:
                data = await self._post("ilink/bot/getupdates", {"get_updates_buf": cursor},
                                        timeout=wait_ms / 1000 + 10)
                err = ""
            except ChannelError as e:
                if e.code == "timeout":                    # an empty long poll
                    continue
                if e.code == "not_configured":
                    return
                data, err = {}, str(e)
            ret, errcode, msg = _code(data)
            if EXPIRED in (ret, errcode):
                def flag(d: dict) -> Any:
                    was, d["expired"] = d.get("expired"), time.time()
                    return was
                was = await asyncio.to_thread(_save, flag) or self._state == "expired"   # damaged file: memory
                self._state = "expired"
                self._error = ("The WeChat session expired: press Restart in Settings -> Messaging -> WeChat and "
                               "scan again")
                log.warning("messaging wechat: session expired (scan the QR code again)")
                if not was:                                # the owner is told once (WeChat itself cannot carry it)
                    _feed("WeChat disconnected", self._error, "warning")
                _invalidate()
                await _sleep(EXPIRED_RETRY)
                started = False
                continue
            if err or ret or errcode:                      # network errors (err) or iLink's own: back off
                fails += 1
                self._error = err or f"WeChat: error {ret or errcode}" + (f" ({msg[:120]})" if msg else "")
                delay = backoff.next()
                if err:
                    self._state = "reconnecting" if fails >= 3 else self._state
                    log.info("messaging wechat: %s (retry in %.0f s)", err, delay)
                await _sleep(delay)
                continue
            if self._state != "connected" or self._error:
                if self._state == "expired":
                    await asyncio.to_thread(_save, lambda d: d.pop("expired", None))
                self._state, self._error = "connected", ""
                _invalidate()
            fails = 0
            backoff.reset()
            self._seen_at = time.time()
            hint = data.get("longpolling_timeout_ms")
            if isinstance(hint, int) and 1000 <= hint <= 120_000:
                wait_ms = hint
            msgs = data.get("msgs")
            for m in msgs if isinstance(msgs, list) else []:   # a damaged batch never stops the long poll
                if not isinstance(m, dict):
                    continue
                try:                                       # one malformed message never stops the long poll
                    inc = await self.incoming(m)
                except Exception:  # noqa: BLE001
                    log.exception("messaging wechat: message %s not read", m.get("message_id"))
                    continue
                if inc is not None:                        # to the core in the order written, per chat
                    self._inbox.run(inc.chat, self.core.receive(self, inc), "msg-wechat-in")
            nxt = str(data.get("get_updates_buf") or "")
            if nxt and nxt != cursor:                      # saved after dispatch: a crash re-reads, never loses
                cursor = nxt
                await asyncio.to_thread(_save, lambda d, c=nxt: d.__setitem__("cursor", c))

    async def incoming(self, m: dict) -> Incoming | None:
        """One WeixinMessage -> Incoming (None: ours, a group, a duplicate). Keeps the sender's context token."""
        sender = str(m.get("from_user_id") or "").strip()
        if not sender or sender == self._account() or m.get("message_type") == 2:
            return None
        if m.get("group_id") or m.get("room_id"):          # the bot lives in one-to-one chats only
            return None
        mid = str(m.get("message_id") or m.get("seq") or "")
        if not self._seen.first(mid):
            return None
        ctx = str(m.get("context_token") or "").strip()
        if ctx and self._ctx_kept.get(sender) != ctx:      # the same token again: no rewrite of the state file
            await asyncio.to_thread(self._keep_ctx, sender, ctx)
        text: list[str] = []
        files: list[FileIn] = []
        reply_to, quote_ = None, ""
        for it in m.get("item_list") or []:
            if not isinstance(it, dict):
                continue
            kind = it.get("type")
            tag = mid or secrets.token_hex(3)
            if kind == ITEM_TEXT:
                text.append(str((it.get("text_item") or {}).get("text") or ""))
                ref = it.get("ref_msg") if isinstance(it.get("ref_msg"), dict) else None
                if ref:
                    item = ref.get("message_item") if isinstance(ref.get("message_item"), dict) else {}
                    reply_to = str(ref.get("svr_id") or item.get("msg_id") or "") or None
                    quoted = str((item.get("text_item") or {}).get("text") or "") \
                        if item.get("type") == ITEM_TEXT else ""
                    quote_ = quoted or str(ref.get("title") or "")
            elif kind == ITEM_VOICE:
                v = it.get("voice_item") or {}
                said = str(v.get("text") or "").strip()
                if said:                                   # WeChat's transcript: ffmpeg cannot read SILK audio
                    text.append(said)
                elif (v.get("media") or {}).get("aes_key"):
                    files.append(self._file(ITEM_VOICE, v, f"voice-{tag}.silk", "audio/silk"))
            elif kind in MEDIA:
                field, _, name, mime = MEDIA[kind]
                d = it.get(field) or {}
                name = name.format(tag) if name else str(d.get("file_name") or f"file-{tag}")
                media = d.get("media") or {}
                if media.get("encrypt_query_param") or media.get("full_url"):
                    files.append(self._file(kind, d, name, mime or _mime(name)))
        return Incoming(chat=sender, user=sender, text="\n".join(t for t in text if t).strip(), msg_id=mid,
                        reply_to=reply_to, quote=quote_, files=files, private=True)

    @staticmethod
    def _file(kind: int, d: dict, name: str, mime: str) -> FileIn:
        media = d.get("media") or {}
        size = 0
        with contextlib.suppress(TypeError, ValueError):
            size = int(d.get("len") or 0)
        return FileIn(ref={"kind": kind, "param": str(media.get("encrypt_query_param") or ""),
                           "url": str(media.get("full_url") or ""), "key": str(media.get("aes_key") or ""),
                           "hex": str(d.get("aeskey") or "") if kind == ITEM_IMAGE else ""},
                      name=name, mime=mime, size=size)

    def _keep_ctx(self, user: str, ctx: str) -> None:
        def fn(d: dict) -> None:
            c = d.setdefault("ctx", {})
            c.pop(user, None)
            c[user] = ctx
            while len(c) > CTX_KEEP:
                del c[next(iter(c))]
        if len(self._ctx_kept) >= CTX_KEEP:
            self._ctx_kept.clear()
        self._ctx_kept[user] = ctx                      # also what a reply uses while wechat.json is damaged
        _save(fn)

    def _ctx(self, user: str) -> str:
        return str((store.load(CID).get("ctx") or {}).get(user) or self._ctx_kept.get(user) or "")

    def _drop_ctx(self, user: str) -> None:
        self._ctx_kept.pop(user, None)
        _save(lambda d: (d.get("ctx") or {}).pop(user, None))

    # ---- sending -----------------------------------------------------------------------------
    async def _send_items(self, chat: str, items: list[dict]) -> str:
        self._need_token()
        state = await asyncio.to_thread(store.load, CID)
        if state.get("expired"):
            raise ChannelError("The WeChat session expired: press Restart in Settings -> Messaging -> WeChat and "
                               "scan the QR code again", "expired")
        ctx = str((state.get("ctx") or {}).get(chat) or self._ctx_kept.get(chat) or "")
        for attempt in range(3):
            client_id = f"hm-{secrets.token_hex(12)}"
            msg: dict[str, Any] = {"from_user_id": "", "to_user_id": chat, "client_id": client_id, "message_type": 2,
                                   "message_state": 2, "item_list": items}
            if ctx:
                msg["context_token"] = ctx
            data = await self._post("ilink/bot/sendmessage", {"msg": msg})
            ret, errcode, errmsg = _code(data)
            if not ret and not errcode:
                self._seen_at = time.time()
                return str(data.get("message_id") or client_id)
            if _expired(data) or _stale(data):
                if not ctx:
                    raise ChannelError("WeChat did not take the message: write to the bot in WeChat first (it can "
                                       "only answer a conversation you opened), or scan the QR code again if the "
                                       "session expired", "no_context")
                ctx = ""                                   # this conversation's token went stale: once without
                await asyncio.to_thread(self._drop_ctx, chat)
                continue
            if LIMITED in (ret, errcode) and attempt < 2:
                await _sleep(3.0 * (attempt + 1))
                continue
            raise ChannelError(f"WeChat refused the message (error {ret or errcode}"
                               + (f": {errmsg[:120]}" if errmsg else "") + ")", "refused")
        raise ChannelError("WeChat: too many messages, try again later", "rate_limited")

    async def _send(self, chat: str, item: dict) -> Sent:
        mid = await self._send_items(chat, [item])
        await self._stop_typing(chat)
        return Sent(mid, chat)

    async def send(self, chat: str, text: str, *, thread: str | None = None, reply_to: str | None = None,
                   buttons: Any = None, silent: bool = False, incoming: Incoming | None = None) -> Sent | None:
        return await self._send(chat, {"type": ITEM_TEXT, "text_item": {"text": text if text and text.strip() else "…"}})

    async def send_file(self, chat: str, path: Path, caption: str = "", *, thread: str | None = None,
                        voice: bool = False, reply_to: str | None = None) -> Sent | None:
        path = Path(path)
        if path.stat().st_size > MAX_SEND_MB * 1024 * 1024:
            raise ChannelError(f"WeChat: files above {MAX_SEND_MB} MB are not sent from this server", "too_big")
        self._need_token()
        mime = _mime(path.name)
        kind = ITEM_IMAGE if mime.startswith("image/") else ITEM_VIDEO if mime.startswith("video/") else ITEM_FILE
        field, media_type = MEDIA[kind][:2]
        key, filekey = secrets.token_bytes(16), secrets.token_hex(16)

        def seal() -> tuple[int, bytes, str]:
            plain = path.read_bytes()
            return len(plain), encrypt(plain, key), hashlib.md5(plain).hexdigest()   # iLink's checksum, not security
        size, cipher, md5 = await asyncio.to_thread(seal)
        up = await self._post("ilink/bot/getuploadurl", {
            "filekey": filekey, "media_type": media_type, "to_user_id": chat, "rawsize": size,
            "rawfilemd5": md5, "filesize": len(cipher), "no_need_thumb": True, "aeskey": key.hex()})
        url = str(up.get("upload_full_url") or "")
        if not url and up.get("upload_param"):
            url = (f"{cdn_base()}/upload?encrypted_query_param={quote(str(up['upload_param']), safe='')}"
                   f"&filekey={quote(filekey, safe='')}")
        if not url or not _allowed_cdn(url):
            raise ChannelError("WeChat gave no upload address for the file", "no_upload")
        param = ""
        for attempt in range(3):                           # network errors and 5xx: tried 3 times
            try:
                r = await self._client().post(url, content=cipher, headers={"Content-Type": "application/octet-stream"},
                                              timeout=120)
            except httpx.HTTPError as e:
                if attempt == 2:
                    raise ChannelError(f"WeChat CDN unreachable ({type(e).__name__})", "network") from None
                continue
            param = r.headers.get("x-encrypted-param") or ""
            if r.status_code == 200 and param:
                break
            if 400 <= r.status_code < 500 or attempt == 2:
                raise ChannelError(f"WeChat CDN refused the file (HTTP {r.status_code})", "upload_failed")
        media = {"encrypt_query_param": param, "aes_key": base64.b64encode(key.hex().encode()).decode(),
                 "encrypt_type": 1}
        extra = {ITEM_IMAGE: {"mid_size": len(cipher)}, ITEM_VIDEO: {"video_size": len(cipher), "video_md5": md5},
                 ITEM_FILE: {"file_name": path.name, "len": str(size)}}[kind]
        item = {"type": kind, field: {"media": media, **extra}}
        if caption and caption.strip():                    # captions go as their own message (as WeChat does)
            await self._send_items(chat, [{"type": ITEM_TEXT, "text_item": {"text": caption}}])
        return await self._send(chat, item)

    async def download(self, f: FileIn, dest: Path) -> Path:
        ref = f.ref if isinstance(f.ref, dict) else {}
        url = str(ref.get("url") or "")
        if url and not _allowed_cdn(url):
            raise ChannelError("WeChat: refused a file address outside WeChat's CDN", "bad_url")
        if not url:
            if not ref.get("param"):
                raise ChannelError("WeChat gave no address for this file", "no_media")
            url = f"{cdn_base()}/download?encrypted_query_param={quote(str(ref['param']), safe='')}"
        key = _media_key(ref)
        if key is None and ref.get("kind") != ITEM_IMAGE:
            raise ChannelError("WeChat gave no key for this file", "no_media")
        try:                                               # redirects followed on the CDN only; no token sent there
            async with net.stream(self._client(), url, hops=_allowed_cdn, who="WeChat",
                                  timeout=httpx.Timeout(60.0, connect=10.0)) as r:
                if r.status_code != 200:
                    raise ChannelError(f"WeChat CDN: HTTP {r.status_code}", f"http_{r.status_code}")
                buf = await net.read_capped(r, DOWNLOAD_MAX + 16, f"WeChat: files above {DOWNLOAD_MAX // 1024 // 1024}"
                                            " MB are not fetched by this server")
        except httpx.HTTPError as e:
            raise ChannelError(f"WeChat CDN unreachable ({type(e).__name__})", "network") from None
        if not dest.suffix:                                # a name of its own: `report.bin` of an earlier file is kept
            from ..core import _unique
            dest = await asyncio.to_thread(_unique, dest.with_suffix(mimetypes.guess_extension(f.mime or "") or ".bin"))
            try:
                await asyncio.to_thread(lambda: dest.write_bytes(decrypt(buf, key) if key else buf))
            except BaseException:
                dest.unlink(missing_ok=True)               # the name reserved here: nobody else's file
                raise
            return dest
        await asyncio.to_thread(lambda: dest.write_bytes(decrypt(buf, key) if key else buf))
        return dest

    # ---- typing ------------------------------------------------------------------------------
    async def _ticket(self, chat: str) -> str:
        got = self._tickets.get(chat)
        if got and time.time() - got[1] < TICKET_TTL:
            return got[0]
        ctx = await asyncio.to_thread(self._ctx, chat)
        payload = {"ilink_user_id": chat, **({"context_token": ctx} if ctx else {})}
        data = await self._post("ilink/bot/getconfig", payload, timeout=10)
        ticket = str(data.get("typing_ticket") or "") if not _code(data)[0] else ""
        if ticket:
            self._tickets[chat] = (ticket, time.time())
        return ticket

    async def _typing(self, chat: str, ticket: str, status: int) -> None:
        await self._post("ilink/bot/sendtyping", {"ilink_user_id": chat, "typing_ticket": ticket, "status": status},
                         timeout=10)

    async def typing(self, chat: str, thread: str | None = None) -> None:
        if not self._token() or not self._typed.ready(chat):   # tried at most every TYPING_EVERY, ticket or not
            return
        try:
            ticket = await self._ticket(chat)
            if ticket:
                await self._typing(chat, ticket, 1)
        except ChannelError as e:
            log.debug("messaging wechat: typing not shown: %s", e)

    async def _stop_typing(self, chat: str) -> None:
        got = self._tickets.get(chat)
        if self._typed.forget(chat) and got:
            with contextlib.suppress(ChannelError):
                await self._typing(chat, got[0], 2)


ADAPTER = WeChatChannel
