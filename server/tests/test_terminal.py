"""Terminals of the web app: off by default, password to turn on, websocket auth, limits, idle close."""
import os
import json
import time
import types

import pytest
from starlette.websockets import WebSocketDisconnect

from maxxing import terminal

ORIGIN = {"origin": "http://testserver"}


@pytest.fixture
def term_env(mx, monkeypatch):
    monkeypatch.setenv("SHELL", "/bin/sh")
    monkeypatch.setenv("HOME", str(mx["tmp"]))
    yield mx
    terminal.close_all()


@pytest.fixture
def on(client, term_env):
    assert client.post("/api/term/enable", json={"password": "correct horse battery"}).json() == {"enabled": True}
    return client


def _read_until(ws, needle: bytes, limit: int = 200) -> bytes:
    got = b""
    for _ in range(limit):
        got += ws.receive_bytes()
        if needle in got:
            return got
    raise AssertionError(got[-500:])


def test_off_by_default_and_the_password_turns_it_on(client, term_env):
    assert client.get("/api/term").json()["enabled"] is False
    assert client.get("/api/settings").json()["code_mode"] is False
    r = client.post("/api/term", json={"cwd": str(term_env["files"])})
    assert r.status_code == 403 and r.json()["error"] == "term_off"
    assert client.post("/api/term/enable", json={"password": "wrong"}).status_code == 401
    assert client.get("/api/term").json()["enabled"] is False
    assert client.post("/api/term/enable", json={"password": "correct horse battery"}).status_code == 200
    assert client.get("/api/settings").json()["code_mode"] is True


def test_a_terminal_runs_commands_in_its_folder(on, term_env):
    t = on.post("/api/term", json={"cwd": str(term_env["files"]), "cols": 80, "rows": 24}).json()
    with on.websocket_connect(f"/api/term/{t['id']}/ws?token={t['token']}", headers=ORIGIN) as ws:
        ws.send_text(json.dumps({"r": [120, 40]}))
        ws.send_text(json.dumps({"i": "echo hi-$((1+2)); pwd\n"}))
        out = _read_until(ws, str(term_env["files"]).encode())
        assert b"hi-3" in out
    # a page reload: a new token, the output since the start comes first
    tok = on.post(f"/api/term/{t['id']}/token").json()["token"]
    with on.websocket_connect(f"/api/term/{t['id']}/ws?token={tok}", headers=ORIGIN) as ws:
        assert b"hi-3" in ws.receive_bytes()
    assert [x["id"] for x in on.get("/api/term").json()["terms"]] == [t["id"]]
    assert on.delete(f"/api/term/{t['id']}").json() == {"ok": True}
    assert terminal.wait_gone(t["id"], 5)


def test_the_websocket_needs_a_fresh_token_the_cookie_and_the_same_origin(on, term_env):
    t = on.post("/api/term", json={"cwd": str(term_env["files"])}).json()
    for url, headers in ((f"/api/term/{t['id']}/ws?token=nope", ORIGIN),
                         (f"/api/term/{t['id']}/ws?token={t['token']}", {"origin": "https://evil.example.com"})):
        with pytest.raises(WebSocketDisconnect):
            with on.websocket_connect(url, headers=headers) as ws:
                ws.receive_bytes()
    tok = on.post(f"/api/term/{t['id']}/token").json()["token"]
    with on.websocket_connect(f"/api/term/{t['id']}/ws?token={tok}", headers=ORIGIN):
        pass
    with pytest.raises(WebSocketDisconnect):                     # used once
        with on.websocket_connect(f"/api/term/{t['id']}/ws?token={tok}", headers=ORIGIN) as ws:
            ws.receive_bytes()
    on.cookies.clear()
    tok = terminal.token(t["id"])
    with pytest.raises(WebSocketDisconnect):
        with on.websocket_connect(f"/api/term/{t['id']}/ws?token={tok}", headers=ORIGIN) as ws:
            ws.receive_bytes()


def test_folder_limit_idle_and_turning_off(on, term_env, tmp_path):
    r = on.post("/api/term", json={"cwd": str(tmp_path.parent)})
    assert r.status_code == 400 and r.json()["error"] == "bad_cwd"
    ids = [on.post("/api/term", json={"cwd": str(term_env["files"])}).json()["id"] for _ in range(terminal.MAX_TERMS)]
    r = on.post("/api/term", json={"cwd": str(term_env["files"])})
    assert r.status_code == 409 and r.json()["error"] == "too_many"
    terminal.get(ids[0]).last = time.time() - terminal.IDLE_S - 1
    assert terminal.reap_idle() == [ids[0]]
    assert terminal.wait_gone(ids[0], 5)
    assert on.post("/api/term/disable").json()["closed"] == terminal.MAX_TERMS - 1
    for i in ids[1:]:
        assert terminal.wait_gone(i, 5)
    assert on.post("/api/term", json={"cwd": str(term_env["files"])}).status_code == 403


def test_opens_at_the_same_time_keep_the_limit(on, term_env, monkeypatch):
    import threading
    real = terminal.subprocess.Popen

    def slow(*a, **kw):                               # every open is inside the start at the same time
        time.sleep(0.3)
        return real(*a, **kw)
    monkeypatch.setattr(terminal.subprocess, "Popen", slow)
    res: list = []

    def one():
        try:
            res.append(terminal.open_term(str(term_env["files"])))
        except terminal.TermError as e:
            res.append(e.status)
    th = [threading.Thread(target=one) for _ in range(12)]
    for t in th:
        t.start()
    for t in th:
        t.join()
    assert len([t for t in res if isinstance(t, terminal.Term)]) == terminal.MAX_TERMS
    assert sorted(t for t in res if isinstance(t, int)) == [409] * (12 - terminal.MAX_TERMS)


def test_a_folder_name_with_nul_or_a_surrogate_is_a_400(on, term_env):
    for cwd in (str(term_env["files"]) + "/a\x00b", str(term_env["files"]) + "/\ud800"):
        r = on.post("/api/term", content=json.dumps({"cwd": cwd}), headers={"content-type": "application/json"})
        assert r.status_code == 400 and r.json()["error"] == "bad_cwd", cwd


def test_frames_that_are_not_objects_keep_the_connection(on, term_env):
    t = on.post("/api/term", json={"cwd": str(term_env["files"])}).json()
    with on.websocket_connect(f"/api/term/{t['id']}/ws?token={t['token']}", headers=ORIGIN) as ws:
        for bad in ("[1]", '"x"', "3", "null", '{"r": [Infinity, 30]}', '{"r": [null, 30]}'):
            ws.send_text(bad)
        ws.send_text(json.dumps({"i": "echo still-$((2+3))\n"}))
        assert b"still-5" in _read_until(ws, b"still-5")


def test_doctor_lists_programs_started_by_hand_and_forgotten():
    from maxxing.cmd_core import stale_units
    now = 1_800_000_000
    show = "\n\n".join([
        f"Id=pm-preview.service\nTransient=yes\nActiveEnterTimestamp=@{now - 20 * 86400}",
        f"Id=mx-dev.service\nTransient=yes\nActiveEnterTimestamp=@{now - 2 * 86400}",
        f"Id=maxxing-0c86cf6b.service\nTransient=yes\nActiveEnterTimestamp=@{now - 30 * 86400}",
        f"Id=caddy.service\nTransient=no\nActiveEnterTimestamp=@{now - 90 * 86400}",
        f"Id=old-dovecot.service\nTransient=yes\nActiveEnterTimestamp=@{now - 8 * 86400}",
    ])
    assert stale_units(show, now) == [("pm-preview.service", 20), ("old-dovecot.service", 8)]


def test_a_signal_never_reaches_the_servers_own_process_group(monkeypatch):
    """Closed or resized right after it started, the shell may still be in the server's group (`setsid` has not run
    yet): it gets the signal alone, never the whole group (the server, or pytest and its runner)."""
    import signal as _signal
    from maxxing import terminal
    sent = []
    monkeypatch.setattr(terminal.os, "getpgid", lambda pid: terminal.os.getpgrp())
    monkeypatch.setattr(terminal.os, "kill", lambda pid, sig: sent.append(("kill", pid, sig)))
    monkeypatch.setattr(terminal.os, "killpg", lambda pg, sig: sent.append(("killpg", pg, sig)))
    t = types.SimpleNamespace(pid=424242, fd=-1)
    terminal._signal(t, _signal.SIGTERM)
    assert sent == [("kill", 424242, _signal.SIGTERM)]
    monkeypatch.setattr(terminal.os, "getpgid", lambda pid: 777)
    terminal._signal(t, _signal.SIGHUP)
    assert sent[-1] == ("killpg", 777, _signal.SIGHUP)


def test_nothing_is_written_to_an_ended_terminal_whose_descriptor_was_reused(tmp_path):
    r, w = os.pipe()
    os.close(r)
    t = terminal.Term(id="t1", cwd=str(tmp_path), pid=0, fd=-1, started=time.time(), title="x", exit=0)
    other = tmp_path / "other.txt"
    t.fd = os.open(other, os.O_WRONLY | os.O_CREAT)        # the number an ended terminal gave back
    try:
        terminal.write(t, b"typed after the exit")
        terminal.resize(t, 80, 24)
    finally:
        os.close(t.fd)
        os.close(w)
    assert other.read_bytes() == b""


def test_a_write_waiting_on_a_full_terminal_never_reaches_the_file_that_reuses_its_number(tmp_path):
    """The shell ends while a write waits (the pty is full): the descriptor is closed under the terminal's lock and
    the waiting write stops, even when the number now belongs to another file."""
    import threading
    r, w = os.pipe()
    os.set_blocking(w, False)
    try:
        while True:
            os.write(w, b"x" * 65536)
    except BlockingIOError:
        pass
    t = terminal.Term(id="t2", cwd=str(tmp_path), pid=0, fd=w, started=time.time(), title="x")
    th = threading.Thread(target=terminal.write, args=(t, b"typed while full"))
    th.start()
    time.sleep(0.1)                                    # the write is in its retry loop
    terminal._ended(t)
    other = tmp_path / "other.txt"
    fd = os.open(other, os.O_WRONLY | os.O_CREAT)      # most likely the number the pty had
    os.close(r)
    try:
        th.join(5)
    finally:
        os.close(fd)
    assert t.fd == -1 and t.exit == 0 and other.read_bytes() == b""


def test_a_browser_that_does_not_read_is_dropped_not_buffered(tmp_path):
    import asyncio
    r, w = os.pipe()
    os.write(w, b"output")
    t = terminal.Term(id="t3", cwd=str(tmp_path), pid=0, fd=r, started=time.time(), title="x")
    q = asyncio.Queue(maxsize=1)
    q.put_nowait(b"unread")
    t.listeners.add(q)
    try:
        terminal._readable(t)
    finally:
        os.close(r)
        os.close(w)
    assert q not in t.listeners and q.get_nowait() == terminal.SLOW and bytes(t.buf) == b"output"


def test_no_token_once_the_terminal_is_off(on, term_env):
    tid = on.post("/api/term", json={"cwd": str(term_env["files"])}).json()["id"]
    from maxxing import config
    config.update_config(code_mode=False)
    with pytest.raises(terminal.TermError):
        terminal.token(tid)
    with pytest.raises(terminal.TermError):
        terminal.take_token(tid, "x")
