"""A device as an exit of the Harness Browser (devices/relay.py + browser/exits.py type `device`): the browser's
connections go through the device's websocket (binary frames), the device connects to the site."""
from __future__ import annotations

import socket
import struct
import threading
import time

import pytest

from conftest import wait_for
from maxxing.browser import exits
from maxxing.devices import relay
from test_devices import CAPS_PC, _online, _pair, _ws, dv  # noqa: F401 - the fixture


class RelayDevice:
    """Harness Link with the `relay` capability: answers `tcp` by connecting, carries the bytes both ways."""

    def __init__(self, ws, caps=None, refuse=False, acks=True, silent=False) -> None:
        self.ws, self.caps, self.refuse, self.acks, self.silent = ws, caps or CAPS_PC + ["relay"], refuse, acks, silent
        self.server_acks = 0
        self.data_frames = 0
        self.ends: list[int] = []
        self.socks: dict[int, socket.socket] = {}
        self.opened: list[tuple[str, int]] = []
        self.lock = threading.Lock()
        threading.Thread(target=self.run, daemon=True).start()

    def send_bytes(self, b: bytes) -> None:
        with self.lock:
            self.ws.send_bytes(b)

    def send_json(self, m: dict) -> None:
        with self.lock:
            self.ws.send_json(m)

    def run(self) -> None:
        self.send_json({"t": "hello", "v": "0.1.2", "os": "linux", "arch": "amd64", "name": "fake", "caps": self.caps,
                        "screen": {"w": 1920, "h": 1080, "scale": 1}, "note": ""})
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
                if op == 0:
                    self.data_frames += 1
                s = self.socks.get(c)
                if s is None:
                    continue
                if op == 0:
                    s.sendall(m["bytes"][5:])
                    if self.acks:
                        self.send_bytes(struct.pack(">BII", 2, c, len(m["bytes"]) - 5))
                elif op == 2:
                    self.server_acks += 1
                else:
                    s.close()
                    self.socks.pop(c, None)
                continue
            import json
            msg = json.loads(m.get("text") or "{}")
            if msg.get("t") != "tcp":
                continue
            self.opened.append((msg["ip"], msg["port"]))
            if self.silent:
                continue
            if self.refuse:
                self.send_json({"t": "err", "id": msg["id"], "code": "refused", "message": "not public"})
                continue
            s = socket.create_connection((msg["ip"], msg["port"]), timeout=5)
            self.socks[msg["c"]] = s
            self.send_json({"t": "ok", "id": msg["id"]})
            threading.Thread(target=self.pump, args=(msg["c"], s), daemon=True).start()

    def pump(self, c: int, s: socket.socket) -> None:
        try:
            while True:
                data = s.recv(65536)
                if not data:
                    break
                self.send_bytes(struct.pack(">BI", 0, c) + data)
        except OSError:
            pass
        try:
            self.send_bytes(struct.pack(">BI", 1, c))
        except Exception:  # noqa: BLE001
            pass


@pytest.fixture
def echo():
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(8)

    def serve() -> None:
        while True:
            try:
                conn, _ = srv.accept()
            except OSError:
                return

            def one(cn: socket.socket) -> None:
                with cn:
                    while data := cn.recv(65536):
                        cn.sendall(data)
            threading.Thread(target=one, args=(conn,), daemon=True).start()
    threading.Thread(target=serve, daemon=True).start()
    yield srv.getsockname()[1]
    srv.close()


@pytest.fixture(autouse=True)
def no_egress_probe(monkeypatch):
    """No call to the internet: the device's own addresses are not asked (one test does it with a local server)."""
    monkeypatch.setattr(relay, "EGRESS_PROBES", [])


@pytest.fixture
def local_ok(monkeypatch):
    """The test's site is on 127.0.0.1: let this one address through the server's check."""
    real = relay.public_ip
    monkeypatch.setattr(relay, "public_ip", lambda ip: ip == "127.0.0.1" or real(ip))


def _exit(c, did: str | None) -> dict:
    r = c.post("/api/browser/exits", json={"type": "device", "name": "My PC", **({"device": did} if did else {})})
    assert r.status_code == 200, r.text
    return r.json()


def _through(up: exits.Upstream, port: int, data: bytes) -> bytes:
    with exits._sock(up, "127.0.0.1", port) as s:
        s.sendall(data)
        out = b""
        while len(out) < len(data):
            chunk = s.recv(65536)
            if not chunk:
                break
            out += chunk
        return out


def test_a_device_carries_the_browser_connections(dv, echo, local_ok):  # noqa: F811
    p = _pair(dv, "linux", "Studio", caps=CAPS_PC + ["relay"])
    e = _exit(dv, p["device_id"])
    assert e["type"] == "device" and e["device"] == p["device_id"]
    with _ws(dv, p["token"]) as ws:
        d = RelayDevice(ws)
        _online(dv, p["device_id"])
        up = exits.runtime().upstream(exits.get(e["id"]))
        assert up.kind == "socks5" and up.host == "127.0.0.1" and up.user == p["device_id"]
        assert _through(up, echo, b"hello") == b"hello"
        big = bytes(range(256)) * 400                       # several frames each way
        assert _through(up, echo, big) == big
        assert d.opened == [("127.0.0.1", echo), ("127.0.0.1", echo)]
        dev = next(x for x in dv.get("/api/devices").json()["devices"] if x["id"] == p["device_id"])
        assert dev["relay"]["at"]
        wait_for(lambda: not dv.get("/api/devices").json()["devices"][0]["relay"]["open"], 5)


def test_the_relay_needs_its_password(dv, echo, local_ok):  # noqa: F811
    p = _pair(dv, "linux", "Studio", caps=CAPS_PC + ["relay"])
    e = _exit(dv, p["device_id"])
    with _ws(dv, p["token"]) as ws:
        RelayDevice(ws)
        _online(dv, p["device_id"])
        up = exits.runtime().upstream(exits.get(e["id"]))
        with pytest.raises(ConnectionError, match="user or password"):
            _through(exits.Upstream("socks5", up.host, up.port, up.user, "wrong"), echo, b"x")


def test_a_private_address_is_refused_before_the_device(dv):  # noqa: F811
    p = _pair(dv, "linux", "Studio", caps=CAPS_PC + ["relay"])
    e = _exit(dv, p["device_id"])
    with _ws(dv, p["token"]) as ws:
        d = RelayDevice(ws)
        _online(dv, p["device_id"])
        up = exits.runtime().upstream(exits.get(e["id"]))
        for ip, port in (("192.168.1.1", 80), ("10.0.0.1", 443), ("127.0.0.1", 80), ("1.1.1.1", 25)):
            with pytest.raises(ConnectionError, match="code 2"), exits._sock(up, ip, port):
                pass
        assert d.opened == []


def test_the_device_can_refuse_too(dv, local_ok):  # noqa: F811
    p = _pair(dv, "linux", "Studio", caps=CAPS_PC + ["relay"])
    e = _exit(dv, p["device_id"])
    with _ws(dv, p["token"]) as ws:
        d = RelayDevice(ws, refuse=True)
        _online(dv, p["device_id"])
        up = exits.runtime().upstream(exits.get(e["id"]))
        with pytest.raises(ConnectionError, match="code 2"), exits._sock(up, "127.0.0.1", 9):
            pass
        assert d.opened == [("127.0.0.1", 9)]


def test_why_a_device_exit_is_down(dv, monkeypatch):  # noqa: F811
    e = _exit(dv, None)
    with pytest.raises(exits.ExitDown, match="choose the device"):
        exits.runtime().upstream(exits.get(e["id"]))
    p = _pair(dv, "linux", "Studio", caps=CAPS_PC + ["relay"])
    assert dv.put(f"/api/browser/exits/{e['id']}", json={"device": p["device_id"]}).status_code == 200
    with pytest.raises(exits.ExitDown, match="Studio is offline: type harness-link"):
        exits.runtime().upstream(exits.get(e["id"]))
    old = _pair(dv, "linux", "Old", caps=CAPS_PC)
    assert dv.put(f"/api/browser/exits/{e['id']}", json={"device": old["device_id"]}).status_code == 200
    with _ws(dv, old["token"]) as ws:
        RelayDevice(ws, caps=CAPS_PC)
        _online(dv, old["device_id"])
        with pytest.raises(exits.ExitDown, match="too old"):
            exits.runtime().upstream(exits.get(e["id"]))
    dv.put("/api/settings", json={"devices_feature": False})
    with pytest.raises(exits.ExitDown, match="Devices are off"):
        exits.runtime().upstream(exits.get(e["id"]))


def test_a_bad_device_id_is_refused(dv):  # noqa: F811
    r = dv.post("/api/browser/exits", json={"type": "device", "device": "../x"})
    assert r.status_code == 400


def test_relay_frames_and_addresses():
    assert relay.parse(relay.frame(0, 7, b"ab")) == (0, 7, b"ab")
    assert relay.parse(b"\x00\x00") is None
    assert relay.public_ip("1.1.1.1") and relay.public_ip("2606:4700::1111")
    for ip in ("10.1.2.3", "172.16.0.1", "192.168.0.1", "127.0.0.1", "169.254.1.1", "100.64.0.1", "::1", "fe80::1",
               "fd00::1", "224.0.0.1", "0.0.0.0", "::ffff:192.168.0.1", "not an ip"):
        assert not relay.public_ip(ip), ip


def test_a_device_that_goes_away_ends_its_connections(dv, echo, local_ok):  # noqa: F811
    p = _pair(dv, "linux", "Studio", caps=CAPS_PC + ["relay"])
    e = _exit(dv, p["device_id"])
    with _ws(dv, p["token"]) as ws:
        RelayDevice(ws)
        _online(dv, p["device_id"])
        up = exits.runtime().upstream(exits.get(e["id"]))
        cm = exits._sock(up, "127.0.0.1", echo)
        s = cm.__enter__()
        s.sendall(b"a")
        assert s.recv(100) == b"a"
    s.settimeout(5)
    t0 = time.time()
    assert s.recv(100) == b""                               # ended, not left hanging
    assert time.time() - t0 < 5
    cm.__exit__(None, None, None)


def test_a_big_transfer_goes_through_the_window_both_ways(dv, echo, local_ok):  # noqa: F811
    p = _pair(dv, "linux", "Studio", caps=CAPS_PC + ["relay"])
    e = _exit(dv, p["device_id"])
    with _ws(dv, p["token"]) as ws:
        d = RelayDevice(ws)
        _online(dv, p["device_id"])
        up = exits.runtime().upstream(exits.get(e["id"]))
        big = bytes(range(256)) * (12 * 1024)              # 3 MB: more than the window, it waits for the acks
        assert _through(up, echo, big) == big
        assert d.server_acks > 0                            # the proxy acks what it took


def test_a_device_that_stops_acking_is_not_flooded(dv, echo, local_ok, monkeypatch):  # noqa: F811
    monkeypatch.setattr(relay, "ACK_WAIT", 1.0)
    p = _pair(dv, "linux", "Studio", caps=CAPS_PC + ["relay"])
    e = _exit(dv, p["device_id"])
    with _ws(dv, p["token"]) as ws:
        d = RelayDevice(ws, acks=False)
        _online(dv, p["device_id"])
        up = exits.runtime().upstream(exits.get(e["id"]))
        with exits._sock(up, "127.0.0.1", echo) as s:
            s.settimeout(10)
            threading.Thread(target=lambda: s.sendall(b"x" * (4 * 1024 * 1024)), daemon=True).start()
            got = 0
            while chunk := s.recv(65536):                   # the server ends it once no ack came for ACK_WAIT
                got += len(chunk)
        assert got <= relay.WINDOW
        assert d.data_frames <= relay.WINDOW_FRAMES


def test_the_houses_own_address_is_refused(dv, local_ok, monkeypatch):  # noqa: F811
    """Where the device goes out (asked through it, /cdn-cgi/trace) is refused: its router, by hairpin NAT."""
    from maxxing.devices.hub import hub
    trace = socket.socket()
    trace.bind(("127.0.0.1", 0))
    trace.listen(4)

    def answer() -> None:
        with trace.accept()[0] as cn:
            cn.recv(4096)
            cn.sendall(b"HTTP/1.1 200 OK\r\nContent-Type: text/plain\r\n\r\nfl=1\nip=127.0.0.1\nts=1\n")
    threading.Thread(target=answer, daemon=True).start()
    monkeypatch.setattr(relay, "EGRESS_PROBES", ["127.0.0.1"])
    monkeypatch.setattr(relay, "EGRESS_PORT", trace.getsockname()[1])
    p = _pair(dv, "linux", "Studio", caps=CAPS_PC + ["relay"])
    e = _exit(dv, p["device_id"])
    with _ws(dv, p["token"]) as ws:
        d = RelayDevice(ws)
        _online(dv, p["device_id"])
        up = exits.runtime().upstream(exits.get(e["id"]))
        with pytest.raises(ConnectionError, match="code 2"), exits._sock(up, "127.0.0.1", 9):
            pass
        assert d.opened == [("127.0.0.1", trace.getsockname()[1])]    # only the question, not the page's address
        assert "127.0.0.1" in hub().seen[p["device_id"]]
    trace.close()
    assert relay.same_network("198.51.7.7", "198.51.7.7") and not relay.same_network("198.51.7.7", "198.51.7.8")
    assert relay.same_network("2a01:e0a:1:2::99", "2a01:e0a:1:2:aaaa::1")        # the house's /64
    assert relay.same_network("2a01:e0a:1:3::99", "2a01:e0a:1:2::1")             # and its other networks (/56)
    assert not relay.same_network("2a01:e0a:1:200::99", "2a01:e0a:1:2::1")
    assert relay.same_network("::ffff:198.51.7.7", "198.51.7.7")
    assert not relay.same_network("1.1.1.1", "testclient") and not relay.same_network("1.1.1.1", "2606:4700::1")


def test_an_open_that_times_out_is_ended_on_the_device(dv, local_ok, monkeypatch):  # noqa: F811
    monkeypatch.setattr(relay, "OPEN_TIMEOUT", 0.5)
    p = _pair(dv, "linux", "Studio", caps=CAPS_PC + ["relay"])
    e = _exit(dv, p["device_id"])
    with _ws(dv, p["token"]) as ws:
        d = RelayDevice(ws, silent=True)
        _online(dv, p["device_id"])
        up = exits.runtime().upstream(exits.get(e["id"]))
        with pytest.raises(ConnectionError, match="code 4"), exits._sock(up, "127.0.0.1", 9):
            pass
        wait_for(lambda: d.ends == [1], 5)                   # a late ok would not leave it open there


def test_a_slow_socks_handshake_is_dropped(dv, monkeypatch):  # noqa: F811
    monkeypatch.setattr(relay, "HANDSHAKE_TIMEOUT", 0.5)
    port = relay.ensure_sync()
    with socket.create_connection(("127.0.0.1", port), timeout=5) as s:
        s.sendall(b"\x05\x01\x02")                          # greeting, then nothing: no password ever
        assert s.recv(10) == b"\x05\x02"
        t0 = time.time()
        assert s.recv(10) == b""
        assert time.time() - t0 < 3


def test_nothing_learned_is_asked_again_later(dv, echo, local_ok, monkeypatch):  # noqa: F811
    """1.1.1.1 slow, blocked or the device paused meanwhile: the next connection after EGRESS_RETRY asks again."""
    from maxxing.devices.hub import hub
    monkeypatch.setattr(relay, "EGRESS_PROBES", ["127.0.0.1"])
    monkeypatch.setattr(relay, "EGRESS_PORT", echo)           # answers no "ip=" line
    monkeypatch.setattr(relay, "EGRESS_TIMEOUT", 0.5)
    p = _pair(dv, "linux", "Studio", caps=CAPS_PC + ["relay"])
    e = _exit(dv, p["device_id"])
    with _ws(dv, p["token"]) as ws:
        RelayDevice(ws)
        _online(dv, p["device_id"])
        up = exits.runtime().upstream(exits.get(e["id"]))
        assert _through(up, echo, b"hi") == b"hi"
        c = hub().conns[p["device_id"]]
        assert c.egress is None and c.egress_retry > time.monotonic()
        assert not hub().seen.get(p["device_id"])


@pytest.mark.parametrize("ip", ["64:ff9b::c0a8:101", "64:ff9b::7f00:1", "64:ff9b::a00:1", "::ffff:192.168.1.1"])
def test_the_device_relay_refuses_a_private_address_written_as_nat64(ip):
    assert relay.public_ip(ip) is False
    assert relay.public_ip("64:ff9b::5db8:d822") is True                     # 93.184.216.34


def test_the_device_socks_handshake_refuses_a_nat64_private_address():
    import asyncio
    s = relay.Socks()

    async def go():
        r = asyncio.StreamReader()
        pkt = b"\x05\x01\x02" + b"\x01\x02ab" + bytes([len(s.token)]) + s.token.encode()
        pkt += b"\x05\x01\x00\x04" + socket.inet_pton(socket.AF_INET6, "64:ff9b::c0a8:101") + struct.pack(">H", 80)
        r.feed_data(pkt)
        r.feed_eof()

        class W:
            buf = b""

            def write(self, b):
                self.buf += b

            async def drain(self):
                pass
        return await s._handshake(r, W())
    assert asyncio.run(go()) is None


def test_same_network_knows_the_device_address_written_as_nat64():
    assert relay.same_network("64:ff9b::5db8:d822", "93.184.216.34") is True
    assert relay.same_network("93.184.216.34", "64:ff9b::5db8:d822") is True
    assert relay.same_network("64:ff9b::5db8:d823", "93.184.216.34") is False
