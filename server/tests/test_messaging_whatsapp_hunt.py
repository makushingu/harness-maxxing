"""WhatsApp bug hunt: the adapter driven end to end with the real messaging core and a fake sessions service
(incoming webhook / bridge line -> core -> session -> answer -> Graph API / bridge), the Cloud API simulated with
httpx.MockTransport, and the real bridge.mjs run by Node against a fake Baileys module (no account, no network)."""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import shutil
import textwrap
import time
from pathlib import Path

import httpx
import pytest

from maxxing.messaging import core as mcore
from maxxing.messaging import store
from maxxing.messaging.base import Button, ChannelError, FileIn
from maxxing.messaging.channels import whatsapp as wa

API = "https://graph.test/v21.0"
SECRET = "app-secret-123"
PID = "111222333444"
OWNER = "33600000001"


class FakeService:
    def __init__(self):
        self.sessions: dict[str, dict] = {}
        self.messages: list[tuple] = []

    def create_session(self, path, source="web", title=None, auto_title=False, **kw):
        time.sleep(0.05)                                   # a real create_session writes files: not instant
        sid = f"s{len(self.sessions) + 1}"
        self.sessions[sid] = {"id": sid, "path": path, "title": title or "New", "state": "idle"}
        return self.sessions[sid]

    def get_session(self, sid):
        return self.sessions.get(sid)

    def list_sessions(self, path=None, archived=None):
        return list(reversed(self.sessions.values()))

    def send_message(self, sid, text, attachments=None, source="web", ref=None, **kw):
        self.messages.append((sid, text, attachments, source, ref))
        self.sessions[sid]["state"] = "running"
        return {"queued": False}

    def end_offset(self, sid):
        return 0

    def read_events(self, sid, offset=0):
        return [], offset

    def last_assistant_text(self, sid, turn_only=False):
        return "**Hello** from _Claude_"

    def ended_turn_text(self, sid, at=None, died=False):
        return self.last_assistant_text(sid, True)

    def on_turn_end(self, cb):
        pass


def sign(body: bytes, secret: str = SECRET) -> dict:
    return {"x-hub-signature-256": "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()}


def hook(*messages, sender=OWNER) -> bytes:
    value = {"messaging_product": "whatsapp", "metadata": {"phone_number_id": PID},
             "contacts": [{"wa_id": sender, "profile": {"name": "Ann"}}], "messages": list(messages)}
    return json.dumps({"object": "whatsapp_business_account",
                       "entry": [{"id": "x", "changes": [{"field": "messages", "value": value}]}]}).encode()


@pytest.fixture
def e2e(mx, monkeypatch):
    """Real Core + WhatsApp Cloud adapter, a fake sessions service, Graph API = MockTransport."""
    monkeypatch.setenv("MAXXING_WHATSAPP_API", API)
    (mx["ws"] / "projects" / "general" / "topics" / "inbox").mkdir(parents=True)
    store.update("whatsapp", enabled=True, owners=[OWNER], home=OWNER,
                 options={"mode": "cloud", "phone_id": PID})
    store.set_secret("whatsapp", "token", "tok-xyz")
    store.set_secret("whatsapp", "app_secret", SECRET)
    svc = FakeService()
    monkeypatch.setattr(mcore, "_service", lambda: svc)
    c = mcore.Core()
    ch = wa.WhatsAppChannel(c)
    c.channels["whatsapp"] = ch
    calls: list[httpx.Request] = []
    media: dict[str, bytes] = {}

    def h(req: httpx.Request) -> httpx.Response:
        calls.append(req)
        if req.url.host == "cdn.test":
            return httpx.Response(200, content=media[req.url.path.strip("/")])
        p = req.url.path
        if req.method == "GET" and p.startswith("/v21.0/media-"):
            mid = p.rsplit("/", 1)[1]
            return httpx.Response(200, json={"url": f"https://cdn.test/{mid}", "mime_type": "image/jpeg"})
        if p.endswith("/media"):
            return httpx.Response(200, json={"id": "up-1"})
        return httpx.Response(200, json={"messages": [{"id": f"wamid.out{len(calls)}"}]})
    ch.transport = httpx.MockTransport(h)
    return c, ch, svc, calls, media, mx


def sent_bodies(calls) -> list[dict]:
    return [json.loads(r.content) for r in calls if r.url.path.endswith("/messages") and r.method == "POST"
            and json.loads(r.content).get("type")]


async def _quiet(c):
    for p in list(c._pending.values()):
        if p.task:
            p.task.cancel()
    await asyncio.sleep(0)
    await c.stop()


# ---- Cloud API, end to end ---------------------------------------------------------------------
def test_cloud_text_round_trip(e2e):
    """Webhook -> core -> session -> turn end -> answer in WhatsApp format, as a reply to the user's message."""
    c, ch, svc, calls, _, _ = e2e

    async def go():
        c.loop = asyncio.get_running_loop()
        body = hook({"from": OWNER, "id": "wamid.in1", "type": "text", "text": {"body": "hello"}})
        assert await ch.on_webhook("POST", sign(body), {}, body) == (200, {"ok": True})
        for _ in range(50):
            await asyncio.sleep(0.02)
            if svc.messages:
                break
        sid, text, _att, source, ref = svc.messages[0]
        assert (text, source) == ("hello", "whatsapp")
        await c.on_turn_end({"id": sid, "state": "idle", "last_turn": {"refs": [ref]}}, {"ok": True})
        await _quiet(c)
    asyncio.run(go())
    out = sent_bodies(calls)
    assert out[-1]["type"] == "text" and out[-1]["text"]["body"] == "*Hello* from _Claude_"
    assert out[-1]["context"] == {"message_id": "wamid.in1"} and out[-1]["to"] == OWNER
    # a reply to the answer continues the same session
    binds = store.load("whatsapp")["binds"]
    assert any(k.startswith(f"{OWNER}|wamid.out") and v == "s1" for k, v in binds.items())


def test_cloud_two_quick_messages_make_one_session_in_order(e2e):
    """Meta delivers each message in its own webhook call (3 photos = 3 calls, a few ms apart). They used to run
    concurrently: two new sessions for one conversation, and the order of the messages lost."""
    c, ch, svc, _, _, _ = e2e

    async def go():
        c.loop = asyncio.get_running_loop()
        for k in range(3):
            body = hook({"from": OWNER, "id": f"wamid.q{k}", "type": "text", "text": {"body": f"part {k}"}})
            assert (await ch.on_webhook("POST", sign(body), {}, body))[0] == 200
        for _ in range(100):
            await asyncio.sleep(0.02)
            if len(svc.messages) == 3:
                break
        await _quiet(c)
    asyncio.run(go())
    assert len(svc.sessions) == 1, svc.sessions
    assert [m[1] for m in svc.messages] == ["part 0", "part 1", "part 2"]


def test_cloud_image_is_downloaded_into_the_topic(e2e):
    c, ch, svc, calls, media, mx = e2e
    media["media-1"] = b"\xff\xd8jpeg"

    async def go():
        c.loop = asyncio.get_running_loop()
        body = hook({"from": OWNER, "id": "wamid.img", "type": "image",
                     "image": {"id": "media-1", "mime_type": "image/jpeg", "caption": "look"}})
        await ch.on_webhook("POST", sign(body), {}, body)
        for _ in range(50):
            await asyncio.sleep(0.02)
            if svc.messages:
                break
        await _quiet(c)
    asyncio.run(go())
    _sid, text, att, _src, _ref = svc.messages[0]
    assert text == "look" and len(att) == 1
    p = Path(att[0])
    assert p.read_bytes() == b"\xff\xd8jpeg" and p.suffix == ".jpg"
    assert str(p).startswith(str(mx["ws"] / "projects/general/topics/inbox/attachments/whatsapp"))
    dl = [r for r in calls if r.url.host == "cdn.test"][0]
    assert dl.headers["authorization"] == "Bearer tok-xyz"


def test_cloud_stranger_then_link_code(e2e):
    c, ch, svc, calls, _, _ = e2e
    stranger = "447700900000"

    async def go():
        c.loop = asyncio.get_running_loop()
        for k in range(2):
            body = hook({"from": stranger, "id": f"wamid.s{k}", "type": "text", "text": {"body": "hi"}},
                        sender=stranger)
            await ch.on_webhook("POST", sign(body), {}, body)
            await asyncio.sleep(0.1)
        code = store.new_link("whatsapp")["code"]
        body = hook({"from": stranger, "id": "wamid.s9", "type": "text", "text": {"body": code}}, sender=stranger)
        await ch.on_webhook("POST", sign(body), {}, body)
        await asyncio.sleep(0.2)
        await _quiet(c)
    asyncio.run(go())
    out = sent_bodies(calls)
    assert len(out) == 2 and all(b["to"] == stranger for b in out)       # one refusal, one "linked"
    assert not svc.messages and store.settings("whatsapp")["owners"] == [stranger]


def test_cloud_button_tap_reaches_the_core(e2e):
    c, ch, svc, _, _, _ = e2e
    svc.create_session("projects/general/topics/inbox")

    async def go():
        c.loop = asyncio.get_running_loop()
        body = hook({"from": OWNER, "id": "wamid.b1", "type": "interactive",
                     "interactive": {"type": "button_reply", "button_reply": {"id": "open:s1", "title": "1. New"}}})
        await ch.on_webhook("POST", sign(body), {}, body)
        await asyncio.sleep(0.2)
        await _quiet(c)
    asyncio.run(go())
    assert store.last("whatsapp", OWNER)["sid"] == "s1"


def test_cloud_reaction_status_and_retry_are_quiet(e2e):
    c, ch, svc, calls, _, _ = e2e

    async def go():
        c.loop = asyncio.get_running_loop()
        body = hook({"from": OWNER, "id": "wamid.r", "type": "reaction",
                     "reaction": {"message_id": "wamid.out1", "emoji": "👍"}})
        await ch.on_webhook("POST", sign(body), {}, body)
        st = json.dumps({"object": "whatsapp_business_account", "entry": [{"changes": [{"value": {
            "metadata": {"phone_number_id": PID},
            "statuses": [{"id": "wamid.out1", "status": "read", "recipient_id": OWNER}]}}]}]}).encode()
        await ch.on_webhook("POST", sign(st), {}, st)
        await asyncio.sleep(0.1)
        await _quiet(c)
    asyncio.run(go())
    assert not calls and not svc.messages and ch.health()["ok"]


# ---- Cloud API: sending -------------------------------------------------------------------------
@pytest.mark.parametrize("name,kind", [("a.wav", "document"), ("a.flac", "document"), ("a.webm", "document"),
                                       ("a.mp3", "audio"), ("a.m4a", "audio"), ("a.amr", "audio"),
                                       ("a.gif", "document"), ("a.png", "image")])
def test_cloud_file_kinds_meta_accepts(e2e, tmp_path, name, kind):
    """Meta's audio messages take aac / amr / mp3 / mp4 / ogg(opus) only: a .wav sent as "audio" was refused and the
    file lost; send other audio as a document."""
    _c, ch, _svc, calls, _, _ = e2e
    f = tmp_path / name
    f.write_bytes(b"x")
    asyncio.run(ch.send_file(OWNER, f))
    up = [r for r in calls if r.url.path.endswith("/media")][0]
    assert b'name="type"' in up.content
    body = sent_bodies(calls)[-1]
    assert body["type"] == kind
    if kind == "audio":
        assert b"audio/amr" in up.content or name != "a.amr"            # Meta wants the lower case type


def test_cloud_window_and_auth_refusals_show_in_health(e2e):
    _c, ch, _svc, _calls, _, _ = e2e
    ch.transport = httpx.MockTransport(lambda r: httpx.Response(
        400, json={"error": {"code": 131047, "message": "Re-engagement message"}}))
    with pytest.raises(ChannelError) as e:
        asyncio.run(ch.send(OWNER, "late"))
    assert e.value.code == "window"
    h = ch.health()
    assert not h["ok"] and "24 hours" in h["error"]
    ch.transport = httpx.MockTransport(lambda r: httpx.Response(200, json={"messages": [{"id": "w1"}]}))
    asyncio.run(ch.send(OWNER, "ok"))
    assert ch.health()["ok"]


def test_cloud_blank_button_labels_are_valid_titles(e2e):
    _c, ch, _svc, calls, _, _ = e2e
    asyncio.run(ch.send(OWNER, "pick", buttons=[[Button("  ", "a"), Button("  ", "b"), Button("x" * 40, "c")]]))
    titles = [b["reply"]["title"] for b in sent_bodies(calls)[-1]["interactive"]["action"]["buttons"]]
    assert len(set(titles)) == 3 and all(t == t.strip() and 0 < len(t) <= 20 for t in titles), titles


def test_cloud_new_message_gets_its_read_mark_at_once(e2e):
    """typing() is throttled to one call per 20 s per chat: a new message right after an answer got no read mark /
    typing indicator until the throttle ran out."""
    _c, ch, _svc, calls, _, _ = e2e

    async def go():
        for k in range(2):
            body = hook({"from": OWNER, "id": f"wamid.t{k}", "type": "text", "text": {"body": "x"}})
            ch._parse(json.loads(body))
            await ch.typing(OWNER)
    asyncio.run(go())
    reads = [json.loads(r.content)["message_id"] for r in calls if b'"status": "read"' in r.content
             or b'"status":"read"' in r.content]
    assert reads == ["wamid.t0", "wamid.t1"]


def test_cloud_signature_edge_cases(e2e):
    _c, ch, _svc, _calls, _, _ = e2e
    body = hook({"from": OWNER, "id": "wamid.z", "type": "text", "text": {"body": "x"}})

    async def go():
        assert (await ch.on_webhook("POST", {"x-hub-signature-256": "sha256="}, {}, body))[0] == 401
        assert (await ch.on_webhook("POST", {"x-hub-signature-256": "sha256=é"}, {}, body))[0] == 401
        up = {"x-hub-signature-256": sign(body)["x-hub-signature-256"].upper().replace("SHA256=", "sha256=")}
        assert (await ch.on_webhook("POST", up, {}, body))[0] == 200
        assert (await ch.on_webhook("POST", sign(b"[1]"), {}, b"[1]"))[0] == 200     # valid JSON, not an object
        assert (await ch.on_webhook("GET", {}, {"hub.mode": "subscribe", "hub.verify_token": "",
                                               "hub.challenge": "1"}, b""))[0] == 403
        store.set_secret("whatsapp", "app_secret", None)
        assert (await ch.on_webhook("POST", sign(body, ""), {}, body))[0] == 401      # no secret: nothing passes
    asyncio.run(go())


# ---- QR code mode, adapter side -----------------------------------------------------------------
class Stdin:
    def __init__(self, proc):
        self.proc = proc
        self.cmds: list[dict] = []

    def write(self, data: bytes):
        for line in data.decode().splitlines():
            c = json.loads(line)
            self.cmds.append(c)
            if c["cmd"] == "send":
                self.proc.push({"type": "result", "id": c["id"], "ok": True, "msg_id": f"OUT{c['id']}"})
            elif c["cmd"] == "typing":
                self.proc.push({"type": "result", "id": c["id"], "ok": True})

    async def drain(self):
        pass

    def close(self):
        pass


class Proc:
    def __init__(self, events=(), stderr: bytes = b""):
        self.stdout = asyncio.StreamReader()
        self.stderr = asyncio.StreamReader()
        if stderr:
            self.stderr.feed_data(stderr)
        self.stderr.feed_eof()
        self.returncode = None
        self.stdin = Stdin(self)
        for ev in events:
            self.push(ev)

    def push(self, ev):
        self.stdout.feed_data((json.dumps(ev) + "\n").encode())

    def end(self):
        self.stdout.feed_eof()
        self.returncode = 0

    async def wait(self):
        return 0

    def kill(self):
        pass


ME = "33611111111"


@pytest.fixture
def web(mx, monkeypatch):
    (mx["ws"] / "projects" / "general" / "topics" / "inbox").mkdir(parents=True)
    store.update("whatsapp", enabled=True, options={"mode": "web"})
    svc = FakeService()
    monkeypatch.setattr(mcore, "_service", lambda: svc)
    c = mcore.Core()
    ch = wa.WhatsAppChannel(c)
    c.channels["whatsapp"] = ch
    return c, ch, svc


def _msg(mid, text="hi", **kw):
    return {"type": "message", "upsert": "notify", "id": mid, "chat": f"{ME}@s.whatsapp.net", "from_me": True,
            "ts": int(time.time()), "text": text, "media": None, "quoted": "", "quoted_text": "", **kw}


def test_web_round_trip_and_order(web):
    """Self chat -> core -> one session (messages in order) -> answer through the bridge, quoting the message."""
    c, ch, svc = web

    async def go():
        c.loop = asyncio.get_running_loop()
        proc = Proc([{"type": "ready", "me": f"{ME}:3@s.whatsapp.net", "lid": "998877:3@lid"}])

        async def spawn():
            return proc
        ch._spawn = spawn
        task = asyncio.ensure_future(ch._bridge_once())
        await asyncio.sleep(0.05)
        for k in range(3):
            proc.push(_msg(f"M{k}", f"part {k}"))
        for _ in range(100):
            await asyncio.sleep(0.02)
            if len(svc.messages) == 3:
                break
        sid, _t, _a, _s, ref = svc.messages[-1]
        await c.on_turn_end({"id": sid, "state": "idle", "last_turn": {"refs": [m[4] for m in svc.messages]}},
                            {"ok": True})
        await _quiet(c)
        proc.end()
        await asyncio.wait_for(task, 2)
        return proc
    proc = asyncio.run(go())
    assert len(svc.sessions) == 1 and [m[1] for m in svc.messages] == ["part 0", "part 1", "part 2"]
    sends = [x for x in proc.stdin.cmds if x["cmd"] == "send"]
    assert sends[-1]["to"] == f"{ME}@s.whatsapp.net" and sends[-1]["text"] == "*Hello* from _Claude_"


def test_web_download_too_big_is_refused_before_the_bridge(web, tmp_path):
    """The bridge downloads a file into memory in one piece: a 2 GB video would take the process down."""
    _c, ch, _svc = web

    async def go():
        ch._state, ch._proc = "connected", Proc()
        with pytest.raises(ChannelError) as e:
            await ch.download(FileIn(ref="M1", mime="video/mp4", size=wa.DOWNLOAD_MAX + 1), tmp_path / "f")
        return e.value
    assert asyncio.run(go()).code == "too_big" and not ch._proc.stdin.cmds


def test_web_closed_reason_is_shown(web):
    """A banned number (403), a session opened elsewhere (440)...: the bridge says why, the adapter kept it to itself
    and Settings showed "starting" forever."""
    _c, ch, _svc = web

    async def go():
        proc = Proc([{"type": "closed", "reason": "closed", "code": 403, "error": "Connection Failure"}])
        proc.end()

        async def spawn():
            return proc
        ch._spawn = spawn
        return await ch._bridge_once()
    assert asyncio.run(go()) == "closed"
    assert "403" in ch.health()["error"] and "Connection Failure" in ch.health()["error"]


def test_web_bridge_crash_is_shown(web):
    """Node dies before saying anything (a module missing, a syntax error): its last stderr lines are the error."""
    _c, ch, _svc = web
    ch._state = "installing"                               # just installed: no QR yet

    async def go():
        proc = Proc(stderr=b"node:internal/modules\nError [ERR_MODULE_NOT_FOUND]: Cannot find package 'pino'\n")
        proc.end()

        async def spawn():
            return proc
        ch._spawn = spawn
        return await ch._bridge_once()
    assert asyncio.run(go()) == "exited"
    assert "Cannot find package 'pino'" in ch.health()["error"]


def test_web_loop_survives_a_bad_event(web, monkeypatch):
    """An unexpected exception while reading the bridge (a bad line, a disk error saving the owner) ended the loop for
    good: no reconnect, state stuck."""
    _c, ch, _svc = web
    monkeypatch.setattr(wa, "installed", lambda: True)

    async def no_install():
        return {"ok": True}
    ch.install = no_install
    runs = []

    async def spawn():
        runs.append(1)
        if len(runs) == 1:
            p = Proc([{"type": "result", "id": "not-a-number"}])
        else:
            p = Proc([{"type": "closed", "reason": "logged_out"}])
        p.end()
        return p
    ch._spawn = spawn
    monkeypatch.setattr(wa.asyncio, "sleep", _fast_sleep)
    asyncio.run(asyncio.wait_for(ch._web_loop(), 5))
    assert len(runs) == 2 and ch.health()["state"] == "logged_out"


_real_sleep = asyncio.sleep


async def _fast_sleep(_d, *a, **kw):
    await _real_sleep(0)


# ---- QR code mode: the real bridge.mjs with a fake Baileys --------------------------------------
FAKE_BAILEYS = r"""
import fs from 'node:fs'
import path from 'node:path'
import { EventEmitter } from 'node:events'
let authDir = ''
const cfg = () => JSON.parse(fs.readFileSync(path.join(authDir, 'fake.json'), 'utf8'))
const log = (o) => fs.appendFileSync(path.join(authDir, 'fake-log.jsonl'), JSON.stringify(o) + '\n')
export const DisconnectReason = { loggedOut: 401, restartRequired: 515 }
export const Browsers = { appropriate: (n) => [n, 'Chrome', '1'] }
export const fetchLatestBaileysVersion = async () => ({ version: [2, 3000, 1] })
let n = 0
export const generateMessageIDV2 = () => `GEN${++n}`
export const jidNormalizedUser = (j) => (j || '').replace(/:\d+@/, '@')
export const useMultiFileAuthState = async (dir) => {
  authDir = dir
  return { state: {}, saveCreds: async () => {
    await new Promise((r) => setTimeout(r, 150))
    fs.writeFileSync(path.join(dir, 'creds.json'), '{"saved":true}')
  } }
}
export const downloadMediaMessage = async (m) => Buffer.from('MEDIA:' + m.key.id)
export const makeWASocket = () => {
  const ev = new EventEmitter()
  const c = cfg()
  const sock = { ev, user: { id: c.me, lid: c.lid || '' },
    sendMessage: async (to, content, opts) => { log({ to, content, opts: { messageId: opts.messageId, quoted: opts.quoted?.key?.id } }); return { key: { id: opts.messageId, remoteJid: to, fromMe: true }, message: {} } },
    sendPresenceUpdate: async (p, to) => log({ presence: p, to }),
    updateMediaMessage: async () => {},
    end: () => { ev.emit('creds.update', {}) },
  }
  setTimeout(() => {
    ev.emit('connection.update', { connection: 'open' })
    for (const m of c.messages || []) ev.emit('messages.upsert', { messages: [m], type: 'notify' })
    if (c.close) ev.emit('connection.update', { connection: 'close', lastDisconnect: { error: { message: 'bye', output: { statusCode: c.close } } } })
  }, 50)
  return sock
}
export default makeWASocket
"""
FAKE_PINO = "const p = () => ({}); p.destination = () => ({}); export default p\n"


@pytest.fixture
def bridge(mx, monkeypatch):
    if not wa._node():
        pytest.skip("node not installed")
    d = wa.web_dir()
    for mod, src in (("@whiskeysockets/baileys", FAKE_BAILEYS), ("pino", FAKE_PINO)):
        m = d / "node_modules" / mod
        m.mkdir(parents=True)
        (m / "package.json").write_text(json.dumps({"name": mod, "type": "module", "main": "index.mjs",
                                                    "version": "0.0.0"}))
        (m / "index.mjs").write_text(textwrap.dedent(src))
    shutil.copyfile(wa.BRIDGE_SRC / "package-lock.json", d / "package-lock.json")
    shutil.copyfile(wa.BRIDGE_SRC / "bridge.mjs", d / "bridge.mjs")
    store.update("whatsapp", enabled=True, options={"mode": "web"})

    class Core:
        def __init__(self):
            self.received = []
            self.tasks = []

        def spawn(self, coro, name="x"):
            t = asyncio.ensure_future(coro)
            self.tasks.append(t)
            return t

        async def receive(self, ch, inc):
            self.received.append(inc)
    core = Core()
    ch = wa.WhatsAppChannel(core)

    def setup(**cfg):
        auth = ch._auth_dir()
        (auth / "fake.json").write_text(json.dumps({"me": f"{ME}:5@s.whatsapp.net", "lid": "998877:5@lid", **cfg}))
        return auth
    return core, ch, setup


def _wa(mid, message, jid=f"{ME}@s.whatsapp.net", from_me=True, ts=None):
    return {"key": {"id": mid, "remoteJid": jid, "fromMe": from_me}, "message": message,
            "messageTimestamp": ts or int(time.time()), "pushName": "Me"}


async def _wait(pred, n=150):
    for _ in range(n):
        if pred():
            return True
        await asyncio.sleep(0.02)
    return False


def test_bridge_self_chat_system_messages_are_not_messages(bridge):
    """Right after linking, the phone sends the new device protocol messages (history sync notice, app state keys) in
    the self chat; a reaction or an edit there is one too. Each one reached the core as an empty message, and Harness
    answered "this kind of message is not supported" to every one of them."""
    core, ch, setup = bridge
    setup(messages=[
        _wa("P1", {"protocolMessage": {"type": 5, "historySyncNotification": {"syncType": 6}}}),
        _wa("P2", {"protocolMessage": {"type": 6, "appStateSyncKeyShare": {"keys": []}}}),
        _wa("R1", {"reactionMessage": {"key": {"id": "OUT1"}, "text": "👍"}}),
        _wa("E1", {"protocolMessage": {"type": 14, "editedMessage": {"conversation": "fixed"}}}),
        _wa("K1", {"senderKeyDistributionMessage": {}, "messageContextInfo": {}}),
        _wa("T1", {"conversation": "real one", "messageContextInfo": {}}),
        _wa("L1", {"locationMessage": {"degreesLatitude": 1}}),
    ])

    async def go():
        task = asyncio.ensure_future(ch._bridge_once())
        assert await _wait(lambda: ch._state == "connected")
        assert await _wait(lambda: len(core.received) >= 2, 50) or True
        await asyncio.sleep(0.3)
        await ch.stop()
        await asyncio.wait_for(task, 5)
    asyncio.run(go())
    assert [i.msg_id for i in core.received] == ["T1", "L1"]           # a location: "unsupported" is right there
    assert core.received[0].text == "real one"


def test_bridge_send_download_and_clean_exit(bridge, tmp_path):
    core, ch, setup = bridge
    auth = setup(messages=[_wa("I1", {"imageMessage": {"mimetype": "image/jpeg", "fileLength": 3, "caption": "pic"}})])
    webp = tmp_path / "a.webp"
    webp.write_bytes(b"RIFF")
    svg = tmp_path / "a.svg"
    svg.write_text("<svg/>")
    png = tmp_path / "a.png"
    png.write_bytes(b"\x89PNG")

    async def go():
        task = asyncio.ensure_future(ch._bridge_once())
        assert await _wait(lambda: len(core.received) == 1)
        inc = core.received[0]
        assert inc.text == "pic" and inc.files[0].mime == "image/jpeg" and inc.files[0].size == 3
        got = await ch.download(inc.files[0], tmp_path / "file-I1")
        assert got.name == "file-I1.jpg" and got.read_bytes() == b"MEDIA:I1"
        s = await ch.send(f"{ME}@s.whatsapp.net", "answer", reply_to="I1")
        assert s.msg_id.startswith("GEN")
        for f in (webp, svg, png):
            await ch.send_file(f"{ME}@s.whatsapp.net", f, caption="c")
        await ch.typing(f"{ME}@s.whatsapp.net")
        await ch.stop()                                    # stdin closed: the bridge saves its keys, then exits
        await asyncio.wait_for(task, 5)
    asyncio.run(go())
    log = [json.loads(x) for x in (auth / "fake-log.jsonl").read_text().splitlines()]
    sent = [x for x in log if "content" in x]
    assert sent[0]["content"] == {"text": "answer"} and sent[0]["opts"]["quoted"] == "I1"
    kinds = [next(iter(x["content"])) for x in sent[1:]]
    assert kinds == ["document", "document", "image"], kinds          # WhatsApp images: JPEG / PNG only
    assert any(x.get("presence") == "composing" for x in log)
    assert (auth / "creds.json").read_text() == '{"saved":true}'      # not cut by process.exit


def test_bridge_download_too_big(bridge, tmp_path):
    core, ch, setup = bridge
    setup(messages=[_wa("V1", {"videoMessage": {"mimetype": "video/mp4", "fileLength": 5 * 1024 ** 3}})])

    async def go():
        task = asyncio.ensure_future(ch._bridge_once())
        assert await _wait(lambda: len(core.received) == 1)
        f = core.received[0].files[0]
        f.size = 0                                         # the adapter's own check aside: the bridge refuses too
        with pytest.raises(ChannelError) as e:
            await ch.download(f, tmp_path / "file-V1")
        await ch.stop()
        await asyncio.wait_for(task, 5)
        return e.value
    err = asyncio.run(go())
    assert "too big" in str(err)
