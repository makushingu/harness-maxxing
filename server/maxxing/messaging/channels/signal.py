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

Privacy: people who are not the owner never get an answer (no "how to link" reply to the contacts of a linked personal
account): only a message carrying the pending link code reaches the core. Attachments signal-cli downloads are moved
into the topic when used and the others deleted after ATTACH_KEEP. Phone numbers are never logged in full.
"""
from __future__ import annotations

import asyncio
import collections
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
from .. import store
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
            raise ChannelError(f"signal-cli could not be installed: {e}", "install_failed") from None
        out = w / "x"
        out.mkdir()
        try:
            with tarfile.open(archive, "r:gz") as tf:
                member = next((t for t in tf.getmembers() if t.isfile() and Path(t.name).name == "signal-cli"
                               and Path(t.name).parts[-2:-1] in ((), ("bin",))), None)
                if member is None or member.size > BINARY_MAX:
                    raise ChannelError("signal-cli could not be installed: the archive has no signal-cli binary",
                                       "install_failed")
                src = tf.extractfile(member)
                if src is None:
                    raise ChannelError("signal-cli could not be installed: unreadable archive", "install_failed")
                with src, open(out / "signal-cli", "wb") as dst:
                    shutil.copyfileobj(src, dst, 1 << 20)
        except tarfile.TarError as e:
            raise ChannelError(f"signal-cli could not be installed: bad archive ({e})", "install_failed") from None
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


def _ext(mime: str) -> str:
    m = (mime or "").split(";")[0].strip().lower()
    return _EXT.get(m) or mimetypes.guess_extension(m) or ""


class SignalChannel(Channel):
    id = CID
    name = "Signal"
    caps = Caps(threads=False, edit=False, buttons=0, reply=True, typing=True, max_chars=4000,
                max_file_mb=FILE_MAX_MB, voice_out=True, markdown="plain")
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
        self._own: collections.OrderedDict[str, None] = collections.OrderedDict()       # timestamps the bot sent
        self._authors: collections.OrderedDict[str, str] = collections.OrderedDict()   # chat|timestamp -> author
        self._typed: dict[str, float] = {}
        self._pruned = 0.0

    # ---- account ----------------------------------------------------------------------------
    def _account(self) -> dict:
        a = store.load(CID).get("account")
        return a if isinstance(a, dict) and (a.get("number") or a.get("aci")) else {}

    def _acct_id(self) -> str:
        a = self._account()
        return str(a.get("number") or a.get("aci") or "")

    def _me(self) -> set[str]:
        a = self._account()
        return {str(x) for x in (a.get("number"), a.get("aci")) if x}

    def _self_chat(self) -> str:
        return self._acct_id()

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
                                "captcha_url": CAPTCHA_URL}
        info["qr"] = self._qr if state == "waiting_qr" else ""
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
        self._task = self.core.spawn(self._loop(), "signal")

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

    async def _loop(self) -> None:
        delay = 1.0
        while not self._stopping:
            try:
                if not installed():
                    self._set_state("installing", "")
                await self.install()
            except ChannelError as e:
                self._set_state("error", str(e))
                log.warning("signal: %s", _mask(e))
                return                                     # fixed by the user, then Restart / setup again
            except Exception as e:  # noqa: BLE001
                self._set_state("error", f"signal-cli could not be installed: {type(e).__name__}")
                log.exception("signal: install failed")
                return
            started = time.monotonic()
            reason = await self._run_once()
            if self._stopping or reason == "stop":
                return
            if reason == "again":                          # linked / registered: start with the account at once
                delay = 1.0
                continue
            if time.monotonic() - started > 120:
                delay = 1.0
            await asyncio.sleep(delay)
            delay = min(delay * 2, BACKOFF_MAX)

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
            # a fresh link: leftovers of an earlier account would make finishLink refuse ("already exists")
            await asyncio.to_thread(self._wipe_data)
        try:
            proc = await self._spawn()
        except OSError as e:
            self._set_state("error", f"signal-cli did not start: {e}")
            return "exited"
        self._proc = proc
        reader = self.core.spawn(self._read(proc), "signal-out")
        err_task = self.core.spawn(self._drain(proc), "signal-err") if getattr(proc, "stderr", None) else None
        work = self.core.spawn(self._work(), "signal-work")
        reason = "exited"
        try:
            done, _ = await asyncio.wait({reader, work}, return_when=asyncio.FIRST_COMPLETED)
            if work in done and not work.cancelled() and work.exception() is None:
                reason = work.result() or "exited"
        finally:
            self._proc = None
            for fut in self._calls.values():
                if not fut.done():
                    fut.set_exception(ChannelError("Signal is not connected", "not_connected"))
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
            for key in ("code", "captcha"):                # one-shot values of the registration
                if store.secret(CID, key):
                    await asyncio.to_thread(store.set_secret, CID, key, None)
            try:
                await self._call("listAccounts", {}, account=False)
            except ChannelError as e:
                if e.code == "not_connected":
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
                self._qr = ""
                self._set_state("error", f"Linking failed: {_mask(e)}")
                return "exited"
            self._qr = ""
            await self._linked(res or {})
            return "again"
        self._qr = ""
        self._set_state("link_expired", "The QR code expired: restart Signal in Settings to get a new one.")
        return "stop"

    async def _linked(self, res: dict) -> None:
        number = str(res.get("number") or "")
        aci = str(res.get("aci") or "")
        await asyncio.to_thread(store.change, CID, lambda d: d.__setitem__(
            "account", {"number": number, "aci": aci, "mode": "link", "at": time.time()}))
        me = aci or number
        st = store.settings(CID)
        if me and not st["owners"]:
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

    async def _register_pending(self) -> None:
        values = await asyncio.to_thread(self._values)
        if not _NUMBER.match(values["number"]):
            self._set_state("error", "Enter the phone number to register in Settings -> Messaging -> Signal.")
            return
        reg = store.load(CID).get("reg") or {}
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
        reg = store.load(CID).get("reg") or {}
        if code and reg.get("number") == number:
            params: dict[str, Any] = {"account": number, "verificationCode": code}
            if (values.get("pin") or "").strip():
                params["pin"] = values["pin"].strip()
            await self._call("verify", params, account=False, timeout=120)

            def done(d: dict) -> None:
                d["account"] = {"number": number, "aci": "", "mode": "register", "at": time.time()}
                d.pop("reg", None)
            await asyncio.to_thread(store.change, CID, done)
            await asyncio.to_thread(store.set_secret, CID, "code", None)
            with contextlib.suppress(ChannelError):
                await self._call("updateProfile", {"account": number, "givenName": "Harness", "familyName": "Maxxing"},
                                 account=False)
            log.info("signal: %s registered", _mask(number))
            self._set_state("starting", "")
            if self._proc is not None:
                self.core.spawn(self._kill(), "signal-restart")       # loaded with its account at the next start
            return {"name": number, "mode": "register", "registered": True,
                    "next": "Registered. Write to this number from your own Signal and send the link code."}
        params = {"account": number}
        captcha = (values.get("captcha") or "").strip()
        if captcha:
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
        d = data_dir() / "attachments"
        if not d.is_dir():
            return
        for p in d.iterdir():
            with contextlib.suppress(OSError):
                if p.is_file() and time.time() - p.stat().st_mtime > ATTACH_KEEP:
                    p.unlink()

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
        if proc is None or getattr(proc, "returncode", None) is not None:
            raise ChannelError("Signal is not connected", "not_connected")
        if account:
            acct = self._acct_id()
            if not acct:
                raise ChannelError("Signal is not connected", "not_connected")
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
            raise ChannelError("Signal is not connected", "not_connected") from None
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
        acct = str(params.get("account") or "")
        if acct and self._me() and acct not in self._me():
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
        if vote is not None:
            await self._vote(inc, vote)
            return
        if not self._allowed(inc):
            return
        self.core.spawn(self.core.receive(self, inc), "signal-in")

    def _allowed(self, inc: Incoming) -> bool:
        """Owners always; anyone else only with the pending link code (no answer to a personal account's contacts)."""
        st = store.settings(CID)
        if inc.user in st["owners"]:
            return True
        return bool(re.search(r"HM-\d{6}", inc.text or "", re.I)) and store.pending_link(CID) is not None

    async def _vote(self, inc: Incoming, emoji: str) -> None:
        """👍 / 👎 on a message of the bot while a numbered choice waits = answer 1 / 2."""
        if inc.user not in store.settings(CID)["owners"]:
            return
        from ..core import CHOICE_TTL
        got = (getattr(self.core, "_choices", None) or {}).get((CID, inc.chat))
        if not got or time.time() - got[0] >= CHOICE_TTL:
            return
        inc.text = VOTE[_VARIANTS.sub("", emoji)]
        inc.files = []
        self.core.spawn(self.core.receive(self, inc), "signal-vote")

    def _map(self, env: dict) -> tuple[Incoming, str | None] | None:
        """An envelope -> (Incoming, the vote emoji of a reaction or None), or None: not for Harness."""
        me = self._me()
        src_num = str(env.get("sourceNumber") or "")
        src_uuid = str(env.get("sourceUuid") or "")
        src_legacy = str(env.get("source") or "")
        from_me = bool(me) and bool({src_num, src_uuid, src_legacy} & me)
        sync = (env.get("syncMessage") or {}).get("sentMessage") if isinstance(env.get("syncMessage"), dict) else None
        if isinstance(sync, dict):
            # the owner wrote from another device of the account: only "Note to Self" is a message to Harness
            dest = {str(sync.get(k) or "") for k in ("destination", "destinationNumber", "destinationUuid")} - {""}
            if not from_me or not (dest & me) or sync.get("groupInfo"):
                return None
            data = sync
            chat, user, name = self._self_chat(), self._user(src_uuid, src_num, src_legacy), "Note to Self"
            private, mentioned = True, True
        elif isinstance(env.get("dataMessage"), dict):
            data = env["dataMessage"]
            group = (data.get("groupInfo") or {}).get("groupId") if isinstance(data.get("groupInfo"), dict) else None
            if from_me:
                return None                                # our own sends coming back
            user = self._user(src_uuid, src_num, src_legacy)
            if not user:
                return None
            name = str(env.get("sourceName") or "")
            if group:
                chat, private = f"group:{group}", False
                mentioned = any(isinstance(m, dict) and ({str(m.get("number") or ""), str(m.get("uuid") or "")} & me)
                                for m in data.get("mentions") or [])
            else:
                chat, private, mentioned = src_num or src_uuid or src_legacy, True, True
        else:
            return None
        ts = str(data.get("timestamp") or env.get("timestamp") or "")
        if ts and ts in self._own:
            return None                                    # a message the bot sent (loops)
        reaction = data.get("reaction")
        if isinstance(reaction, dict):
            emoji = str(reaction.get("emoji") or "")
            target = str(reaction.get("targetSentTimestamp") or "")
            if reaction.get("isRemove") or _VARIANTS.sub("", emoji) not in VOTE or target not in self._own:
                return None
            return Incoming(chat=chat, user=user, msg_id=ts, user_name=name, private=private,
                            mentioned=True), emoji
        text = self._text(data, me)
        inc = Incoming(chat=chat, user=user, text=text, msg_id=ts, user_name=name, private=private,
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
            return None                                    # receipts, typing, profile keys, deletions...
        if ts:
            self._remember(chat, ts, src_uuid or src_num or src_legacy)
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
        out, k = [], 0
        for ch in text:
            if ch == "\ufffc" and k < len(mentions):
                m = mentions[k]
                k += 1
                if {str(m.get("number") or ""), str(m.get("uuid") or "")} & me:
                    continue
                out.append("@" + str(m.get("name") or m.get("number") or "someone"))
            else:
                out.append(ch)
        return re.sub(r"\s{2,}", " ", "".join(out)).strip() if mentions else text.strip()

    def _remember(self, chat: str, ts: str, author: str) -> None:
        if not author:
            return
        key = f"{chat}|{ts}"
        self._authors.pop(key, None)
        self._authors[key] = author
        while len(self._authors) > AUTHORS_KEEP:
            self._authors.popitem(last=False)

    def _sent_by_me(self, chat: str, res: Any) -> Sent:
        ts = str((res or {}).get("timestamp") or "") if isinstance(res, dict) else ""
        if ts:
            self._own[ts] = None
            while len(self._own) > OWN_KEEP:
                self._own.popitem(last=False)
            self._remember(chat, ts, self._acct_id())
        return Sent(ts, chat)

    # ---- sending -----------------------------------------------------------------------------
    def _to(self, chat: str) -> dict:
        if chat.startswith("group:"):
            return {"groupId": chat[len("group:"):]}
        if chat and chat in self._me():
            return {"noteToSelf": True}
        return {"recipient": [chat]}

    def _quote(self, chat: str, reply_to: str | None) -> dict:
        if not reply_to or not re.fullmatch(r"\d{1,20}", str(reply_to)):
            return {}
        author = self._authors.get(f"{chat}|{reply_to}")
        if not author:
            return {}
        return {"quoteTimestamp": int(reply_to), "quoteAuthor": author}

    def _connected(self) -> None:
        if self._proc is None or not self._account():
            raise ChannelError("Signal is not connected", "not_connected")

    async def send(self, chat: str, text: str, *, thread: str | None = None, reply_to: str | None = None,
                   buttons: list[list[Button]] | None = None, silent: bool = False,
                   incoming: Incoming | None = None) -> Sent | None:
        self._connected()
        params = {**self._to(chat), "message": (text or "…")[: self.caps.max_chars], **self._quote(chat, reply_to)}
        res = await self._call("send", params)
        self._error = ""
        return self._sent_by_me(chat, res)

    async def send_file(self, chat: str, path: Path, caption: str = "", *, thread: str | None = None,
                        voice: bool = False, reply_to: str | None = None) -> Sent | None:
        self._connected()
        size = path.stat().st_size
        if size > FILE_MAX_MB * 1024 * 1024:
            raise ChannelError(f"{path.name} is too big for Signal ({size // 1048576} MB)", "too_big")
        params = {**self._to(chat), "attachments": [str(path.resolve())], **self._quote(chat, reply_to)}
        if caption:
            params["message"] = caption[: self.caps.max_chars]
        res = await self._call("send", params, timeout=300)
        return self._sent_by_me(chat, res)

    async def download(self, f: FileIn, dest: Path) -> Path:
        ref = str(f.ref or "")
        if not _ATTACH_ID.match(ref) or ref in (".", ".."):
            raise ChannelError("Unknown Signal attachment", "bad_ref")
        src = data_dir() / "attachments" / ref
        if not src.is_file() or src.is_symlink():
            raise ChannelError("Signal did not download this file (too big, or expired)", "missing")
        if not f.name:
            ext = Path(ref).suffix or _ext(f.mime)
            if ext and not dest.name.endswith(ext):
                dest = dest.with_name(dest.name + ext)
        try:
            await asyncio.to_thread(shutil.copyfile, src, dest)
        except BaseException:
            dest.unlink(missing_ok=True)
            raise
        with contextlib.suppress(OSError):
            src.unlink()                                   # it lives in the topic now
        return dest

    async def typing(self, chat: str, thread: str | None = None) -> None:
        if not chat or chat in self._me() or self._proc is None or not self._account():
            return                                         # no "typing…" in Note to Self
        now = time.monotonic()
        if now - self._typed.get(chat, 0.0) < TYPING_EVERY:
            return
        self._typed[chat] = now
        with contextlib.suppress(ChannelError):
            await self._call("sendTyping", self._to(chat), timeout=15)

    async def react(self, chat: str, msg_id: str, emoji: str) -> None:
        author = self._authors.get(f"{chat}|{msg_id}")
        if not author or self._proc is None or not re.fullmatch(r"\d{1,20}", str(msg_id or "")):
            return
        with contextlib.suppress(ChannelError):
            await self._call("sendReaction", {**self._to(chat), "emoji": emoji, "targetAuthor": author,
                                              "targetTimestamp": int(msg_id)}, timeout=15)


ADAPTER = SignalChannel
