"""Functions of a device (protocol v3): two keys (Harness and the device), Claude's terminal tools (run, send_file,
get_file), the owner's terminal on a device (a `pty` stream), and a function turned off ending its streams."""
from __future__ import annotations

import base64
import json
import socket
import struct
import threading
from http.server import ThreadingHTTPServer


from conftest import wait_for
from maxxing import config, security
from maxxing.devices import function_state, store, turns, wire_mode
from test_devices import CAPS_PC, T, _call, _online, _pair, _text, _ws, dv  # noqa: F401 - the fixture
from test_local_models import SEEN, FakeOllama

CAPS_V3 = CAPS_PC + ["relay", "exec", "files", "pty", "compute", "local"]


class V3Device:
    """Harness Link 0.2 on the other end of WS /api/devices/ws: functions, commands, files, a terminal that echoes."""

    def __init__(self, ws, allow=("screen", "browser"), caps=None) -> None:
        self.ws, self.allow, self.caps = ws, list(allow), caps or CAPS_V3
        self.got: list[dict] = []
        self.files: dict[str, bytes] = {"~/report.txt": b"hello from the laptop"}
        self.ends: list[int] = []
        self.ptys: set[int] = set()
        self.store: dict[str, bytes] = {}                          # bundles: files kept by SHA-256
        self.socks: dict[int, socket.socket] = {}
        self.local_port = 0                                        # a model server "of the computer"
        self.lie = False                                           # announce a size of 0 for every file read
        self.lock = threading.Lock()
        threading.Thread(target=self.run, daemon=True).start()

    def send(self, m: dict) -> None:
        with self.lock:
            self.ws.send_json(m)

    def send_bytes(self, b: bytes) -> None:
        with self.lock:
            self.ws.send_bytes(b)

    def hello(self) -> None:
        self.send({"t": "hello", "v": "0.2.0", "os": "linux", "arch": "amd64", "name": "fake", "caps": self.caps,
                   "screen": {"w": 1920, "h": 1080, "scale": 1}, "note": "", "allow": self.allow,
                   "models": [{"name": "ollama", "port": 11434}]})

    def of(self, t: str) -> list[dict]:
        return [m for m in self.got if m.get("t") == t]

    def run(self) -> None:
        self.hello()
        while True:
            try:
                m = self.ws.receive()
            except Exception:  # noqa: BLE001
                return
            if m.get("type") == "websocket.close":
                return
            if m.get("bytes") is not None:
                op, c = struct.unpack(">BI", m["bytes"][:5])
                if op == 1:
                    self.ends.append(c)
                elif op == 0 and c in self.socks:
                    self.socks[c].sendall(m["bytes"][5:])
                    self.send_bytes(struct.pack(">BII", 2, c, len(m["bytes"]) - 5))
                elif op == 0 and c in self.ptys:                  # the terminal echoes, upper-cased
                    data = m["bytes"][5:]
                    self.send_bytes(struct.pack(">BII", 2, c, len(data)))
                    self.send_bytes(struct.pack(">BI", 0, c) + data.upper())
                continue
            msg = json.loads(m["text"])
            self.got.append(msg)
            t, rid = msg.get("t"), msg.get("id")
            if rid is None:
                continue
            if t == "exec":
                self.send({"t": "ok", "id": rid, "code": 0 if "ok" in msg["cmd"] else 2, "out": "out of " + msg["cmd"],
                           "err": "", "ms": 12})
            elif t == "file_write":
                data = base64.b64decode(msg["data"])
                key = (f"job:{msg['job']}/" if msg.get("job") else "") + msg["path"]
                old = b"" if msg.get("truncate") else self.files.get(key, b"")
                self.files[key] = old[:msg["offset"]] + data
                self.send({"t": "ok", "id": rid, "path": "/home/me/" + msg["path"].lstrip("~/"), "size": len(data)})
            elif t == "job":
                self.files[f"job:{msg['job']}/out.mp4"] = b"MP4" * 4
                self.send({"t": "ok", "id": rid, "code": 0, "out": "", "err": "", "ms": 5})
            elif t == "blobs_have":
                self.send({"t": "ok", "id": rid, "missing": [x for x in msg["hashes"] if x not in self.store]})
            elif t == "bundle_build":
                if msg.get("path"):
                    import io
                    import tarfile
                    with tarfile.open(fileobj=io.BytesIO(self.files.pop(f"job:{msg['job']}/{msg['path']}")),
                                      mode="r:gz") as tf:
                        for m in tf.getmembers():
                            self.store[m.name] = tf.extractfile(m).read()
                for rel, sha in msg["files"].items():
                    self.files[f"job:{msg['job']}/{msg['dir']}/{rel}"] = self.store[sha]
                self.send({"t": "ok", "id": rid, "files": len(msg["files"])})
            elif t == "job_clean":
                for k in [k for k in self.files if k.startswith(f"job:{msg['job']}/")]:
                    del self.files[k]
                self.send({"t": "ok", "id": rid})
            elif t == "file_read":
                key = (f"job:{msg['job']}/" if msg.get("job") else "") + msg["path"]
                if key not in self.files:
                    self.send({"t": "err", "id": rid, "code": "not_found", "message": "no such file"})
                    continue
                b = self.files[key]
                part = b[msg["offset"]:msg["offset"] + 5]           # small chunks: several requests
                self.send({"t": "ok", "id": rid, "data": base64.b64encode(part).decode(),
                           "size": 0 if self.lie else len(b),
                           "eof": msg["offset"] + len(part) >= len(b)})
            elif t == "stream" and msg.get("kind") == "local":
                if msg.get("port") != 11434:
                    self.send({"t": "err", "id": rid, "code": "refused", "message": "no model server there"})
                    continue
                sk = socket.create_connection(("127.0.0.1", self.local_port))
                self.socks[msg["c"]] = sk
                self.send({"t": "ok", "id": rid})
                threading.Thread(target=self.pipe, args=(msg["c"], sk), daemon=True).start()
            elif t == "stream" and msg.get("kind") == "pty":
                self.ptys.add(msg["c"])
                self.send({"t": "ok", "id": rid})
            elif t == "shot":
                self.send({"t": "ok", "id": rid, "jpeg": base64.b64encode(b"\xff\xd8JPEG").decode(), "w": 1280,
                           "h": 720, "sw_screen": 1920, "sh_screen": 1080})
            else:
                self.send({"t": "ok", "id": rid})


    def pipe(self, c: int, sk: socket.socket) -> None:
        while True:
            try:
                data = sk.recv(32768)
            except OSError:
                data = b""
            if not data:
                self.socks.pop(c, None)
                self.send_bytes(struct.pack(">BI", 1, c))
                return
            self.send_bytes(struct.pack(">BI", 0, c) + data)


def _dev(c, did) -> dict:
    return next(d for d in c.get("/api/devices").json()["devices"] if d["id"] == did)


def test_get_file_stops_at_the_limit_even_when_the_app_announces_less(dv, monkeypatch):
    """The size a device announces is not trusted: the bytes written count too."""
    from maxxing.devices import tools
    monkeypatch.setattr(tools, "FILE_MAX", 20)
    p = _pair(dv, "linux", "laptop", CAPS_V3)
    did = p["device_id"]
    with _ws(dv, p["token"]) as ws:
        d = V3Device(ws, allow=["screen", "terminal"])
        _online(dv, did)
        tok = turns.write_turn("sess01", T)
        d.files["~/big.bin"] = b"y" * 50
        d.lie = True
        r = _call(dv, "sess01", "get_file", {"device": did, "src": "~/big.bin", "dest": "got/big.bin"}, tok)
        assert r.get("isError") and "too large" in _text(r), r
        assert not (config.workspace() / T / "got" / "big.bin").exists()


def test_modes_and_older_apps():
    old = {"caps": CAPS_PC}                                       # an app of protocol v2: no allow
    dev = {"id": "dev_00000001"}                                  # no mode: control
    assert function_state(dev, old, "screen") == "on" and function_state(dev, old, "browser") == "on"
    assert function_state(dev, old, "terminal") == "unsupported"
    dev["mode"] = "view"
    assert function_state(dev, old, "browser") == "harness_off" and function_state(dev, old, "screen") == "on"
    dev["mode"] = "power"
    assert function_state(dev, old, "browser") == "on" and function_state(dev, old, "terminal") == "harness_off"
    v3 = {"caps": CAPS_V3, "allow": ["screen"]}
    assert function_state(dev, v3, "compute") == "device_off"
    v3["allow"].append("compute")
    assert function_state(dev, v3, "compute") == "on"
    dev["mode"] = "control"
    assert function_state(dev, v3, "terminal") == "device_off"
    # "power" is said only to an app that knows it; an older one hears "view" (no clicks, no typing either)
    dev["mode"] = "power"
    assert wire_mode(dev, {"caps": CAPS_V3 + ["update"]}) == "power" and wire_mode(dev, v3) == "view"
    assert wire_mode({"mode": "control"}, None) == "control"


def test_switches_of_before_the_modes_never_open_more(dv):
    """A device paired before the modes kept its `functions` switches: the terminal it never allowed stays closed
    once it updates (Harness Link 0.2 turns every function on by default)."""
    p = _pair(dv, "linux", "laptop", CAPS_V3)
    did = p["device_id"]
    d = store.load()
    for x in d["devices"]:
        if x["id"] == did:
            x["functions"] = ["screen", "browser"]
    config.write_json(store._path(), {k: v for k, v in d.items() if not k.startswith("_")}, mode=0o600)
    dev = store.get(did)
    assert dev["mode"] == "power" and "functions" not in dev
    v3 = {"caps": CAPS_V3 + ["update"], "allow": ["screen", "browser", "models", "compute", "terminal"]}
    assert function_state(dev, v3, "terminal") == "harness_off" and function_state(dev, v3, "browser") == "on"
    assert store._mode_of_functions({"mode": "control", "functions": ["screen"]}) == "view"
    assert store._mode_of_functions({"mode": "control", "functions": ["screen", "browser", "terminal"]}) == "control"
    assert store._mode_of_functions({"mode": "view", "functions": ["terminal"]}) == "view"


def test_modes_in_settings(dv):
    p = _pair(dv, "linux", "laptop", CAPS_V3)
    did = p["device_id"]
    assert _dev(dv, did)["mode"] == "control"
    assert dv.put(f"/api/devices/{did}", json={"mode": "nope"}).status_code == 422
    r = dv.put(f"/api/devices/{did}", json={"mode": "power"})
    assert r.status_code == 200 and r.json()["mode"] == "power"
    with _ws(dv, p["token"]) as ws:
        d = V3Device(ws, allow=["screen", "models"], caps=CAPS_V3 + ["update"])
        _online(dv, did)
        wait_for(lambda: _dev(dv, did)["function_states"]["models"] == "on", 5)
        st = _dev(dv, did)["function_states"]
        assert st == {"screen": "on", "browser": "device_off", "models": "on", "compute": "device_off",
                      "terminal": "harness_off"}
        assert _dev(dv, did)["hello"]["models"] == [{"name": "ollama", "port": 11434}]
        wait_for(lambda: any(a.get("mode") == "power" for a in d.of("access")), 5)


def test_claude_runs_commands_and_copies_files(dv):
    p = _pair(dv, "linux", "laptop", CAPS_V3)
    did = p["device_id"]
    with _ws(dv, p["token"]) as ws:
        d = V3Device(ws, allow=["screen", "terminal"])
        _online(dv, did)
        tok = turns.write_turn("sess01", T)
        assert dv.put(f"/api/devices/{did}", json={"mode": "power"}).status_code == 200
        r = _call(dv, "sess01", "run", {"device": "laptop", "command": "echo ok"}, tok)
        assert r.get("isError") and "Settings -> Devices" in _text(r), r            # not in this mode
        assert dv.put(f"/api/devices/{did}", json={"mode": "control"}).status_code == 200
        assert "functions: screen, terminal" in _text(_call(dv, "sess01", "devices", token=tok))
        r = _call(dv, "sess01", "run", {"device": "laptop", "command": "echo ok", "cwd": "~/x", "timeout": 5000}, tok)
        assert not r.get("isError") and "Exit code 0" in _text(r) and "out of echo ok" in _text(r), r
        ex = d.of("exec")[-1]
        assert ex["cmd"] == "echo ok" and ex["cwd"] == "~/x" and ex["timeout"] == 3000
        r = _call(dv, "sess01", "run", {"device": "laptop", "command": "false"}, tok)
        assert r.get("isError") and "Exit code 2" in _text(r)

        ws_root = config.workspace()
        src = ws_root / T / "notes.txt"
        src.parent.mkdir(parents=True, exist_ok=True)
        src.write_bytes(b"x" * 10)
        r = _call(dv, "sess01", "send_file", {"device": did, "src": "notes.txt", "dest": "~/n.txt"}, tok)
        assert not r.get("isError") and d.files["~/n.txt"] == b"x" * 10, r
        r = _call(dv, "sess01", "send_file", {"device": did, "src": "/etc/hostname", "dest": "~/h"}, tok)
        assert r.get("isError") and "outside the workspace" in _text(r)
        r = _call(dv, "sess01", "get_file", {"device": did, "src": "~/report.txt", "dest": "got/report.txt"}, tok)
        assert not r.get("isError"), r
        assert (ws_root / T / "got" / "report.txt").read_bytes() == b"hello from the laptop"
        r = _call(dv, "sess01", "get_file", {"device": did, "src": "~/missing", "dest": "got/m.txt"}, tok)
        assert r.get("isError") and not (ws_root / T / "got" / "m.txt").exists()
        acts = store.actions(10, did)
        assert any(a["tool"] == "run" and a["args"].get("command") == "echo ok" for a in acts)

        # the person turns Screen off on the computer: screenshots are refused, commands still work
        d.allow = ["terminal"]
        d.hello()
        wait_for(lambda: _dev(dv, did)["function_states"]["screen"] == "device_off", 5)
        r = _call(dv, "sess01", "screenshot", {"device": did}, tok)
        assert r.get("isError") and "turned off on the device" in _text(r)
        assert not d.of("shot")


def test_the_owner_opens_a_terminal_on_the_device(dv):
    p = _pair(dv, "linux", "laptop", CAPS_V3)
    did = p["device_id"]
    with _ws(dv, p["token"]) as ws:
        d = V3Device(ws, allow=["screen"])
        _online(dv, did)
        cookie = security.make_cookie()
        dv.cookies.set(security.COOKIE, cookie)
        origin = {"origin": "http://testserver"}

        def term():
            tok = dv.post("/api/devices/live-token").json()["token"]
            return dv.websocket_connect(f"/api/devices/{did}/terminal?t={tok}&cols=90&rows=20", headers=origin)

        with term() as t:                                          # off on the device: closed with the reason
            m = t.receive()
            assert m["type"] == "websocket.close" and m["code"] == 4403 and "turned off on the device" in m["reason"]
        d.allow = ["screen", "terminal"]
        d.hello()
        wait_for(lambda: _dev(dv, did)["function_states"]["terminal"] == "on", 5)
        with term() as t:
            wait_for(lambda: d.ptys, 5)
            opened = d.of("stream")[-1]
            assert opened["kind"] == "pty" and opened["cols"] == 90 and opened["rows"] == 20
            t.send_text(json.dumps({"i": "ls\r"}))
            assert t.receive_bytes() == b"LS\r"
            t.send_text(json.dumps({"r": [120, 40]}))
            wait_for(lambda: d.of("pty_size"), 5)
            assert d.of("pty_size")[-1] == {"t": "pty_size", "c": opened["c"], "cols": 120, "rows": 40}
            # a mode without the terminal: it ends on the device and here
            assert dv.put(f"/api/devices/{did}", json={"mode": "power"}).status_code == 200
            wait_for(lambda: opened["c"] in d.ends, 5)
            m = t.receive()
            assert m["type"] == "websocket.close"
        tok = dv.post("/api/devices/live-token").json()["token"]
        with dv.websocket_connect(f"/api/devices/{did}/terminal?t={tok}", headers={"origin": "http://evil"}) as t:
            assert t.receive()["code"] == 4401                     # another origin


def test_a_mode_changed_while_a_terminal_opens_closes_it(dv, monkeypatch):
    """View only set between the check of the terminal and the opening of its stream (functions_changed found no stream
    to close then): the new stream is closed, on the device too, and the terminal refused."""
    from maxxing.devices import hub as hubmod
    p = _pair(dv, "linux", "laptop", CAPS_V3)
    did = p["device_id"]
    h = hubmod.hub()
    real, calls = h.need, []

    async def need(device_id, f):
        dev = await real(device_id, f)
        if f == "terminal" and not calls:
            calls.append(1)
            store.update(device_id, mode="view")                 # the owner's PUT lands right here
            await h.functions_changed(device_id)
        return dev

    monkeypatch.setattr(h, "need", need)
    with _ws(dv, p["token"]) as ws:
        d = V3Device(ws, allow=["screen", "terminal"])
        _online(dv, did)
        cookie = security.make_cookie()
        dv.cookies.set(security.COOKIE, cookie)
        tok = dv.post("/api/devices/live-token").json()["token"]
        with dv.websocket_connect(f"/api/devices/{did}/terminal?t={tok}", headers={"origin": "http://testserver"}) as t:
            m = t.receive()
            assert m["type"] == "websocket.close" and m["code"] == 4403, m
        wait_for(lambda: d.of("stream"), 5)
        opened = d.of("stream")[-1]
        wait_for(lambda: opened["c"] in d.ends, 5)
        assert not hubmod.hub().conns[did].streams


def test_the_models_of_a_computer_reach_local_models(dv, monkeypatch):
    from maxxing import local_models as lm
    srv = ThreadingHTTPServer(("127.0.0.1", 0), FakeOllama)         # Ollama "on the laptop"
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    monkeypatch.setenv("MAXXING_OLLAMA_URL", "http://127.0.0.1:9")   # none on the server
    monkeypatch.setattr(lm, "PROBE_PORTS", {})
    lm.forget()
    SEEN.clear()
    dv.put("/api/settings", json={"local_models_feature": True, "public_url": "https://ui.example.com"})
    p = _pair(dv, "linux", "laptop", CAPS_V3)
    did = p["device_id"]
    assert dv.put(f"/api/devices/{did}", json={"mode": "view"}).status_code == 200
    try:
        with _ws(dv, p["token"]) as ws:
            d = V3Device(ws, allow=["screen", "models"])
            d.local_port = srv.server_port
            _online(dv, did)
            lm.forget()
            assert not [m for m in dv.get("/api/local-models").json()["models"] if m["id"].startswith("laptop/")]
            assert dv.put(f"/api/devices/{did}", json={"mode": "power"}).status_code == 200
            lm.forget()
            models = dv.get("/api/local-models").json()["models"]
            mine = {m["id"]: m for m in models if m["id"].startswith("laptop/")}
            assert set(mine) == {"laptop/llama3.2:3b", "laptop/nomic-embed-text:latest"}, models
            assert mine["laptop/llama3.2:3b"]["source"] == "laptop · Ollama"
            key = dv.get("/api/local-models/key").json()["value"]
            # the same client: the device's websocket lives on its event loop
            r = dv.post("/api/local-models/v1/chat/completions", headers={"Authorization": f"Bearer {key}"},
                        json={"model": "laptop/llama3.2:3b", "messages": []})
            assert r.status_code == 200 and r.json() == {"ok": "/v1/chat/completions", "model": "llama3.2:3b"}, r.text
            assert SEEN[-1]["body"]["model"] == "llama3.2:3b"
            assert SEEN[-1]["host"] == "127.0.0.1:11434"             # as a client of the computer (Ollama checks it)
            assert all(m.get("port") == 11434 for m in d.of("stream"))
    finally:
        srv.shutdown()
        lm.forget()


def test_a_video_renders_on_a_computer(dv, monkeypatch, tmp_path):
    from maxxing.devices import render as dr
    proj = tmp_path / "proj"
    (proj / "src").mkdir(parents=True)
    (proj / "src" / "index.jsx").write_text("x")
    (proj / "node_modules" / "remotion").mkdir(parents=True)
    (proj / "node_modules" / "remotion" / "package.json").write_text('{"version": "4.0.547"}')

    async def fake_bundle(project, entry, out):
        (out / "assets").mkdir(parents=True)
        (out / "index.html").write_text("<html>")
        (out / "assets" / "a.js").write_bytes(b"js" * 10)
        (out / "bundle.js.map").write_text("map")               # Remotion reads it on the device
    monkeypatch.setattr(dr, "_bundle", fake_bundle)

    def go(device="auto", token=None):
        return dv.post("/api/devices/render", json={"device": device, "project": str(proj), "comp": "Intro",
                                                    "out": "out/video.mp4"},
                       headers={"x-maxxing-local": token if token is not None else dr.local_token()}).text.splitlines()

    assert dv.post("/api/devices/render", json={"project": str(proj)}).status_code == 403
    from fastapi.testclient import TestClient
    anon = TestClient(dv.app)                                   # no cookie: the route checks its own token
    r = anon.post("/api/devices/render", json={"project": str(proj)}, headers={"x-maxxing-local": "nope"})
    assert r.status_code == 403 and r.json()["error"] == "forbidden"
    assert go()[-1].startswith("error no online computer whose mode allows renders")
    p = _pair(dv, "linux", "laptop", CAPS_V3)
    did = p["device_id"]
    assert dv.put(f"/api/devices/{did}", json={"mode": "power"}).status_code == 200
    with _ws(dv, p["token"]) as ws:
        d = V3Device(ws, allow=["screen", "compute"])
        _online(dv, did)
        lines = go()
        assert lines[-1] == f"done {(proj / 'out' / 'video.mp4').resolve()}", lines
        assert (proj / "out" / "video.mp4").read_bytes() == b"MP4" * 4
        job = d.of("job")[-1]
        assert job["kind"] == "remotion" and job["version"] == "4.0.547" and job["args"] == ["bundle", "Intro", "out.mp4"]
        sent = {m["path"] for m in d.of("file_write")}
        assert sent == {"bundle/index.html", "bundle/assets/a.js", "bundle/bundle.js.map"}
        assert not [k for k in d.files if k.startswith("job:")]      # job folder emptied
    with _ws(dv, p["token"]) as ws:                             # Harness Link 0.2.1: the files go once, packed
        d = V3Device(ws, allow=["screen", "compute"], caps=CAPS_V3 + ["bundles"])
        _online(dv, did)

        lines = go()
        assert lines[-1].startswith("done "), lines
        assert any(x.startswith("sending 3 of 3 files") for x in lines), lines
        assert {m["path"] for m in d.of("file_write")} == {"blobs.tar.gz"}
        build = d.of("bundle_build")[-1]
        assert set(build["files"]) == {"index.html", "assets/a.js", "bundle.js.map"} and build["dir"] == "bundle"
        assert len(d.store) == 3
        n = len(d.of("file_write"))
        lines = go()                                            # same project again: nothing to send
        assert lines[-1].startswith("done ") and any("already has every file" in x for x in lines), lines
        assert len(d.of("file_write")) == n and "path" not in d.of("bundle_build")[-1]
        assert (proj / "out" / "video.mp4").read_bytes() == b"MP4" * 4
        assert not [k for k in d.files if k.startswith("job:")]
        assert go(token="nope") == ['{"error":"forbidden","message":"Only `maxxing` commands of this server"}']


def test_a_terminal_without_the_browser_never_becomes_control(dv):
    """Control lends the browser, models and compute too: a device whose browser was switched off on purpose was
    migrated to Control. It becomes View only, and the feed says how to get the terminal back."""
    from maxxing import feed
    dev = {"id": "dev_0123abcd", "name": "Laptop", "mode": "control", "functions": ["screen", "terminal"]}
    assert store._mode_of_functions(dict(dev)) == "view"
    config.write_json(store._path(), {"devices": [dev], "invites": []}, mode=0o600)
    posts = []
    real = feed.post
    feed.post = lambda *a, **k: posts.append(a) or real(*a, **k)
    try:
        for _ in range(5):                         # migrated and saved at the first read, told once
            assert next(x for x in store.load()["devices"] if x["id"] == dev["id"])["mode"] == "view"
    finally:
        feed.post = real
    assert len(posts) == 1
    saved = json.loads(store._path().read_text())["devices"][0]
    assert saved["mode"] == "view" and "functions" not in saved
    told = [e for e in feed.list_events()["events"] if "Laptop is now View only" in e["title"]]
    assert len(told) == 1


# The device render pipeline alone (maxxing.devices.render): a fake hub that answers as told.
def _video_proj(tmp_path):
    proj = tmp_path / "proj"
    (proj / "src").mkdir(parents=True)
    (proj / "src" / "index.jsx").write_text("x")
    (proj / "node_modules" / "remotion").mkdir(parents=True)
    (proj / "node_modules" / "remotion" / "package.json").write_text('{"version": "4.0.547"}')
    return proj


class _RenderHub:
    def __init__(self, reader):
        self.reader, self.calls = reader, []

    def online(self, did): return True
    def paused(self, did): return False
    def conn(self, did): return None

    async def need(self, did, fn): return {}

    async def request(self, did, msg, timeout=None):
        self.calls.append(msg["t"])
        if msg["t"] == "job":
            return {"code": 0}
        if msg["t"] == "file_read":
            return self.reader(msg)
        return {}


def _render_lines(monkeypatch, proj, reader):
    import asyncio
    from maxxing.devices import render as dr

    async def fake_bundle(project, entry, out):
        out.mkdir(parents=True)
        (out / "index.html").write_text("<html>")
    h = _RenderHub(reader)
    monkeypatch.setattr(dr, "_bundle", fake_bundle)
    monkeypatch.setattr(dr, "hub", lambda: h)
    monkeypatch.setattr(dr, "pick", lambda ref: {"id": "d1", "name": "laptop"})

    async def run():
        return [line async for line in dr.render("laptop", proj, "Intro", "out/video.mp4")]
    return asyncio.run(run()), h


def test_a_malformed_device_answer_ends_the_render_with_an_error_line(monkeypatch, tmp_path):
    proj = _video_proj(tmp_path)
    lines, _ = _render_lines(monkeypatch, proj, lambda msg: {"size": "lots", "data": ""})
    assert lines[-1].startswith("error ValueError"), lines
    lines, _ = _render_lines(monkeypatch, proj, lambda msg: {"size": 3, "data": "!!not base64"})
    assert lines[-1].startswith("error "), lines
    assert not (proj / "out" / "video.mp4").exists()


def test_a_video_the_device_sends_only_in_part_ends_the_render_with_an_error(monkeypatch, tmp_path):
    proj = _video_proj(tmp_path)
    data = base64.b64encode(b"MP4").decode()
    lines, _ = _render_lines(monkeypatch, proj, lambda msg: {"size": 10, "data": data if msg["offset"] == 0 else ""})
    assert lines[-1] == "error the device sent 3 of 10 bytes of the video", lines
    assert not (proj / "out" / "video.mp4").exists()


def test_a_link_at_the_name_of_the_partial_video_is_never_written_through(monkeypatch, tmp_path):
    proj = _video_proj(tmp_path)
    victim = tmp_path / "victim.txt"
    victim.write_text("keep me")
    (proj / "out").mkdir()
    (proj / "out" / ".video.mp4.part").symlink_to(victim)   # planted by a cloned project
    data = base64.b64encode(b"MP4").decode()
    lines, _ = _render_lines(monkeypatch, proj, lambda msg: {"size": 3, "data": data})
    assert lines[-1].startswith("done "), lines
    assert victim.read_text() == "keep me"
    assert (proj / "out" / "video.mp4").read_bytes() == b"MP4" and not (proj / "out" / "video.mp4").is_symlink()


def test_two_renders_of_one_video_never_share_the_partial_file(monkeypatch, tmp_path):
    """Another render of out/video.mp4 is copying into `.video.mp4.part`: a render that fails leaves it alone."""
    proj = _video_proj(tmp_path)
    (proj / "out").mkdir()
    (proj / "out" / ".video.mp4.part").write_bytes(b"the other render")
    lines, _ = _render_lines(monkeypatch, proj, lambda msg: {"size": "lots", "data": ""})
    assert lines[-1].startswith("error "), lines
    assert (proj / "out" / ".video.mp4.part").read_bytes() == b"the other render"


def test_cancelling_a_device_render_stops_the_bundler(monkeypatch, tmp_path):
    import asyncio
    import os
    import signal
    import time
    import pytest
    from maxxing import cmd_video
    from maxxing.devices import render as dr
    proj = _video_proj(tmp_path)
    pidf = tmp_path / "pid"
    npx = tmp_path / "npx"
    npx.write_text(f"#!/bin/sh\necho $$ > {pidf}\nexec sleep 30\n")
    npx.chmod(0o755)
    monkeypatch.setattr(cmd_video, "render_cmd", lambda *a: [str(npx)])
    h = _RenderHub(lambda msg: {})
    monkeypatch.setattr(dr, "hub", lambda: h)
    monkeypatch.setattr(dr, "pick", lambda ref: {"id": "d1", "name": "laptop"})

    async def main():
        async def lines():
            return [line async for line in dr.render("laptop", proj, "Intro", "out/video.mp4")]
        t = asyncio.create_task(lines())
        for _ in range(100):
            await asyncio.sleep(0.05)
            if pidf.exists() and pidf.read_text().strip():
                break
        t.cancel()
        with pytest.raises(asyncio.CancelledError):
            await t
    asyncio.run(main())
    pid = int(pidf.read_text())
    for _ in range(20):
        alive = os.path.exists(f"/proc/{pid}") and open(f"/proc/{pid}/stat").read().split()[2] != "Z"
        if not alive:
            break
        time.sleep(0.05)
    if alive:
        os.kill(pid, signal.SIGKILL)
    assert not alive


def test_the_cli_renders_here_when_no_computer_can_render(monkeypatch, tmp_path, capsys):
    import asyncio
    import io
    import urllib.request
    from maxxing import cmd_video
    from maxxing.devices import render as dr
    monkeypatch.setattr(dr, "pick", lambda ref: None)
    monkeypatch.setattr(dr, "hub", lambda: _RenderHub(lambda msg: {}))

    async def first():
        return [line async for line in dr.render("auto", tmp_path, "Intro", "out/v.mp4")]
    said = "\n".join(asyncio.run(first())).encode() + b"\n"     # what the server streams

    class Answer(io.BytesIO):
        def __enter__(self): return self
        def __exit__(self, *a): pass
    monkeypatch.setattr(urllib.request, "urlopen", lambda *a, **k: Answer(said))
    monkeypatch.setattr(dr, "local_token", lambda: "t" * 40)
    assert cmd_video.render_on_device(tmp_path, "Intro", "out/v.mp4", "auto") is None
    assert "failed" not in capsys.readouterr().out
    monkeypatch.setattr(urllib.request, "urlopen", lambda *a, **k: Answer(said))
    assert cmd_video.render_on_device(tmp_path, "Intro", "out/v.mp4", "laptop") == 1    # a named one: say it


def test_a_device_cannot_fill_the_disk_with_the_video(monkeypatch, tmp_path):
    import base64
    from maxxing.devices import render as dr
    proj = _video_proj(tmp_path)
    full = base64.b64encode(b"x" * dr.CHUNK).decode()
    lines, h = _render_lines(monkeypatch, proj, lambda msg: {"size": 10 ** 13, "data": full})
    assert lines[-1].startswith("error the video is too large"), lines
    assert h.calls.count("file_read") == 1                      # refused before writing anything
    lines, h = _render_lines(monkeypatch, proj, lambda msg: {"size": 3, "data": full})
    assert lines[-1].startswith("error the device sent more"), lines        # more than it announced
    big = base64.b64encode(b"x" * (dr.CHUNK + 1)).decode()
    lines, h = _render_lines(monkeypatch, proj, lambda msg: {"size": 10 ** 7, "data": big})
    assert lines[-1].startswith("error the device sent more"), lines        # a chunk larger than asked
    assert not (proj / "out" / "video.mp4").exists() and not list((proj / "out").iterdir())
    lines, h = _render_lines(monkeypatch, proj, lambda msg: {"size": 7, "data": base64.b64encode(
        b"MP4data"[msg["offset"]:msg["offset"] + 2]).decode()})
    assert lines[-1].startswith("done ") and (proj / "out" / "video.mp4").read_bytes() == b"MP4data", lines
