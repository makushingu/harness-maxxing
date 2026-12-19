"""Signal adapter (maxxing/messaging/channels/signal.py): signal-cli install (pinned sha256 checked before extraction),
the QR code link, registration steps, envelope -> Incoming mapping (1:1, group mention, quote, voice note, Note to
Self, own sends), reactions answering a numbered choice, sending, downloads, and the deps.toml entry - with a fake
signal-cli process speaking JSON-RPC on its stdin/stdout (no binary, no network)."""
from __future__ import annotations

import asyncio
import hashlib
import io
import json
import tarfile
import time
import urllib.request
from pathlib import Path

import pytest

from maxxing import config, deps
from maxxing.messaging import store
from maxxing.messaging.base import ChannelError, FileIn, Incoming
from maxxing.messaging.channels import signal as sig

ME = "+33611111111"
ACI = "11111111-1111-4111-8111-111111111111"
ANN = "+33622222222"
ANN_UUID = "22222222-2222-4222-8222-222222222222"


def run(coro):
    return asyncio.run(coro)


class FakeCore:
    def __init__(self):
        self.received: list[Incoming] = []
        self.tasks: list[asyncio.Task] = []
        self.channels: dict = {}
        self._choices: dict = {}

    def spawn(self, coro, name="x"):
        t = asyncio.ensure_future(coro)
        self.tasks.append(t)
        return t

    async def receive(self, ch, inc):
        self.received.append(inc)

    async def settle(self):
        for _ in range(5):
            await asyncio.sleep(0)
        pending = [t for t in self.tasks if not t.done()]
        if pending:
            await asyncio.wait(pending, timeout=0.2)


class FakeStdin:
    def __init__(self, proc):
        self.proc = proc

    def write(self, b: bytes) -> None:
        req = json.loads(b)
        self.proc.requests.append(req)
        res = self.proc.handler(req)
        if res is not None:
            self.proc.feed({"jsonrpc": "2.0", "id": req["id"], **res})

    async def drain(self) -> None:
        pass

    def close(self) -> None:
        self.proc.end(0)


class FakeProc:
    """signal-cli jsonRpc: `handler(request)` -> {"result": ...} / {"error": ...} / None (answered later)."""

    def __init__(self, handler=None):
        self.stdout = asyncio.StreamReader()
        self.stderr = None
        self.returncode = None
        self.requests: list[dict] = []
        self.handler = handler or (lambda req: {"result": {}})
        self.stdin = FakeStdin(self)

    def feed(self, obj: dict) -> None:
        self.stdout.feed_data((json.dumps(obj) + "\n").encode())

    def end(self, code: int) -> None:
        if self.returncode is None:
            self.returncode = code
            self.stdout.feed_eof()

    async def wait(self) -> int:
        while self.returncode is None:
            await asyncio.sleep(0.01)
        return self.returncode

    def kill(self) -> None:
        self.end(-9)

    def calls(self, method: str) -> list[dict]:
        return [r for r in self.requests if r["method"] == method]


@pytest.fixture
def linked(mx):
    """A linked account; the owner is the account holder (Note to Self), plus a running fake signal-cli."""
    store.update("signal", enabled=True, options={"mode": "link"}, owners=[ACI], home=ME, home_name="Note to Self")
    store.change("signal", lambda d: d.__setitem__("account", {"number": ME, "aci": ACI, "mode": "link"}))
    core = FakeCore()
    ch = sig.SignalChannel(core)
    return core, ch


def attach(ch, handler=None) -> FakeProc:
    """Plug a fake signal-cli in and read its stdout (inside a running loop)."""
    proc = FakeProc(handler)
    ch._proc = proc
    ch.core.spawn(ch._read(proc))
    return proc


def env(data=None, *, src=ANN, uuid=ANN_UUID, name="Ann", sync=None) -> dict:
    e = {"source": src, "sourceNumber": src, "sourceUuid": uuid, "sourceName": name, "sourceDevice": 1,
         "timestamp": (data or sync or {}).get("timestamp", 1700)}
    if data is not None:
        e["dataMessage"] = data
    if sync is not None:
        e["syncMessage"] = {"sentMessage": sync}
    return e


# ---- install ---------------------------------------------------------------------------------------------------
def _tarball(name: str = "signal-cli", body: bytes = b"#!/bin/sh\necho signal-cli 0.14.10\n") -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        info = tarfile.TarInfo(name)
        info.size = len(body)
        info.mode = 0o755
        tf.addfile(info, io.BytesIO(body))
    return buf.getvalue()


class _Resp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def _serve(monkeypatch, payload: bytes, sha: str) -> list[str]:
    asked: list[str] = []

    def urlopen(req, timeout=60):
        asked.append(req.full_url)
        return _Resp(payload)
    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    monkeypatch.setattr(sig, "machine", lambda: "x86_64")
    monkeypatch.setattr(sig, "SIGNAL_CLI_SHA256", {"x86_64": sha})
    return asked


def test_install_refuses_an_archive_whose_sha256_does_not_match(mx, monkeypatch):
    _serve(monkeypatch, _tarball(), "0" * 64)
    with pytest.raises(ChannelError, match="checksum mismatch") as e:
        sig._install_sync()
    assert e.value.code == "install_failed"
    assert not sig.binary().exists() and not sig.installed()
    assert not list((config.STATE / "tmp").iterdir())             # the private work folder is gone


def test_install_extracts_the_pinned_build_once(mx, monkeypatch):
    payload = _tarball()
    asked = _serve(monkeypatch, payload, hashlib.sha256(payload).hexdigest())
    got = sig._install_sync()
    assert got == {"ok": True, "installed": True, "version": sig.SIGNAL_CLI_VERSION}
    assert asked == [sig.SIGNAL_CLI_URL.format(v=sig.SIGNAL_CLI_VERSION)]
    assert asked[0].startswith("https://github.com/AsamK/signal-cli/releases/download/v")
    b = sig.binary()
    assert b.read_bytes().startswith(b"#!/bin/sh") and b.stat().st_mode & 0o777 == 0o755
    cur = config.STATE / "tools" / "signal-cli" / "current"
    assert cur.is_symlink() and cur.resolve() == b.parent.resolve() and sig.installed()
    assert deps.read_record()["signal-cli"]["files"] == {str(b): hashlib.sha256(b.read_bytes()).hexdigest()}
    assert sig._install_sync()["installed"] is False and len(asked) == 1     # idempotent: no second download


def test_install_refuses_an_archive_without_the_binary(mx, monkeypatch):
    payload = _tarball("README.md", b"hello")
    _serve(monkeypatch, payload, hashlib.sha256(payload).hexdigest())
    with pytest.raises(ChannelError, match="no signal-cli binary"):
        sig._install_sync()
    assert not sig.installed()


def test_arm64_is_refused_with_a_clear_message(mx, monkeypatch):
    monkeypatch.setattr(sig, "machine", lambda: "aarch64")
    ch = sig.SignalChannel(FakeCore())
    with pytest.raises(ChannelError, match="x86_64 only") as e:
        run(ch.check({"mode": "link"}))
    assert e.value.code == "unsupported"
    assert ch.setup_info()["state"] == "unsupported"


def test_start_installs_then_shows_installing(mx, monkeypatch):
    monkeypatch.setattr(sig, "machine", lambda: "x86_64")
    store.update("signal", enabled=True, options={"mode": "link"})
    core = FakeCore()
    ch = sig.SignalChannel(core)
    gate: dict = {}

    async def slow_install():
        gate["state"] = ch.health()["state"]
        raise ChannelError("signal-cli could not be installed: offline", "install_failed")
    ch.install = slow_install

    async def go():
        await ch.start()
        await core.settle()
    run(go())
    assert gate["state"] == "installing"
    assert ch.health() == {"ok": False, "error": "signal-cli could not be installed: offline", "seen": 0.0,
                           "state": "error"}


# ---- link ------------------------------------------------------------------------------------------------------
def test_link_shows_the_uri_then_records_the_account_and_owner(mx, monkeypatch):
    monkeypatch.setattr(sig, "machine", lambda: "x86_64")
    store.update("signal", enabled=True, options={"mode": "link"})
    (sig.data_dir() / "+330000.old").write_text("stale")
    core = FakeCore()
    ch = sig.SignalChannel(core)
    uri = "sgnl://linkdevice?uuid=abc&pub_key=xyz"

    def handler(req):
        if req["method"] == "startLink":
            return {"result": {"deviceLinkUri": uri}}
        return None                                                  # finishLink waits for the phone
    procs: list[FakeProc] = []

    async def spawn():
        procs.append(FakeProc(handler))
        return procs[-1]
    ch._spawn = spawn

    async def go():
        task = asyncio.ensure_future(ch._run_once())
        for _ in range(200):
            if ch.setup_info()["qr"]:
                break
            await asyncio.sleep(0.01)
        info = ch.setup_info()
        assert info["qr"] == uri and info["state"] == "waiting_qr" and info["mode"] == "link"
        assert any("second phone number" in s for s in info["steps"])
        proc = procs[0]
        fin = proc.calls("finishLink")[0]
        assert fin["params"] == {"deviceLinkUri": uri, "deviceName": "Harness Maxxing"}
        proc.feed({"jsonrpc": "2.0", "id": fin["id"], "result": {"number": ME, "aci": ACI}})
        return await asyncio.wait_for(task, 2)
    assert run(go()) == "again"
    assert not (sig.data_dir() / "+330000.old").exists()            # a fresh link starts from an empty folder
    assert store.load("signal")["account"]["number"] == ME
    st = store.settings("signal")
    assert st["owners"] == [ACI] and st["home"] == ME and st["home_name"] == "Note to Self"
    assert ch.setup_info()["qr"] == "" and ch.setup_info()["number"] == ME


def test_an_expired_qr_code_gives_a_new_one(mx, monkeypatch):
    store.update("signal", enabled=True, options={"mode": "link"})
    ch = sig.SignalChannel(FakeCore())
    n = {"start": 0}

    def handler(req):
        if req["method"] == "startLink":
            n["start"] += 1
            return {"result": {"deviceLinkUri": f"sgnl://linkdevice?uuid={n['start']}&pub_key=k"}}
        if n["start"] < 2:
            return {"error": {"code": -1, "message": "Link request timed out, please try again."}}
        return {"result": {"number": ME, "aci": ACI}}

    async def go():
        attach(ch, handler)
        return await ch._link()
    assert run(go()) == "again" and n["start"] == 2


# ---- register --------------------------------------------------------------------------------------------------
def test_register_asks_for_the_captcha_then_the_code_then_verifies(mx, monkeypatch):
    monkeypatch.setattr(sig, "machine", lambda: "x86_64")
    store.update("signal", enabled=True, options={"mode": "register", "number": "+33633333333"})
    core = FakeCore()
    ch = sig.SignalChannel(core)
    core.channels["signal"] = ch
    answers = {"register": {"error": {"code": -1, "message": "Captcha required for verification, use --captcha"}}}

    def handler(req):
        return answers.get(req["method"], {"result": {}})

    async def go():
        proc = attach(ch, handler)
        with pytest.raises(ChannelError, match="signalcaptchas.org") as e:
            await sig.SignalChannel(core).check({"mode": "register", "number": "+33 6 33 33 33 33"})
        assert e.value.code == "captcha"
        answers.pop("register")
        got = await sig.SignalChannel(core).check({"mode": "register", "number": "+33633333333",
                                                   "captcha": "signalcaptcha://tok"})
        assert "code" in got["next"] and ch.health()["state"] == "waiting_code"
        assert proc.calls("register")[-1]["params"] == {"account": "+33633333333", "captcha": "signalcaptcha://tok"}
        got = await sig.SignalChannel(core).check({"mode": "register", "number": "+33633333333", "code": "123-456"})
        assert got["registered"] is True
        assert proc.calls("verify")[0]["params"] == {"account": "+33633333333", "verificationCode": "123456"}
        await core.settle()
    run(go())
    assert store.load("signal")["account"]["number"] == "+33633333333" and "reg" not in store.load("signal")


def test_register_needs_a_number_in_international_format(mx, monkeypatch):
    monkeypatch.setattr(sig, "machine", lambda: "x86_64")
    with pytest.raises(ChannelError, match="international format"):
        run(sig.SignalChannel(FakeCore()).check({"mode": "register", "number": "0612345678"}))


# ---- incoming --------------------------------------------------------------------------------------------------
def test_a_private_message_with_a_quote(linked):
    _, ch = linked
    inc, vote = ch._map(env({"timestamp": 1700, "message": "hi there", "quote": {"id": 1600, "text": "old one"}}))
    assert vote is None
    assert (inc.chat, inc.user, inc.user_name, inc.text, inc.msg_id) == (ANN, ANN_UUID, "Ann", "hi there", "1700")
    assert inc.reply_to == "1600" and inc.quote == "old one" and inc.private and inc.mentioned


def test_a_group_message_mentioning_the_bot(linked):
    _, ch = linked
    data = {"timestamp": 1701, "message": "\ufffc can you check \ufffc?", "groupInfo": {"groupId": "Z3JvdXA=", "type": "DELIVER"},
            "mentions": [{"uuid": ACI, "number": ME, "start": 0, "length": 1},
                         {"uuid": "x", "number": "+33699999999", "name": "Bob", "start": 16, "length": 1}]}
    inc, _ = ch._map(env(data))
    assert inc.chat == "group:Z3JvdXA=" and not inc.private and inc.mentioned
    assert inc.text == "can you check @Bob?"
    data2 = {"timestamp": 1702, "message": "just chatting", "groupInfo": {"groupId": "Z3JvdXA="}}
    inc2, _ = ch._map(env(data2))
    assert not inc2.mentioned and not inc2.private


def test_a_voice_note_and_a_file(linked):
    _, ch = linked
    data = {"timestamp": 1703, "message": None, "attachments": [
        {"contentType": "audio/aac", "filename": None, "id": "v0ice.aac", "size": 2048, "isVoiceNote": True},
        {"contentType": "application/pdf", "filename": "bill.pdf", "id": "b1ll.pdf", "size": 10, "isVoiceNote": False}]}
    inc, _ = ch._map(env(data))
    assert [(f.ref, f.voice, f.name, f.mime) for f in inc.files] == [
        ("v0ice.aac", True, "", "audio/aac"), ("b1ll.pdf", False, "bill.pdf", "application/pdf")]


def test_note_to_self_is_the_owner_and_other_syncs_are_ignored(linked):
    _, ch = linked
    mine = {"timestamp": 1704, "message": "summarize my inbox", "destination": ME, "destinationNumber": ME,
            "destinationUuid": ACI}
    inc, _ = ch._map(env(src=ME, uuid=ACI, name="Me", sync=mine))
    assert (inc.chat, inc.user, inc.text, inc.private) == (ME, ACI, "summarize my inbox", True)
    to_ann = {**mine, "destination": ANN, "destinationNumber": ANN, "destinationUuid": ANN_UUID}
    assert ch._map(env(src=ME, uuid=ACI, sync=to_ann)) is None                   # the owner's chat with Ann
    in_group = {**mine, "groupInfo": {"groupId": "Z3JvdXA="}}
    assert ch._map(env(src=ME, uuid=ACI, sync=in_group)) is None
    assert ch._map(env(src=ANN, uuid=ANN_UUID, sync=mine)) is None               # a sync can only come from us
    assert ch._map(env({"timestamp": 1705, "message": "x"}, src=ME, uuid=ACI)) is None
    assert ch._map({"source": ANN, "sourceUuid": ANN_UUID, "timestamp": 1, "receiptMessage": {"isDelivery": True}}) is None
    assert ch._map(env({"timestamp": 1706, "typingMessage": {}})) is None


def test_own_sends_coming_back_are_ignored(linked):
    core, ch = linked

    async def go():
        proc = attach(ch, lambda req: {"result": {"timestamp": 2000}})
        sent = await ch.send(ME, "the answer")
        assert sent.msg_id == "2000" and sent.chat == ME
        assert proc.calls("send")[0]["params"] == {"account": ME, "noteToSelf": True, "message": "the answer"}
        echo = {"timestamp": 2000, "message": "the answer", "destinationNumber": ME, "destinationUuid": ACI}
        await ch._on_envelope(env(src=ME, uuid=ACI, sync=echo))
        await core.settle()
    run(go())
    assert core.received == []


def test_strangers_reach_the_core_only_with_the_pending_link_code(linked):
    core, ch = linked

    async def go():
        await ch._on_envelope(env({"timestamp": 1800, "message": "hello?"}))
        await ch._on_envelope(env({"timestamp": 1801, "message": "HM-123456"}))     # no code pending
        link = store.new_link("signal")
        await ch._on_envelope(env({"timestamp": 1802, "message": f"my code {link['code']}"}))
        await ch._on_envelope(env(src=ME, uuid=ACI, sync={"timestamp": 1803, "message": "/help",
                                                          "destinationNumber": ME}))
        await core.settle()
    run(go())
    assert [i.msg_id for i in core.received] == ["1802", "1803"]


def test_a_thumbs_up_on_a_numbered_choice_answers_it(linked):
    core, ch = linked

    async def go():
        attach(ch, lambda req: {"result": {"timestamp": 3000}})
        await ch.send(ME, "Approve? 1 = Yes · 2 = No")
        react = {"timestamp": 3001, "destinationNumber": ME,
                 "reaction": {"emoji": "👍", "targetAuthorUuid": ACI, "targetSentTimestamp": 3000, "isRemove": False}}
        await ch._on_envelope(env(src=ME, uuid=ACI, sync=react))           # no choice waiting: nothing
        await core.settle()
        assert core.received == []
        core._choices[("signal", ME)] = (time.time(), [("Yes", "al:1:ok"), ("No", "al:1:no")], ["3000"], False)
        await ch._on_envelope(env(src=ME, uuid=ACI, sync={**react, "timestamp": 3002}))
        down = {**react, "timestamp": 3003, "reaction": {**react["reaction"], "emoji": "👎"}}
        await ch._on_envelope(env(src=ME, uuid=ACI, sync=down))
        other = {**react, "timestamp": 3004, "reaction": {**react["reaction"], "targetSentTimestamp": 1}}
        await ch._on_envelope(env(src=ME, uuid=ACI, sync=other))           # not a message of the bot
        await core.settle()
    run(go())
    assert [(i.chat, i.user, i.text) for i in core.received] == [(ME, ACI, "1"), (ME, ACI, "2")]


# ---- sending ---------------------------------------------------------------------------------------------------
def test_send_quotes_the_message_it_answers(linked):
    _, ch = linked
    store.update("signal", owners=[ACI, ANN_UUID])

    async def go():
        proc = attach(ch, lambda req: {"result": {"timestamp": 4000}})
        inc, _ = ch._map(env({"timestamp": 1700, "message": "question"}))
        sent = await ch.send(inc.chat, "answer", reply_to=inc.msg_id)
        assert proc.calls("send")[0]["params"] == {"account": ME, "recipient": [ANN], "message": "answer",
                                                   "quoteTimestamp": 1700, "quoteAuthor": ANN_UUID}
        await ch.send("group:Z3JvdXA=", "to the group")
        assert proc.calls("send")[1]["params"] == {"account": ME, "groupId": "Z3JvdXA=", "message": "to the group"}
        await ch.send(ANN, "unknown quote", reply_to="999")
        assert "quoteTimestamp" not in proc.calls("send")[2]["params"]
        return sent
    sent = run(go())
    assert sent.msg_id == "4000" and sent.chat == ANN


def test_send_file_typing_and_reaction(linked, tmp_path):
    _, ch = linked
    f = tmp_path / "answer.ogg"
    f.write_bytes(b"OggS")

    async def go():
        proc = attach(ch, lambda req: {"result": {"timestamp": 5000}})
        await ch.send_file(ANN, f, "listen", voice=True)
        p = proc.calls("send")[0]["params"]
        assert p["attachments"] == [str(f.resolve())] and p["message"] == "listen" and p["recipient"] == [ANN]
        await ch.typing(ANN)
        await ch.typing(ANN)                                               # rate-limited
        await ch.typing(ME)                                                # never in Note to Self
        assert [r["params"] for r in proc.calls("sendTyping")] == [{"account": ME, "recipient": [ANN]}]
        await ch.react(ANN, "5000", "👀")
        assert proc.calls("sendReaction")[0]["params"] == {"account": ME, "recipient": [ANN], "emoji": "👀",
                                                           "targetAuthor": ME, "targetTimestamp": 5000}
    run(go())


def test_sending_without_the_process_says_not_connected(linked):
    _, ch = linked
    with pytest.raises(ChannelError, match="Signal is not connected") as e:
        run(ch.send(ANN, "hi"))
    assert e.value.code == "not_connected"
    store.change("signal", lambda d: d.pop("account"))
    fresh = sig.SignalChannel(FakeCore())

    async def go():
        attach(fresh)
        await fresh.send(ANN, "hi")
    with pytest.raises(ChannelError, match="not connected"):
        run(go())


def test_a_refusal_is_a_channel_error_without_the_full_number(linked):
    _, ch = linked

    async def go():
        attach(ch, lambda req: {"error": {"code": -1, "message": "Failed to send to +33622222222: rate limit"}})
        await ch.send(ANN, "hi")
    with pytest.raises(ChannelError) as e:
        run(go())
    assert "+33622222222" not in str(e.value) and "+33…22" in str(e.value)


def test_download_moves_the_attachment_signal_cli_stored(linked, tmp_path):
    _, ch = linked
    src = sig.data_dir() / "attachments"
    src.mkdir()
    (src / "v0ice.aac").write_bytes(b"AAC")
    dest = tmp_path / "topic" / "voice-1703"
    dest.parent.mkdir()
    out = run(ch.download(FileIn(ref="v0ice.aac", mime="audio/aac", voice=True), dest))
    assert out.name == "voice-1703.aac" and out.read_bytes() == b"AAC" and not (src / "v0ice.aac").exists()
    for bad in ("../signal.json", "a/b", ""):
        with pytest.raises(ChannelError):
            run(ch.download(FileIn(ref=bad), tmp_path / "x"))
    with pytest.raises(ChannelError, match="did not download"):
        run(ch.download(FileIn(ref="gone.jpg"), tmp_path / "y"))


def test_the_process_environment_has_no_server_secrets(mx, monkeypatch):
    monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", "secret-token")
    monkeypatch.setenv("MAXXING_STATE", "/somewhere")
    env_ = sig._child_env()
    assert "CLAUDE_CODE_OAUTH_TOKEN" not in env_ and "MAXXING_STATE" not in env_
    assert env_["HOME"] == str(sig.data_dir())


def test_caps_and_identity():
    c = sig.SignalChannel.caps
    assert (sig.ADAPTER.id, sig.ADAPTER.name, sig.ADAPTER.docs) == ("signal", "Signal", "messaging.md#signal")
    assert (c.threads, c.rooms, c.max_threads, c.edit, c.buttons, c.reply, c.typing, c.max_chars, c.max_file_mb,
            c.voice_out, c.markdown) == (True, True, 30, False, 0, True, True, 4000, 100, True, "plain")
    assert [f.key for f in sig.SignalChannel.fields()] == ["mode", "number", "captcha", "code", "pin", "places"]


# ---- deps.toml -------------------------------------------------------------------------------------------------
def test_deps_manifest_declares_signal_cli_like_garage(mx):
    c = deps.get("signal-cli")
    assert c["update"] == "manual" and c["owner"] == "root" and c["kind"] == "archive"
    assert (config.CODE / c["pins"]).resolve() == Path(sig.__file__).resolve()
    assert deps.expand(c["path"]) == config.STATE / "tools" / "signal-cli"
    assert deps.expand(c["remove"][0]) == sig.binary().parent.parent
    assert all(len(v) == 64 for v in sig.SIGNAL_CLI_SHA256.values())
    assert sig.SIGNAL_CLI_URL.startswith("https://github.com/AsamK/signal-cli/releases/download/")
    row = next(r for r in deps.status() if r["name"] == "signal-cli")
    assert row["state"] == "not installed"
    assert not [r for r in deps.verify(["signal-cli"]) if r["level"] == "fail"]


def test_a_restart_while_the_sms_code_is_awaited_sends_no_second_sms(mx):
    store.update("signal", enabled=True, options={"mode": "register", "number": "+33633333333"})
    store.change("signal", lambda d: d.__setitem__("reg", {"number": "+33633333333", "at": time.time()}))
    ch = sig.SignalChannel(FakeCore())

    async def go():
        proc = attach(ch)
        await ch._register_pending()
        return proc
    proc = run(go())
    assert proc.calls("register") == [] and ch.health()["state"] == "waiting_code"


def test_an_unreadable_state_file_never_wipes_the_linked_account(mx):
    store.update("signal", enabled=True, options={"mode": "link"})
    store.change("signal", lambda d: d.__setitem__("account", {"number": ME, "aci": ACI, "mode": "link"}))
    keys = sig.data_dir() / "data" / "accounts.json"
    keys.parent.mkdir(parents=True, exist_ok=True)
    keys.write_text("{}")
    store._path("signal").write_text("{corrupt")
    ch = sig.SignalChannel(FakeCore())

    async def spawn():
        raise OSError("no signal-cli here")
    ch._spawn = spawn
    run(ch._run_once())
    assert keys.exists()                                          # the keys of the account are still there
    assert ch.health()["state"] == "error" and "cannot be read" in ch.health()["error"]


def test_saving_the_settings_again_sends_no_sms_for_the_registered_number(mx, monkeypatch):
    monkeypatch.setattr(sig, "machine", lambda: "x86_64")
    num = "+33633333333"
    store.update("signal", enabled=True, options={"mode": "register", "number": num})
    store.change("signal", lambda d: d.__setitem__("account", {"number": num, "aci": "", "mode": "register"}))
    core = FakeCore()
    ch = sig.SignalChannel(core)
    core.channels["signal"] = ch

    async def go():
        proc = attach(ch)
        ch._set_state("connected", "")
        got = await sig.SignalChannel(core).check({"mode": "register", "number": num, "places": "none"})
        return proc, got
    proc, got = run(go())
    assert proc.calls("register") == [] and got["registered"] is True
    assert ch.health()["state"] == "connected"


def test_a_thumbs_up_on_an_older_message_of_the_bot_does_not_answer_the_choice(linked):
    core, ch = linked
    stamps = iter([100, 102])

    async def go():
        attach(ch, lambda req: {"result": {"timestamp": next(stamps)}})
        await ch.send(ME, "An earlier answer")
        await ch.send(ME, "Approve? 1 = Yes · 2 = No")
        core._choices[("signal", ME)] = (time.time(), [("Yes", "al:1:ok"), ("No", "al:1:no")], ["102"], False)
        react = {"timestamp": 103, "destinationNumber": ME,
                 "reaction": {"emoji": "👍", "targetAuthorUuid": ACI, "targetSentTimestamp": 100, "isRemove": False}}
        await ch._on_envelope(env(src=ME, uuid=ACI, sync=react))
        await core.settle()
    run(go())
    assert core.received == []


def test_a_mention_keeps_the_line_breaks_and_indentation_of_the_message(linked):
    _, ch = linked
    data = {"timestamp": 1703, "message": "￼ look:\ndef f():\n    return 1\n\nend, ￼ ok",
            "groupInfo": {"groupId": "Z3JvdXA=", "type": "DELIVER"},
            "mentions": [{"uuid": ACI, "number": ME, "start": 0, "length": 1},
                         {"uuid": ACI, "number": ME, "start": 37, "length": 1}]}
    inc, _ = ch._map(env(data))
    assert inc.text == "look:\ndef f():\n    return 1\n\nend, ok"


def test_a_list_accounts_that_fails_is_not_connected(linked):
    _, ch = linked

    async def timeout(method, params, **kw):
        raise ChannelError("Signal did not answer in time", "timeout")
    ch._call = timeout
    assert run(asyncio.wait_for(ch._work(), 2)) == "exited"
    assert ch.health()["ok"] is False and ch.health()["state"] == "error"

    async def other(method, params, **kw):
        return [{"number": "+33699999999"}]
    ch._call = other
    assert run(asyncio.wait_for(ch._work(), 2)) == "exited"
    assert ch.health()["state"] == "error" and "does not know the account" in ch.health()["error"]
def test_two_unnamed_attachments_of_one_message_keep_both_files(linked):
    from maxxing import config
    from maxxing.messaging import core
    _, ch = linked
    src = sig.data_dir() / "attachments"
    src.mkdir(exist_ok=True)
    (src / "a1").write_bytes(b"ONE")
    (src / "a2").write_bytes(b"TWO")
    (config.workspace() / "p" / "t").mkdir(parents=True, exist_ok=True)
    inc = Incoming(chat="c", user="u", msg_id="1700")

    async def go():
        return [await core.Core._download(None, ch, FileIn(ref=r, mime="image/jpeg"), "p/t", inc) for r in ("a1", "a2")]
    got = run(go())
    assert got[0] != got[1] and got[0].suffix == got[1].suffix == ".jpg"
    assert [p.read_bytes() for p in got] == [b"ONE", b"TWO"]
    assert sorted(p.name for p in got[0].parent.iterdir()) == ["file-1700-2.jpg", "file-1700.jpg"]


def test_a_write_into_an_unreadable_state_never_drops_the_linked_account(mx):
    # a link code asked while signal.json is damaged used to replace it with {"link": ...}: the next start found no
    # account, no damaged file either, and wiped the keys
    store.update("signal", enabled=True, options={"mode": "link"})
    store.change("signal", lambda d: d.__setitem__("account", {"number": ME, "aci": ACI, "mode": "link"}))
    keys = sig.data_dir() / "data" / "accounts.json"
    keys.parent.mkdir(parents=True, exist_ok=True)
    keys.write_text("{}")
    p = store._path("signal")
    damaged = p.read_text()[:-5]                                   # truncated: the account is still in the bytes
    p.write_text(damaged)
    for _ in range(2):
        with pytest.raises(store.StateUnreadable):
            store.new_link("signal")
    assert p.read_text() == damaged                                # never written over
    copies = list(p.parent.glob("signal.json.damaged-*"))
    assert len(copies) == 1 and copies[0].read_text() == damaged   # one copy, not one per attempt
    ch = sig.SignalChannel(FakeCore())

    async def spawn():
        raise OSError("no signal-cli here")
    ch._spawn = spawn
    run(ch._run_once())
    assert keys.exists() and ch.health()["state"] == "error"
