"""Signal adapter, bug hunt: a fake signal-cli EXECUTABLE (a small Python script speaking jsonRpc on its stdin/stdout,
started by the adapter's own _spawn) for the process side (args, huge / partial lines, crash and restart), plus
envelope mapping corner cases (link mode where finishLink gives only the number, malformed envelopes, skin-tone
votes), JSON-RPC ids and the tar extraction of the install. No real signal-cli, no network."""
from __future__ import annotations

import asyncio
import hashlib
import io
import json
import sys
import tarfile
import time
import urllib.request

import pytest

from maxxing import config
from maxxing.messaging import store
from maxxing.messaging.base import ChannelError, Incoming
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


class Proc:
    """In-memory signal-cli: requests answered by `handler`, stdout fed by the test."""

    def __init__(self, handler=None, limit=2 ** 16):
        self.stdout = asyncio.StreamReader(limit=limit)
        self.stderr = None
        self.returncode = None
        self.requests: list[dict] = []
        self.handler = handler or (lambda req: {"result": {}})
        proc = self

        class Stdin:
            def write(self, b):
                req = json.loads(b)
                proc.requests.append(req)
                res = proc.handler(req)
                if res is not None:
                    proc.feed({"jsonrpc": "2.0", "id": req["id"], **res})

            async def drain(self):
                pass

            def close(self):
                proc.end(0)
        self.stdin = Stdin()

    def feed(self, obj) -> None:
        self.stdout.feed_data(((json.dumps(obj) if not isinstance(obj, bytes) else obj.decode()) + "\n").encode())

    def end(self, code: int) -> None:
        if self.returncode is None:
            self.returncode = code
            self.stdout.feed_eof()

    async def wait(self):
        while self.returncode is None:
            await asyncio.sleep(0.01)
        return self.returncode

    def kill(self):
        self.end(-9)


def _env(data=None, *, src=ANN, uuid=ANN_UUID, name="Ann", sync=None) -> dict:
    e = {"source": src, "sourceNumber": src, "sourceUuid": uuid, "sourceName": name, "sourceDevice": 1,
         "timestamp": (data or sync or {}).get("timestamp", 1700)}
    if data is not None:
        e["dataMessage"] = data
    if sync is not None:
        e["syncMessage"] = {"sentMessage": sync}
    return e


def _note(text: str, ts: int) -> dict:
    """The owner writes in Note to Self from their phone (what a linked signal-cli receives)."""
    return _env(src=ME, uuid=ACI, name="Me", sync={"timestamp": ts, "message": text, "destination": ME,
                                                    "destinationNumber": ME, "destinationUuid": ACI})


async def _settle(core, n=20):
    for _ in range(n):
        await asyncio.sleep(0)
    pending = [t for t in core.tasks if not t.done()]
    if pending:
        await asyncio.wait(pending, timeout=0.2)


# ---- link mode: finishLink of signal-cli 0.14 answers {"number": ...} only (no aci) ------------------------------
def test_note_to_self_reaches_the_core_when_finish_link_gave_only_the_number(mx):
    store.update("signal", enabled=True, options={"mode": "link"})
    core = FakeCore()
    ch = sig.SignalChannel(core)

    async def go():
        await ch._linked({"number": ME})                     # the real answer of finishLink
        assert store.settings("signal")["owners"] == [ME]
        await ch._on_message({"jsonrpc": "2.0", "method": "receive",
                              "params": {"account": ME, "envelope": _note("hello Harness", 5001)}})
        await _settle(core)
    run(go())
    assert [i.text for i in core.received] == ["hello Harness"]
    inc = core.received[0]
    assert inc.user in store.settings("signal")["owners"] and inc.chat == ME and inc.private


def test_a_vote_in_note_to_self_counts_when_finish_link_gave_only_the_number(mx):
    store.update("signal", enabled=True, options={"mode": "link"})
    core = FakeCore()
    ch = sig.SignalChannel(core)

    async def go():
        await ch._linked({"number": ME})
        proc = Proc(lambda req: {"result": {"timestamp": 9000}})
        ch._proc = proc
        core.spawn(ch._read(proc))
        await ch.send(ME, "1 = Yes · 2 = No")
        core._choices[("signal", ME)] = (time.time(), [("Yes", "y"), ("No", "n")], ["9000"], False)
        react = _env(src=ME, uuid=ACI, sync={"timestamp": 9100, "destination": ME, "destinationUuid": ACI,
                                             "reaction": {"emoji": "👍", "targetAuthor": ME,
                                                          "targetSentTimestamp": 9000, "isRemove": False}})
        proc.feed({"jsonrpc": "2.0", "method": "receive", "params": {"account": ME, "envelope": react}})
        await _settle(core)
    run(go())
    assert [i.text for i in core.received] == ["1"]


def test_a_thumbs_up_with_a_skin_tone_answers_the_choice(mx):
    store.update("signal", enabled=True, options={"mode": "link"}, owners=[ANN_UUID], home=ANN)
    store.change("signal", lambda d: d.__setitem__("account", {"number": ME, "aci": ACI, "mode": "link"}))
    core = FakeCore()
    ch = sig.SignalChannel(core)

    async def go():
        proc = Proc(lambda req: {"result": {"timestamp": 7000}})
        ch._proc = proc
        core.spawn(ch._read(proc))
        await ch.send(ANN, "1 = Yes · 2 = No")
        core._choices[("signal", ANN)] = (time.time(), [("Yes", "y"), ("No", "n")], ["7000"], False)
        for k, emoji in enumerate(("👍🏽", "👎🏻")):
            proc.feed({"jsonrpc": "2.0", "method": "receive", "params": {"account": ME, "envelope": _env(
                {"timestamp": 7100 + k, "reaction": {"emoji": emoji, "targetAuthor": ME,
                                                     "targetSentTimestamp": 7000, "isRemove": False}})}})
        await _settle(core)
    run(go())
    assert [i.text for i in core.received] == ["1", "2"]


# ---- the reader: one bad envelope or a huge line never stops receiving ------------------------------------------
def test_a_malformed_envelope_does_not_stop_the_reader(mx):
    store.update("signal", enabled=True, owners=[ANN_UUID], home=ANN)
    store.change("signal", lambda d: d.__setitem__("account", {"number": ME, "aci": ACI, "mode": "link"}))
    core = FakeCore()
    ch = sig.SignalChannel(core)

    async def go():
        proc = Proc()
        reader = core.spawn(ch._read(proc))
        bad = _env({"timestamp": 1, "message": "x", "attachments": [{"id": "a1", "size": "big"}]})
        bad2 = _env({"timestamp": 2, "message": "￼ hi", "mentions": [{"start": "zero", "uuid": ACI}]})
        for e in (bad, bad2):
            proc.feed({"jsonrpc": "2.0", "method": "receive", "params": {"account": ME, "envelope": e}})
        proc.feed(b"{not json")
        proc.feed({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "parse error"}})
        proc.feed({"jsonrpc": "2.0", "id": 999, "result": {}})                       # an id nobody waits for
        proc.feed({"jsonrpc": "2.0", "method": "receive", "params": {"account": ME,
                                                                      "envelope": _env({"timestamp": 3, "message": "ok"})}})
        await _settle(core)
        assert not reader.done(), reader.exception() if reader.done() else None
        proc.end(0)
        await asyncio.wait_for(reader, 1)
    run(go())
    assert [i.text for i in core.received] == ["ok"]


def test_a_line_over_the_reader_limit_is_skipped(mx):
    store.update("signal", enabled=True, owners=[ANN_UUID], home=ANN)
    store.change("signal", lambda d: d.__setitem__("account", {"number": ME, "aci": ACI, "mode": "link"}))
    core = FakeCore()
    ch = sig.SignalChannel(core)

    async def go():
        proc = Proc(limit=1024)
        reader = core.spawn(ch._read(proc))
        proc.feed({"jsonrpc": "2.0", "method": "receive", "params": {"account": ME,
                                                                      "envelope": _env({"timestamp": 1, "message": "x" * 5000})}})
        proc.feed({"jsonrpc": "2.0", "method": "receive", "params": {"account": ME,
                                                                      "envelope": _env({"timestamp": 2, "message": "after"})}})
        await _settle(core)
        assert not reader.done(), reader.exception() if reader.done() else None
    run(go())
    assert [i.text for i in core.received] == ["after"]


def test_a_refused_call_and_a_timeout_are_channel_errors(mx, monkeypatch):
    store.change("signal", lambda d: d.__setitem__("account", {"number": ME, "aci": ACI, "mode": "link"}))
    core = FakeCore()
    ch = sig.SignalChannel(core)

    async def go():
        proc = Proc(lambda req: None if req["method"] == "sendTyping" else
                    {"error": {"code": -1, "message": f"Failed to send message to {ANN}"}})
        ch._proc = proc
        core.spawn(ch._read(proc))
        with pytest.raises(ChannelError) as e:
            await ch.send(ANN, "x")
        assert ANN not in str(e.value) and e.value.code == "refused"
        with pytest.raises(ChannelError) as e:
            await ch._call("sendTyping", {"recipient": [ANN]}, timeout=0.05)
        assert e.value.code == "timeout" and ch._calls == {}
    run(go())


# ---- install: only the regular signal-cli file is ever written ---------------------------------------------------
class _Resp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def test_install_never_extracts_links_or_paths_outside(mx, monkeypatch, tmp_path):
    victim = tmp_path / "victim"
    victim.write_text("keep")
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        for name, target in (("signal-cli", str(victim)), ("bin/signal-cli", str(victim))):
            link = tarfile.TarInfo(name)
            link.type = tarfile.SYMTYPE
            link.linkname = target
            tf.addfile(link)
        hard = tarfile.TarInfo("x/signal-cli")
        hard.type = tarfile.LNKTYPE
        hard.linkname = str(victim)
        tf.addfile(hard)
        evil = b"evil"
        for name in ("../../signal-cli", "../escape.sh"):
            info = tarfile.TarInfo(name)
            info.size = len(evil)
            tf.addfile(info, io.BytesIO(evil))
        good = b"#!/bin/sh\necho real\n"
        info = tarfile.TarInfo("signal-cli-0.14.10/bin/signal-cli")
        info.size = len(good)
        info.mode = 0o4777                                   # setuid in the archive: never kept
        tf.addfile(info, io.BytesIO(good))
    payload = buf.getvalue()
    monkeypatch.setattr(urllib.request, "urlopen", lambda req, timeout=60: _Resp(payload))
    monkeypatch.setattr(sig, "machine", lambda: "x86_64")
    monkeypatch.setattr(sig, "SIGNAL_CLI_SHA256", {"x86_64": hashlib.sha256(payload).hexdigest()})
    assert sig._install_sync()["installed"]
    b = sig.binary()
    assert b.read_bytes() == good and not b.is_symlink() and b.stat().st_mode & 0o7777 == 0o755
    assert victim.read_text() == "keep"
    assert not (config.STATE / "escape.sh").exists() and not (config.STATE.parent / "escape.sh").exists()
    assert sorted(p.name for p in b.parent.iterdir()) == ["signal-cli"]


def test_forget_removes_the_account_keys(mx):
    store.change("signal", lambda d: d.__setitem__("account", {"number": ME, "aci": ACI, "mode": "link"}))
    (sig.data_dir() / "data").mkdir()
    (sig.data_dir() / "data" / "keys").write_text("secret")
    run(sig.SignalChannel(FakeCore()).forget())
    assert not config.STATE.joinpath(*sig.DATA_DIR).exists()


# ---- end to end with a fake signal-cli executable ----------------------------------------------------------------
FAKE_CLI = r'''
import json, os, sys, time
args = sys.argv[1:]
cfg_dir = args[args.index("--config") + 1]
scen = json.load(open(os.path.join(cfg_dir, "fake.json")))
runs_p = os.path.join(cfg_dir, "runs")
run = int(open(runs_p).read()) + 1 if os.path.exists(runs_p) else 1
open(runs_p, "w").write(str(run))
with open(os.path.join(cfg_dir, "argv.json"), "w") as f:
    json.dump({"argv": args, "env": sorted(os.environ), "cwd": os.getcwd()}, f)
out = sys.stdout
def emit(obj):
    out.write(json.dumps(obj) + "\n"); out.flush()
for line in sys.stdin:
    req = json.loads(line)
    with open(os.path.join(cfg_dir, "requests.jsonl"), "a") as f:
        f.write(json.dumps({"run": run, **req}) + "\n")
    m = req["method"]
    if m == "listAccounts":
        emit({"jsonrpc": "2.0", "id": req["id"], "result": [{"number": scen["number"]}]})
        if run == 1:
            out.write("x" * scen["huge"] + "\n")         # a line over the reader's limit
            out.write('{"jsonrpc": "2.0", "method": "rec')  # a line written in two parts
            out.flush(); time.sleep(0.05)
            out.write('eive", "params": ' + json.dumps({"account": scen["number"], "envelope": scen["envelopes"][0]})
                      + "}\n"); out.flush()
            for e in scen["envelopes"][1:]:
                emit({"jsonrpc": "2.0", "method": "receive", "params": {"account": scen["number"], "envelope": e}})
    elif m == "send":
        emit({"jsonrpc": "2.0", "id": req["id"], "result": {"timestamp": 424242 + run, "results": []}})
        if req["params"].get("message") == "crash":
            sys.stderr.write("boom " + scen["number"] + "\n"); sys.stderr.flush()
            os._exit(3)
    else:
        emit({"jsonrpc": "2.0", "id": req["id"], "result": {}})
'''


def test_end_to_end_with_a_fake_signal_cli_process(mx, monkeypatch, tmp_path):
    script = tmp_path / "bin" / "signal-cli"
    script.parent.mkdir()
    script.write_text(f"#!{sys.executable}\n" + FAKE_CLI)
    script.chmod(0o755)
    monkeypatch.setattr(sig, "binary", lambda version=sig.SIGNAL_CLI_VERSION: script)
    monkeypatch.setattr(sig, "installed", lambda: True)
    monkeypatch.setattr(sig, "machine", lambda: "x86_64")
    monkeypatch.setenv("MSG_SIGNAL_TEST_SECRET", "s3cret")
    real_sleep = asyncio.sleep
    slept: list[float] = []

    async def fast_sleep(s, *a, **k):
        slept.append(s)
        await real_sleep(0.01)
    monkeypatch.setattr(sig.asyncio, "sleep", fast_sleep)

    async def no_install():
        return {"ok": True}
    store.update("signal", enabled=True, options={"mode": "link"}, owners=[ME], home=ME, home_name="Note to Self")
    store.change("signal", lambda d: d.__setitem__("account", {"number": ME, "aci": "", "mode": "link"}))
    d = sig.data_dir()
    (d / "fake.json").write_text(json.dumps({"number": ME, "huge": 17 * 1024 * 1024, "envelopes": [
        _note("first", 100),
        {**_env({"timestamp": 101, "message": "from a stranger"})},
        {"source": ANN, "sourceUuid": ANN_UUID, "timestamp": 102, "receiptMessage": {"isRead": True, "timestamps": [1]}},
        {"source": ANN, "sourceUuid": ANN_UUID, "timestamp": 103, "typingMessage": {"action": "STARTED"}},
        _note("second", 104),
    ]}))
    core = FakeCore()
    ch = sig.SignalChannel(core)
    ch.install = no_install

    async def until(cond, t=15.0):
        end = time.monotonic() + t
        while time.monotonic() < end:
            if cond():
                return True
            await real_sleep(0.02)
        return False

    async def go():
        await ch.start()
        assert await until(lambda: len(core.received) >= 2), (ch.health(), [i.text for i in core.received])
        assert ch.health()["state"] == "connected"
        sent = await ch.send(ME, "crash")                    # signal-cli dies right after answering
        assert sent.msg_id == "424243"
        assert await until(lambda: (d / "runs").read_text() == "2" and ch.health()["state"] == "connected")
        sent = await ch.send(ME, "back")
        assert sent.msg_id == "424244"
        await ch.stop()
        assert await until(lambda: ch._proc is None)
    run(go())
    assert [i.text for i in core.received] == ["first", "second"]
    info = json.loads((d / "argv.json").read_text())
    assert info["argv"][:2] == ["--config", str(d)] and "jsonRpc" in info["argv"]
    assert "MSG_SIGNAL_TEST_SECRET" not in info["env"] and "MAXXING_STATE" not in info["env"]
    reqs = [json.loads(x) for x in (d / "requests.jsonl").read_text().splitlines()]
    sends = [r for r in reqs if r["method"] == "send"]
    assert all(r["params"]["account"] == ME and r["params"].get("noteToSelf") for r in sends)
    assert len({r["id"] for r in reqs if r["run"] == 2}) == len([r for r in reqs if r["run"] == 2])
    assert slept and slept[0] == 1.0                          # restarted after the backoff, not in a tight loop
