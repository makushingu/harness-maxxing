"""Signal, through signal-cli (https://github.com/AsamK/signal-cli), run by the server as a child process.

Engine: the official GraalVM native build of signal-cli ("Linux-native" release archive: one binary, no Java). Pinned
here (SIGNAL_CLI_VERSION / SIGNAL_CLI_URL / SIGNAL_CLI_SHA256: the one place that downloads it, declared in deps.toml
[signal-cli]), downloaded on demand by start() into a private work folder, checked against its sha256 BEFORE it is
extracted, installed root-owned under <state>/tools/signal-cli/<version> with a `current` link. signal-cli publishes no
native build for arm64 (there it needs Java 25 and a self-built libsignal): Signal is refused there with a clear message.

Process: `signal-cli --config <state>/messaging/signal --scrub-log jsonRpc` in multi-account mode (no `-a`): JSON-RPC
over its stdin/stdout - no TCP or HTTP port, so no other local user can drive the account - restarted with a backoff,
with a minimal environment (none of the server's keys). Incoming messages are its "receive" notifications.

Two setup modes (field "mode"):
- "link" (default, recommended): signal-cli becomes a linked device of a Signal account (startLink -> an
  sgnl://linkdevice URI shown as a QR code by Settings -> finishLink). Best with a SECOND number / phone for the bot:
  the owner writes to that number and links with the code of Settings. With the owner's own account, the conversation
  with Harness is "Note to Self" (the owner's messages to their own number arrive as sync messages): the account holder
  is the owner, no link code, and every other chat is ignored.
- "register": a dedicated number registered by signal-cli itself (number -> captcha when Signal asks for one ->
  the SMS code -> verify).

Session places (modes "threads" / "mirror", option "places"): Signal has no threads, so each open session gets a
Signal GROUP of its own (caps.rooms; at most MAX_GROUPS, each one shows in the phone's chat list):
- "groups" (default): `updateGroup` creates it (name = the session title cut to Signal's 32 characters, description =
  where it lives and its web link, only admins may add members), `updateGroup` renames it, closing removes the owner
  then `quitGroup` (delete). Members: the bot's account and the owner when they are two accounts (a second number, or
  "register"); with the owner's own account (link + Note to Self) the group has no other member, and what the owner
  writes there reaches signal-cli as SYNC messages (sentMessage + groupInfo): accepted for our groups only - the
  owner's other groups are never read nor answered.
- "none": one conversation only (caps.threads off: no thread mode; the mirror copies into that conversation).
The places' space is the fixed key SPACE (no real conversation); a place id is "group:<groupId>". A send / rename to a
group the bot is no longer in raises "thread_gone" (the core opens a new one); a group update in one of our groups
(the owner left, the group was deleted) is checked with `listGroups` and reported to the sync (`place_gone`).
The JSON-RPC parameter names are signal-cli's CLI options in camelCase, gathered in the RPC_* constants.

Privacy: people who are not the owner never get an answer (no "how to link" reply to the contacts of a linked personal
account): only a message carrying the pending link code reaches the core. Attachments signal-cli downloads are moved
into the topic when used and the others deleted after ATTACH_KEEP. Phone numbers are never logged in full.
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import mimetypes
import os
import platform
import re
import shutil
import tarfile
import time
from pathlib import Path
from typing import Any

from ... import bus, config
from .. import net, store
from ..base import Button, Caps, Channel, ChannelError, Field, FileIn, Incoming, Sent

log = logging.getLogger("maxxing.messaging")

CID = "signal"
MODES = ("link", "register")
SIGNAL_CLI_VERSION = "0.14.10"
SIGNAL_CLI_URL = "https://github.com/AsamK/signal-cli/releases/download/v{v}/signal-cli-{v}-Linux-native.tar.gz"
# sha256 of the official release asset (equal to the digest GitHub shows for it); no native build for aarch64
SIGNAL_CLI_SHA256 = {
    "x86_64": "db9297789c5bbc6131df505d2f37abe43efa0b54200585f5e56b478e1cd93916",
}
TOOLS_DIR = ("tools", "signal-cli")
DATA_DIR = ("messaging", "signal")
DEVICE_NAME = "Harness Maxxing"
CAPTCHA_URL = "https://signalcaptchas.org/registration/generate.html"
DOWNLOAD_TIMEOUT = 1800.0
BINARY_MAX = 1024 * 1024 * 1024    # the binary in the archive (~400 MB today)
CALL_TIMEOUT = 60.0
LINK_TIMEOUT = 300.0               # finishLink waits for the phone this long at most per QR code
LINK_TRIES = 6                     # then the setup screen asks for a restart (no endless calls to Signal)
BACKOFF_MAX = 300.0
TYPING_EVERY = 10.0                # Signal shows "typing…" ~15 s
OWN_KEEP = 2000
AUTHORS_KEEP = 2000
ATTACH_KEEP = 2 * 86400            # attachments signal-cli downloaded and nobody used
FILE_MAX_MB = 100
VOTE = {"👍": "1", "👎": "2"}       # a reaction on a numbered choice of the bot
_VARIANTS = re.compile("[\ufe0f\U0001F3FB-\U0001F3FF]")   # skin tones / emoji style: 👍🏽 is a 👍
_NUMBER = re.compile(r"^\+[1-9]\d{6,14}$")
_ATTACH_ID = re.compile(r"^[A-Za-z0-9._-]{1,200}$")
_TS = re.compile(r"\d{1,20}")
_LINK_CODE = re.compile(r"HM-\d{6}", re.I)
NOT_CONNECTED = "Signal is not connected"
# session places (Signal groups)
SPACE = "signal:sessions"          # the key of the places' space: no real conversation behind it
PLACES = ("groups", "none")
MAX_GROUPS = 30                    # every group shows in the phone's chat list: fewer than Discord channels
GROUP_NAME_MAX = 32                # Signal's limit on a group name
GROUP_ABOUT_MAX = 480              # ... and on its description
GROUP_CHECK_EVERY = 5.0            # one listGroups per group update burst
# signal-cli JSON-RPC parameter names (its CLI options in camelCase): the one place to fix them
RPC_GROUP_ID = "groupId"           # updateGroup / quitGroup / send / listGroups: -g, --group-id
RPC_NAME = "name"                  # updateGroup -n, --name
RPC_ABOUT = "description"          # updateGroup -d, --description
RPC_MEMBERS = "member"             # updateGroup -m, --member (a list)
RPC_REMOVE = "removeMember"        # updateGroup -r, --remove-member (a list)
RPC_ADD_PERM = "setPermissionAddMember"   # updateGroup --set-permission-add-member every-member|only-admins
RPC_DELETE = "delete"              # quitGroup --delete: its local data too
# signal-cli's refusals for a group the account left / never had (NotAGroupMemberException, GroupNotFoundException)
_GONE = ("not a member", "notagroupmember", "group not found", "groupnotfound", "unknown group", "invalid group id",
         "group does not exist")
_EXT = {"audio/aac": ".aac", "audio/mp4": ".m4a", "audio/ogg": ".ogg", "audio/mpeg": ".mp3", "image/jpeg": ".jpg",
        "image/png": ".png", "image/webp": ".webp", "image/gif": ".gif", "video/mp4": ".mp4",
        "application/pdf": ".pdf", "text/plain": ".txt"}

LINK_STEPS = [
    ("Best: a second phone number for Harness (a cheap SIM or a second phone with Signal). You then write to that "
     "number from your own Signal, and link with the code shown here."),
    "On the phone of the account Harness should use: Signal -> Settings -> Linked devices -> Link new device.",
    "Scan this QR code.",
    "Your own account works too: then write to Harness in \"Note to Self\" (Harness ignores your other chats).",
]
REGISTER_STEPS = [
    "Enter a phone number that is NOT used by a Signal app (it becomes Harness's own account) and save.",
    (f"If Signal asks for a captcha: open {CAPTCHA_URL}, solve it, right-click \"Open Signal\", copy the link, paste "
     "it in Captcha and save again."),
    "Signal sends a code by SMS to that number: enter it in Verification code and save again.",
    "Then write to that number from your own Signal and link with the code shown here.",
]


def machine() -> str:
    m = platform.machine().lower()
    return {"amd64": "x86_64", "arm64": "aarch64"}.get(m, m)


def supported() -> str:
    """The pinned build for this machine, or ChannelError (arm64: no native build of signal-cli)."""
    m = machine()
    if m not in SIGNAL_CLI_SHA256:
        raise ChannelError(f"Signal is not available on this server ({m}): signal-cli publishes a ready-made build for "
                           "x86_64 only (on arm64 it needs Java 25 and a self-built libsignal).", "unsupported")
    return m


def tools_dir() -> Path:
    return config.state_dir(*TOOLS_DIR)


def binary(version: str = SIGNAL_CLI_VERSION) -> Path:
    return config.STATE.joinpath(*TOOLS_DIR, version, "signal-cli")


def installed() -> bool:
    b = binary()
    cur = config.STATE.joinpath(*TOOLS_DIR, "current")
    return b.is_file() and os.access(b, os.X_OK) and cur.is_symlink() and cur.resolve() == b.parent.resolve()


def data_dir() -> Path:
    d = config.state_dir(*DATA_DIR)
    with contextlib.suppress(OSError):
        d.chmod(0o700)
    return d


def _mask(text: Any) -> str:
    """Phone numbers in a text -> "+33…78" (logs, errors shown in the log)."""
    return re.sub(r"\+\d{4,15}", lambda m: f"{m.group(0)[:3]}…{m.group(0)[-2:]}", str(text or ""))


def _child_env() -> dict[str, str]:
    """signal-cli gets a minimal environment: none of the server's keys or settings."""
    env = {k: v for k, v in os.environ.items() if k in ("PATH", "LANG", "LC_ALL", "USER")}
    env["HOME"] = str(data_dir())
    tmp = config.state_dir("tmp")
    with contextlib.suppress(OSError):
        tmp.chmod(0o700)
    env["TMPDIR"] = str(tmp)
    return env


def _not_installed(why: Any) -> ChannelError:
    return ChannelError(f"signal-cli could not be installed: {why}", "install_failed")


def _install_sync() -> dict:
    """Download, check, extract, switch `current`. Nothing runs or is extracted before the sha256 matched."""
    from ... import deps
    m = supported()
    if installed():
        return {"ok": True, "installed": False, "version": SIGNAL_CLI_VERSION}
    final = binary().parent
    url = SIGNAL_CLI_URL.format(v=SIGNAL_CLI_VERSION)
    with deps.work_dir() as w:
        try:
            archive = deps.fetch_verified(url, SIGNAL_CLI_SHA256[m], w / "signal-cli.tar.gz", timeout=DOWNLOAD_TIMEOUT)
        except deps.DepError as e:
            raise _not_installed(e) from None
        out = w / "x"
        out.mkdir()
        try:
            with tarfile.open(archive, "r:gz") as tf:
                member = next((t for t in tf.getmembers() if t.isfile() and Path(t.name).name == "signal-cli"
                               and Path(t.name).parts[-2:-1] in ((), ("bin",))), None)
                if member is None or member.size > BINARY_MAX:
                    raise _not_installed("the archive has no signal-cli binary")
                src = tf.extractfile(member)
                if src is None:
                    raise _not_installed("unreadable archive")
                with src, open(out / "signal-cli", "wb") as dst:
                    shutil.copyfileobj(src, dst, 1 << 20)
        except tarfile.TarError as e:
            raise _not_installed(f"bad archive ({e})") from None
        b = out / "signal-cli"
        b.chmod(0o755)
        with contextlib.suppress(PermissionError):
            os.chown(b, 0, 0)
        sha = deps.file_sha(b)
        base = tools_dir()
        tmp = base / f".{SIGNAL_CLI_VERSION}.new"
        shutil.rmtree(tmp, ignore_errors=True)
        tmp.mkdir(mode=0o755)
        shutil.move(str(b), tmp / "signal-cli")
        shutil.rmtree(final, ignore_errors=True)
        os.replace(tmp, final)
    deps._symlink(final, base / "current")                 # noqa: SLF001 - the same atomic switch as deps updates
    for d in base.iterdir():                               # older versions: not used any more
        if d.name not in ("current", SIGNAL_CLI_VERSION) and not d.name.startswith("."):
            shutil.rmtree(d, ignore_errors=True)
    with contextlib.suppress(Exception):
        deps.write_record("signal-cli", {"version": SIGNAL_CLI_VERSION, "files": {str(final / "signal-cli"): sha}})
    log.info("signal: signal-cli %s installed", SIGNAL_CLI_VERSION)
    return {"ok": True, "installed": True, "version": SIGNAL_CLI_VERSION}


def _move(src: Path, dest: Path) -> None:
    """A rename when on the same disk, else a copy then the source removed."""
    try:
        os.replace(src, dest)
    except OSError:
        shutil.copyfile(src, dest)
        with contextlib.suppress(OSError):
            src.unlink()


def _ext(mime: str) -> str:
    m = (mime or "").split(";")[0].strip().lower()
    return _EXT.get(m) or mimetypes.guess_extension(m) or ""


def _caps(places: str) -> Caps:
    return Caps(threads=places == "groups", rooms=True, max_threads=MAX_GROUPS, edit=False, buttons=0, reply=True,
                typing=True, max_chars=4000, max_file_mb=FILE_MAX_MB, voice_out=True, markdown="plain")


class _PlacesCaps:
    """`caps` follow the "places" option (no thread mode with "none"). Read on the class (api/messaging.py does
    `cls.caps`), it gives the default ("groups"). A plain descriptor without __set__: tests may still assign `ch.caps`."""

    def __get__(self, obj: Any, owner: Any = None) -> Caps:
        return _caps(obj.places if obj is not None else PLACES[0])


def _group_name(title: str) -> str:
    """A place title within Signal's 32 characters: "[emoji ]project/topic · session" keeps the emoji and the session
    title when the whole does not fit (the description says where it lives)."""
    title = " ".join(str(title or "").split()) or "Harness"
    if len(title) > GROUP_NAME_MAX and " · " in title:
        head, tail = title.split(" · ", 1)
        icon = head.split(" ", 1)[0] if " " in head and not head[0].isalnum() else ""
        title = f"{icon} {tail}".strip()
    return title if len(title) <= GROUP_NAME_MAX else title[: GROUP_NAME_MAX - 1].rstrip() + "…"


def _gone(e: ChannelError) -> bool:
    low = str(e).lower().replace("'", "")
    return e.code == "refused" and any(g in low or g in low.replace(" ", "") for g in _GONE)


class SignalChannel(Channel):
    id = CID
    name = "Signal"
    caps = _PlacesCaps()                                   # type: ignore[assignment]
    docs = "messaging.md#signal"

    def __init__(self, core: Any):
        super().__init__(core)
        mode = str((store.settings(CID)["options"] or {}).get("mode") or "link")
        self.mode = mode if mode in MODES else "link"
        self._state = "stopped"
        self._error = ""
        self._seen = 0.0
        self._qr = ""
        self._proc: Any = None
        self._task: asyncio.Task | None = None
        self._stopping = False
        self._calls: dict[int, asyncio.Future] = {}
        self._n = 0
        self._own = net.Lru(OWN_KEEP)                 # timestamps the bot sent
        self._authors = net.Lru(AUTHORS_KEEP)         # chat|timestamp -> author
        self._typed = net.Throttle(TYPING_EVERY)
        self._backoff = net.Backoff(cap=BACKOFF_MAX, jitter=0.0, healthy=120.0)
        self._pruned = 0.0
        self._acct: dict | None = None                # the store's account, read once (this adapter writes it)
        self._places: set[str] = set()                # "group:<id>" known to be session places (store.place_of)
        self._where = net.Lru(OWN_KEEP)               # timestamp -> group, for messages of the places
        self._checked = net.Throttle(GROUP_CHECK_EVERY)

    @property
    def places(self) -> str:
        p = str((store.settings(CID)["options"] or {}).get("places") or PLACES[0])
        return p if p in PLACES else PLACES[0]

    @property
    def place_kind(self) -> str:                           # type: ignore[override]
        return "groups" if self.places == "groups" else ""

    # ---- account ----------------------------------------------------------------------------
    def _account(self) -> dict:
        if self._acct is None:
            a = store.load(CID).get("account")
            self._acct = a if isinstance(a, dict) and (a.get("number") or a.get("aci")) else {}
        return self._acct

    def _set_account(self, a: dict) -> None:
        def write(d: dict) -> None:
            d["account"] = a
            d.pop("reg", None)
        store.change(CID, write)
        self._acct = a

    def _acct_id(self) -> str:
        a = self._account()
        return str(a.get("number") or a.get("aci") or "")

    def _me(self) -> set[str]:
        a = self._account()
        return {str(x) for x in (a.get("number"), a.get("aci")) if x}

    # ---- setup -------------------------------------------------------------------------------
    @classmethod
    def fields(cls) -> list[Field]:
        return [
            Field("mode", "Connection", kind="select", options=list(MODES), placeholder="link", required=False,
                  help="link (recommended) = Harness becomes a linked device of a Signal account, by QR code: best "
                       "with a second number for Harness; your own account works too (Note to Self). register = a "
                       "spare number registered by Harness itself (SMS code)."),
            Field("number", "Phone number", required=False, placeholder="+33612345678",
                  help="register only: the number Harness registers, with its country code. It must not be used by "
                       "a Signal app (registering it would sign that app out)."),
            Field("captcha", "Captcha", secret=True, required=False, kind="password",
                  help=f"register only, when Signal asks for it: open {CAPTCHA_URL}, solve it, right-click "
                       "\"Open Signal\" and copy the link (signalcaptcha://…)."),
            Field("code", "Verification code", secret=True, required=False, kind="text", placeholder="123456",
                  help="register only: the code Signal sent by SMS, after the first save."),
            Field("pin", "Registration lock PIN", secret=True, required=False, kind="password",
                  help="register only: when the number had a Signal PIN (registration lock)."),
            Field("places", "Session places", kind="select", options=list(PLACES), placeholder=PLACES[0],
                  required=False,
                  help=f"groups = in the threads / mirror modes, a Signal group per open session (at most "
                       f"{MAX_GROUPS}, each one in your chat list). none = one conversation only."),
        ]

    async def check(self, values: dict[str, str]) -> dict:
        supported()
        mode = (values.get("mode") or "link").strip() or "link"
        if mode not in MODES:
            raise ChannelError(f"Unknown connection {mode!r} (link or register)", "bad_mode")
        if mode == "link":
            return {"name": "Signal (linked device)", "mode": "link",
                    "next": "Scan the QR code shown here with Signal -> Settings -> Linked devices."}
        number = re.sub(r"[\s().-]", "", values.get("number") or "")
        if not _NUMBER.match(number):
            raise ChannelError("The phone number must be in international format, e.g. +33612345678", "bad_number")
        values["number"] = number
        running = (getattr(self.core, "channels", None) or {}).get(CID)
        if isinstance(running, SignalChannel) and running._alive():
            if running._account().get("number") == number and not re.sub(r"\D", "", values.get("code") or ""):
                # this number is the account already: saving other options must not ask Signal for a new SMS
                return {"name": number, "mode": "register", "registered": True,
                        "next": "Registered. Write to this number from your own Signal and send the link code."}
            return await running._register_step(values)
        return {"name": number, "mode": "register",
                "next": "Harness installs signal-cli, then asks Signal for a code by SMS (see this screen)."}

    def setup_info(self) -> dict:
        state = self._state
        if state == "stopped" and not installed():
            state = "not_installed"
        info: dict[str, Any] = {"mode": self.mode, "state": state, "error": self._error,
                                "number": self._acct_id(), "version": SIGNAL_CLI_VERSION,
                                "steps": LINK_STEPS if self.mode == "link" else REGISTER_STEPS,
                                "captcha_url": CAPTCHA_URL, "qr": self._qr if state == "waiting_qr" else ""}
        try:
            supported()
        except ChannelError as e:
            info["error"] = str(e)
            info["state"] = "unsupported"
        return info

    # ---- lifecycle ---------------------------------------------------------------------------
    async def start(self) -> None:
        supported()
        self._stopping = False
        self._set_state("starting")
        self._task = self.spawn(net.reconnect(self._once, stopping=lambda: self._stopping, backoff=self._backoff,
                                              on_error=self._failed), "signal")

    async def stop(self) -> None:
        self._stopping = True
        await self._kill()
        if self._task is not None and not self._task.done() and self._task is not asyncio.current_task():
            self._task.cancel()
        self._state = "stopped"

    async def forget(self) -> None:
        """Remove the account data of signal-cli (keys, contacts, attachments). Not called by the API yet."""
        await self.stop()
        await asyncio.to_thread(shutil.rmtree, config.STATE.joinpath(*DATA_DIR), True)

    def health(self) -> dict:
        return {"ok": self._state == "connected", "error": self._error, "seen": self._seen, "state": self._state}

    async def install(self) -> dict:
        """signal-cli at the pinned version (quick when already there)."""
        return await asyncio.to_thread(_install_sync)

    def _set_state(self, state: str, error: str | None = None) -> None:
        self._state = state
        if error is not None:
            self._error = error
        bus.invalidate("messaging")

    def _alive(self) -> bool:
        p = self._proc
        return p is not None and getattr(p, "returncode", None) is None

    async def _once(self) -> str:
        """Install when needed, then one run of signal-cli. net.Fatal: the user must act (Restart / setup again)."""
        try:
            if not installed():
                self._set_state("installing", "")
            await self.install()
        except ChannelError as e:
            raise net.Fatal(str(e)) from None
        except Exception as e:  # noqa: BLE001
            log.exception("signal: install failed")
            raise net.Fatal(str(_not_installed(type(e).__name__))) from None
        reason = await self._run_once()
        if reason == "stop":
            raise net.Fatal()
        if reason == "again":                              # linked / registered: start with the account at once
            self._backoff.reset()
        return reason

    def _failed(self, e: BaseException) -> None:
        if not isinstance(e, net.Fatal):
            log.warning("signal: run failed (%s)", type(e).__name__)
        elif e.args:                                       # none: the state already says why
            self._set_state("error", str(e))
            log.warning("signal: %s", _mask(e))

    async def _spawn(self) -> Any:
        """The signal-cli process (tests replace this with a fake one)."""
        return await asyncio.create_subprocess_exec(
            str(binary()), "--config", str(data_dir()), "--scrub-log", "--trust-new-identities", "on-first-use",
            "jsonRpc", "--receive-mode", "on-start", "--ignore-stories", "--ignore-avatars", "--ignore-stickers",
            cwd=str(data_dir()), stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE, env=_child_env(), limit=2 ** 24)

    async def _run_once(self) -> str:
        """Run signal-cli until it exits (or the work of this run is done). Returns "again", "stop" or "exited"."""
        if not self._account() and self.mode == "link":
            if await asyncio.to_thread(store.unreadable, CID):
                # no account only because the state cannot be read: never wipe the keys of a linked account
                self._acct = None
                self._set_state("error", "The Signal state (messaging/signal.json) cannot be read: nothing was "
                                         "deleted. Repair or remove it, then restart Signal.")
                return "stop"
            # a fresh link: leftovers of an earlier account would make finishLink refuse ("already exists")
            await asyncio.to_thread(self._wipe_data)
        try:
            proc = await self._spawn()
        except OSError as e:
            self._set_state("error", f"signal-cli did not start: {e}")
            return "exited"
        self._proc = proc
        reader = self.spawn(self._read(proc), "signal-out")
        err_task = self.spawn(self._drain(proc), "signal-err") if getattr(proc, "stderr", None) else None
        work = self.spawn(self._work(), "signal-work")
        reason = "exited"
        try:
            done, _ = await asyncio.wait({reader, work}, return_when=asyncio.FIRST_COMPLETED)
            if work in done and not work.cancelled() and work.exception() is None:
                reason = work.result() or "exited"
        finally:
            self._proc = None
            for fut in self._calls.values():
                if not fut.done():
                    fut.set_exception(ChannelError(NOT_CONNECTED, "not_connected"))
            self._calls.clear()
            for t in (work, reader, err_task):
                if t is not None and not t.done():
                    t.cancel()
            await self._kill(proc)
            if self._state in ("connected", "starting") and not self._stopping:
                self._set_state("starting")
        return reason

    async def _work(self) -> str:
        """What this run is for: receive (an account), show a QR code (link) or wait for the SMS code (register)."""
        if self._account():
            def drop() -> None:                            # one-shot values of the registration
                for key in ("code", "captcha"):
                    if store.secret(CID, key):
                        store.set_secret(CID, key, None)
            await asyncio.to_thread(drop)
            try:
                got = await self._call("listAccounts", {}, account=False)
            except ChannelError as e:
                if e.code != "not_connected":              # not_connected: the process ended, the next run says why
                    self._set_state("error", f"signal-cli does not answer: {_mask(e)}")
                return "exited"
            number = str(self._account().get("number") or "")
            if isinstance(got, list) and number and number not in {str((a or {}).get("number") or "")
                                                                   for a in got if isinstance(a, dict)}:
                self._set_state("error", f"signal-cli does not know the account {_mask(number)}: set Signal up again.")
                return "exited"
            self._seen = time.time()
            self._set_state("connected", "")
            await asyncio.to_thread(self._prune)
            await asyncio.Event().wait()                   # until the process exits or the channel stops
        if self.mode == "link":
            return await self._link()
        await self._register_pending()
        await asyncio.Event().wait()
        return "exited"

    async def _link(self) -> str:
        for _ in range(LINK_TRIES):
            try:
                got = await self._call("startLink", {}, account=False)
            except ChannelError as e:
                self._set_state("error", f"Signal did not give a link code: {e}")
                return "exited"
            uri = str((got or {}).get("deviceLinkUri") or "")
            if not uri.startswith("sgnl://"):
                self._set_state("error", "Signal did not give a link code")
                return "exited"
            self._qr = uri
            self._set_state("waiting_qr", "")
            try:
                res = await self._call("finishLink", {"deviceLinkUri": uri, "deviceName": DEVICE_NAME},
                                       account=False, timeout=LINK_TIMEOUT + 30)
            except ChannelError as e:
                if e.code == "timeout":
                    continue                               # QR code expired: a new one
                self._set_state("error", f"Linking failed: {_mask(e)}")
                return "exited"
            finally:
                self._qr = ""
            await self._linked(res or {})
            return "again"
        self._set_state("link_expired", "The QR code expired: restart Signal in Settings to get a new one.")
        return "stop"

    async def _linked(self, res: dict) -> None:
        number = str(res.get("number") or "")
        aci = str(res.get("aci") or "")
        await asyncio.to_thread(self._set_account, {"number": number, "aci": aci, "mode": "link", "at": time.time()})
        me = aci or number
        if me and not store.settings(CID)["owners"]:
            # the account holder is the owner: "Note to Self" is the conversation with Harness until someone links
            # another number with the code of Settings (a second-number setup)
            await asyncio.to_thread(store.update, CID, owners=[me], home=number or aci, home_name="Note to Self",
                                    enabled=True)
        log.info("signal: linked to %s", _mask(number) or "an account without number")
        self._set_state("starting", "")

    # ---- register mode -----------------------------------------------------------------------
    def _values(self) -> dict[str, str]:
        opts = store.settings(CID)["options"] or {}
        return {"number": str(opts.get("number") or ""), "captcha": store.secret(CID, "captcha"),
                "code": store.secret(CID, "code"), "pin": store.secret(CID, "pin")}

    @staticmethod
    def _reg() -> dict:
        return store.load(CID).get("reg") or {}

    async def _register_pending(self) -> None:
        values = await asyncio.to_thread(self._values)
        if not _NUMBER.match(values["number"]):
            self._set_state("error", "Enter the phone number to register in Settings -> Messaging -> Signal.")
            return
        reg = await asyncio.to_thread(self._reg)
        if reg.get("number") == values["number"] and not (values.get("code") or "").strip():
            self._set_state("waiting_code", "")            # an SMS is on its way: no second one at each restart
            return
        try:
            await self._register_step(values)
        except ChannelError as e:
            self._set_state("captcha" if e.code == "captcha" else "error", str(e))

    async def _register_step(self, values: dict[str, str]) -> dict:
        """One step of the registration on the running signal-cli: verify the code when one is given for the pending
        number, else ask Signal for an SMS code (with the captcha when there is one). ChannelError for the user."""
        number = values["number"]
        code = re.sub(r"\D", "", values.get("code") or "")
        if code and (await asyncio.to_thread(self._reg)).get("number") == number:
            params: dict[str, Any] = {"account": number, "verificationCode": code}
            if (values.get("pin") or "").strip():
                params["pin"] = values["pin"].strip()
            await self._call("verify", params, account=False, timeout=120)

            def done() -> None:
                self._set_account({"number": number, "aci": "", "mode": "register", "at": time.time()})
                store.set_secret(CID, "code", None)
            await asyncio.to_thread(done)
            with contextlib.suppress(ChannelError):
                await self._call("updateProfile", {"account": number, "givenName": "Harness", "familyName": "Maxxing"},
                                 account=False)
            log.info("signal: %s registered", _mask(number))
            self._set_state("starting", "")
            if self._proc is not None:
                self.spawn(self._kill(), "signal-restart")       # loaded with its account at the next start
            return {"name": number, "mode": "register", "registered": True,
                    "next": "Registered. Write to this number from your own Signal and send the link code."}
        params = {"account": number}
        if captcha := (values.get("captcha") or "").strip():
            params["captcha"] = captcha
        try:
            await self._call("register", params, account=False, timeout=120)
        except ChannelError as e:
            if "captcha" in str(e).lower():
                raise ChannelError(f"Signal asks for a captcha: open {CAPTCHA_URL}, solve it, right-click "
                                   "\"Open Signal\", copy the link, paste it in Captcha and save again.",
                                   "captcha") from None
            raise
        await asyncio.to_thread(store.change, CID, lambda d: d.__setitem__("reg", {"number": number, "at": time.time()}))
        self._set_state("waiting_code", "")
        return {"name": number, "mode": "register",
                "next": "Signal sent a code by SMS: enter it in Verification code and save again."}

    # ---- the process -------------------------------------------------------------------------
    def _wipe_data(self) -> None:
        d = data_dir()
        for p in d.iterdir():
            if p.is_dir() and not p.is_symlink():
                shutil.rmtree(p, ignore_errors=True)
            else:
                p.unlink(missing_ok=True)

    def _prune(self) -> None:
        """Attachments signal-cli downloaded that nobody used (other chats, old ones)."""
        self._pruned = time.time()
        old = self._pruned - ATTACH_KEEP
        with contextlib.suppress(OSError), os.scandir(data_dir() / "attachments") as it:
            for p in it:
                with contextlib.suppress(OSError):
                    if p.is_file(follow_symlinks=False) and p.stat().st_mtime < old:
                        os.unlink(p.path)

    async def _read(self, proc: Any) -> None:
        while True:
            try:
                line = await proc.stdout.readline()
            except ValueError:                             # a line over the reader's limit: dropped, not fatal
                log.warning("signal: an over-long line of signal-cli was skipped")
                continue
            if not line:
                return
            try:
                msg = json.loads(line)
            except ValueError:
                continue
            if isinstance(msg, dict):
                try:
                    await self._on_message(msg)
                except Exception:  # noqa: BLE001 - one odd envelope never stops receiving (nor restarts signal-cli)
                    log.exception("signal: message not handled")

    async def _drain(self, proc: Any) -> None:
        while True:
            line = await proc.stderr.readline()
            if not line:
                return
            log.debug("signal-cli: %s", _mask(line.decode(errors="replace").rstrip()[:300]))

    async def _kill(self, proc: Any = None) -> None:
        proc = proc or self._proc
        if proc is None or getattr(proc, "returncode", 0) is not None:
            return
        with contextlib.suppress(Exception):
            proc.stdin.close()
        try:
            await asyncio.wait_for(proc.wait(), 5)
        except Exception:  # noqa: BLE001
            with contextlib.suppress(ProcessLookupError):
                proc.kill()

    async def _call(self, method: str, params: dict, *, account: bool = True,
                    timeout: float = CALL_TIMEOUT) -> Any:
        """One JSON-RPC request -> its result; ChannelError with signal-cli's reason."""
        proc = self._proc
        acct = self._acct_id() if account else "-"
        if not self._alive() or not acct:
            raise ChannelError(NOT_CONNECTED, "not_connected")
        if account:
            params = {"account": acct, **params}
        self._n += 1
        n = self._n
        fut: asyncio.Future = asyncio.get_running_loop().create_future()
        self._calls[n] = fut
        try:
            proc.stdin.write((json.dumps({"jsonrpc": "2.0", "method": method, "params": params, "id": n}) + "\n").encode())
            await proc.stdin.drain()
            res = await asyncio.wait_for(fut, timeout)
        except (BrokenPipeError, ConnectionResetError):
            raise ChannelError(NOT_CONNECTED, "not_connected") from None
        except TimeoutError:
            raise ChannelError("Signal did not answer in time", "timeout") from None
        finally:
            self._calls.pop(n, None)
        err = res.get("error")
        if err:
            msg = _mask((err.get("message") if isinstance(err, dict) else err) or "refused")
            low = msg.lower()
            if "timed out" in low:
                raise ChannelError(f"Signal: {msg[:300]}", "timeout")
            if "rate limit" in low or "ratelimit" in low:     # the sync stops its pass and goes on later
                raise ChannelError(f"Signal: {msg[:300]}", "rate_limited")
            if "authorizationfailed" in low or "not registered" in low or "unregistered user" in low.replace(" ", ""):
                self._set_state("logged_out", "Signal signed Harness out (device unlinked or number re-registered): "
                                              "set Signal up again.")
            raise ChannelError(f"Signal: {msg[:300]}", "refused")
        self._seen = time.time()
        return res.get("result")

    async def _on_message(self, msg: dict) -> None:
        if "id" in msg and ("result" in msg or "error" in msg):
            try:
                fut = self._calls.pop(int(msg.get("id") or 0), None)
            except (TypeError, ValueError):
                fut = None
            if fut is not None and not fut.done():
                fut.set_result(msg)
            return
        if msg.get("method") != "receive":
            return
        params = msg.get("params") or {}
        if isinstance(params.get("result"), dict):         # subscription form
            params = params["result"]
        acct, me = str(params.get("account") or ""), self._me()
        if acct and me and acct not in me:
            return                                         # another local account (not ours)
        env = params.get("envelope")
        if not isinstance(env, dict):
            return
        self._seen = time.time()
        await self._on_envelope(env)
        if time.time() - self._pruned > 3600:
            await asyncio.to_thread(self._prune)

    # ---- incoming ----------------------------------------------------------------------------
    async def _on_envelope(self, env: dict) -> None:
        got = self._map(env)
        if got is None:
            return
        inc, vote = got
        if inc is None:                                    # an update of one of our groups: still ours?
            if vote and self._checked.ready(vote):
                self.spawn(self._check_group(vote), "signal-group")
            return
        if vote is not None:
            await self._vote(inc, vote)
            return
        if not self._allowed(inc):
            return
        self.spawn(self.core.receive(self, inc), "signal-in")

    def _allowed(self, inc: Incoming) -> bool:
        """Owners always; anyone else only with the pending link code (no answer to a personal account's contacts)."""
        st = store.settings(CID)
        if inc.user in st["owners"]:
            return True
        return bool(_LINK_CODE.search(inc.text or "")) and store.pending_link(CID) is not None

    async def _vote(self, inc: Incoming, emoji: str) -> None:
        """👍 / 👎 on a message of the numbered choice that waits = answer 1 / 2."""
        if inc.user not in store.settings(CID)["owners"]:
            return
        from ..core import CHOICE_TTL
        got = (getattr(self.core, "_choices", None) or {}).get((CID, inc.chat))
        if not got or time.time() - got[0] >= CHOICE_TTL or len(got) < 3 or inc.reply_to not in got[2]:
            return                                         # only a reaction on a message of the choice answers it
        inc.text = VOTE[_VARIANTS.sub("", emoji)]
        inc.files = []
        self.spawn(self.core.receive(self, inc), "signal-vote")

    @staticmethod
    def _group_of(data: dict) -> str:
        g = data.get("groupInfo")
        return str(g.get("groupId") or "") if isinstance(g, dict) else ""

    def _ours(self, gid: str) -> bool:
        """A group is one of our session places (store.place_of, positives cached)."""
        place = f"group:{gid}"
        if not gid:
            return False
        if place in self._places:
            return True
        if store.place_of(CID, place) is not None:
            self._places.add(place)
            return True
        return False

    def _map(self, env: dict) -> tuple[Incoming | None, str | None] | None:
        """An envelope -> (Incoming, the vote emoji of a reaction or None), or None: not for Harness.
        (None, "group:<id>"): an update without text in one of our groups (someone left, it was deleted...)."""
        me = self._me()
        srcs = (str(env.get("sourceUuid") or ""), str(env.get("sourceNumber") or ""), str(env.get("source") or ""))
        src_uuid, src_num, src_legacy = srcs
        from_me = bool(set(srcs) & me)
        sync = (env.get("syncMessage") or {}).get("sentMessage") if isinstance(env.get("syncMessage"), dict) else None
        thread: str | None = None
        if isinstance(sync, dict):
            # the owner wrote from another device of the account: only "Note to Self" and our session groups (the
            # owner's own account: they are its groups) are messages to Harness - never the owner's other groups
            dest = {str(sync.get(k) or "") for k in ("destination", "destinationNumber", "destinationUuid")} - {""}
            group = self._group_of(sync)
            if not from_me:
                return None
            if group:
                if not self._ours(group):
                    return None
                chat, thread, private = SPACE, f"group:{group}", False
            elif dest & me and not sync.get("groupInfo"):
                chat, private = self._acct_id(), True
            else:
                return None
            data = sync
            user, name, mentioned = self._user(*srcs), "Note to Self", True
        elif isinstance(env.get("dataMessage"), dict):
            data = env["dataMessage"]
            group = self._group_of(data)
            if from_me:
                return None                                # our own sends coming back
            user = self._user(*srcs)
            if not user:
                return None
            name = str(env.get("sourceName") or "")
            if group and self._ours(group):                # a session place: every message is for Harness
                chat, thread, private, mentioned = SPACE, f"group:{group}", False, True
            elif group:
                chat, private = f"group:{group}", False
                mentioned = any(isinstance(m, dict) and ({str(m.get("number") or ""), str(m.get("uuid") or "")} & me)
                                for m in data.get("mentions") or [])
            else:
                chat, private, mentioned = src_num or src_uuid or src_legacy, True, True
        else:
            return None
        conv = thread or chat
        ts = str(data.get("timestamp") or env.get("timestamp") or "")
        if ts in self._own:
            return None                                    # a message the bot sent (loops)
        reaction = data.get("reaction")
        if isinstance(reaction, dict):
            emoji = str(reaction.get("emoji") or "")
            target = str(reaction.get("targetSentTimestamp") or "")
            if reaction.get("isRemove") or _VARIANTS.sub("", emoji) not in VOTE or target not in self._own:
                return None
            return Incoming(chat=chat, user=user, msg_id=ts, user_name=name, thread=thread, private=private,
                            mentioned=True, reply_to=target), emoji
        text = self._text(data, me)
        inc = Incoming(chat=chat, user=user, text=text, msg_id=ts, user_name=name, thread=thread, private=private,
                       mentioned=mentioned)
        quote = data.get("quote")
        if isinstance(quote, dict) and quote.get("id"):
            inc.reply_to = str(quote.get("id"))
            inc.quote = str(quote.get("text") or "")
        for a in data.get("attachments") or []:
            if not isinstance(a, dict) or not a.get("id"):
                continue
            mime = str(a.get("contentType") or "")
            voice = bool(a.get("isVoiceNote") or a.get("voiceNote")) or (mime == "audio/aac" and not a.get("filename"))
            inc.files.append(FileIn(ref=str(a["id"]), name=str(a.get("filename") or ""), mime=mime,
                                    size=int(a.get("size") or 0), voice=voice))
        if not inc.text and not inc.files:
            if thread and not data.get("reaction") and str((data.get("groupInfo") or {}).get("type") or "") != "DELIVER":
                return None, thread                        # a group change (UPDATE / QUIT): checked by _check_group
            return None                                    # receipts, typing, profile keys, deletions...
        if ts:
            self._remember(conv, ts, src_uuid or src_num or src_legacy)
            if thread:
                self._where.put(ts, thread)
        return inc, None

    @staticmethod
    def _user(*ids: str) -> str:
        """The sender's id as the owners list knows it (a linked account's owner is its number when finishLink gave
        no aci, while envelopes carry the uuid too), else the uuid first."""
        owners = store.settings(CID)["owners"]
        return next((x for x in ids if x and x in owners), "") or next((x for x in ids if x), "")

    @staticmethod
    def _text(data: dict, me: set[str]) -> str:
        """The text, each mention placeholder (U+FFFC) replaced: the bot's removed, others as @name."""
        text = str(data.get("message") or "")
        mentions = sorted((m for m in data.get("mentions") or [] if isinstance(m, dict)),
                          key=lambda m: int(m.get("start") or 0))
        out, k, dropped = [], 0, False
        for ch in text:
            if ch == "\ufffc" and k < len(mentions):
                m = mentions[k]
                k += 1
                if {str(m.get("number") or ""), str(m.get("uuid") or "")} & me:
                    dropped = True
                    continue
                out.append("@" + str(m.get("name") or m.get("number") or "someone"))
            elif dropped and ch in " \t" and (not out or out[-1] in " \t\n"):
                pass                                       # the space left by the removed mention, only that one
            else:
                out.append(ch)
            dropped = False
        return "".join(out).strip()

    def _remember(self, chat: str, ts: str, author: str) -> None:
        if author:
            self._authors.put(f"{chat}|{ts}", author)

    def _sent_by_me(self, chat: str, res: Any, thread: str | None = None) -> Sent:
        """What a send returned -> Sent (a place's messages: chat = SPACE, thread = the group)."""
        conv = thread or chat
        ts = str(res.get("timestamp") or "") if isinstance(res, dict) else ""
        if ts:
            self._own.put(ts)
            self._remember(conv, ts, self._acct_id())
            if thread:
                self._where.put(ts, thread)
        return Sent(ts, chat, thread)

    # ---- sending -----------------------------------------------------------------------------
    def _target(self, chat: str, thread: str | None) -> tuple[str, str | None]:
        """(the conversation to send to, the place when it is one): a place of the SPACE is its group; the SPACE
        without a place falls back on the home conversation."""
        if chat == SPACE:
            if thread and str(thread).startswith("group:"):
                return str(thread), str(thread)
            return str(store.settings(CID)["home"] or ""), None
        return chat, None

    def _to(self, chat: str) -> dict:
        if chat.startswith("group:"):
            return {RPC_GROUP_ID: chat[len("group:"):]}
        if chat and chat in self._me():
            return {"noteToSelf": True}
        return {"recipient": [chat]}

    def _quote(self, chat: str, reply_to: str | None) -> dict:
        author = self._authors.get(f"{chat}|{reply_to}") if reply_to and _TS.fullmatch(str(reply_to)) else None
        return {"quoteTimestamp": int(reply_to), "quoteAuthor": author} if author else {}

    def _connected(self) -> None:
        if self._proc is None or not self._account():
            raise ChannelError(NOT_CONNECTED, "not_connected")

    async def _in_place(self, place: str | None, method: str, params: dict, **kw: Any) -> Any:
        """A call about a session place: a group the account is no longer in -> "thread_gone"."""
        try:
            return await self._call(method, params, **kw)
        except ChannelError as e:
            if place and _gone(e):
                self._places.discard(place)
                raise ChannelError("This Signal group is gone (left or deleted)", "thread_gone") from None
            raise

    async def send(self, chat: str, text: str, *, thread: str | None = None, reply_to: str | None = None,
                   buttons: list[list[Button]] | None = None, silent: bool = False,
                   incoming: Incoming | None = None) -> Sent | None:
        self._connected()
        conv, place = self._target(chat, thread)
        if not conv:
            raise ChannelError(NOT_CONNECTED, "not_connected")
        params = {**self._to(conv), "message": (text or "…")[: self.caps.max_chars], **self._quote(conv, reply_to)}
        res = await self._in_place(place, "send", params)
        self._error = ""
        return self._sent_by_me(chat, res, place)

    async def send_file(self, chat: str, path: Path, caption: str = "", *, thread: str | None = None,
                        voice: bool = False, reply_to: str | None = None) -> Sent | None:
        self._connected()
        size = path.stat().st_size
        if size > FILE_MAX_MB * 1024 * 1024:
            raise ChannelError(f"{path.name} is too big for Signal ({size // 1048576} MB)", "too_big")
        conv, place = self._target(chat, thread)
        if not conv:
            raise ChannelError(NOT_CONNECTED, "not_connected")
        params = {**self._to(conv), "attachments": [str(path.resolve())], **self._quote(conv, reply_to)}
        if caption:
            params["message"] = caption[: self.caps.max_chars]
        return self._sent_by_me(chat, await self._in_place(place, "send", params, timeout=300), place)

    # ---- session places (Signal groups) ------------------------------------------------------
    def _members(self) -> list[str]:
        """The owners who are other accounts than the bot's (none with the owner's own account: Note to Self)."""
        me = self._me()
        return [o for o in store.settings(CID)["owners"] if o not in me]

    def _place_ready(self) -> None:
        # "network": the sync stops its pass and tries again later (a place is never forgotten while signal-cli
        # restarts)
        if self._proc is None or not self._account():
            raise ChannelError(NOT_CONNECTED, "network")

    async def space(self, home: str) -> str:
        return SPACE

    async def new_thread(self, chat: str, title: str, first: Sent | None = None, *, about: str = "") -> str | None:
        """A new private group: the bot (admin) and the owner, only admins may add members."""
        self._place_ready()
        params: dict[str, Any] = {RPC_NAME: _group_name(title), RPC_ADD_PERM: "only-admins"}
        if members := self._members():
            params[RPC_MEMBERS] = members
        if about:
            params[RPC_ABOUT] = about[:GROUP_ABOUT_MAX]
        res = await self._call("updateGroup", params, timeout=120)
        gid = str((res or {}).get("groupId") or "") if isinstance(res, dict) else ""
        if not gid:
            raise ChannelError("Signal did not create the group", "refused")
        place = f"group:{gid}"
        self._places.add(place)
        return place

    async def rename_thread(self, chat: str, thread: str, title: str) -> None:
        self._place_ready()
        if not str(thread).startswith("group:"):
            raise ChannelError("Not a Signal group", "thread_gone")
        await self._in_place(thread, "updateGroup", {RPC_GROUP_ID: thread[len("group:"):], RPC_NAME: _group_name(title)})

    async def close_thread(self, chat: str, thread: str) -> None:
        """The owner is removed (the group stops in their phone: "you were removed"), then the bot leaves and
        forgets it. Signal cannot delete a group from the owner's phone: they can delete the chat."""
        thread = str(thread)
        if not thread.startswith("group:"):
            return
        self._place_ready()
        gid = thread[len("group:"):]
        try:
            if members := self._members():
                await self._in_place(thread, "updateGroup", {RPC_GROUP_ID: gid, RPC_REMOVE: members})
            await self._in_place(thread, "quitGroup", {RPC_GROUP_ID: gid, RPC_DELETE: True})
        except ChannelError as e:
            if e.code != "thread_gone":                    # already gone: closed
                raise
        self._places.discard(thread)

    def place_link(self, chat: str, thread: str) -> str:
        return ""                                          # Signal has no link to a group: the core names the session

    async def _check_group(self, place: str) -> None:
        """An update of one of our groups: the bot no longer in it, or the owner gone from it (they left / deleted
        it) -> the sync forgets it and opens a new one for the open session."""
        gid = place[len("group:"):]
        try:
            got = await self._call("listGroups", {RPC_GROUP_ID: [gid]}, timeout=30)
        except ChannelError:
            return
        g = next((x for x in got or [] if isinstance(x, dict) and str(x.get("id") or "") == gid), None) \
            if isinstance(got, list) else None
        gone = g is None or g.get("isMember") is False
        members = self._members()
        if not gone and members:
            ids = {str(m.get(k)) for key in ("members", "pendingMembers", "requestingMembers")
                   for m in g.get(key) or [] if isinstance(m, dict) for k in ("number", "uuid") if m.get(k)}
            if not ids & set(members):                     # the owner left: nobody reads it any more
                gone = True
                with contextlib.suppress(ChannelError):
                    await self._call("quitGroup", {RPC_GROUP_ID: gid, RPC_DELETE: True})
        if not gone:
            return
        self._places.discard(place)
        log.info("signal: a session group was left or deleted")
        sync = getattr(self.core, "sync", None)
        if sync is not None:
            self.spawn(sync.place_gone(CID, place), "signal-gone")

    async def download(self, f: FileIn, dest: Path) -> Path:
        ref = str(f.ref or "")
        if not _ATTACH_ID.match(ref) or ref in (".", ".."):
            raise ChannelError("Unknown Signal attachment", "bad_ref")
        src = data_dir() / "attachments" / ref
        if not src.is_file() or src.is_symlink():
            raise ChannelError("Signal did not download this file (too big, or expired)", "missing")
        if not f.name:
            ext = Path(ref).suffix or _ext(f.mime)
            if ext and not dest.name.endswith(ext):          # a name of its own: an earlier file of the message is kept
                from ..core import _unique
                dest = await asyncio.to_thread(_unique, dest.with_name(dest.name + ext))
        try:
            await asyncio.to_thread(_move, src, dest)      # it lives in the topic now
        except BaseException:
            dest.unlink(missing_ok=True)
            raise
        return dest

    async def typing(self, chat: str, thread: str | None = None) -> None:
        chat, place = self._target(chat, thread)
        if place and not self._members():
            return                                         # a group of the owner's own account: nobody to show it to
        if not chat or chat in self._me() or self._proc is None or not self._typed.ready(chat):
            return                                         # no "typing…" in Note to Self
        with contextlib.suppress(ChannelError):
            await self._call("sendTyping", self._to(chat), timeout=15)

    async def react(self, chat: str, msg_id: str, emoji: str) -> None:
        if chat == SPACE:                                  # a place's message: its group
            chat = self._where.get(str(msg_id)) or ""
        author = self._authors.get(f"{chat}|{msg_id}")
        if not author or self._proc is None or not _TS.fullmatch(str(msg_id or "")):
            return
        with contextlib.suppress(ChannelError):
            await self._call("sendReaction", {**self._to(chat), "emoji": emoji, "targetAuthor": author,
                                              "targetTimestamp": int(msg_id)}, timeout=15)


ADAPTER = SignalChannel
