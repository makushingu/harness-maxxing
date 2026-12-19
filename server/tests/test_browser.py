"""Harness Browser (maxxing/browser): rules, proxy and exits, profiles and who uses which, tabs, ask_human, turn
tokens, runner flags, API, CLI, the live view's pace.

No real Chromium here: the parts that start one (unit.py, live.py) are tried by hand on a real server.
"""
from __future__ import annotations

import asyncio
import base64
import contextlib
import json
import os
import shutil
import subprocess
import sys
import time
import threading
from pathlib import Path

import pytest

from conftest import wait_for, wait_idle

A = "projects/acme/topics/blog/agents/writer"
T = "projects/acme/topics/blog"
MCP = Path(__file__).resolve().parents[1] / "maxxing" / "browser_mcp.py"


# ---- rules ---------------------------------------------------------------------------------------------------------
def test_pages_that_can_never_be_opened():
    from maxxing.browser import rules
    for url in ("file:///etc/passwd", "chrome://settings", "view-source:https://example.com", "javascript:alert(1)",
                "devtools://devtools/x", "http://localhost:8787/", "http://127.0.0.1/", "http://[::1]/",
                "http://192.168.1.1/", "http://router.local/", "http://10.0.0.5.nip.io/", "http:/example.com",
                "http:\\\\127.0.0.1", "http://93.184.216.34/"):
        assert rules.page_refusal(url, None), url
    for url in ("https://example.com/a?b=1", "about:blank", "data:text/html,hi", None):
        assert rules.page_refusal(url, None) is None, url


def test_a_public_address_written_another_way_is_still_an_address():
    from maxxing.browser import rules
    for url in ("https://8.8.8.8./", "https://\uff18.\uff18.\uff18.\uff18/", "https://8.8.8.8\u3002/",
                "https://1.1.1.1\uff0e/", "https://\uff11\uff13\uff14\uff17\uff14\uff14\uff10\uff17\uff12/"):
        assert rules.page_refusal(url, None) == "Open sites by their name, not by an IP address.", url


def test_a_public_address_with_a_character_the_browser_ignores_is_still_an_address():
    from maxxing.browser import rules
    for url in ("https://8.8.8\u00ad.8/", "https://1.1\u034f.1.1/", "https://8.8.8.8\u200b/"):
        assert rules.page_refusal(url, None) == "Open sites by their name, not by an IP address.", url


def test_a_list_of_domains_allows_only_its_sites_and_their_subdomains():
    from maxxing.browser import rules
    sites = [rules.clean_site(x) for x in ["Example.com", "https://shop.acme.io/path", "*.blog.dev"]]
    assert sites == ["example.com", "shop.acme.io", "blog.dev"]
    assert [rules.clean_site(x) for x in ["co.uk", "bad site", "x"]] == [None, None, None]
    assert rules.page_refusal("https://www.example.com/", sites) is None
    assert rules.page_refusal("https://a.blog.dev/", sites) is None
    assert "not one of this agent's domains" in rules.page_refusal("https://example.org/", sites)
    assert "not one of this agent's domains" in rules.page_refusal("https://example.com.evil.io/", sites)
    assert rules.page_refusal("https://example.org/") is None              # no list: any public site
    assert rules.page_refusal("http://192.168.1.1/") and rules.page_refusal("file:///etc/passwd")


def test_devtools_commands_that_are_refused():
    from maxxing.browser import relay, rules
    for cmd in ({"id": 1, "method": "Browser.setDownloadBehavior", "params": {"behavior": "allow"}},
                {"id": 2, "method": "DOM.setFileInputFiles", "params": {"files": ["/etc/passwd"]}},
                {"id": 3, "method": "Storage.getCookies"},
                {"id": 4, "method": "Page.navigate", "params": {"url": "file:///etc/shadow"}},
                {"id": 5, "method": "Target.createTarget", "params": {"url": "http://127.0.0.1:8787/"}},
                {"id": 6, "method": "Extensions.loadUnpacked", "params": {"path": "/tmp"}},
                {"id": 7, "method": "Input.dispatchDragEvent", "params": {"data": {"files": ["/x"]}}},
                {"id": 10, "method": "Page.navigate", "params": "x"},          # answered, the relay goes on
                {"id": 11, "method": "Target.createTarget", "params": ["https://example.org/"]}):
        fwd, err = relay.filter_command(json.dumps(cmd), None)
        assert fwd is None and json.loads(err)["id"] == cmd["id"], cmd
    fwd, err = relay.filter_command(json.dumps({"id": 8, "method": "Page.navigate",
                                                "params": {"url": "https://example.org/"}}), ["example.com"])
    assert fwd is None and "not one of this agent's domains" in json.loads(err)["error"]["message"]
    ok = json.dumps({"id": 9, "method": "Runtime.evaluate", "params": {"expression": "1+1"}, "sessionId": "S"})
    assert relay.filter_command(ok, None) == (ok, None)
    assert rules.check_command("x" * (2 << 20))[0] == "command too large"


def test_the_policy_blocks_local_pages_and_downloads():
    from maxxing.browser import rules
    p = rules.policy(downloads=False)
    # "*": what is not the web is refused (tiktok://, mailto:... opened the "Open xdg-open?" window of Chromium)
    assert "file://*" in p["URLBlocklist"] and "*" in p["URLBlocklist"]
    # the web stays open, and one exception to the blocked chrome:// pages: the list of suggestions under the address
    # bar (noVNC display); no local or application scheme is let back in
    assert {"http://*", "https://*", "chrome://omnibox-popup.top-chrome"} <= set(p["URLAllowlist"])
    assert not [a for a in p["URLAllowlist"] if a.split(":")[0] in ("file", "javascript", "view-source", "tiktok")]
    # and in the page itself such a link is cancelled, so that the page stays (script of the watcher, own world)
    assert "preventDefault" in rules.APP_LINK_GUARD and "navigate" in rules.APP_LINK_GUARD and rules.APP_LINK_WORLD
    assert p["DownloadRestrictions"] == 3 and rules.policy(downloads=True)["DownloadRestrictions"] == 0
    # the search engine of the settings is the one of Chromium's own address bar too (the window of the noVNC display)
    assert p["DefaultSearchProviderSearchURL"] == "https://www.google.com/search?q={searchTerms}"
    ddg = rules.policy(search="duckduckgo")
    assert ddg["DefaultSearchProviderEnabled"] and ddg["DefaultSearchProviderSearchURL"] == "https://duckduckgo.com/?q={searchTerms}"



def test_without_a_unit_downloads_are_set_over_devtools_and_doctor_warns(tmp_path, monkeypatch):
    """Direct mode (installs without root): Chromium never sees the managed policy, so the server sets downloads
    itself and `maxxing doctor` says the browser runs without its sandbox and policy."""
    from maxxing import browser, cmd_core
    from maxxing.browser import unit
    assert unit.download_behavior(None) == {"behavior": "deny"}
    assert unit.download_behavior(tmp_path / "dl") == {"behavior": "allow", "downloadPath": str(tmp_path / "dl")}
    monkeypatch.setattr(browser, "feature_on", lambda: True)
    monkeypatch.setattr(unit, "available", lambda fresh=False: {"ok": True, "missing": []})
    monkeypatch.setenv("MAXXING_BROWSER_LAUNCH", "direct")
    c = cmd_core.check_browser()
    assert c["level"] == cmd_core.WARN and "without its sandbox and Chromium policy" in c["title"]
    monkeypatch.delenv("MAXXING_BROWSER_LAUNCH")
    assert cmd_core.check_browser()["level"] == cmd_core.OK

# ---- proxy ---------------------------------------------------------------------------------------------------------
def test_the_proxy_refuses_local_answers_and_raw_addresses(tmp_path, monkeypatch):
    from maxxing.browser.proxy import Proxy

    async def go():
        px = Proxy(tmp_path / "p.sock")
        loop = asyncio.get_running_loop()
        answers = {"public.test": "93.184.216.34", "rebind.test": "127.0.0.1", "lan.test": "192.168.0.4"}

        async def fake(host, port, **kw):
            if host not in answers:
                raise OSError("no such host")
            return [(2, 1, 6, "", (answers[host], port))]
        monkeypatch.setattr(px, "_resolve", fake)
        assert await px.check("public.test", 443) == ["93.184.216.34"]
        for h in ("rebind.test", "lan.test", "localhost", "127.0.0.1", "[::1]", "x.localhost", "nowhere.test"):
            assert await px.check(h, 443) is None, h
    asyncio.run(go())


def test_a_one_way_stream_is_not_closed_as_idle(tmp_path, monkeypatch):
    """A download (or a server-sent stream) where only the site talks: the tunnel stays open while bytes flow
    one way, and closes only once nothing moved either way for IDLE_TIMEOUT."""
    import socket
    from maxxing.browser import proxy

    monkeypatch.setattr(proxy, "IDLE_TIMEOUT", 0.4)

    async def go():
        px = proxy.Proxy(tmp_path / "p.sock")
        a1, a2 = socket.socketpair()                  # browser side: a1 = the browser, a2 = the proxy's end
        b1, b2 = socket.socketpair()                  # site side: b1 = the site, b2 = the proxy's end
        br, bw = await asyncio.open_connection(sock=a1)
        pr, pw = await asyncio.open_connection(sock=a2)
        ur, uw = await asyncio.open_connection(sock=b2)
        sr, sw = await asyncio.open_connection(sock=b1)
        last = [time.monotonic()]
        tunnel = asyncio.gather(px._pipe(pr, uw, True, last), px._pipe(ur, pw, False, last))
        for _ in range(6):                            # 1.2 s of the site talking, the browser silent
            sw.write(b"x")
            await sw.drain()
            await asyncio.sleep(0.2)
        got = b""
        while len(got) < 6:
            got += await asyncio.wait_for(br.read(10), 1)
        assert got == b"xxxxxx"
        await asyncio.wait_for(tunnel, 2)            # then quiet both ways: closed
        assert await asyncio.wait_for(br.read(10), 1) == b""
        for w in (bw, sw):
            w.close()
    asyncio.run(go())


def test_a_half_closed_client_still_gets_the_answer(tmp_path):
    """The client sends its request then shuts its writing side: the site sees the end, answers, and the answer
    still reaches the client (the half-close is passed on, the tunnel is not torn down)."""
    import socket
    from maxxing.browser import proxy

    async def go():
        px = proxy.Proxy(tmp_path / "p.sock")
        a1, a2 = socket.socketpair()
        b1, b2 = socket.socketpair()
        br, bw = await asyncio.open_connection(sock=a1)
        pr, pw = await asyncio.open_connection(sock=a2)
        ur, uw = await asyncio.open_connection(sock=b2)
        sr, sw = await asyncio.open_connection(sock=b1)

        async def site():
            data = await sr.read()                    # up to the client's end of writing
            await asyncio.sleep(0.2)
            sw.write(b"pong:" + data)
            await sw.drain()
            sw.close()
        last = [time.monotonic()]
        tunnel = asyncio.gather(px._pipe(pr, uw, True, last), px._pipe(ur, pw, False, last), site())
        bw.write(b"ping")
        await bw.drain()
        bw.write_eof()
        assert await asyncio.wait_for(br.read(), 3) == b"pong:ping"
        await asyncio.wait_for(tunnel, 3)
        bw.close()
    asyncio.run(go())


def test_a_client_that_stops_reading_does_not_hold_its_slot(tmp_path, monkeypatch):
    """The site keeps sending, the client keeps the socket open but no longer reads (a paused tab): the stalled
    way gives up after IDLE_TIMEOUT and ends the whole tunnel, so the connection slot is freed."""
    import socket
    from maxxing.browser import proxy

    monkeypatch.setattr(proxy, "IDLE_TIMEOUT", 0.5)

    async def go():
        px = proxy.Proxy(tmp_path / "p.sock")
        a1, a2 = socket.socketpair()
        b1, b2 = socket.socketpair()
        br, bw = await asyncio.open_connection(sock=a1)
        pr, pw = await asyncio.open_connection(sock=a2)
        ur, uw = await asyncio.open_connection(sock=b2)
        sr, sw = await asyncio.open_connection(sock=b1)
        bw.transport.pause_reading()

        async def flood():
            with contextlib.suppress(Exception):
                while True:
                    sw.write(b"x" * 65536)
                    await asyncio.wait_for(sw.drain(), 0.1)
        flooding = asyncio.ensure_future(flood())
        try:
            await asyncio.wait_for(px._tunnel(pr, pw, ur, uw), 4)
        finally:
            flooding.cancel()
            for w in (bw, sw):
                w.close()
    asyncio.run(go())


def test_a_plain_http_client_left_open_after_the_answer_does_not_hold_its_slot(tmp_path, monkeypatch):
    """A plain http request: the site answers and closes, the client keeps its socket open without a next request:
    the way out gives up after IDLE_TIMEOUT and the tunnel ends, so the connection slot is freed."""
    import socket
    from maxxing.browser import proxy

    monkeypatch.setattr(proxy, "IDLE_TIMEOUT", 0.5)

    async def go():
        px = proxy.Proxy(tmp_path / "p.sock")
        a1, a2 = socket.socketpair()
        b1, b2 = socket.socketpair()
        br, bw = await asyncio.open_connection(sock=a1)
        pr, pw = await asyncio.open_connection(sock=a2)
        ur, uw = await asyncio.open_connection(sock=b2)
        sr, sw = await asyncio.open_connection(sock=b1)

        async def site():
            sw.write(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\nConnection: close\r\n\r\nok")
            await sw.drain()
            sw.close()
        tunnel = asyncio.ensure_future(px._tunnel(pr, pw, ur, uw, (0, False)))
        await site()
        try:
            await asyncio.wait_for(asyncio.shield(tunnel), 3)
        finally:
            tunnel.cancel()
            bw.close()
        assert (await asyncio.wait_for(br.read(), 1)).endswith(b"ok")
    asyncio.run(go())


def test_the_proxy_tries_ipv4_first_then_the_next_address(tmp_path, monkeypatch):
    """A site with an IPv6 address first (Wikipedia) opened through a phone exit with no IPv6 way out: IPv4 is tried
    first, and an address that fails gives way to the next one instead of failing the page."""
    from maxxing.browser import exits
    from maxxing.browser.proxy import Proxy

    async def go():
        px = Proxy(tmp_path / "p.sock")
        loop = asyncio.get_running_loop()

        async def fake(host, port, **kw):
            return [(10, 1, 6, "", ("2a02:ec80::1", port, 0, 0)), (2, 1, 6, "", ("185.15.59.224", port)),
                    (2, 1, 6, "", ("185.15.59.225", port))]
        monkeypatch.setattr(px, "_resolve", fake)
        assert await px.check("wiki.test", 443) == ["185.15.59.224", "185.15.59.225", "2a02:ec80::1"]

        async def echo(r, w):
            w.write(b"hello from the second address")
            await w.drain()
            w.close()
        srv = await asyncio.start_server(echo, "127.0.0.1", 0)
        port = srv.sockets[0].getsockname()[1]
        tried = []
        real = exits.open_via

        async def open_via(up, ip, p, timeout=15.0):
            tried.append(ip)
            if ip != "127.0.0.1":
                raise OSError("the SOCKS proxy could not connect (code 1)")
            return await real(up, ip, p, timeout)
        monkeypatch.setattr(exits, "open_via", open_via)

        async def check(host, p):
            return ["192.0.2.1", "127.0.0.1"]
        px.check = check
        await px.start()
        try:
            r, w = await asyncio.open_unix_connection(str(tmp_path / "p.sock"))
            w.write(f"CONNECT wiki.test:{port} HTTP/1.1\r\nHost: wiki.test\r\n\r\n".encode())
            await w.drain()
            data = b""
            while b"second address" not in data:
                chunk = await asyncio.wait_for(r.read(200), 5)
                assert chunk, data
                data += chunk
            assert data.startswith(b"HTTP/1.1 200") and tried == ["192.0.2.1", "127.0.0.1"]
            w.close()
        finally:
            await px.stop()
            srv.close()
    asyncio.run(go())


def test_the_proxy_forwards_to_the_checked_address_only(tmp_path):
    """End to end on a unix socket: a CONNECT to an allowed name reaches it, a local name gets 403."""
    from maxxing.browser.proxy import Proxy

    async def go():
        async def echo(r, w):
            w.write(b"hello from upstream")
            await w.drain()
            w.close()
        up = await asyncio.start_server(echo, "127.0.0.1", 0)
        port = up.sockets[0].getsockname()[1]
        px = Proxy(tmp_path / "p.sock")

        async def check(host, p):
            return ["127.0.0.1"] if host == "allowed.test" else None
        px.check = check
        await px.start()
        try:
            r, w = await asyncio.open_unix_connection(str(tmp_path / "p.sock"))
            w.write(f"CONNECT allowed.test:{port} HTTP/1.1\r\nHost: allowed.test\r\n\r\n".encode())
            await w.drain()
            data = b""
            while b"hello from upstream" not in data:
                chunk = await asyncio.wait_for(r.read(200), 5)
                assert chunk, data
                data += chunk
            assert data.startswith(b"HTTP/1.1 200")
            w.close()
            r, w = await asyncio.open_unix_connection(str(tmp_path / "p.sock"))
            w.write(b"GET http://localhost/ HTTP/1.1\r\nHost: localhost\r\n\r\n")
            await w.drain()
            data = await asyncio.wait_for(r.read(500), 5)
            assert data.startswith(b"HTTP/1.1 403") and px.blocked[-1][1] == "localhost"
            w.close()
        finally:
            await px.stop()
            up.close()
    asyncio.run(go())


# ---- ask_human (browser_mcp.py + browser/asks.py) -------------------------------------------------------------------
class Mcp:
    def __init__(self, folder: Path, url: str = "http://127.0.0.1:9/none", wait: float = 60, session: str = "sess01"):
        env = {**os.environ, "MAXXING_BROWSER_ASKS": str(folder), "MAXXING_SESSION": session,
               "MAXXING_BROWSER_OWNER": f"agent:{A}", "MAXXING_BROWSER_WAIT": str(wait),
               "MAXXING_BROWSER_URL": url, "MAXXING_BROWSER_TOKEN": "t"}
        self.p = subprocess.Popen([sys.executable, "-I", str(MCP)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                  text=True, env=env)

    def send(self, msg: dict) -> None:
        self.p.stdin.write(json.dumps(msg) + "\n")
        self.p.stdin.flush()

    def recv(self) -> dict:
        return json.loads(self.p.stdout.readline())

    def close(self) -> int:
        self.p.stdin.close()
        return self.p.wait(timeout=10)


def _files(folder: Path) -> list[dict]:
    return [json.loads(f.read_text()) for f in sorted(folder.glob("*.json"))]


def test_mcp_lists_ask_human_even_when_the_server_is_away(tmp_path):
    m = Mcp(tmp_path)
    m.send({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
    assert m.recv()["result"]["serverInfo"]["name"] == "maxxing-browser"
    m.send({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
    assert [t["name"] for t in m.recv()["result"]["tools"]] == ["ask_human"]
    m.send({"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "click", "arguments": {}}})
    r = m.recv()["result"]
    assert r["isError"] and "did not answer" in r["content"][0]["text"]
    assert m.close() == 0


def test_ask_human_waits_for_the_person(tmp_path, mx, monkeypatch):
    from maxxing import browser
    from maxxing.browser import asks
    folder = browser.asks_dir()
    folder.mkdir(parents=True)
    m = Mcp(folder)
    m.send({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
            "params": {"name": "ask_human", "arguments": {"reason": "Solve the captcha", "what": "captcha"}}})
    req = wait_for(lambda: _files(folder))[0]
    assert req["status"] == "pending" and req["what"] == "captcha" and req["owner"] == f"agent:{A}"
    assert asks.pending(owner=f"agent:{A}") and asks.pending(session="sess01")[0]["reason"] == "Solve the captcha"
    asks.decide(req["id"], "done", note="signed in")
    text = m.recv()["result"]["content"][0]["text"]
    assert "handed the browser back" in text and "signed in" in text
    with pytest.raises(asks.AskError) as e:
        asks.decide(req["id"], "skip")
    assert e.value.status == 409
    m.send({"jsonrpc": "2.0", "id": 2, "method": "tools/call",
            "params": {"name": "ask_human", "arguments": {"reason": "Type the code"}}})
    wait_for(lambda: len(asks.pending()) == 1)
    assert m.close() == 0                           # Claude Code gone: what waited expires
    assert all(d["status"] != "pending" for d in _files(folder)) and not asks.pending()


def test_ask_human_times_out(tmp_path, mx, monkeypatch):
    from maxxing import browser_mcp
    monkeypatch.setattr(browser_mcp, "POLL_S", 0.05)
    monkeypatch.setattr(browser_mcp, "MIN_WAIT_S", 0.3)
    monkeypatch.setenv("MAXXING_BROWSER_WAIT", "0.3")
    text = browser_mcp.ask("Sign in", "sign_in", tmp_path)
    assert "Nobody answered" in text and _files(tmp_path)[0]["status"] == "timeout"


def test_ask_human_switched_off_writes_nothing_in_the_current_folder(tmp_path, mx, monkeypatch):
    """Settings -> Browser -> ask off: MAXXING_BROWSER_ASKS is empty; the request is answered at once, never written
    in the folder the tools run in."""
    from maxxing import browser_mcp
    monkeypatch.setenv("MAXXING_BROWSER_ASKS", "")
    monkeypatch.setenv("MAXXING_BROWSER_WAIT", "1")
    monkeypatch.setattr(browser_mcp, "MIN_WAIT_S", 3)
    cwd = tmp_path / "cwd"
    cwd.mkdir()
    monkeypatch.chdir(cwd)
    t0 = time.time()
    assert browser_mcp.wait("Sign in", "sign_in") == {"status": "none"}
    assert time.time() - t0 < 2 and list(cwd.iterdir()) == []


def test_a_request_is_announced_once_and_resolved(client, topic, mx):
    from maxxing import browser, feed
    from maxxing.browser import asks
    _agent(client)
    folder = browser.asks_dir()
    folder.mkdir(parents=True, exist_ok=True)
    rid = "0123456789abcdef"
    (folder / f"{rid}.json").write_text(json.dumps({"id": rid, "session": "nosuchsession", "owner": f"agent:{A}",
                                                    "reason": "Solve the captcha", "what": "captcha",
                                                    "at": time.time(), "expires": time.time() + 600,
                                                    "status": "pending"}))
    assert asks.scan() is True and asks.scan() is False
    evs = [e for e in feed.list_events()["events"] if e.get("ref") == f"human:{rid}"]
    assert len(evs) == 1 and [a["id"] for a in evs[0]["actions"]] == ["open", "skip"]
    assert evs[0]["url"] == "/settings/browser?session=nosuchsession"
    feed.act(evs[0]["id"], "skip", by="web")
    assert json.loads((folder / f"{rid}.json").read_text())["status"] == "skip"
    ev = feed.get(evs[0]["id"])
    assert ev["resolved"] and ev["resolution"] == "Skipped"


def test_a_request_of_a_turn_that_is_gone_expires(mx):
    from maxxing import browser
    from maxxing.browser import asks
    folder = browser.asks_dir()
    folder.mkdir(parents=True, exist_ok=True)
    rid = "fedcba9876543210"
    (folder / f"{rid}.json").write_text(json.dumps({"id": rid, "session": "gone01", "owner": f"topic:{T}",
                                                    "reason": "x", "at": time.time() - 60,
                                                    "expires": time.time() + 600, "status": "pending"}))
    asks.scan()
    assert json.loads((folder / f"{rid}.json").read_text())["status"] == "expired"


# ---- settings, owners, turns ---------------------------------------------------------------------------------------
def _agent(client, **extra) -> None:
    assert client.put("/api/settings", json={"agents_page": True}).status_code == 200
    r = client.post("/api/agents", json={"topic_path": T, "name": "writer", **extra})
    assert r.status_code == 200, r.text


def test_an_owner_is_off_until_turned_on(client, topic, mx):
    from maxxing import browser
    _agent(client)
    assert browser.active_for(A) is None and browser.active_for(T) is None
    r = client.put("/api/browser/owner", json={"path": A, "enabled": True})
    assert r.status_code == 200, r.text
    # turned on, an agent uses its project's profile: made at its first use, with main's exit
    assert r.json()["own"] == {"enabled": True} and r.json()["profile"] == "" and r.json()["project"] == "projects/acme"
    assert browser.active_for(A) is None                 # the feature is off
    assert client.put("/api/settings", json={"browser_feature": True}).status_code == 200
    assert client.get("/api/settings").json()["browser_feature"] is True
    owner, prof, s = browser.active_for(A)
    assert owner == f"agent:{A}" and prof["id"] == "acme" and prof["project"] == "projects/acme" and "sites" not in prof
    assert client.get("/api/browser/owner", params={"path": A}).json()["from"]["profile"] == "project:projects/acme"
    assert client.delete("/api/browser/profiles/acme").status_code == 409     # a project's stays: forget it instead
    assert client.get(f"/api/agents/acme/blog/writer").json()["browser"]["enabled"] is True
    r = client.put("/api/browser/settings", json={"idle_min": 45})
    assert r.status_code == 200 and r.json()["settings"]["idle_min"] == 45
    assert client.put("/api/browser/profiles/acme", json={"name": "Acme"}).status_code == 200
    # a project turns it on for all its topics; the agent's switch is its own
    r = client.put("/api/browser/owner", json={"path": "projects/acme", "enabled": True})
    assert r.status_code == 200 and r.json()["kind"] == "project"
    assert browser.active_for(T)[1]["name"] == "Acme"
    assert json.loads((mx["ws"] / "projects/acme/.maxxing.json").read_text())["browser"] == {"enabled": True}
    assert client.get("/api/browser/owner", params={"path": T}).json()["from"]["enabled"] == "project:projects/acme"
    assert client.get("/api/browser/owner", params={"path": "projects"}).status_code == 400
    assert client.get("/api/browser/owner", params={"path": "projects/acme/topics/nope"}).status_code == 404
    st = client.get("/api/browser").json()
    assert st["feature"] is True and st["settings"]["idle_min"] == 45
    assert [p["id"] for p in st["profiles"]] == ["main", "acme"] and st["profiles"][0]["state"] == "stopped"
    assert st["profiles"][1]["agents"] == 1
    v = client.get("/api/browser/profiles/acme").json()
    assert [n["id"] for n in v["agents"]] == [f"agent:{A}"] and v["temporary"] == []
    # a topic or a project never picks a profile: its sessions use the project's
    assert client.put("/api/browser/owner", json={"path": T, "profile": "main"}).status_code == 400
    assert client.get("/api/browser/profiles/main").json()["browser"]["tabs"] == []
    assert client.get("/api/browser/profiles/nope").status_code == 404
    assert client.post("/api/browser/profiles/main/tabs/nope/show").status_code == 404


def test_the_mcp_route_needs_the_turn_token(client, mx):
    from maxxing.browser import turns
    assert client.post("/api/browser/mcp/sess01", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"}).status_code == 403
    tok = turns.write_turn("sess01", f"topic:{T}")
    r = client.post("/api/browser/mcp/sess01", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
                    headers={"Authorization": "Bearer nope"})
    assert r.status_code == 403
    # TestClient's peer is "testclient", not loopback: the route also checks that
    r = client.post("/api/browser/mcp/sess01", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
                    headers={"Authorization": f"Bearer {tok}"})
    assert r.status_code == 403
    assert turns.check_turn("sess01", tok) and not turns.check_turn("sess01", tok + "x")
    turns.end_turn("sess01")
    assert turns.read_turn("sess01") is None


def test_the_tools_offered_never_name_a_server_file():
    from maxxing.browser import cdm
    tools = cdm.offered(cdm.shipped_tools())
    names = {t["name"] for t in tools}
    assert "navigate_page" in names and "click" in names and not names & cdm.BLOCKED_TOOLS
    for t in tools:
        keep = {"filePaths"} if t["name"] == cdm.UPLOAD_TOOL else set()   # to pool.call only (pool._upload), never the child
        assert not set((t.get("inputSchema") or {}).get("properties") or {}) & (set(cdm.SERVER_FILE_ARGS) - keep), t["name"]
    nav = next(t for t in tools if t["name"] == "navigate_page")
    assert nav["description"].startswith(cdm.WHEN)


def test_upload_file_is_offered_with_its_files_and_nothing_else_keeps_a_server_path():
    from maxxing.browser import cdm
    up = next(t for t in cdm.offered(cdm.shipped_tools()) if t["name"] == cdm.UPLOAD_TOOL)
    assert up["description"] == cdm.UPLOAD_DESCRIPTION
    assert up["inputSchema"]["properties"]["filePaths"]["maxItems"] == 20
    # its paths go on to pool.call (replaced there by staged copies); every other tool loses its server files
    args = {"uid": "1_2", "filePaths": ["a.png"], "filePath": "/etc/passwd"}
    assert cdm.clean_args(args, cdm.UPLOAD_TOOL) == {"uid": "1_2", "filePaths": ["a.png"]}
    assert cdm.clean_args(args, "click") == {"uid": "1_2"} and cdm.clean_args(args) == {"uid": "1_2"}


def test_a_turn_gets_the_browser_only_when_it_is_on(client, topic, mx):
    from maxxing.engines import claude_code
    from maxxing.sessions import runner
    _agent(client)
    agent: dict = {}
    free = ["Read"]
    assert runner.browser_config("sess01", A, agent, free) == ""
    client.put("/api/settings", json={"browser_feature": True})
    client.put("/api/browser/owner", json={"path": A, "enabled": True})
    f = runner.browser_config("sess01", A, agent, free)
    assert f and claude_code._native_all(free) == ["Read", "mcp__maxxing-browser"]
    spec = json.loads(Path(f).read_text())["mcpServers"]["maxxing-browser"]
    assert oct(Path(f).stat().st_mode & 0o777) == "0o600"
    assert spec["env"]["MAXXING_BROWSER_OWNER"] == f"agent:{A}" and spec["env"]["MAXXING_BROWSER_URL"].endswith(
        "/api/browser/mcp/sess01")
    assert spec["env"]["MAXXING_BROWSER_PROFILE"] == "acme"            # its project's profile
    forced = {"approvals_forced": True}
    forced_free: list[str] = []
    assert runner.browser_config("sess02", A, forced, forced_free) and forced_free == []
    assert runner.browser_config("sess03", T, {}, [])                  # its topic says nothing: on
    client.put("/api/browser/owner", json={"path": T, "enabled": False})
    assert runner.browser_config("sess04", T, {}, []) == ""              # turned off
    client.put("/api/browser/owner", json={"path": A, "inherit": ["enabled"]})
    assert runner.browser_config("sess05", A, {}, []) == ""              # an agent that says nothing: off
    runner.browser_done("sess01")
    assert not Path(f).exists()


def test_a_session_turn_lists_the_browser_tools(client, topic, mx):
    client.put("/api/settings", json={"browser_feature": True})
    client.put("/api/browser/owner", json={"path": T, "enabled": True})
    sid = client.post("/api/sessions", json={"path": T, "message": "NOTOOL hi"}).json()["id"]
    wait_idle(client, sid)
    calls = [json.loads(ln) for ln in (mx["fake_dir"] / "calls.jsonl").read_text().splitlines()]
    argv = calls[-1]["argv"]
    assert "--mcp-config" in argv and any("browser" in a for a in argv if a.endswith(".mcp.json"))
    from maxxing.browser import turns
    assert turns.read_turn(sid) is None                 # removed at the end of the turn


def test_the_owners_conversation_gets_the_browser_like_its_runs(client, topic, mx):
    """The manager turn (the owner's conversation, in the agent's sandbox) has the browser tools when its agent has
    the browser on: pre-allowed, never denied by the sandbox settings."""
    from maxxing import agents
    from maxxing.sessions import store
    from test_agent_guard import _settings
    _agent(client, sandbox=True)
    client.put("/api/settings", json={"browser_feature": True})
    client.put("/api/browser/owner", json={"path": A, "enabled": True})
    r = client.post("/api/agents/acme/blog/writer/run", json={"text": "NOTOOL hi"})
    assert r.status_code == 200, r.text
    sid = r.json()["session"]["id"]
    wait_idle(client, sid)
    assert agents.manager_turn(store.read(sid))
    calls = [json.loads(ln) for ln in (mx["fake_dir"] / "calls.jsonl").read_text().splitlines()]
    argv = calls[-1]["argv"]
    assert any(a.endswith(f"{sid}.mcp.json") for a in argv)
    allowed = ",".join(argv[i + 1] for i, a in enumerate(argv) if a == "--allowedTools")
    assert "mcp__maxxing-browser" in allowed
    deny = _settings(argv)["permissions"]["deny"]
    assert not [d for d in deny if "mcp__" in d]
    assert "Harness Browser" in argv[argv.index("--append-system-prompt") + 1]


def test_the_manager_asks_for_its_browser_and_turns_it_off_at_once(client, topic, mx):
    """`maxxing agents set <itself> browser.enabled=true` in the owner's conversation: more power, an approval card;
    off: safer, applied without asking."""
    from maxxing import agents, approvals
    _agent(client, sandbox=True)
    r = agents.request_change(A, {"browser": {"enabled": True}}, session="sess-mgr1")
    assert r["applied"] == [] and r["asked"] == ["browser"]
    assert not agents.load(A)["browser"].get("enabled")
    assert "browser: off -> on" in approvals.get(r["request"])["input"]["description"]
    approvals.decide(r["request"], "allow")
    assert agents.load(A)["browser"]["enabled"] is True
    r = agents.request_change(A, {"browser": {"enabled": False}}, session="sess-mgr1")
    assert r["applied"] == ["browser"] and r["asked"] == []
    assert not agents.load(A)["browser"].get("enabled")


def test_an_agent_turn_cannot_change_its_browser(monkeypatch):
    from maxxing import agent_guard
    monkeypatch.setattr(agent_guard, "agent_turn", lambda: {"path": A, "tampered": False})
    assert "not allowed" in agent_guard.check_cli(["browser", "set", A, "on"])
    assert agent_guard.check_cli(["browser", "status"]) is None
    assert "not allowed" in agent_guard.check_cli(["browser", "enable"])


def test_cli_enable_installs_first_then_switches(mx, monkeypatch, capsys):
    from maxxing import browser, cli
    from maxxing.browser import unit
    ran = []
    monkeypatch.setattr(unit, "available", lambda fresh=False: {"ok": bool(ran), "missing": [] if ran else ["socat"]})
    monkeypatch.setattr(unit, "setup", lambda log: ran.append(1) or ["installed socat"])
    assert cli.main(["browser", "enable"]) == 0 and ran and browser.feature_on()
    assert cli.main(["browser", "disable"]) == 0 and not browser.feature_on()
    monkeypatch.setattr(unit, "setup", lambda log: [])                   # nothing could be installed
    ran.clear()
    assert cli.main(["browser", "enable"]) == 1 and not browser.feature_on()


def test_cli_set_show(mx, capsys):
    from maxxing import browser, cli
    (mx["ws"] / T).mkdir(parents=True)
    assert cli.main(["browser", "set", "acme/blog", "on"]) == 0
    assert browser.own_block(f"topic:{T}") == {"enabled": True}
    assert cli.main(["browser", "profile", "add", "Shop", "--fallback-vps"]) == 0
    assert browser.profile("shop")["on_exit_down"] == "vps"
    assert cli.main(["browser", "set", "acme", "inherit", "--profile", "shop"]) == 1   # only an agent chooses
    assert browser.resolve(T)["profile"] == ""                                       # its project's, not made yet
    assert browser.active_for(T) is None                                             # the feature is off
    assert cli.main(["browser", "settings", "--tab-sleep", "30"]) == 0 and browser.settings()["tab_sleep_min"] == 30
    assert cli.main(["browser", "show", "acme/blog", "--json"]) == 0
    assert cli.main(["browser", "set", "acme/blog", "off"]) == 0
    assert browser.own_block(f"topic:{T}")["enabled"] is False
    assert cli.main(["browser", "settings", "--max-tabs", "99"]) == 1          # out of range
    assert cli.main(["browser", "profile", "rm", "main"]) == 1                 # main stays
    (browser.actions_dir() / "shop.jsonl").parent.mkdir(parents=True, exist_ok=True)
    (browser.actions_dir() / "shop.jsonl").write_text("{}\n")                 # its journal
    assert cli.main(["browser", "profile", "rm", "shop"]) == 0 and browser.profile("shop") is None
    assert not (browser.actions_dir() / "shop.jsonl").exists()                 # erased with it
    with pytest.raises(SystemExit):
        cli.main(["browser", "set", "acme/nope", "on"])


def test_a_page_blocked_by_the_list_is_explained():
    from maxxing.browser import pool
    res = {"content": [{"type": "text", "text": "Error: net::ERR_BLOCKED_BY_ADMINISTRATOR at https://a.example.org/"}]}
    out = pool._explain(res)
    assert out["content"][-1]["text"] == pool.BLOCKED_HINT and len(res["content"]) == 1
    ok = {"content": [{"type": "text", "text": "Successfully navigated"}]}
    assert pool._explain(ok) is ok


def _browser(pid="main"):
    from maxxing import browser
    from maxxing.browser import pool as pool_mod
    from maxxing.browser.tabs import Tabs
    p = pool_mod.Pool()
    b = pool_mod.Browser(browser.profile(pid) or {"id": pid}, p.tabs(pid))
    p.browsers[pid] = b
    return p, b


def test_claude_is_told_what_the_person_did_in_a_tab_of_its_own(mx):
    from maxxing.browser import navs, pool as pool_mod
    p, b = _browser()
    t = pool_mod.Turn("s1", f"topic:{T}")
    b.tabs.claim(t.by)
    b.tabs.resolve({"targetId": "t1", "type": "page", "url": "about:blank"})       # the turn's tab
    b.tabs.resolve({"targetId": "t2", "type": "page", "url": "about:blank"})       # the person's own tab
    assert b.tabs.nav_of("t1") == "session:s1" and b.tabs.nav_of("t2") == navs.ME
    p._moved(b, "t1", "https://shop.example.com/login?token=secret", "Sign in")  # nobody took over: not a person's move
    assert b.trail == {}
    b.control = {t.nav: {"tab": "t1", "vid": 1, "at": time.time()}}
    p._moved(b, "t1", "https://shop.example.com/login?token=secret", "")
    p._moved(b, "t1", "https://shop.example.com/login?token=secret", "Sign in")    # its title came later: same entry
    p._moved(b, "t1", "https://shop.example.com/account", "My account")
    assert [x["url"] for x in b.trail["t1"]] == ["https://shop.example.com/login", "https://shop.example.com/account"]
    b.control = {navs.ME: {"tab": "t2", "vid": 1, "at": time.time()}}
    p._moved(b, "t2", "https://bank.example.com/", "My bank")                      # a tab of the person only: never told
    assert "t2" not in b.trail
    t.told_at = 0
    told = pool_mod.trail_text(p._untold(b, t))
    assert told == "https://shop.example.com/login (Sign in) -> https://shop.example.com/account (My account)"
    assert p._untold(b, t) == []                    # told once
    other = pool_mod.Turn("s2", "topic:projects/acme/topics/shop")
    other.told_at = 0
    assert p._untold(b, other) == []                # another session's browser: not told to it
    assert p._tabs_note(b, t) == []                 # the person is busy in their own browser, not in this one
    b.control[t.nav] = {"tab": "t1", "vid": 1, "at": time.time()}
    assert "The person is using the tab" in p._tabs_note(b, t)[0]["text"]

def test_a_hand_back_gives_the_pages_and_a_picture(tmp_path, mx, monkeypatch):
    from maxxing import browser_mcp
    d = {"status": "done", "note": "code typed", "page": {"url": "https://shop.example.com/account", "title": "My account"},
         "trail": [{"url": "https://shop.example.com/login", "title": "Sign in", "at": 1}], "picture": "aGVsbG8="}
    text = browser_mcp.answer(d)
    assert "went to: https://shop.example.com/login (Sign in)" in text
    assert "The page now: https://shop.example.com/account (My account)" in text and "code typed" in text
    monkeypatch.setattr(browser_mcp, "wait", lambda *a, **k: d)
    content = browser_mcp.ask_content("Sign in", "sign_in")
    assert content[1] == {"type": "image", "data": "aGVsbG8=", "mimeType": "image/jpeg"}
    monkeypatch.setattr(browser_mcp, "wait", lambda *a, **k: {"status": "skip"})
    assert [c["type"] for c in browser_mcp.ask_content("Sign in", "sign_in")] == ["text"]


def test_an_agent_waiting_in_its_browser_waits_for_the_user(client, topic, mx, monkeypatch):
    from maxxing import agents
    from maxxing.browser import asks
    _agent(client)
    monkeypatch.setattr(agents, "_metas", lambda path: [{"id": "sess01", "state": "running"}])
    assert agents.status(A)["waiting"] == 0
    monkeypatch.setitem(asks._counts, "sess01", 1)
    assert agents.status(A)["waiting"] == 1


def test_decide_keeps_only_the_hand_back_fields(mx):
    from maxxing import browser
    from maxxing.browser import asks
    folder = browser.asks_dir()
    folder.mkdir(parents=True, exist_ok=True)
    rid = "00112233445566aa"
    (folder / f"{rid}.json").write_text(json.dumps({"id": rid, "session": "s1", "owner": f"topic:{T}", "reason": "x",
                                                    "at": time.time(), "expires": time.time() + 60, "status": "pending"}))
    out = asks.decide(rid, "done", extra={"trail": [], "page": {"url": "https://a.example"}, "picture": "eA==",
                                          "status": "skip", "owner": "agent:other"})
    saved = json.loads((folder / f"{rid}.json").read_text())
    assert saved["status"] == "done" and saved["owner"] == f"topic:{T}" and saved["picture"] == "eA=="
    assert "picture" not in out and asks.get(rid)["status"] == "done"


def test_a_sandboxed_agent_browses_only_its_domains(client, topic, mx):
    from maxxing import agents, browser
    _agent(client)
    assert browser.agent_sites(f"agent:{A}") is None                          # free: any public site
    assert browser.agent_sites(f"topic:{T}") is None and browser.agent_sites("session:x") is None
    a = agents.load(A)
    agents._save(A, {**a, "sandbox": True, "domains": ["api.github.com", "*.Example.com", "not a site"]})
    assert browser.agent_sites(f"agent:{A}") == ["api.github.com", "example.com"]
    client.put("/api/settings", json={"browser_feature": True})
    assert client.put("/api/browser/owner", json={"path": A, "enabled": True}).json()["sites"] == \
        ["api.github.com", "example.com"]
    agents._save(A, {**a, "sandbox": True, "domains": []})
    assert browser.agent_sites(f"agent:{A}") == []                            # no domain: no page


def test_adding_a_domain_from_the_live_view_keeps_the_stored_list(client, topic, mx):
    """The bar of the live view adds one site: wildcards, addresses and internal names of the list stay as stored
    (`sites` is only the cleaned view of it)."""
    from maxxing import agents
    _agent(client)
    stored = ["*.example.com", "10.0.0.5", "intranet", "api.github.com", "*.github.com"]
    agents._save(A, {**agents.load(A), "sandbox": True, "domains": stored})
    r = client.post("/api/browser/owner/domains", json={"path": A, "host": "new.org"})
    assert r.status_code == 200, r.text
    assert agents.load(A)["domains"] == stored + ["new.org"]
    assert "new.org" in r.json()["sites"]
    assert client.post("/api/browser/owner/domains", json={"path": A, "host": "not a site"}).status_code == 400
    assert client.post("/api/browser/owner/domains", json={"path": T, "host": "new.org"}).status_code == 400


def test_two_domain_adds_at_once_keep_both(client, topic, mx):
    """Add this domain clicked from the live view and from a notification at the same time: no add is lost."""
    import threading
    from maxxing import agents
    from maxxing.browser import domains
    _agent(client)
    agents._save(A, {**agents.load(A), "sandbox": True, "domains": []})
    hosts = [f"h{i}.example.net" for i in range(20)]
    errors: list[BaseException] = []

    def one(h: str) -> None:
        try:
            domains.add(A, h)
        except BaseException as e:  # noqa: BLE001
            errors.append(e)
    threads = [threading.Thread(target=one, args=(h,)) for h in hosts]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert not errors
    assert sorted(agents.load(A)["domains"]) == sorted(hosts)


def test_a_domain_past_the_cap_is_refused_not_dropped(client, topic, mx):
    """At MAX_DOMAINS, one more add answers an error instead of 200 with the new site silently left out."""
    from maxxing import agents
    _agent(client)
    full = [f"h{i}.example.net" for i in range(agents.MAX_DOMAINS)]
    agents._save(A, {**agents.load(A), "sandbox": True, "domains": full})
    r = client.post("/api/browser/owner/domains", json={"path": A, "host": "new.org"})
    assert r.status_code == 400, r.text
    assert agents.load(A)["domains"] == full
    assert client.post("/api/browser/owner/domains", json={"path": A, "host": full[0]}).status_code == 200


def test_the_sites_of_a_turn_are_fixed_when_it_starts(client, topic, mx):
    """A sandboxed run: its domains, written in its turn file (no agent read per page); the owner's conversation
    (not sandboxed) and sessions: any public site."""
    from maxxing import agents
    from maxxing.browser import turns
    from maxxing.sessions import runner
    _agent(client)
    client.put("/api/settings", json={"browser_feature": True})
    client.put("/api/browser/owner", json={"path": A, "enabled": True})
    agents._save(A, {**agents.load(A), "sandbox": True, "domains": ["example.com"]})
    runner.browser_config("run0001", A, {"sandbox": True}, [])
    runner.browser_config("chat0001", A, {"sandbox": False, "manager": True}, [])
    assert turns.sites_of(turns.read_turn("run0001")) == ["example.com"]
    assert turns.sites_of(turns.read_turn("chat0001")) is None
    agents._save(A, {**agents.load(A), "domains": ["example.com", "example.org"]})
    assert turns.sites_of(turns.read_turn("run0001")) == ["example.com"]        # the next run gets the new list
    assert turns.sites_of({"owner": f"agent:{A}", "token": "x"}) == ["example.com", "example.org"]   # a file of before


def test_a_run_stopped_at_another_site_offers_to_add_it(client, topic, mx):
    from maxxing import agents, feed
    from maxxing.browser import domains, rules
    _agent(client)
    agents._save(A, {**agents.load(A), "sandbox": True, "domains": ["example.com"]})
    assert rules.off_domains("https://accounts.example.org/login", ["example.com"]) == "accounts.example.org"
    assert rules.off_domains("https://www.example.com/", ["example.com"]) is None        # allowed
    assert rules.off_domains("http://127.0.0.1/", ["example.com"]) is None               # never: not a domain to add
    assert rules.off_domains("file:///etc/passwd", ["example.com"]) is None
    for url in ("https://evil.com\u3002/", "https://\uff45vil.com/", "https://EVIL.com./"):   # proposed as it is added
        site = rules.off_domains(url, ["example.com"])
        assert site == rules.clean_site(site) == "evil.com", url
        assert rules.page_refusal(url, ["example.com", site]) is None, url
    # read as Chromium reads it: the host proposed is the one refused, never the one after a backslash
    assert rules.off_domains("https://good.org\\@evil.com/", ["x.com"]) == "good.org"
    assert rules.off_domains("https://ev\til.com/", ["x.com"]) == "evil.com"
    assert domains.blocked(f"session:x", "https://example.org/", None) is None            # a session: free
    assert domains.blocked(f"agent:{A}", "https://example.org/a", ["example.com"]) == "example.org"
    domains.blocked(f"agent:{A}", "https://example.org/b", ["example.com"])                # once a day
    evs = [e for e in feed.list_events(None, False, None, 50)["events"] if e.get("ref") == f"browsersite:{A}|example.org"]
    assert len(evs) == 1 and evs[0]["actions"][0]["id"] == "add" and evs[0]["agent"] == A
    done = feed.act(evs[0]["id"], "add")
    assert agents.load(A)["domains"] == ["example.com", "example.org"]
    assert done["resolution"] == "example.org added" and done["actions"] == []


def test_a_tab_of_a_sandboxed_agent_that_left_its_domains_is_emptied(mx):
    from maxxing.browser import pool as pool_mod

    class W:
        pages = {"t1": {"url": "https://www.example.com/a"}, "t2": {"url": "https://evil.example.org/"}}
        went: list = []

        async def cdp_navigate(self, tid, url):
            self.went.append((tid, url))

    class Tabs:
        def awake(self, nav):
            return [{"target": "t1"}, {"target": "t2"}]

    b = type("B", (), {"watcher": W(), "tabs": Tabs(), "pid": "acme"})()
    t = type("T", (), {"nav": f"agent:{A}", "owner": f"agent:{A}"})()
    notes = asyncio.run(pool_mod.Pool()._keep_to(b, t, ["example.com"]))
    assert W.went == [("t2", "about:blank")] and len(notes) == 1 and "evil.example.org" in notes[0]


# ---- profiles and who uses which -------------------------------------------------------------------------------------
def test_settings_of_before_the_profiles_become_the_main_profile(mx):
    from maxxing import browser, config
    config.update_config(browser={"web": "list", "sites": ["example.com"], "profile": "keep", "idle_min": 40})
    s = browser.settings()
    assert s["idle_min"] == 40 and s["exits"] == []
    assert s["profiles"] == [{**browser.PROFILE_DEFAULTS, "id": "main"}]          # its old site list: dropped
    old = browser.profiles_dir() / "harness"
    old.mkdir(parents=True)
    (browser.home() / "tabs.json").write_text('{"tabs": []}')
    browser.migrate()
    assert browser.profile_dir("main").is_dir() and not old.exists()
    assert (browser.tabs_dir() / "main.json").is_file()


def test_the_removed_display_and_human_settings_leave_config_json_at_the_next_save(mx):
    from maxxing import browser, config
    config.update_config(browser={"display": "vnc", "human": "on", "idle_min": 40, "later_key": 1,
                                  "profiles": [{"id": "main", "display": "vnc", "human": "on"}]})
    browser.set_settings({"tab_sleep_min": 30})
    saved = config.load_config()["browser"]
    assert "display" not in saved and "human" not in saved and saved["tab_sleep_min"] == 30
    assert saved["idle_min"] == 40 and saved["later_key"] == 1                   # nothing else is touched
    assert "display" not in saved["profiles"][0]


def test_profiles_are_added_changed_and_deleted(mx):
    from maxxing import browser
    shop = browser.set_profile({"name": "Boutique Paris", "web": "list", "sites": ["example.com"]})   # of before
    assert "web" not in shop and "sites" not in shop
    assert shop["id"] == "boutique-paris" and shop["exit"] == "direct" and shop["on_exit_down"] == "wait"
    assert browser.set_profile({"name": "Boutique Paris"})["id"] == "boutique-paris-2"
    with pytest.raises(browser.BrowserError):
        browser.set_profile({"exit": "nope"}, "boutique-paris")             # no such exit
    with pytest.raises(browser.BrowserError):
        browser.set_profile({"name": " "})
    with pytest.raises(browser.BrowserError):
        browser.delete_profile("main")
    browser.delete_profile("boutique-paris-2")
    assert [p["id"] for p in browser.profiles()] == ["main", "boutique-paris"]


def test_a_folder_uses_its_project_profile_and_an_agent_may_choose_another(mx):
    from maxxing import agents, browser, workspace
    (mx["ws"] / T).mkdir(parents=True)
    agents.create(T, "writer")
    browser.set_profile({"name": "Support"})
    assert browser.chain(A) == [f"agent:{A}", f"topic:{T}", "project:projects/acme"]
    assert browser.resolve(A) == {"enabled": False, "profile": "", "project": "projects/acme",
                                  "from": {"enabled": "", "profile": ""}}
    workspace.set_folder_browser("projects/acme", {"enabled": True, "profile": "support"})   # a project's pick: ignored
    r = browser.resolve(T, create=True)
    assert r["enabled"] and r["profile"] == "acme" and r["from"] == {"enabled": "project:projects/acme",
                                                                     "profile": "project:projects/acme"}
    p = browser.profile("acme")
    assert p["project"] == "projects/acme" and p["name"] == "acme"
    assert browser.ensure_project_profile("projects/acme") == "acme"                # made once
    r = browser.resolve(A)
    assert not r["enabled"] and r["profile"] == "acme"            # its switch is its own, its profile its project's
    agents.update(A, {"browser": {"enabled": True, "profile": "support"}})
    assert browser.resolve(A)["profile"] == "support" and browser.resolve(A)["from"]["profile"] == f"agent:{A}"
    browser.delete_profile("support")                              # gone: its project's again
    assert browser.resolve(A)["profile"] == "acme"
    agents.update(A, {"browser": {"profile": "own"}})              # of before: its project's
    assert "profile" not in agents.load(A)["browser"]
    # a second profile naming the same project is just a profile
    s = browser.settings()
    s["profiles"].append({**s["profiles"][1], "id": "acme-2"})
    assert browser.clean_settings(s)["profiles"][2]["project"] == ""


def test_every_project_with_agents_gets_its_profile(client, topic, mx):
    from maxxing import browser
    _agent(client)
    (mx["ws"] / "projects/empty/topics/x").mkdir(parents=True)
    client.put("/api/settings", json={"browser_feature": True})
    st = client.get("/api/browser").json()
    assert [(p["id"], p["project"]) for p in st["profiles"]] == [("main", ""), ("acme", "projects/acme")]
    # the project gone: its profile may be deleted
    import shutil
    shutil.rmtree(mx["ws"] / "projects/acme")
    assert browser.project_gone(browser.profile("acme"))
    browser.delete_profile("acme")


def test_a_new_page_belongs_to_who_asked(mx):
    from maxxing.browser.tabs import Tabs, mine
    t = Tabs("main")
    first = t.resolve({"targetId": "p0", "type": "page", "url": "about:blank"})
    assert first["by"] == {"kind": "you"}                               # nobody asked: the person's
    assert t.resolve({"targetId": "x", "type": "page", "url": "chrome://omnibox-popup.top-chrome/"}) is None
    t.claim({"kind": "session", "sid": "s1", "path": T})
    own = t.resolve({"targetId": "p1", "type": "page", "url": "about:blank"})
    assert own["by"]["sid"] == "s1" and mine(own, "s1", "") and not mine(own, "s2", "")
    popup = t.resolve({"targetId": "p2", "type": "page", "url": "https://a.example.com/", "openerId": "p1"})
    assert popup["by"]["sid"] == "s1"                                   # a popup: its opener's
    assert t.resolve({"targetId": "p1", "type": "page", "url": "https://x.example"}) is own
    t.changed({"targetId": "p1", "url": "https://shop.example.com/", "title": "Shop"})
    t.gone("p1", keep=True)                                             # asleep: kept without a page
    assert own["target"] is None and own in t.asleep()
    t.claim(own["by"], key=own["key"])                                  # woken: the same tab again
    again = t.resolve({"targetId": "p9", "type": "page", "url": "https://shop.example.com/"})
    assert again is own and own["target"] == "p9"
    t.dirty = True
    t.save()
    t2 = Tabs("main")
    t2.load()                                                           # a browser start: all asleep, blank ones gone
    assert {x["url"] for x in t2.ordered()} == {"https://shop.example.com/", "https://a.example.com/"}
    assert all(not x["target"] for x in t2.ordered())
    assert Tabs("other").file() != t2.file()


@pytest.mark.parametrize("content", ['{"tabs": 5}', '{"tabs": {"a": 1}}', '{"tabs": true}', "[" * 100000])
def test_a_damaged_tabs_file_does_not_stop_the_browser(mx, content):
    from maxxing import browser
    from maxxing.browser.tabs import Tabs
    t = Tabs("main")
    browser.tabs_dir().mkdir(parents=True, exist_ok=True)
    t.file().write_text(content)
    t.load()
    assert t.items == {}


def test_a_turn_sees_only_the_tabs_of_its_own_browser(mx):
    """The relay between a turn's tools and Chromium hides the other navigators' tabs: their events are dropped, an
    auto-attach to one is detached at once (its messages dropped), they are not listed, commands naming them are
    refused; a new tab is made by the server in the turn's navigator. It still follows which page a session drives."""
    from maxxing.browser.view import OWN_IDS, View
    own = {"page1": "session:s1", "page2": "me"}
    tab_page = {"tab1": "page1", "tab2": "page2"}
    used, made = [], []

    async def page_of(tab, wait):
        return tab_page.get(tab)

    async def create(params):
        made.append(params.get("url"))
        own["page3"] = "session:s1"
        return "page3"

    async def run():
        v = View("session:s1", lambda info: own.get(info.get("targetId")), page_of, create, used.append)
        mine = {"method": "Target.targetCreated", "params": {"targetInfo": {"targetId": "page1", "type": "page"}}}
        other = {"method": "Target.targetCreated", "params": {"targetInfo": {"targetId": "page2", "type": "page"}}}
        assert (await v.incoming(mine))[0] is mine and (await v.incoming(other))[0] is None
        frame = {"method": "Target.targetCreated", "params": {"targetInfo": {"targetId": "f1", "type": "iframe"}}}
        assert (await v.incoming(frame))[0] is None                     # frames: only through a page of its own
        # a service worker serves every page of its origin, whatever the navigator: never shown, detached at once
        sw = {"targetId": "sw1", "type": "service_worker", "url": "https://bank.example/sw.js"}
        assert (await v.incoming({"method": "Target.targetCreated", "params": {"targetInfo": sw}}))[0] is None
        out, extra = await v.incoming({"method": "Target.attachedToTarget", "params": {"sessionId": "S5", "targetInfo": sw}})
        assert out is None and extra[-1]["method"] == "Target.detachFromTarget"
        assert v.outgoing({"id": 4, "method": "Runtime.evaluate", "sessionId": "S5", "params": {}})
        assert v.outgoing({"id": 3, "method": "Target.attachToTarget", "params": {"targetId": "sw1"}})
        # auto-attach to another navigator's tab: let it run, detach it, drop everything of that session
        out, extra = await v.incoming({"method": "Target.attachedToTarget", "params": {"sessionId": "S9", "targetInfo": {
            "targetId": "tab2", "type": "tab"}}})
        assert out is None and [c["method"] for c in extra] == ["Runtime.runIfWaitingForDebugger",
                                                               "Target.detachFromTarget"]
        assert all(c["id"] > OWN_IDS for c in extra)
        assert (await v.incoming({"id": extra[0]["id"], "result": {}}))[0] is None   # answers to the relay itself
        assert (await v.incoming({"method": "Page.frameNavigated", "sessionId": "S9", "params": {}}))[0] is None
        assert v.outgoing({"id": 5, "method": "Runtime.evaluate", "sessionId": "S9", "params": {}})
        assert v.outgoing({"id": 6, "method": "Target.attachToTarget", "params": {"targetId": "page2"}})
        assert v.outgoing({"id": 7, "method": "Target.closeTarget", "params": {"targetId": "page2"}})
        # its own tab: attached, followed
        await v.incoming({"method": "Target.attachedToTarget", "params": {"sessionId": "S1", "targetInfo": {
            "targetId": "tab1", "type": "tab"}}})
        await v.incoming({"method": "Target.attachedToTarget", "sessionId": "S1", "params": {"sessionId": "S2",
                                                                                           "targetInfo": {
            "targetId": "page1", "type": "page"}}})
        assert v.outgoing({"id": 8, "method": "Page.navigate", "sessionId": "S2", "params": {"url": "https://a.example"}}) is None
        assert used == ["page1"] and v.page("S2") == "page1"
        assert v.outgoing({"id": 9, "method": "Target.getTargets", "params": {}}) is None
        for twin in (9, 9.0, True, "9", None, -1, 10**10):         # never one the browser could read as the awaited 9
            assert v.outgoing({"id": twin, "method": "Runtime.evaluate", "params": {}}), twin
        listed, _ = await v.incoming({"id": 9, "result": {"targetInfos": [
            {"targetId": "page1", "type": "page"}, {"targetId": "page2", "type": "page"},
            {"targetId": "tab2", "type": "tab"}, {"targetId": "b", "type": "browser"}]}})
        assert [i["targetId"] for i in listed["result"]["targetInfos"]] == ["page1", "b"]
        answer = await v.new_tab({"id": 10, "method": "Target.createTarget", "params": {"url": "https://b.example"}})
        assert answer == {"id": 10, "result": {"targetId": "page3"}} and made == ["https://b.example"]
        assert v.outgoing({"id": 11, "method": "Target.activateTarget", "params": {"targetId": "page3"}}) is None
        await v.incoming({"method": "Target.detachedFromTarget", "params": {"sessionId": "S2"}})
        assert v.page("S2") == ""
    asyncio.run(run())

def test_claude_waits_while_the_person_has_its_tab(mx, monkeypatch):
    from maxxing.browser import pool as pool_mod
    monkeypatch.setattr(pool_mod, "TAB_WAIT", 0.6)
    p, b = _browser()

    async def run():
        b.released = asyncio.Event()
        b.state = "running"
        b.control = {"me": {"tab": "t1", "vid": 1, "name": "web", "at": time.time()}}
        b.released.clear()
        assert await p.wait_tab(b, "t2") is None                     # another tab: no wait
        assert "using this tab" in (await p.wait_tab(b, "t1"))       # gave up
        waiter = asyncio.create_task(p.wait_tab(b, "t1"))
        await asyncio.sleep(0.1)
        await p.release("main", 1)                                   # the person lets it go: Claude goes on
        assert await asyncio.wait_for(waiter, 2) is None
    asyncio.run(run())


def test_cookies_are_never_read_over_devtools():
    from maxxing.browser import rules
    # a profile's sign-ins are never read or set over DevTools (the user's accounts are in it)
    for m in ("Network.getCookies", "Network.setCookie", "Storage.getCookies", "Target.sendMessageToTarget"):
        assert rules.check_command(json.dumps({"id": 3, "method": m, "params": {}}))[0] is not None, m
    # nor any site's storage, which holds sign-in tokens too: read or written by origin, without opening the site
    bank = {"storageId": {"securityOrigin": "https://bank.example", "isLocalStorage": True}}
    for m, params in (("DOMStorage.getDOMStorageItems", bank), ("DOMStorage.setDOMStorageItem", {**bank, "key": "a", "value": "b"}),
                      ("Storage.getSharedStorageEntries", {"ownerOrigin": "https://bank.example"}),
                      ("Storage.clearDataForStorageKey", {"storageKey": "https://bank.example/", "storageTypes": "all"}),
                      ("IndexedDB.requestData", {"securityOrigin": "https://bank.example"})):
        assert rules.check_command(json.dumps({"id": 4, "method": m, "params": params}))[0] is not None, m


def test_the_live_view_lays_the_page_out_for_its_own_size():
    """The page in front takes the live view's size (clamped), the window's extra height is learned from the first
    picture, and the page goes back to Claude's size when nobody watches."""
    from maxxing.browser import live

    class FakeCdp:
        def __init__(self):
            self.bounds = []

        async def call(self, method, params=None, session=None, timeout=30.0):
            if method == "Browser.getWindowForTarget":
                return {"windowId": 1}
            if method == "Browser.setWindowBounds":
                self.bounds.append((params["bounds"]["width"], params["bounds"]["height"]))
            return {}

    async def run():
        w = live.Watcher(None, "", lambda: None)
        w.cdp = FakeCdp()
        sc = w.screen("me")
        sc.front = sc.casting = "T1"
        w.viewer_nav[1] = "me"
        await w.resize(1, 1000, 600)
        await w.resize(1, "x", None)                  # ignored
        await w.resize(2, 500, 500)                   # not a viewer: ignored
        w._learn(sc, {"deviceWidth": 1000, "deviceHeight": 457})
        await asyncio.sleep(0.01)
        await w.resize(1, 100, 99999)
        assert w.cdp.bounds == [(1000, 600), (1000, 743), (360, 1743)]
        sc.viewers[1] = lambda d: None
        await w.unwatch(1)
        assert sc.size == live.SIZE and w.cdp.bounds[-1] == (1280, 943)

    asyncio.run(run())


# ---- exits ---------------------------------------------------------------------------------------------------------
def test_exits_keep_their_secret_in_the_vault(mx):
    from maxxing import browser, config, vault
    from maxxing.browser import exits
    e = exits.set_exit({"name": "Rented", "type": "proxy", "url": "proxy.example.net:1080", "user": "me"}, None, "pw")
    assert e == {"id": "rented", "name": "Rented", "type": "proxy", "url": "socks5://proxy.example.net:1080",
                 "user": "me"}
    assert vault.get("BROWSER_EXIT_RENTED") == "pw" and "pw" not in json.dumps(config.load_config())
    with pytest.raises(browser.BrowserError):
        exits.set_exit({"name": "x", "type": "proxy", "url": "ftp://a.example:21"})
    with pytest.raises(browser.BrowserError):
        exits.set_exit({"name": "x", "type": "tailscale", "login_server": "http://plain.example"})
    browser.set_profile({"name": "Shop", "exit": "rented"})
    with pytest.raises(browser.BrowserError) as err:
        exits.delete_exit("rented")
    assert err.value.code == "in_use"
    browser.set_profile({"exit": "direct"}, "shop")
    exits.delete_exit("rented")
    assert vault.get("BROWSER_EXIT_RENTED") is None and exits.exits() == []


async def _fake_socks(log: list, accept: bool = True):
    """A SOCKS5 server (user / password) that answers "hello via exit" whatever the address asked."""
    async def handle(r, w):
        try:
            head = await r.readexactly(2)
            await r.readexactly(head[1])
            w.write(b"\x05\x02")
            await w.drain()
            ver, ulen = await r.readexactly(2)
            user = (await r.readexactly(ulen)).decode()
            plen = (await r.readexactly(1))[0]
            pw = (await r.readexactly(plen)).decode()
            ok = accept and (user, pw) == ("me", "pw")
            w.write(b"\x01" + (b"\x00" if ok else b"\x01"))
            await w.drain()
            if not ok:
                return
            req = await r.readexactly(4)
            addr = await r.readexactly(4 if req[3] == 1 else 16)
            port = int.from_bytes(await r.readexactly(2), "big")
            import ipaddress
            log.append((str(ipaddress.ip_address(addr)), port))
            w.write(b"\x05\x00\x00\x01" + bytes(4) + b"\x00\x00")
            w.write(b"hello via exit")
            await w.drain()
        finally:
            w.close()
    return await asyncio.start_server(handle, "127.0.0.1", 0)


def test_the_proxy_goes_out_by_the_exit_to_the_checked_address(tmp_path, mx):
    """A profile with an exit: the host is checked here, the exit gets the checked address (never the name), a down
    exit gets the "offline" page, never this server's own way out."""
    from maxxing.browser import exits
    from maxxing.browser.proxy import Proxy

    async def go():
        seen: list = []
        srv = await _fake_socks(seen)
        port = srv.sockets[0].getsockname()[1]
        up = {"v": ("rented", exits.Upstream("socks5", "127.0.0.1", port, "me", "pw"))}

        def upstream():
            if isinstance(up["v"], Exception):
                raise up["v"]
            return up["v"]
        px = Proxy(tmp_path / "p.sock", upstream=upstream)

        async def check(host, p):
            return ["93.184.215.14"] if host == "shop.example.com" else None
        px.check = check
        await px.start()
        try:
            r, w = await asyncio.open_unix_connection(str(tmp_path / "p.sock"))
            w.write(b"CONNECT shop.example.com:443 HTTP/1.1\r\nHost: shop.example.com\r\n\r\n")
            await w.drain()
            data = b""
            while b"hello via exit" not in data:
                chunk = await asyncio.wait_for(r.read(200), 5)
                assert chunk, data
                data += chunk
            assert data.startswith(b"HTTP/1.1 200") and seen == [("93.184.215.14", 443)]
            w.close()
            up["v"] = exits.ExitDown("the phone is offline")
            r, w = await asyncio.open_unix_connection(str(tmp_path / "p.sock"))
            w.write(b"CONNECT shop.example.com:443 HTTP/1.1\r\nHost: shop.example.com\r\n\r\n")
            await w.drain()
            data = await asyncio.wait_for(r.read(500), 5)
            assert data.startswith(b"HTTP/1.1 502") and b"the phone is offline" in data
            w.close()
            assert seen == [("93.184.215.14", 443)]
        finally:
            await px.stop()
            srv.close()
    asyncio.run(go())


def test_an_http_proxy_exit_gets_a_connect_with_its_password():
    from maxxing.browser import exits

    async def go():
        got: list = []

        async def handle(r, w):
            got.append((await r.readuntil(b"\r\n\r\n")).decode())
            w.write(b"HTTP/1.1 200 Connection established\r\n\r\nhi")
            await w.drain()
            w.close()
        srv = await asyncio.start_server(handle, "127.0.0.1", 0)
        port = srv.sockets[0].getsockname()[1]
        r, w = await exits.open_via(exits.Upstream("http", "127.0.0.1", port, "me", "pw"), "93.184.215.14", 443)
        assert await r.read(10) == b"hi"
        w.close()
        srv.close()
        assert got[0].startswith("CONNECT 93.184.215.14:443 HTTP/1.1") and "Proxy-Authorization: Basic bWU6cHc=" in got[0]
    asyncio.run(go())


def test_an_http_proxy_with_endless_headers_marks_its_exit_down(monkeypatch):
    from maxxing.browser import exits

    async def go():
        async def handle(r, w):
            await r.readuntil(b"\r\n\r\n")
            w.write(b"HTTP/1.1 200 OK\r\nX: " + b"a" * 100_000)
            await w.drain()
            await asyncio.sleep(1)
            w.close()
        srv = await asyncio.start_server(handle, "127.0.0.1", 0)
        port = srv.sockets[0].getsockname()[1]
        up = exits.Upstream("http", "127.0.0.1", port)
        with pytest.raises(ConnectionError):
            await exits.open_via(up, "93.184.215.14", 443)
        e = {"id": "px", "type": "proxy", "url": f"http://127.0.0.1:{port}", "user": ""}
        monkeypatch.setattr(exits, "get", lambda eid, s=None: e)
        rt = exits.Runtime()
        monkeypatch.setattr(rt, "upstream", lambda e: up)
        monkeypatch.setattr(exits, "CHECK_HOST", ("127.0.0.1", 9))
        assert await rt.check("px") is False
        assert rt.state["px"]["ok"] is False
        srv.close()
    asyncio.run(go())


def _fake_http_proxy(answer):
    """A proxy on 127.0.0.1 that reads the CONNECT then calls answer(conn); returns its port."""
    import socket
    lsn = socket.socket()
    lsn.bind(("127.0.0.1", 0))
    lsn.listen()

    def run():
        while True:
            c, _ = lsn.accept()

            def one(c=c):
                with contextlib.suppress(OSError):
                    c.recv(4096)
                    answer(c)
                c.close()
            threading.Thread(target=one, daemon=True).start()
    threading.Thread(target=run, daemon=True).start()
    return lsn.getsockname()[1]


def _exit_test_in_thread(exits, port, monkeypatch, wait=10.0):
    """_test_sync through the fake proxy (no DNS, no network); None when it is still running after `wait`."""
    import socket
    real = socket.getaddrinfo
    monkeypatch.setattr(socket, "getaddrinfo", lambda h, *a, **k: real("127.0.0.1" if h == "ip-api.com" else h, *a, **k))
    got: list = []
    t = threading.Thread(target=lambda: got.append(exits._test_sync(exits.Upstream("http", "127.0.0.1", port), speed=False)),
                         daemon=True)
    t.start()
    t.join(wait)
    return got[0] if got else None


def test_the_exit_test_gives_up_on_an_http_proxy_with_endless_headers(monkeypatch):
    from maxxing.browser import exits

    def endless(c):
        c.sendall(b"HTTP/1.1 200 OK\r\n")
        while True:
            c.sendall(b"X-A: " + b"a" * 8000 + b"\r\n")
    out = _exit_test_in_thread(exits, _fake_http_proxy(endless), monkeypatch)
    assert out is not None and out["ok"] is False and "too long" in out["error"]


def test_the_exit_test_gives_up_on_an_http_proxy_that_drips_its_answer(monkeypatch):
    from maxxing.browser import exits

    def drip(c):
        for b in b"HTTP/1.1 200 OK\r\n" + b"X" * 1000:
            c.sendall(bytes([b]))
            time.sleep(0.1)
    monkeypatch.setattr(exits, "CONNECT_TIMEOUT", 1.0)
    out = _exit_test_in_thread(exits, _fake_http_proxy(drip), monkeypatch, wait=6.0)
    assert out is not None and out["ok"] is False and out["error"]


def test_the_exit_test_fails_cleanly_on_an_answer_that_is_not_a_json_object(monkeypatch):
    from maxxing.browser import exits

    def json_list(c):
        c.sendall(b"HTTP/1.1 200 OK\r\n\r\n")
        c.recv(4096)
        c.sendall(b"HTTP/1.1 200 OK\r\n\r\n[]")
    out = _exit_test_in_thread(exits, _fake_http_proxy(json_list), monkeypatch)
    assert out is not None and out["ok"] is False and out["error"] == "no answer"


def test_the_exit_test_survives_a_number_where_the_operator_is_expected(monkeypatch):
    """An answer whose "as" is a number (misconfigured or hostile proxy) gives a clean result, not an uncaught
    AttributeError (a 500 on POST /exits/{id}/test, the exit neither tested nor marked offline)."""
    from maxxing.browser import exits

    def as_number(c):
        c.sendall(b"HTTP/1.1 200 OK\r\n\r\n")
        c.recv(4096)
        c.sendall(b'HTTP/1.1 200 OK\r\n\r\n{"status":"success","query":"1.2.3.4","as":123}')
    out = _exit_test_in_thread(exits, _fake_http_proxy(as_number), monkeypatch)
    assert out is not None and out["ok"] is True and out["asn"] == "123"


def test_a_tool_waits_for_its_exit_then_says_it_is_offline(client, topic, mx, monkeypatch):
    """Down exit: the tool waits `exit_wait_s`, answers that the exit is offline, the session keeps a card and the user
    gets one notification; when it comes back, a session that asked to go on gets a message."""
    from maxxing import browser, feed
    from maxxing.browser import exits, pool as pool_mod
    from maxxing.sessions import service
    monkeypatch.setattr(pool_mod, "EXIT_POLL", 0.05)
    browser.set_settings({"exit_wait_s": 0})
    exits.set_exit({"name": "Phone", "type": "proxy", "url": "socks5://127.0.0.1:9"})
    prof = browser.set_profile({"name": "Shop", "exit": "phone"})
    rt = exits.runtime()
    state = {"ok": False}

    async def check(eid):
        rt.mark(eid, state["ok"], "" if state["ok"] else "no answer")
        if state["ok"]:
            await asyncio.to_thread(exits._resume_waiters, eid)
        return state["ok"]
    monkeypatch.setattr(rt, "check", check)
    sent = []
    monkeypatch.setattr(service, "send_message", lambda sid, text, *a, **k: sent.append((sid, text)))
    p = pool_mod.Pool()
    why = asyncio.run(p.exit_ready(prof, "sess01", f"topic:{T}"))
    assert "is offline (no answer)" in why and "never uses this server's address" in why
    w = exits.waiting_for("sess01")
    assert w["exit"] == "phone" and w["profile"] == "shop" and w["resume"] is False
    ev = feed.find("browserexit:phone")
    assert ev and {a["id"] for a in ev["actions"]} == {"retry", "resume"}
    feed.act(ev["id"], "resume")                                   # "go on when it is back"
    assert exits.waiting_for("sess01")["resume"] is True
    state["ok"] = True
    assert asyncio.run(p.exit_ready(prof, "sess01", f"topic:{T}")) is None
    assert exits.waiting_for("sess01") is None
    assert asyncio.run(check("phone")) is True
    # a profile that may fall back never waits
    assert asyncio.run(p.exit_ready({**prof, "on_exit_down": "vps"}, "sess02", f"topic:{T}")) is None


def test_a_connection_looked_at_is_checked_and_tested_by_itself(mx, monkeypatch):
    """Settings -> Browser read: an exit never checked (a restart) is checked and its address tested in the
    background, without the 2 MB speed test; the last test is kept on disk; looking again a moment later does nothing."""
    from maxxing import bus
    from maxxing.browser import exits
    exits.set_exit({"name": "Phone", "type": "proxy", "url": "socks5://127.0.0.1:9"})
    rt = exits.Runtime()
    calls = []

    async def check(eid):
        calls.append(("check", eid))
        rt.mark(eid, True, "", 30)
        return True

    async def test(eid, speed=True):
        calls.append(("test", eid, speed))
        rt._keep_test(eid or "direct", {"ok": True, "ip": "203.0.113.7", "at": time.time()})
        return rt.tests[eid or "direct"]
    monkeypatch.setattr(rt, "check", check)
    monkeypatch.setattr(rt, "test", test)
    loop = asyncio.new_event_loop()
    t = threading.Thread(target=loop.run_forever, daemon=True)
    t.start()
    monkeypatch.setattr(bus, "_loop", loop)
    try:
        rt.refresh_seen(exits.exits())
        deadline = time.time() + 3
        while (rt._refreshing or len(calls) < 3) and time.time() < deadline:
            time.sleep(0.02)
        assert ("check", "phone") in calls and ("test", "phone", False) in calls and ("test", None, False) in calls
        assert rt.public(exits.get("phone"))["state"] == "up"
        n = len(calls)
        rt.refresh_seen(exits.exits())                               # fresh: nothing to do
        time.sleep(0.1)
        assert len(calls) == n
    finally:
        loop.call_soon_threadsafe(loop.stop)
    assert exits.Runtime().tests["phone"]["ip"] == "203.0.113.7"   # kept through a restart
    rt._keep_test("phone", {"ok": True, "ip": "x", "mbps": 12.5, "at": 1})
    rt._keep_test("phone", {"ok": True, "ip": "y", "at": 2})          # a quick test keeps the last speed
    assert rt.tests["phone"]["mbps"] == 12.5


def test_a_profile_whose_exit_is_gone_never_goes_out_directly(mx):
    """config.json edited by hand: the exit a profile names is gone. It is read back as is and treated as down."""
    import pytest as _pytest
    from maxxing import browser, config
    from maxxing.browser import exits, pool as pool_mod
    cfg = config.load_config()
    cfg["browser"] = {"profiles": [{"id": "shop", "name": "Shop", "exit": "phone"}]}
    config.save_config(cfg)
    prof = browser.profile("shop")
    assert prof["exit"] == "phone"
    p = pool_mod.Pool()
    with _pytest.raises(exits.ExitDown):
        p._upstream("shop")
    assert "no longer exists" in asyncio.run(p.exit_ready(prof, "sess01", f"topic:{T}"))
    assert asyncio.run(p.exit_ready({**prof, "on_exit_down": "vps"}, "s", "x")) is None
    # and it never stops a save of anything else: settings, another profile, a project's profile made on first use
    assert browser.set_settings({"ask": False})["ask"] is False
    assert browser.set_profile({"name": "New"})["name"] == "New"
    assert browser.profile("shop")["exit"] == "phone"            # still waiting for its connection, never direct
    assert browser.ensure_project_profile("projects/acme")
    # `main` itself on a gone connection: a project's profile made from it waits for that connection too
    cfg = config.load_config()
    cfg["browser"]["profiles"][0]["exit"] = "phone"
    config.save_config(cfg)
    assert browser.profile(browser.ensure_project_profile("projects/blog"))["exit"] == "phone"
    with _pytest.raises(browser.BrowserError):                   # a new value naming no connection: refused
        browser.set_profile({"exit": "nowhere"}, "shop")


def test_exits_come_back_and_resume_the_turns_that_asked(mx, monkeypatch):
    from maxxing.browser import exits
    from maxxing.sessions import service, store
    sent = []
    monkeypatch.setattr(service, "send_message", lambda sid, text, *a, **k: sent.append(sid))
    monkeypatch.setattr(store, "read", lambda sid: {"id": sid, "state": "idle"})
    e = {"id": "phone", "name": "Phone"}
    exits.wait_down("sess01", f"topic:{T}", e, {"id": "shop", "name": "Shop"})
    exits.wait_down("sess02", f"topic:{T}", e, {"id": "shop", "name": "Shop"})
    exits.set_resume("sess01")
    exits._resume_waiters("phone")
    assert sent == ["sess01"] and exits._waiters() == []


def test_a_turn_still_running_when_its_exit_comes_back_gets_its_go_on_message_queued(mx, monkeypatch):
    """Go on when it is back, while the turn that stopped is still running: the message is queued, not dropped."""
    from maxxing.browser import exits
    from maxxing.sessions import service, store
    sent = []
    monkeypatch.setattr(service, "send_message", lambda sid, text, *a, **k: sent.append(sid))
    monkeypatch.setattr(store, "read", lambda sid: {"id": sid, "state": "running"})
    exits.wait_down("sess01", f"topic:{T}", {"id": "phone", "name": "Phone"}, {"id": "shop", "name": "Shop"})
    exits.set_resume("sess01")
    exits._resume_waiters("phone")
    assert sent == ["sess01"] and exits._waiters() == []


def test_the_session_list_reads_the_turns_waiting_for_an_exit_once(mx, monkeypatch):
    from maxxing.browser import exits
    from maxxing.sessions import service, store
    metas = [store.create(store.new_meta(T, f"s{i}")) for i in range(3)]
    exits.wait_down(metas[1]["id"], f"topic:{T}", {"id": "phone", "name": "Phone"}, {"id": "shop", "name": "Shop"})
    reads = []
    real = exits._waiters
    monkeypatch.setattr(exits, "_waiters", lambda: reads.append(1) or real())
    rows = {s["id"]: s for s in service.list_sessions()}
    assert len(reads) == 1                                     # not once a session
    assert rows[metas[1]["id"]]["browser_exit"]["exit"] == "phone"
    assert rows[metas[0]["id"]]["browser_exit"] is None and rows[metas[2]["id"]]["browser_exit"] is None
    assert service.get_session(metas[1]["id"])["browser_exit"]["exit"] == "phone"


def test_too_many_profiles_put_the_oldest_unused_one_to_sleep(mx, monkeypatch):
    from maxxing import browser
    from maxxing.browser import pool as pool_mod
    browser.set_settings({"max_active_profiles": 2})
    for n in ("A", "B", "C"):
        browser.set_profile({"name": n})
    p = pool_mod.Pool()
    stopped = []

    async def stop(pid, why):
        stopped.append(pid)
        p.browsers.pop(pid, None)
    monkeypatch.setattr(p, "_stop_locked", stop)
    for pid, used in (("a", 10), ("b", 20)):
        b = p.browsers[pid] = pool_mod.Browser(browser.profile(pid), p.tabs(pid))
        b.state, b.last_use = "running", used
    asyncio.run(p._make_room("c"))
    assert stopped == ["a"]
    p.browsers["a"] = b = pool_mod.Browser(browser.profile("a"), p.tabs("a"))
    b.state = "running"
    b.turns["s"] = pool_mod.Turn("s", f"topic:{T}")
    p.browsers["b"].control = {"tab": "x", "vid": 1, "at": time.time()}
    with pytest.raises(browser.BrowserError) as err:
        asyncio.run(p._make_room("c"))
    assert err.value.code == "too_many_profiles"


# ---- the live view's pace ------------------------------------------------------------------------------------------
def test_a_card_picture_of_a_watched_page_is_its_live_picture():
    """A clipped screenshot rescales the page for a moment: the live view would show it small every time a card
    refreshes. A page someone watches gives its last live picture instead; one nobody watches is captured."""
    from maxxing.browser import live

    class FakeCdp:
        def __init__(self):
            self.calls = []

        async def call(self, method, params=None, session=None, timeout=30.0):
            self.calls.append(method)
            if method == "Page.captureScreenshot":
                return {"data": base64.b64encode(b"shot").decode()}
            return {}

    async def run():
        w = live.Watcher(None, "", lambda: None)
        w.cdp = FakeCdp()
        w.sessions = {"t1": "s1", "t2": "s2"}
        w.pages = {"t1": {"url": "https://example.com/"}, "t2": {"url": "https://example.org/"}}
        sc = w.screen("me")
        sc.viewers = {1: lambda b: None}
        sc.casting, sc.frame, sc.frame_of = "t1", b"live", "t1"
        assert await w.picture(tid="t1") == b"live"
        assert "Page.captureScreenshot" not in w.cdp.calls
        assert await w.picture(tid="t2") == b"shot"            # not the one watched
        sc.frame_of = "t2"                                       # a picture of the tab shown before
        assert await w.picture(tid="t1") == b"shot"
    asyncio.run(run())


def test_pictures_flow_while_every_viewer_has_room_and_wait_for_the_slowest():
    """Chromium makes the next picture only after our ack. We ack at once while every viewer has fewer than INFLIGHT
    pictures on their way (a far viewer gets several per round trip); a viewer at its limit holds the next ack until
    it confirms one, and gets no picture meanwhile. Pictures that queue lower the quality ("auto"); distance alone
    (the fastest round trip) does not."""
    from maxxing.browser import live

    class FakeCdp:
        def __init__(self):
            self.sent = []

        async def send_nowait(self, method, params=None, session=None):
            self.sent.append((method, (params or {}).get("sessionId")))

        async def call(self, method, params=None, session=None, timeout=30.0):
            self.sent.append((method, params))
            return {}

    async def run():
        w = live.Watcher(None, "", lambda: None)
        w.cdp = FakeCdp()
        sc = w.screen("me")
        sc.front = sc.casting = "T1"
        w.sessions["T1"] = "S1"
        got = {1: 0, 2: 0}

        def sender(vid):
            async def send(data):
                got[vid] += 1
            return send
        await w.watch(1, "me", sender(1))
        await w.watch(2, "me", sender(2))
        acks = lambda: [x for x in w.cdp.sent if x[0] == "Page.screencastFrameAck"]
        for n in range(live.INFLIGHT):
            await w._frame("S1", {"sessionId": 10 + n, "data": "aGk=", "metadata": {}})
        assert got == {1: live.INFLIGHT, 2: live.INFLIGHT}
        assert [a[1] for a in acks()] == [10, 11]                 # the third one waits: no room left
        w.delivered(1, 2, 0.30)
        await asyncio.sleep(0)
        assert len(acks()) == 2                                    # viewer 2 is still full
        w.delivered(2, 2, 0.31)
        await asyncio.sleep(0.01)
        assert [a[1] for a in acks()] == [10, 11, 12]
        await w._frame("S1", {"sessionId": 13, "data": "aGk=", "metadata": {}})
        assert got == {1: live.INFLIGHT + 1, 2: live.INFLIGHT + 1}
        # far but flowing (0.3 s each, never more): the quality does not go down (it may go up)
        sc.adapted = 0
        q = sc.q
        w.delivered(1, 2, 0.30)
        assert sc.q >= q
        # queueing (round trips much above the fastest one): it goes down
        sc.adapted = 0
        q = sc.q
        w.delivered(2, 2, 3.0)
        assert sc.q == q - live.Q_STEP and sc.want()[0] == sc.q
        await w.unwatch(1)
        await w.unwatch(2)
        assert w.watched() is False
    asyncio.run(run())

def test_tailscale_names_the_devices_online_but_not_approved_as_exit(monkeypatch):
    """A phone with "Run as exit node" on is no exit until approved in the Tailscale console: the wizard says so."""
    from maxxing.browser import exits
    st = {"BackendState": "Running", "Self": {"UserID": 1}, "User": {"1": {"LoginName": "me@example.com"}},
          "Peer": {"a": {"HostName": "localhost", "OS": "iOS", "Online": True, "TailscaleIPs": ["100.1.1.1"]},
                   "b": {"HostName": "box", "OS": "linux", "Online": True, "TailscaleIPs": ["100.1.1.2"]},
                   "c": {"HostName": "pixel", "OS": "android", "Online": True, "ExitNodeOption": True,
                         "TailscaleIPs": ["100.1.1.3"]}}}
    monkeypatch.setattr(exits, "tailscale_bins", lambda: ("tailscaled", "tailscale"))
    monkeypatch.setattr(exits.Tailscale, "ensure", classmethod(lambda cls, e: 0))
    monkeypatch.setattr(exits.Tailscale, "cli", classmethod(
        lambda cls, eid, *a, timeout=20: subprocess.CompletedProcess(a, 0, json.dumps(st), "")))
    out = exits.Tailscale.status({"id": "phone"})
    assert out["state"] == "no_node"
    assert out["unapproved"] == [{"name": "localhost", "os": "iOS"}]
    assert [n["name"] for n in out["nodes"]] == ["pixel"]


def test_the_unit_script_sets_its_own_home():
    """A launcher's --setenv=HOME (a wrapper) wins over the unit's Environment=: in a read-only HOME, Chromium's crash
    handler stops it at once. The unit script sets HOME itself (not in direct mode, where MX_RUN is the home)."""
    from maxxing.browser import unit
    sh = unit.HOST_SH.read_text()
    assert '[ -z "$MX_RUN" ] && export HOME=/tmp' in sh
    assert sh.index("export HOME=/tmp") < sh.index("exec ")


def test_the_address_bar_searches_what_is_not_an_address():
    from maxxing.browser import rules
    assert rules.address("example.com") == "https://example.com"
    assert rules.address("fr.wikipedia.org/wiki/Paris") == "https://fr.wikipedia.org/wiki/Paris"
    assert rules.address("https://shop.example.com/a?b=1") == "https://shop.example.com/a?b=1"
    assert rules.address("about:blank") == "about:blank"
    assert rules.address("chat gpt") == "https://www.google.com/search?q=chat+gpt"
    assert rules.address("météo paris") == "https://www.google.com/search?q=m%C3%A9t%C3%A9o+paris"
    assert rules.address("python") == "https://www.google.com/search?q=python"
    assert rules.address("  ") == ""
    assert rules.address("chat gpt", "duckduckgo") == "https://duckduckgo.com/?q=chat+gpt"
    assert rules.address("chat gpt", "bing") == "https://www.bing.com/search?q=chat+gpt"
    from maxxing import browser
    assert browser.clean_settings({})["search"] == "google"
    assert browser.clean_settings({"search": "bing"})["search"] == "bing"
    with pytest.raises(browser.BrowserError):
        browser.clean_settings({"search": "altavista"}, strict=True)


def test_files_reach_a_page_only_from_the_uploads_folder():
    """DOM.setFileInputFiles stays refused, except for files copied into a profile's uploads folder."""
    import json
    from maxxing.browser import rules

    def why(files):
        return rules.check_command(json.dumps({"id": 1, "method": "DOM.setFileInputFiles",
                                               "params": {"files": files, "backendNodeId": 3}}))[0]
    assert why(["/mxrun/uploads/ab12/cv.pdf"]) is None
    for bad in (["/etc/passwd"], ["/mxrun/uploads/../cdp.sock"], ["/mxprofile/Default/Cookies"], [],
                ["/mxrun/uploads/a/x.pdf", "/root/.ssh/id_ed25519"]):
        assert why(bad), bad
    assert rules.check_command(json.dumps({"id": 2, "method": "Page.setInterceptFileChooserDialog",
                                           "params": {"enabled": True}}))[0] is None


def test_claude_gives_a_page_only_files_of_its_folder(tmp_path, monkeypatch):
    from maxxing import browser, config
    from maxxing.browser import pool as pool_mod
    monkeypatch.setenv("MAXXING_BROWSER_LAUNCH", "direct")
    ws = tmp_path / "ws"
    topic = ws / "projects" / "acme" / "topics" / "blog"
    (topic / "attachments").mkdir(parents=True)
    (topic / "attachments" / "cv.pdf").write_bytes(b"%PDF-1.4")
    (ws / "projects" / "acme" / "topics" / "other").mkdir(parents=True)
    (ws / "projects" / "acme" / "topics" / "other" / "secret.txt").write_text("no")
    monkeypatch.setattr(config, "workspace", lambda: ws)

    class B:
        run = tmp_path / "run" / "main"
    out = pool_mod.claude_file(B(), "projects/acme/topics/blog", "attachments/cv.pdf")
    assert out.startswith(str(B.run / "uploads")) and Path(out).read_bytes() == b"%PDF-1.4"
    assert pool_mod.claude_file(B(), "projects/acme/topics/blog/agents/writer", str(topic / "attachments" / "cv.pdf"))
    for bad in ("../other/secret.txt", str(ws / "projects/acme/topics/other/secret.txt"), "/etc/passwd", "nope.pdf"):
        with pytest.raises(browser.BrowserError):
            pool_mod.claude_file(B(), "projects/acme/topics/blog", bad)


def test_a_link_loop_or_a_nul_byte_in_a_given_path_is_a_tool_error(tmp_path, monkeypatch):
    """upload_file: a link that points to itself or a NUL byte in a path is a clear refusal (BrowserError, a tool
    error), never an exception that fails the whole call."""
    from maxxing import browser, config
    from maxxing.browser import pool as pool_mod
    monkeypatch.setenv("MAXXING_BROWSER_LAUNCH", "direct")
    ws = tmp_path / "ws"
    topic = ws / "projects" / "acme" / "topics" / "blog"
    topic.mkdir(parents=True)
    (topic / "loop").symlink_to(topic / "loop")
    monkeypatch.setattr(config, "workspace", lambda: ws)

    class B:
        run = tmp_path / "run" / "main"
    for bad in ("loop", "a\x00b.pdf"):
        with pytest.raises(browser.BrowserError):
            pool_mod.claude_file(B(), "projects/acme/topics/blog", bad)


def test_a_folder_swapped_for_a_link_never_carries_an_outside_file_to_a_page(tmp_path, monkeypatch):
    import io
    import threading
    from maxxing import browser, config
    from maxxing.browser import pool as pool_mod
    monkeypatch.setenv("MAXXING_BROWSER_LAUNCH", "direct")
    ws = tmp_path / "ws"
    topic = ws / "projects" / "acme" / "topics" / "blog"
    (topic / "real").mkdir(parents=True)
    (topic / "real" / "f.txt").write_text("inside")
    (tmp_path / "outside").mkdir()
    (tmp_path / "outside" / "f.txt").write_text("SECRET")
    monkeypatch.setattr(config, "workspace", lambda: ws)

    class B:
        run = tmp_path / "run" / "main"
    d, real, stop = topic / "d", topic / "real", threading.Event()

    def swap():                         # the folder of the path, then a link to elsewhere, then the folder again
        while not stop.is_set():
            os.rename(d, real)
            os.symlink(tmp_path / "outside", d)
            os.unlink(d)
            os.rename(real, d)
    os.rename(real, d)
    t = threading.Thread(target=swap)
    t.start()
    leaked = 0
    try:
        for _ in range(3000):
            try:
                out = pool_mod.claude_file(B(), "projects/acme/topics/blog", "d/f.txt")
            except browser.BrowserError:
                continue
            leaked += Path(out).read_text() == "SECRET"
    finally:
        stop.set()
        t.join()
    assert leaked == 0
    monkeypatch.setattr(pool_mod, "UPLOAD_MAX", 10)       # a file that grew after the size check: never copied whole
    with pytest.raises(browser.BrowserError) as e:
        pool_mod.stage(B(), "big.bin", src=io.BytesIO(b"x" * 11))
    assert e.value.status == 413
    assert not any(f.is_file() and f.name == "big.bin" for f in (B.run / "uploads").rglob("*"))


def test_an_agent_uses_its_project_profile_unless_it_chooses_another(client, topic, mx):
    from maxxing import agents, browser
    _agent(client)
    client.put("/api/settings", json={"browser_feature": True})
    assert client.put("/api/browser/profiles/main", json={"on_exit_down": "vps"}).status_code == 200
    r = client.put("/api/browser/owner", json={"path": A, "enabled": True}).json()
    assert r["enabled"] and browser.active_for(A)[1]["id"] == "acme" and browser.profile("acme")["on_exit_down"] == "vps"
    assert r["sites"] is None                                                  # a free agent: any public site
    assert client.put("/api/browser/owner", json={"path": A, "profile": "main"}).json()["profile"] == "main"
    r = client.put("/api/browser/owner", json={"path": A, "inherit": ["profile"]}).json()
    assert r["profile"] == "acme" and [p["id"] for p in browser.profiles()] == ["main", "acme"]
    assert client.put("/api/browser/owner", json={"path": T, "inherit": ["profile"]}).status_code == 400
    agents.update(A, {"browser": {"profile": "main"}})       # its manager's change card
    assert browser.resolve(A)["profile"] == "main" and browser.active_for(A)[1]["id"] == "main"

def test_a_profile_picture_is_empty_while_it_sleeps(client, mx):
    """The agent panel's card never starts a browser to draw it."""
    client.put("/api/settings", json={"browser_feature": True})
    assert client.get("/api/browser/profiles/main/picture").status_code == 204
    assert client.get("/api/browser/profiles/nope/picture").status_code == 404
    assert client.post("/api/browser/profiles/main/files", files={"files": ("a.txt", b"x")}).status_code == 409


def test_an_unchanged_picture_is_not_sent_again(client, mx, monkeypatch):
    from maxxing.browser import pool as pool_mod
    client.put("/api/settings", json={"browser_feature": True})
    shot = {"data": b"\xff\xd8jpeg-1"}

    async def thumb(pid, nav, width=480):
        return shot["data"]
    monkeypatch.setattr(pool_mod.pool(), "thumb", thumb)
    r = client.get("/api/browser/profiles/main/picture")
    assert r.status_code == 200 and r.content == shot["data"] and r.headers["etag"]
    again = client.get("/api/browser/profiles/main/picture", headers={"If-None-Match": r.headers["etag"]})
    assert again.status_code == 304 and not again.content and again.headers["etag"] == r.headers["etag"]
    shot["data"] = b"\xff\xd8jpeg-2"
    moved = client.get("/api/browser/profiles/main/picture", headers={"If-None-Match": r.headers["etag"]})
    assert moved.status_code == 200 and moved.content == shot["data"]


# ---- navigators ----------------------------------------------------------------------------------------------------
def test_the_person_has_one_navigator_on_any_profile(mx):
    """"me" always exists (on main); it moves to another profile; a profile deleted sends it back to main."""
    from maxxing import browser
    from maxxing.browser import navs
    assert [n["id"] for n in navs.person()] == ["me"] and navs.profile_of("me") == "main"
    browser.set_profile({"name": "Shop"})
    row, old = navs.update("me", profile="shop")
    assert old == "main" and row["profile"] == "shop" and navs.profile_of("me") == "shop"
    navs.on_profile_deleted("shop")
    assert navs.profile_of("me") == "main"
    assert navs.get_person("me-2") is None
    assert navs.valid("agent:projects/acme/topics/blog/agents/writer") and navs.valid("session:abcdef12")
    assert not navs.valid("agent:../x y") and not navs.valid("you")
    assert navs.of_turn("s1", f"topic:{T}") == "session:s1"
    assert navs.of_turn("s1", "agent:projects/acme/topics/blog/agents/writer") == "agent:projects/acme/topics/blog/agents/writer"

def test_a_tab_belongs_to_the_navigator_that_opened_it(mx):
    """A claimed page lands in the claim's navigator; a popup in its opener's; an unknown one in the person's first;
    a tab woken up keeps its key; old saved tabs learn their navigator from who opened them."""
    from maxxing.browser.tabs import Tabs, _clean
    t = Tabs("main")
    c = t.claim({"kind": "session", "sid": "s1"}, "session:s1")
    assert t.resolve({"targetId": "p1", "type": "page", "url": "about:blank"})["nav"] == "session:s1"
    t.unclaim(c)
    assert t.resolve({"targetId": "p2", "type": "page", "url": "https://a.example/", "openerId": "p1"})["nav"] == "session:s1"
    assert t.resolve({"targetId": "p3", "type": "page", "url": "https://b.example/"})["nav"] == "me"
    t.assign("p3", {"kind": "agent", "path": "projects/acme/topics/blog/agents/writer"}, "agent:projects/acme/topics/blog/agents/writer")
    assert t.nav_of("p3") == "agent:projects/acme/topics/blog/agents/writer" and [x["key"] for x in t.of_nav("session:s1")] == [t.of_target("p1")["key"],
                                                                                          t.of_target("p2")["key"]]
    t.gone("p2", keep=True)
    key = next(x["key"] for x in t.asleep("session:s1"))
    t.resolve({"targetId": "p4", "type": "page", "url": "https://a.example/", "openerId": "p1"})
    t.assign("p4", {"kind": "session", "sid": "s1"}, "session:s1", key)
    assert t.of_target("p4")["key"] == key and not t.asleep("session:s1")
    assert _clean({"key": "k", "url": "https://x/", "by": {"kind": "agent", "path": "projects/acme/topics/blog/agents/w"}})["nav"] \
        == "agent:projects/acme/topics/blog/agents/w"
    moved = t.take([key])
    other = Tabs("shop")
    other.put(moved)
    assert other.asleep("session:s1")[0]["key"] == key and key not in t.items


def test_new_tabs_are_made_one_at_a_time_in_their_navigator(mx):
    """pool.create holds the profile's lock: the page Chromium announces is the one asked for, in its navigator,
    even when the answer comes before the announcement."""
    from maxxing.browser import pool as pool_mod
    p, b = _browser()

    class FakeWatcher:
        n = 0

        async def open_tab(self, url, nav):
            FakeWatcher.n += 1
            await asyncio.sleep(0.01)
            return f"new{FakeWatcher.n}"
    b.watcher = FakeWatcher()

    async def run():
        a, c = await asyncio.gather(p.create(b, {"kind": "agent", "path": "projects/acme/topics/blog/agents/w"}, "",
                                             "agent:projects/acme/topics/blog/agents/w"),
                                    p.create(b, {"kind": "you"}, "https://a.example/", "me"))
        assert b.tabs.nav_of(a) == "agent:projects/acme/topics/blog/agents/w" and b.tabs.nav_of(c) == "me"
        assert b.tabs.claims == []
    asyncio.run(run())
    assert pool_mod.Turn("s9", "agent:projects/acme/topics/blog/agents/w").nav == "agent:projects/acme/topics/blog/agents/w"


def test_a_tab_woken_up_twice_keeps_one_page(mx):
    """A double click on a sleeping tab: the second wake reuses the page of the first (pool.create rechecks under its
    lock), and a page claimed for a tab that already has one stays a tab of its own - closing the first page never
    takes the tab of the second."""
    from maxxing.browser.tabs import Tabs
    by = {"kind": "you"}
    sleeping = {"key": "k1", "url": "https://a.example/", "title": "", "by": by, "nav": "me", "at": 1.0, "used": 1.0}
    t = Tabs("main")
    t.put([dict(sleeping)])
    for tid in ("T1", "T2"):                                  # what two pool.create(key=k1) in a row did
        c = t.claim(by, "me", "k1")
        t.resolve({"targetId": tid, "type": "page", "url": "https://a.example/"})
        t.unclaim(c)
        t.assign(tid, by, "me", "k1")
    assert t.of_target("T1")["key"] == "k1" and t.of_target("T2")["key"] != "k1"
    t.gone("T1")
    assert t.of_target("T2") is not None

    p, b = _browser()
    b.tabs.put([dict(sleeping)])

    class FakeWatcher:
        n = 0

        async def open_tab(self, url, nav):
            FakeWatcher.n += 1
            await asyncio.sleep(0.01)
            return f"new{FakeWatcher.n}"
    b.watcher = FakeWatcher()

    async def run():
        return await asyncio.gather(p.create(b, by, "https://a.example/", "me", key="k1"),
                                    p.create(b, by, "https://a.example/", "me", key="k1"))
    a, c = asyncio.run(run())
    assert a == c == "new1" and FakeWatcher.n == 1 and b.tabs.items["k1"]["target"] == "new1"


def test_a_navigator_id_names_an_agent_folder_or_nothing():
    from maxxing.browser import navs
    assert navs.valid("agent:projects/acme/topics/blog/agents/writer") and navs.valid("me") and not navs.valid("me-2")
    for bad in ("agent:projects/../topics/x/agents/y", "agent:projects/a/topics/b/agents/..",
                "agent:projects/a/topics/b", "agent:projects/a/topics/b/agents/w/x", "me-x", "session:a b"):
        assert not navs.valid(bad), bad


def test_the_api_moves_the_person_navigator(client, mx):
    from maxxing import browser
    from maxxing.browser import pool as pool_mod
    st = client.get("/api/browser").json()
    assert [n["id"] for n in st["navigators"] if n["kind"] == "person"] == ["me"]
    assert client.post("/api/browser/navigators", json={}).status_code in (404, 405)   # no second one
    assert client.put("/api/browser/navigators/me", json={"profile": "nope"}).status_code == 404
    pool_mod.pool().tabs("main").claim({"kind": "you"}, "me")
    pool_mod.pool().tabs("main").resolve({"targetId": "x1", "type": "page", "url": "https://a.example/"})
    pool_mod.pool().tabs("main").gone("x1", keep=True)
    browser.set_profile({"name": "Shop"})
    assert client.put("/api/browser/navigators/me", json={"profile": "shop"}).status_code == 200
    assert pool_mod.pool().tabs("shop").asleep("me") and not pool_mod.pool().tabs("main").of_nav("me")
    assert client.get("/api/browser/profiles/main/picture?nav=../x").status_code == 400
    assert client.get("/api/browser/profiles/main/picture?nav=me-9").status_code == 400   # only one: me


def test_a_session_navigator_is_temporary_and_journaled(client, mx):
    """Its tabs close once the session has had no turn for idle_min; the profile's journal keeps a line."""
    import time as _t
    from maxxing.browser import pool as pool_mod, replays
    tabs = pool_mod.pool().tabs("main")
    tabs.claim({"kind": "session", "sid": "sess01"}, "session:sess01")
    tabs.resolve({"targetId": "x1", "type": "page", "url": "https://a.example/"})
    tabs.gone("x1", keep=True)
    replays.log_action("main", {"at": _t.time() - 60, "session": "sess01", "nav": "session:sess01",
                                "tool": "navigate_page", "args": {"url": "https://a.example/x"}, "ok": True})
    replays.log_action("main", {"at": _t.time(), "session": "sess02", "nav": "agent:" + A, "tool": "click", "ok": True})
    v = client.get("/api/browser/profiles/main").json()
    assert [(r["session"], r["sites"], r["open"]) for r in v["temporary"]] == [("sess01", ["a.example"], True)]
    asyncio.run(pool_mod.pool()._close_sessions())
    assert tabs.of_nav("session:sess01")                   # used just now: kept
    for t in tabs.of_nav("session:sess01"):
        t["used"] = 0
    asyncio.run(pool_mod.pool()._close_sessions())
    assert not tabs.of_nav("session:sess01")
    v = client.get("/api/browser/profiles/main").json()
    assert [(r["session"], r["open"]) for r in v["temporary"]] == [("sess01", False)]


def test_general_and_system_use_the_general_profile(client, mx):
    """The projects general and system have no profile of their own: their sessions use `main` ("General"). A
    profile made for one of them before stays as a profile of its own (no project: it can be deleted)."""
    from maxxing import browser
    from maxxing import config
    s = browser.settings()
    s["profiles"].append({**browser.PROFILE_DEFAULTS, "id": "general", "name": "general", "project": "projects/general"})
    config.update_config(browser=s)                     # as an older version wrote it
    assert any(p["id"] == "general" for p in browser.profiles())
    for project in ("projects/general", "projects/system"):
        assert browser.ensure_project_profile(project) == browser.MAIN
        assert browser.resolve(f"{project}/topics/inbox")["profile"] == browser.MAIN
    assert browser.resolve("projects/acme/topics/blog", create=True)["profile"] not in ("", browser.MAIN)
    assert all(p.get("project") != "projects/general" for p in browser.profiles())


def test_an_infinite_number_in_the_settings_is_refused(mx):
    from maxxing import browser, config
    with pytest.raises(browser.BrowserError) as e:
        browser.set_settings({"max_tabs": float("inf")})      # a raw body {"max_tabs": 1e999}
    assert e.value.status == 400 and e.value.code == "bad_browser"
    config.update_config(browser={"exit_wait_s": float("-inf")})   # written by hand: the default, never a crash
    assert browser.settings()["exit_wait_s"] == browser.DEFAULTS["exit_wait_s"]


def test_profiles_made_at_the_same_time_are_all_kept(mx, monkeypatch):
    from maxxing import browser, config
    real = config.update_config

    def slow(**kw):
        time.sleep(0.05)
        return real(**kw)
    monkeypatch.setattr(config, "update_config", slow)
    ts = [threading.Thread(target=browser.set_profile, args=({"name": f"prof{i}"},)) for i in range(8)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    assert sorted(p["id"] for p in browser.profiles()) == ["main"] + [f"prof{i}" for i in range(8)]


def test_a_json_file_nested_too_deep_reads_as_empty(mx):
    from maxxing import browser, browser_mcp
    from maxxing.browser import exits, navs, turns
    deep = "[" * 100000 + "]" * 100000
    browser.home().mkdir(parents=True, exist_ok=True)
    sid = "0" * 8 + "-0000-0000-0000-" + "0" * 12
    for f in (browser.home() / "deep.json", browser.home() / "waiting.json", browser.home() / "navigators.json",
              turns.turn_file(sid)):
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(deep)
    assert browser_mcp.read(browser.home() / "deep.json") is None
    assert exits._waiters() == [] and turns.read_turn(sid) is None
    assert navs.person()[0]["id"] == navs.ME


def test_turns_waiting_for_an_exit_at_the_same_time_are_all_kept(mx, monkeypatch):
    from maxxing import bus, config
    from maxxing.browser import exits
    real = config.write_json

    def slow(*a, **kw):
        time.sleep(0.05)
        return real(*a, **kw)
    monkeypatch.setattr(config, "write_json", slow)
    monkeypatch.setattr(bus, "invalidate", lambda *a: None)
    monkeypatch.setattr("maxxing.feed.post", lambda *a, **kw: None)
    e, prof = {"id": "phone", "name": "Phone"}, {"id": "main", "name": "Main"}
    ts = [threading.Thread(target=exits.wait_down, args=(f"t{i}", "session:x", e, prof)) for i in range(2)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    assert sorted(w["session"] for w in exits._waiters()) == ["t0", "t1"]


@pytest.mark.parametrize("down", [True, False], ids=["down", "cold"])
def test_connections_through_an_exit_share_one_lookup(mx, monkeypatch, down):
    from maxxing.browser import exits
    rt, calls = exits.Runtime(), []

    def lookup(e):
        calls.append(e["id"])
        time.sleep(0.1)                                   # Tailscale: systemctl, tailscale status
        if down:
            raise exits.ExitDown("the Tailscale exit is not ready")
        return exits.Upstream("socks5", "127.0.0.1", 1080)
    monkeypatch.setattr(rt, "_upstream", lookup)
    out: list = []

    def connect():
        try:
            out.append(rt.upstream({"id": "ts", "type": "tailscale"}))
        except exits.ExitDown as ex:
            out.append(str(ex))
    ts = [threading.Thread(target=connect) for _ in range(30)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    assert len(out) == 30 and len(calls) == 1


def test_a_lone_surrogate_in_a_tool_argument_never_breaks_the_journal(mx):
    from maxxing.browser import replays
    replays.log_action("main", {"at": 1, "tool": "click", "args": replays.summary("click", {"uid": "\ud800"})})
    replays.log_action("main", {"at": 2, "tool": "navigate_page", "args": replays.summary("navigate_page", {"url": "about:\ud800"})})
    got = replays.actions("main")
    assert [e["at"] for e in got] == [2, 1]
    assert got[1]["args"]["uid"] == "?"


def test_a_running_profile_never_waits_behind_another_profile_starting(mx):
    from types import SimpleNamespace
    p, b = _browser()
    b.state = "running"
    b.watcher = SimpleNamespace(cdp=SimpleNamespace(closed=False))

    async def go():
        await p._start_lock.acquire()                  # another profile is starting (up to 30 s)
        try:
            return await asyncio.wait_for(p.ensure("main"), 2)
        finally:
            p._start_lock.release()
    assert asyncio.run(go()) is b


def test_turn_ids_reject_a_trailing_newline():
    from maxxing.browser import replays, turns
    assert turns.SID_RE.match("abcdef")
    assert not turns.SID_RE.match("abcdef\n")
    assert not replays.SID_RE.match("abcdef\n")


def test_a_browser_ask_with_a_bad_timestamp_does_not_break_the_listing(tmp_path, mx):
    from maxxing import browser
    from maxxing.browser import asks
    folder = browser.asks_dir()
    folder.mkdir(parents=True)
    ok = {"id": "a" * 16, "session": "s1", "owner": "web", "at": time.time(), "status": "pending"}
    bad = {**ok, "id": "b" * 16, "at": "yesterday"}
    (folder / f"{ok['id']}.json").write_text(json.dumps(ok))
    (folder / f"{bad['id']}.json").write_text(json.dumps(bad))
    assert [d["id"] for d in asks.pending()] == [ok["id"]]
    asks.scan()
    asks.prime()


def test_a_decision_is_announced_once_even_if_the_scan_runs_in_between(tmp_path, mx, monkeypatch):
    from maxxing import browser
    from maxxing.browser import asks
    folder = browser.asks_dir()
    folder.mkdir(parents=True)
    rid = "0123456789abcdef"
    assert asks.ID_RE.match(rid) and not asks.ID_RE.match(rid + "\n")
    from maxxing import browser_mcp
    browser_mcp.write_atomic(folder / f"{rid}.json", {"id": rid, "status": "pending", "at": time.time(), "owner": "x"})
    asks._seen[rid] = "pending"
    done = []

    def fake_done(d):
        done.append(d["id"])
        if len(done) == 1:
            asks.scan()                                  # the periodic scan runs between the write and the bookkeeping
    monkeypatch.setattr(asks, "_done", fake_done)
    asks.decide(rid, "skip")
    assert done == [rid]


def test_a_request_file_is_parsed_again_only_when_it_changes(mx, monkeypatch):
    from maxxing import browser, browser_mcp
    from maxxing.browser import asks
    folder = browser.asks_dir()
    folder.mkdir(parents=True)
    f = folder / "a1b2c3d4e5f60718.json"
    f.write_text(json.dumps({"id": "a1b2c3d4e5f60718", "status": "pending", "at": 1.0, "img": "x" * 1000, "profile": "main"}))
    reads = []
    real = browser_mcp.read
    monkeypatch.setattr(browser_mcp, "read", lambda p: (reads.append(p), real(p))[1])
    for _ in range(3):
        asks.pending_for_profile("main")
    assert len(reads) == 1
    f.write_text(json.dumps({"id": "a1b2c3d4e5f60718", "status": "done", "at": 1.0}))
    assert not asks.pending() and len(reads) == 2


def test_a_sessions_tabs_sleep_when_its_turn_ends(mx):
    """A page left running by a turn (a 3D render) does not keep the CPU busy: the session's tabs sleep once its turn
    ended TURN_END_SLEEP ago, the person's and those of a navigator someone watches stay awake."""
    p, b = _browser()
    closed = []

    class FakeWatcher:
        def watched(self, nav=None):
            return nav == "session:s2"

        async def close_tab(self, target, sleep=False):
            closed.append((target, sleep))
            b.tabs.gone(target, keep=sleep)
    b.watcher = FakeWatcher()
    for target, by, nav in (("t1", {"kind": "session", "sid": "s1"}, "session:s1"), ("t2", {"kind": "you"}, "me"),
                            ("t3", {"kind": "session", "sid": "s2"}, "session:s2")):
        b.tabs.resolve({"targetId": target, "type": "page", "url": "https://a.example/"})
        b.tabs.assign(target, by, nav)

    async def run():
        assert [await p._sleep_turn_tabs(b, nav) for nav in ("session:s1", "me", "session:s2")] == [True, True, False]
    asyncio.run(run())
    assert closed == [("t1", True)]
    assert [t["nav"] for t in b.tabs.asleep()] == ["session:s1"]


def test_a_sessions_tabs_stay_awake_while_its_next_turn_runs(mx, monkeypatch):
    """Turn 2 started before TURN_END_SLEEP and has not called the browser yet: its pages may be in use."""
    from maxxing.sessions import store
    p, b = _browser()
    closed = []

    class FakeWatcher:
        def watched(self, nav=None):
            return False

        async def close_tab(self, target, sleep=False):
            closed.append(target)
    b.watcher = FakeWatcher()
    b.tabs.resolve({"targetId": "t1", "type": "page", "url": "https://a.example/"})
    b.tabs.assign("t1", {"kind": "session", "sid": "s1"}, "session:s1")
    monkeypatch.setattr(store, "read", lambda sid: {"id": sid, "state": "running"} if sid == "s1" else None)
    assert asyncio.run(p._sleep_turn_tabs(b, "session:s1")) is False and closed == []
    monkeypatch.setattr(store, "read", lambda sid: {"id": sid, "state": "idle"})
    assert asyncio.run(p._sleep_turn_tabs(b, "session:s1")) is True and closed == ["t1"]


def test_old_profile_tabs_sleep_while_the_session_runs_on_another_profile(mx, monkeypatch):
    """The folder moved from profile A to B: the session runs on B, the tabs it left in A sleep all the same."""
    from maxxing.browser import pool
    from maxxing.sessions import store
    p, b = _browser()
    closed = []

    class FakeWatcher:
        def watched(self, nav=None):
            return False

        async def close_tab(self, target, sleep=False):
            closed.append(target)
    b.watcher = FakeWatcher()
    b.tabs.resolve({"targetId": "t1", "type": "page", "url": "https://a.example/"})
    b.tabs.assign("t1", {"kind": "session", "sid": "s1"}, "session:s1")
    monkeypatch.setattr(store, "read", lambda sid: {"id": sid, "state": "running"})
    monkeypatch.setattr(pool, "read_turn", lambda sid: {"owner": "x", "token": "y", "profile": b.pid + "-other"})
    assert asyncio.run(p._sleep_turn_tabs(b, "session:s1")) is True and closed == ["t1"]


def test_a_damaged_journal_line_never_breaks_the_profile_page(mx):
    from maxxing import browser
    from maxxing.browser import replays
    d = browser.actions_dir()
    d.mkdir(parents=True, exist_ok=True)
    ok = json.dumps({"at": 1, "tool": "click", "session": "sess01", "nav": "session:sess01", "args": [1]})
    (d / "main.jsonl").write_bytes(ok.encode() + b'\n{"at": 2, "tool": "x\xc3\n[1, 2]\n"text"\n')   # a torn character, not objects
    assert [e["at"] for e in replays.actions("main", 30)] == [1]
    assert [r["session"] for r in replays.sessions("main")] == ["sess01"]
    (d / "main.jsonl").write_bytes(b'{"at": 0, "tool": "x\xc3\n' + (ok + "\n").encode() * 3000)    # big: compacted
    replays.log_action("main", {"at": 3, "tool": "click"})                                       # never raises
    assert replays.actions("main", 1)[0]["at"] == 3


def test_concurrent_journal_writes_lose_no_line_and_stay_small(mx):
    import threading
    from maxxing import browser
    from maxxing.browser import replays
    pad = "u" * 900                                     # long lines: 500 of them stay above the size limit
    for i in range(700):
        replays.log_action("main", {"at": i, "tool": "click", "page": pad})
    marks: list[str] = []

    def write(k):
        for j in range(150):
            marks.append(f"m{k}x{j}")
            replays.log_action("main", {"at": j, "tool": "click", "session": marks[-1], "page": pad})
    ts = [threading.Thread(target=write, args=(k,)) for k in range(4)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    f = browser.actions_dir() / "main.jsonl"
    lines = f.read_text().splitlines()
    got = {json.loads(ln).get("session") for ln in lines}          # every line whole
    assert not [m for m in marks[-100:] if m not in got]
    assert f.stat().st_size <= 400_000 and not list(f.parent.glob("*.tmp"))


def test_a_reused_command_id_never_lets_the_list_of_tabs_out_unfiltered():
    import asyncio
    from maxxing.browser.view import View
    navs = {"mine": "A", "other": "B"}
    v = View("A", lambda info: navs.get(str(info.get("targetId"))))
    assert v.outgoing({"id": 7, "method": "Target.getTargets"}) is None
    assert v.outgoing({"id": 7, "method": "Target.attachToBrowserTarget"})        # refused: 7 still awaited
    assert v.outgoing({"id": 7, "method": "Runtime.evaluate"})
    assert v.outgoing({"id": "8", "method": "Target.getTargets"})                 # not a number: refused
    answer = {"id": 7, "result": {"targetInfos": [{"targetId": "mine", "type": "page"}, {"targetId": "other", "type": "page"}]}}
    out, _ = asyncio.run(v.incoming(answer))
    assert [i["targetId"] for i in out["result"]["targetInfos"]] == ["mine"]
    assert v.outgoing({"id": 7, "method": "Target.getTargets"}) is None           # answered: free again


def test_network_events_never_carry_the_sites_cookies():
    from maxxing.browser import relay
    ev = {"method": "Network.requestWillBeSentExtraInfo", "sessionId": "s1", "params": {
        "requestId": "1", "headers": {"Cookie": "SID=secret1", "Accept": "*/*"},
        "associatedCookies": [{"blockedReasons": [], "cookie": {"name": "SID", "value": "secret1", "httpOnly": True}}]}}
    out = json.loads(relay.no_cookies(json.dumps(ev)))
    assert "secret1" not in json.dumps(out) and out["params"]["headers"] == {"Accept": "*/*"}
    ev = {"method": "Network.responseReceivedExtraInfo", "params": {"requestId": "1", "headers": {"set-cookie": "SID=secret2"},
                                                                     "headersText": "HTTP/1.1 200\r\nSet-Cookie: SID=secret2"}}
    assert "secret2" not in relay.no_cookies(json.dumps(ev))
    ev = {"method": "Fetch.requestPaused", "params": {"request": {"headers": {"cookie": "a=secret3"}},
                                                       "responseHeaders": [{"name": "Set-Cookie", "value": "b=secret4"}]}}
    assert "secret3" not in (t := relay.no_cookies(json.dumps(ev))) and "secret4" not in t
    ev = {"method": "Audits.issueAdded", "sessionId": "s1", "params": {"issue": {"code": "CookieIssue", "details": {
        "cookieIssueDetails": {"rawCookieLine": "sid=secret5; SameSite=None", "cookie": {"name": "sid", "domain": "bank.example",
                                                                                          "path": "/"},
                               "cookieWarningReasons": [], "cookieExclusionReasons": ["ExcludeSameSiteNoneInsecure"],
                               "operation": "SetCookie"}}}}}
    out = json.loads(relay.no_cookies(json.dumps(ev)))
    issue = out["params"]["issue"]["details"]["cookieIssueDetails"]
    assert "secret5" not in json.dumps(out) and "bank.example" not in json.dumps(out)
    assert issue["cookieExclusionReasons"] == ["ExcludeSameSiteNoneInsecure"]     # the issue itself still reaches the tools
    other = json.dumps({"method": "Page.frameNavigated", "params": {"frame": {"url": "https://a/?cookie=1"}}})
    assert relay.no_cookies(other) == other


def test_a_refused_address_of_another_scheme_is_logged_without_its_credentials():
    from maxxing.browser import replays
    assert replays.page("ftp://u:SECRETPW@h/x") == "ftp:"
    assert replays.summary("navigate_page", {"url": "javascript:fetch('https://x/?k=SECRET2')"}) == {"url": "javascript:"}
    assert replays.page("about:blank") == "about:blank" and replays.page("chrome://newtab/") == "chrome://newtab/"
    assert replays.page("https://u:p@a.example/x?t=1") == "https://a.example/x"


def test_cookie_headers_in_capitals_are_dropped_too():
    from maxxing.browser import relay
    ev = {"method": "Fetch.requestPaused", "params": {"responseHeaders": [{"name": "SET-COOKIE", "value": "sid=SECRET1"}]}}
    assert "SECRET1" not in relay.cookies_out(json.dumps(ev))
    ev = {"method": "Network.responseReceivedExtraInfo", "params": {"headers": {"SET-COOKIE": "sid=SECRET2"}}}
    assert "SECRET2" not in relay.cookies_out(json.dumps(ev))
    ev = {"method": "Network.webSocketWillSendHandshakeRequest", "params": {"request": {"headers": {"COOKIE": "a=SECRET3"}}}}
    assert "SECRET3" not in relay.cookies_out(json.dumps(ev))
    other = json.dumps({"method": "Page.screencastFrame", "params": {"data": "AAAA"}})
    assert relay.cookies_out(other) == other


def test_a_link_planted_in_place_of_the_uploads_folder_is_never_followed(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from maxxing.browser import pool as pool_mod, unit
    monkeypatch.delenv("MAXXING_BROWSER_LAUNCH", raising=False)
    monkeypatch.setattr(unit, "user_ids", lambda: (os.geteuid(), os.getegid()))
    run = tmp_path / "run" / "main"
    run.mkdir(parents=True)
    victim = tmp_path / "victim"
    victim.mkdir()
    os.chmod(victim, 0o755)
    (run / "uploads").symlink_to(victim)                     # what the browser's user could do in its run folder
    out = pool_mod.stage(SimpleNamespace(run=run), "a.txt", b"hello")
    assert not list(victim.iterdir()) and (victim.stat().st_mode & 0o777) == 0o755
    assert not (run / "uploads").is_symlink() and out.startswith("/mxrun/uploads/")
    assert (run / "uploads" / out.split("/")[3] / "a.txt").read_bytes() == b"hello"


def test_two_callers_at_once_attach_to_a_page_once():
    """The screencast starting and a mouse move at the same moment: one DevTools session, not two (the pictures would
    go to the session nobody reads)."""
    from maxxing.browser import live

    class FakeCdp:
        def __init__(self):
            self.attached = 0

        async def call(self, method, params=None, session=None, timeout=30.0):
            if method == "Target.attachToTarget":
                self.attached += 1
                await asyncio.sleep(0.05)
                return {"sessionId": f"s{self.attached}"}
            return {}

    async def run():
        w = live.Watcher(None, "", lambda: None)
        w.cdp = FakeCdp()
        assert await asyncio.gather(w._session("t1"), w._session("t1")) == ["s1", "s1"]
        assert w.cdp.attached == 1 and w.sessions == {"t1": "s1"} and not w._attaching
        assert await w._session("t1") == "s1" and w.cdp.attached == 1
    asyncio.run(run())


def test_a_dialog_answer_that_fails_leaves_the_dialog_to_answer():
    """Answering an alert / confirm times out: the dialog stays shown (the page still waits for an answer)."""
    from maxxing.browser import live

    class FakeCdp:
        fail: BaseException | None = asyncio.TimeoutError()

        async def call(self, method, params=None, session=None, timeout=30.0):
            if method == "Page.handleJavaScriptDialog" and self.fail:
                raise self.fail
            return {}

    async def run():
        w = live.Watcher(None, "")
        w.cdp, w.sessions = FakeCdp(), {"t1": "s1"}
        w.dialogs["t1"] = {"type": "confirm", "message": "Sure?", "default": ""}
        with pytest.raises(asyncio.TimeoutError):
            await w._answer_dialog(w.nav_of("t1"), {"accept": True})
        assert "t1" in w.dialogs
        w.cdp.fail = RuntimeError("No dialog is showing")                 # closed meanwhile: forgotten
        await w._answer_dialog(w.nav_of("t1"), {"accept": True})
        assert "t1" not in w.dialogs
    asyncio.run(run())


def test_a_page_enable_that_fails_is_attached_again_next_time():
    """Page.enable times out: the page is not kept half attached (no dialogs, no file chooser) for ever."""
    from maxxing.browser import live

    class FakeCdp:
        def __init__(self):
            self.calls, self.n = [], 0

        async def call(self, method, params=None, session=None, timeout=30.0):
            self.calls.append(method)
            if method == "Target.attachToTarget":
                self.n += 1
                return {"sessionId": f"S{self.n}"}
            if method == "Page.enable" and self.calls.count("Page.enable") == 1:
                raise asyncio.TimeoutError()
            return {}

    async def run():
        w = live.Watcher(None, "")
        w.cdp = FakeCdp()
        with pytest.raises(asyncio.TimeoutError):
            await w._session("T")
        assert "T" not in w.sessions and "Target.detachFromTarget" in w.cdp.calls
        assert await w._session("T") == "S2" and w.sessions == {"T": "S2"}
        assert w.cdp.calls.count("Page.enable") == 2
    asyncio.run(run())


def test_a_page_closed_while_it_is_attached_leaves_no_session():
    from maxxing.browser import live

    class FakeCdp:
        def __init__(self):
            self.calls, self.go = [], asyncio.Event()

        async def call(self, method, params=None, session=None, timeout=30.0):
            self.calls.append(method)
            if method == "Target.attachToTarget":
                await self.go.wait()
                return {"sessionId": "S1"}
            return {}

    async def run():
        w = live.Watcher(None, "")
        w.cdp = FakeCdp()
        w.pages["T"] = {"url": "https://a.example.com/", "title": "", "at": 1.0}
        job = asyncio.ensure_future(w._session("T"))
        await asyncio.sleep(0)
        await w._event({"method": "Target.targetDestroyed", "params": {"targetId": "T"}})
        w.cdp.go.set()
        with pytest.raises(RuntimeError):
            await job
        assert w.sessions == {} and "Target.detachFromTarget" in w.cdp.calls and "Page.enable" not in w.cdp.calls
        assert not w._gone_attaching
    asyncio.run(run())


def test_a_damaged_tab_in_the_tabs_file_does_not_lose_the_others(mx):
    import json
    from maxxing.browser.tabs import Tabs
    t = Tabs("main")
    t.file().parent.mkdir(parents=True, exist_ok=True)
    tab = lambda key, at: {"key": key, "url": f"https://{key}.example.com/", "title": key, "at": at, "used": at}
    t.file().write_text(json.dumps({"tabs": [tab("aaa", 1.0), tab("bbb", "hier"), tab("ccc", [1]), tab("ddd", 2.0)]}))
    t.load()
    assert {x["key"] for x in t.ordered()} == {"aaa", "bbb", "ccc", "ddd"}
    assert all(isinstance(x["at"], float) and isinstance(x["used"], float) for x in t.ordered())


def test_an_accented_domain_of_a_sandboxed_agent_is_recognised():
    """bücher.de is stored in punycode: the address as typed (Unicode) is one of the agent's domains; faß.de is stored
    as Chromium writes it (xn--fa-hia.de, not fass.de)."""
    from maxxing.browser import rules
    sites = [rules.clean_site("bücher.de")]
    assert sites == ["xn--bcher-kva.de"]
    assert rules.page_refusal("https://www.bücher.de/", sites) is None
    assert rules.off_domains("https://www.bücher.de/", sites) is None
    assert rules.page_refusal("https://www.xn--bcher-kva.de/", sites) is None
    assert rules.page_refusal("https://bucher.de/", sites) is not None
    assert rules.clean_site("faß.de") == "xn--fa-hia.de"
    assert rules.page_refusal("https://faß.de/", [rules.clean_site("faß.de")]) is None


def test_dot_folders_are_not_projects_nor_topics(mx):
    from maxxing import browser, cli
    for p in ("projects/..", "projects/.", "projects/../topics/x", "projects/acme/topics/..", "projects/./topics/."):
        assert browser.owner_of(p) is None, p
    assert browser.project_of("projects/../x") is None and browser.topic_of("projects/acme/topics/../x") is None
    assert browser.owner_of("projects/acme") == "project:projects/acme" and browser.owner_of("projects/.a") == "project:projects/.a"
    for args in (["browser", "set", "..", "off"], ["browser", "show", ".."]):
        try:
            rc = cli.main(args)
        except SystemExit as e:
            rc = e.code
        assert rc not in (0, None), args


def test_cli_takes_the_full_folder_as_its_help_says(mx, capsys):
    from maxxing import cli
    (mx["ws"] / T).mkdir(parents=True)
    assert cli.main(["browser", "show", str(mx["ws"] / "projects/acme")]) == 0
    assert cli.main(["browser", "set", str(mx["ws"] / T) + "/", "on"]) == 0
    try:
        rc = cli.main(["browser", "show", str(mx["tmp"] / "elsewhere/projects/acme")])
    except SystemExit as e:
        rc = e.code
    assert rc not in (0, None)


class _MuteWs:
    """A browser socket that answers nothing unless told to (`answer`), and can fail on send."""

    def __init__(self, fail_send: bool = False) -> None:
        self.sent: list[dict] = []
        self.fail_send = fail_send
        self._in: asyncio.Queue = asyncio.Queue()

    async def send(self, raw: str) -> None:
        if self.fail_send:
            raise ConnectionError("send failed")
        self.sent.append(json.loads(raw))

    def answer(self, m: dict) -> None:
        self._in.put_nowait(json.dumps(m))

    def __aiter__(self):
        return self

    async def __anext__(self):
        return await self._in.get()

    async def close(self) -> None:
        pass


def test_a_cdp_call_that_never_gets_its_answer_leaves_nothing_behind():
    from maxxing.browser import relay

    async def go():
        cdp = relay.Cdp(_MuteWs())
        for _ in range(100):
            with pytest.raises(asyncio.TimeoutError):
                await cdp.call("Page.enable", timeout=0.001)
        t = asyncio.create_task(cdp.call("Page.enable"))
        await asyncio.sleep(0.01)
        t.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await t
        bad = relay.Cdp(_MuteWs(fail_send=True))
        with pytest.raises(ConnectionError):
            await bad.call("Page.enable")
        try:
            assert len(cdp._wait) == 0 and len(bad._wait) == 0
        finally:
            await cdp.close()
            await bad.close()
    asyncio.run(go())


def test_the_answer_to_a_fire_and_forget_command_is_not_an_event():
    from maxxing.browser import relay
    seen: list[dict] = []

    async def go():
        ws = _MuteWs()
        cdp = relay.Cdp(ws, seen.append)
        await cdp.send_nowait("Input.dispatchMouseEvent", {"type": "mouseMoved", "x": 1, "y": 1})
        ws.answer({"id": ws.sent[-1]["id"], "result": {}})
        ws.answer({"method": "Page.frameNavigated", "params": {}})
        await asyncio.sleep(0.05)
        await cdp.close()
    asyncio.run(go())
    assert [m.get("method") for m in seen] == ["Page.frameNavigated"]


def test_without_a_unit_the_browser_starts_and_sets_its_own_downloads(mx, monkeypatch):
    """Issue #263: in direct mode the start path sends Browser.setDownloadBehavior through the real command rules,
    which refuse it to every client: the server's own call goes out, the same call without `own` stays refused."""
    from maxxing.browser import pool as pool_mod, relay, rules, unit

    class AnsweringWs(_MuteWs):
        async def send(self, raw: str) -> None:
            await super().send(raw)
            self.answer({"id": self.sent[-1]["id"], "result": {}})

    ws = AnsweringWs()

    class FakeProxy:
        def __init__(self, *a, **kw) -> None:
            pass

        async def start(self) -> None:
            pass

    class FakeWatcher:
        def __init__(self, *a) -> None:
            self.cdp = None

        async def start(self) -> None:
            self.cdp = relay.Cdp(ws)

        def watched(self) -> bool:
            return False

    async def fake_start(*a):
        return None

    async def fake_ready(*a):
        return "/devtools/browser/x"
    monkeypatch.setenv("MAXXING_BROWSER_LAUNCH", "direct")
    monkeypatch.setattr(unit, "available", lambda fresh=False: {"ok": True, "missing": []})
    monkeypatch.setattr(unit, "prepare_dirs", lambda *a: None)
    monkeypatch.setattr(unit, "user_ids", lambda: None)
    monkeypatch.setattr(unit, "start", fake_start)
    monkeypatch.setattr(unit, "ready", fake_ready)
    monkeypatch.setattr(unit, "server_memory", lambda: (0, 0))
    monkeypatch.setattr(pool_mod, "Proxy", FakeProxy)
    monkeypatch.setattr(pool_mod, "Watcher", FakeWatcher)
    monkeypatch.setattr(rules, "UPLOAD_ROOTS", list(rules.UPLOAD_ROOTS))
    assert rules.check_command(json.dumps({"id": 1, "method": "Browser.setDownloadBehavior",
                                           "params": {"behavior": "deny"}}))[0]   # still refused to clients
    p, b = _browser()

    async def go():
        await p._start(b)
        assert b.state == "running"
        assert [m["method"] for m in ws.sent] == ["Browser.setDownloadBehavior"]
        assert ws.sent[0]["params"] == {"behavior": "deny"}
        with pytest.raises(PermissionError):
            await b.watcher.cdp.call("Browser.setDownloadBehavior", {"behavior": "allow", "downloadPath": "/"})
        assert len(ws.sent) == 1
        await b.watcher.cdp.close()
    asyncio.run(go())


def test_a_cdp_message_that_is_not_an_object_does_not_stop_the_reader():
    from maxxing.browser import relay
    seen: list[dict] = []

    async def go():
        ws = _MuteWs()
        cdp = relay.Cdp(ws, seen.append)
        ws._in.put_nowait('"invalid"')                 # JSON, a string holding "id"
        ws._in.put_nowait("[1, 2]")
        ws.answer({"method": "Page.frameNavigated", "params": {}})
        await asyncio.sleep(0.05)
        try:
            assert not cdp.closed
        finally:
            await cdp.close()
    asyncio.run(go())
    assert [m.get("method") for m in seen] == ["Page.frameNavigated"]


def test_a_page_gone_while_a_failed_attach_detaches_can_be_attached_again():
    from maxxing.browser import live

    async def run():
        w = live.Watcher(None, "")

        class FakeCdp:
            ok = False

            async def call(self, method, params=None, session=None, timeout=30.0):
                if method == "Target.attachToTarget":
                    return {"sessionId": "S2" if self.ok else "S1"}
                if method == "Page.enable" and not self.ok:
                    raise RuntimeError("Target closed")
                if method == "Target.detachFromTarget" and not self.ok:   # it moved to chrome:// meanwhile
                    await w._event({"method": "Target.targetDestroyed", "params": {"targetId": "T"}})
                return {}

            async def send_nowait(self, *a, **k):
                pass

        w.cdp = FakeCdp()
        w.pages["T"] = {"url": "https://a.example.com/", "title": "", "at": 1.0}
        with pytest.raises(RuntimeError):
            await w._session("T")
        await asyncio.sleep(0)
        w.pages["T"] = {"url": "https://b.example.com/", "title": "", "at": 2.0}   # back on a web page
        w.cdp.ok = True
        assert await w._session("T") == "S2" and not w._gone_attaching
    asyncio.run(run())


def test_tabs_never_attached_leave_no_waiting_event():
    from maxxing.browser import live

    async def run():
        w = live.Watcher(None, "")
        for i in range(50):
            assert await w.page_of(f"TAB{i}", 0.001) is None
        late = asyncio.ensure_future(w.page_of("TABX", 2.0))       # attached while it waits: found
        await asyncio.sleep(0)
        w.tab_sessions["S"] = "TABX"
        await w._event({"method": "Target.attachedToTarget", "sessionId": "S",
                        "params": {"sessionId": "P", "targetInfo": {"type": "page", "targetId": "PX"}}})
        assert await late == "PX"
        assert w._tab_ev == {}
    asyncio.run(run())


@pytest.mark.parametrize("raw", ["1.1.1.11", "8.8.8.88", "http://9.9.9.99/"])
def test_clean_site_rejects_an_ip_with_a_long_last_octet(raw):
    from maxxing.browser import rules
    assert rules.clean_site(raw) is None


class _QueueWs:
    def __init__(self):
        self.q: asyncio.Queue = asyncio.Queue()
        self.sent: list = []

    async def send(self, raw):
        self.sent.append(json.loads(raw))

    async def close(self):
        await self.q.put(None)

    def __aiter__(self):
        return self

    async def __anext__(self):
        m = await self.q.get()
        if m is None:
            raise StopAsyncIteration
        return m


def _cdp_answer(*replies):
    from maxxing.browser import relay

    async def go():
        ws = _QueueWs()
        c = relay.Cdp(ws)
        t = asyncio.create_task(c.call("Page.enable", timeout=2))
        await asyncio.sleep(0)
        for r in replies:
            await ws.q.put(r)
        try:
            return await t
        finally:
            await c.close()
    return asyncio.run(go())


@pytest.mark.parametrize("bad", ['{"id": [1]}', '{"id": {"a": 1}}'])
def test_cdp_reader_survives_an_unhashable_id(bad):
    assert _cdp_answer(bad, json.dumps({"id": 1, "result": {"ok": 1}})) == {"ok": 1}


@pytest.mark.parametrize("err", ['"boom"', '["boom"]', "1"])
def test_cdp_call_error_that_is_not_an_object_is_a_runtimeerror(err):
    with pytest.raises(RuntimeError, match="boom|1"):
        _cdp_answer('{"id": 1, "error": %s}' % err)


def test_cdp_call_result_that_is_not_an_object_is_empty():
    assert _cdp_answer('{"id": 1, "result": [1, 2]}') == {}


def test_a_waiting_turn_with_a_session_that_is_not_text_does_not_break_the_session_list(client):
    from maxxing import browser
    from maxxing.browser import exits
    browser.home().mkdir(parents=True, exist_ok=True)
    (browser.home() / "waiting.json").write_text(
        '[{"session": ["s1"], "exit": "e"}, {"session": "s2", "exit": {"a": 1}}, {"session": "s3", "exit": "e"}]')
    exits._wcache = (None, [])
    assert [w["session"] for w in exits._waiters()] == ["s3"]
    assert client.get("/api/sessions").status_code == 200


async def _fake_child(code: str):
    from maxxing.browser import cdm
    proc = await asyncio.create_subprocess_exec(sys.executable, "-c", code, stdin=asyncio.subprocess.PIPE,
                                                stdout=asyncio.subprocess.PIPE)
    return cdm.Child(proc)


def test_a_dead_tools_child_or_a_text_error_is_a_runtime_error_the_pool_restarts_on():
    async def dead():
        c = await _fake_child("import sys; sys.exit(0)")
        await c.proc.wait()
        await asyncio.sleep(0.2)
        with pytest.raises(RuntimeError):
            await c.call("tools/call", {"name": "x"}, timeout=3)

    async def text_error():
        c = await _fake_child("import sys, json\nm = json.loads(sys.stdin.readline())\n"
                              "print(json.dumps({'id': m['id'], 'error': 'boom'}), flush=True)\nsys.stdin.readline()")
        try:
            with pytest.raises(RuntimeError, match="boom"):
                await c.call("tools/call", {}, timeout=5)
        finally:
            await c.stop()
    asyncio.run(dead())
    asyncio.run(text_error())


@pytest.mark.parametrize("raw", ["[]", '"x"', "null", '{"version": "@", "tools": 5}'])
def test_a_damaged_tools_list_reads_as_nothing(raw):
    from maxxing import browser
    from maxxing.browser import cdm
    browser.home().mkdir(parents=True, exist_ok=True)
    (browser.home() / "tools.json").write_text(raw.replace("@", str(cdm.unit.CDM_VERSION)))
    try:
        assert isinstance(cdm.shipped_tools(), list)
    finally:
        (browser.home() / "tools.json").unlink()


@pytest.mark.parametrize("raw", ["[" * 200000, "@items"])
def test_a_tools_list_nested_too_deep_or_with_odd_items_reads_as_the_valid_tools(raw):
    from maxxing import browser
    from maxxing.browser import cdm
    browser.home().mkdir(parents=True, exist_ok=True)
    if raw == "@items":
        raw = json.dumps({"version": cdm.unit.CDM_VERSION, "tools": [1, "x", None, {"name": 5}, {"name": "hover"}]})
    (browser.home() / "tools.json").write_text(raw)
    try:
        tools = cdm.shipped_tools()
        assert all(isinstance(t, dict) and isinstance(t.get("name"), str) for t in tools)
        cdm.offered(tools)
    finally:
        (browser.home() / "tools.json").unlink()


def test_a_saved_tab_with_a_long_key_is_found_again():
    from maxxing import browser
    from maxxing.browser import tabs as tabs_mod
    t = tabs_mod.Tabs("longkey")
    browser.tabs_dir().mkdir(parents=True, exist_ok=True)
    t.file().write_text(json.dumps({"tabs": [{"key": "k" * 30, "url": "https://a.example", "at": 1, "nav": "me"}]}))
    t.load()
    (key,) = t.items
    assert t.items[key]["key"] == key


def test_a_blocked_tool_is_refused_even_without_a_tools_list(monkeypatch):
    from maxxing import browser
    from maxxing.browser import cdm, pool as pool_mod
    seen = []
    monkeypatch.setattr(cdm, "shipped_tools", lambda: [])
    monkeypatch.setattr(pool_mod, "read_turn", lambda sid: {"owner": f"topic:{T}", "profile": "main"})
    monkeypatch.setattr(browser, "active_for", lambda *a, **k: True)
    monkeypatch.setattr(browser, "profile", lambda *a, **k: seen.append("profile") or None)
    p = pool_mod.Pool()
    for name in ("lighthouse_audit", "screencast_start"):
        res = asyncio.run(p.call("sess01", name, {"outputDirPath": "/etc"}))
        assert res["isError"] and "Unknown browser tool" in res["content"][0]["text"]
    assert seen == []
    assert cdm.clean_args({"uid": "1", "filePaths": ["/root/.ssh/id_rsa"], "outputDirPath": "/etc/cron.d"}) == {"uid": "1"}


def test_the_relay_secret_is_never_on_the_command_line(monkeypatch, tmp_path):
    from maxxing.browser import cdm, unit
    fake = tmp_path / "node.sh"
    fake.write_text(f'#!/bin/sh\nprintf "%s\\n" "$@" > {tmp_path}/argv\nprintf "%s" "${cdm.HEADERS_ENV}" > {tmp_path}/env\n')
    fake.chmod(0o755)
    monkeypatch.setattr(unit, "node_bin", lambda: str(fake))
    monkeypatch.setattr(unit, "cdm_entry", lambda: fake)
    with pytest.raises(RuntimeError):
        asyncio.run(cdm.Child.start("ws://127.0.0.1:1/api/browser/cdp/main", "S3CRET-of-the-turn"))
    assert "S3CRET" not in (tmp_path / "argv").read_text()
    assert json.loads((tmp_path / "env").read_text()) == {"X-Browser-Secret": "S3CRET-of-the-turn"}
    node = shutil.which("node")
    if node:                                         # node passes it on as --wsHeaders, then forgets it
        entry = tmp_path / "entry.mjs"
        entry.write_text(f"console.log(JSON.stringify([process.argv.slice(2), process.env.{cdm.HEADERS_ENV} ?? null]))")
        out = subprocess.run([node, "-e", cdm.BOOT, str(entry), "--a"], capture_output=True, text=True, timeout=30,
                             env={**cdm.env(), cdm.HEADERS_ENV: '{"X": "1"}'}).stdout
        assert json.loads(out) == [["--a", "--wsHeaders", '{"X": "1"}'], None]


def test_the_tools_list_is_read_once_and_written_only_when_it_changes(monkeypatch):
    from maxxing import browser, config
    from maxxing.browser import cdm
    browser.home().mkdir(parents=True, exist_ok=True)
    f = browser.home() / "tools.json"
    f.unlink(missing_ok=True)
    tools = [{"name": "click"}]
    writes, real_write = [], config.write_json
    monkeypatch.setattr(config, "write_json", lambda p, d, *a, **k: writes.append(p) or real_write(p, d, *a, **k))
    try:
        for _ in range(5):
            cdm.remember_tools(tools)
        assert len(writes) == 1
        reads, real_read = [], Path.read_text
        monkeypatch.setattr(Path, "read_text", lambda self, *a, **k: reads.append(self) or real_read(self, *a, **k))
        for _ in range(10):
            assert cdm.shipped_tools() == tools
        assert reads == []
        cdm.remember_tools([{"name": "hover"}])
        assert len(writes) == 2 and cdm.shipped_tools() == [{"name": "hover"}]
    finally:
        f.unlink(missing_ok=True)


class _FakeWatcher:
    def __init__(self, closed=False):
        from types import SimpleNamespace
        self.cdp = SimpleNamespace(closed=closed)

    def watched(self, nav=None):
        return False

    async def stop(self):
        pass


def test_a_browser_found_dead_never_stops_the_one_started_again_meanwhile(mx, monkeypatch):
    """_tidy waits for `systemctl is-active` before stopping a dead browser: a tool call may start that profile
    again meanwhile; the new browser stays."""
    from maxxing.browser import pool as pool_mod, unit
    p, old = _browser()
    old.state, old.watcher = "running", _FakeWatcher(closed=True)
    stopped = []

    async def start(b):
        b.state, b.watcher = "running", _FakeWatcher()

    async def unit_stop(slug, proc, run=None):
        stopped.append(slug)

    async def unit_active(slug):
        fresh.append(await p.ensure("main"))            # a turn starts the profile again while we wait
        return False
    fresh = []
    monkeypatch.setattr(p, "_start", start)
    monkeypatch.setattr(unit, "unit_active", unit_active)
    monkeypatch.setattr(unit, "stop", unit_stop)
    asyncio.run(p._tidy(old))
    assert fresh and fresh[0] is not old
    assert p.browsers.get("main") is fresh[0] and fresh[0].state == "running"
    assert stopped == ["main"]                          # only the dead one


def test_an_idle_browser_taken_again_while_its_stop_waits_for_the_lock_stays(mx, monkeypatch):
    """The watcher finds a profile unused, but another profile's start holds the lock (up to READY_TIMEOUT): a turn
    takes the profile again by ensure's fast path meanwhile; once the lock is free, it is not stopped under it."""
    from maxxing import browser
    from maxxing.browser import pool as pool_mod, unit
    p, b = _browser()
    b.state, b.watcher, b.last_use = "running", _FakeWatcher(), time.time() - 86400
    stopped = []

    async def unit_stop(slug, proc, run=None):
        stopped.append(slug)

    async def unit_active(slug):
        return True
    monkeypatch.setattr(browser, "feature_on", lambda: True)
    monkeypatch.setattr(unit, "unit_active", unit_active)
    monkeypatch.setattr(unit, "stop", unit_stop)

    async def go():
        await p._start_lock.acquire()                   # another profile is starting
        tidy = asyncio.create_task(p._tidy(b))
        await asyncio.sleep(0.05)
        got = await p.ensure("main")                    # a turn takes it again (pool.call: ensure, then _turn)
        got.turns["s1"] = pool_mod.Turn("s1", f"topic:{T}")
        got.last_use = time.time()
        p._start_lock.release()
        await tidy
        return got
    assert asyncio.run(go()) is b
    assert b.state == "running" and p.browsers.get("main") is b and stopped == []


def test_an_error_on_one_profile_never_stops_the_tidy_of_the_others(mx, monkeypatch):
    from maxxing import browser
    from maxxing.browser import pool as pool_mod, unit
    for n in ("A", "B"):
        browser.set_profile({"name": n})
    p = pool_mod.Pool()
    for pid in ("a", "b"):
        b = p.browsers[pid] = pool_mod.Browser(browser.profile(pid), p.tabs(pid))
        b.state, b.watcher, b.last_use = "running", _FakeWatcher(), time.time() - 86400
    p.browsers["a"].turns["s1"] = pool_mod.Turn("s1", f"topic:{T}")

    def turn_alive(sid):
        raise ValueError("turn file unreadable")

    async def unit_active(slug):
        return True

    async def unit_stop(slug, proc, run=None):
        pass
    monkeypatch.setattr(pool_mod, "turn_alive", turn_alive)
    monkeypatch.setattr(browser, "feature_on", lambda: True)
    monkeypatch.setattr(unit, "unit_active", unit_active)
    monkeypatch.setattr(unit, "stop", unit_stop)
    asyncio.run(p.tidy())
    assert "b" not in p.browsers and "a" in p.browsers


@pytest.mark.parametrize("schema", ["abc", 5, {"properties": [1, 2]}, {"required": 3}, {"properties": "x"}])
def test_a_tool_with_a_damaged_input_schema_never_breaks_the_tools_list(schema):
    from maxxing import browser
    from maxxing.browser import cdm
    browser.home().mkdir(parents=True, exist_ok=True)
    (browser.home() / "tools.json").write_text(json.dumps({"version": cdm.unit.CDM_VERSION, "tools": [
        {"name": "click", "inputSchema": schema}, {"name": "hover", "inputSchema": {"properties": {"uid": {}}}}]}))
    try:
        assert [t["name"] for t in cdm.offered(cdm.shipped_tools())] == ["hover"]
    finally:
        (browser.home() / "tools.json").unlink()


@pytest.mark.parametrize("answer", [b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\n[]",
                                    b"HTTP/1.1 200 OK\r\nX-Big: " + b"a" * 70000 + b"\r\n\r\n{}",
                                    b"HTTP/1.1 200 OK\r\nContent-Length: -5\r\n\r\n{}"])
def test_an_odd_devtools_answer_is_tried_again_then_reported_as_no_answer(tmp_path, monkeypatch, answer):
    from types import SimpleNamespace
    from maxxing.browser import unit
    monkeypatch.setattr(unit, "READY_TIMEOUT", 1.0)
    (tmp_path / "cdp.sock").parent.mkdir(exist_ok=True)
    asked = []

    async def go():
        async def serve(r, w):
            asked.append(1)
            await r.readuntil(b"\r\n\r\n")
            w.write(answer)
            await w.drain()
            w.close()
        srv = await asyncio.start_unix_server(serve, str(tmp_path / "cdp.sock"))
        try:
            with pytest.raises(RuntimeError, match="did not answer in time"):
                await unit.ready(tmp_path, SimpleNamespace(returncode=None), "main")
        finally:
            srv.close()
    asyncio.run(go())
    assert len(asked) > 1                               # tried again


def test_a_tools_list_with_an_item_left_out_is_written_once(monkeypatch):
    from maxxing import browser, config
    from maxxing.browser import cdm
    browser.home().mkdir(parents=True, exist_ok=True)
    f = browser.home() / "tools.json"
    f.unlink(missing_ok=True)
    writes, real_write = [], config.write_json
    monkeypatch.setattr(config, "write_json", lambda p, d, *a, **k: writes.append(p) or real_write(p, d, *a, **k))
    try:
        for _ in range(5):
            cdm.remember_tools([{"name": "click"}, {"description": "no name"}, {"name": "x", "inputSchema": 5}])
        assert len(writes) == 1 and cdm.shipped_tools() == [{"name": "click"}]
    finally:
        f.unlink(missing_ok=True)


def test_an_exit_test_answer_dripping_byte_by_byte_times_out(monkeypatch):
    """The exit test reads its answer within READ_BUDGET in all, not 30 s per byte."""
    import socket as _socket
    from maxxing.browser import exits
    monkeypatch.setattr(exits, "READ_BUDGET", 0.5)

    def drip(w):
        with contextlib.suppress(OSError):
            for _ in range(30):
                w.sendall(b"x")
                time.sleep(0.1)
        w.close()

    for partial in (False, True):
        r, w = _socket.socketpair()
        threading.Thread(target=drip, args=(w,), daemon=True).start()
        t0 = time.monotonic()
        try:
            if partial:
                got = exits._read_all(r, 65536, partial=True)
                assert 0 < len(got) < 30
            else:
                with pytest.raises(TimeoutError):
                    exits._read_all(r, 65536)
        finally:
            r.close()
        assert time.monotonic() - t0 < 2


def test_the_exit_test_gives_up_on_a_socks5_proxy_that_drips_its_answer(monkeypatch):
    """The SOCKS5 handshake of the exit test has CONNECT_TIMEOUT in all, like the HTTP CONNECT, not 30 s per byte."""
    import socket as _socket
    from maxxing.browser import exits
    monkeypatch.setattr(exits, "CONNECT_TIMEOUT", 0.5)

    def proxy(w):
        with contextlib.suppress(OSError):
            w.recv(16)                                   # the greeting
            w.sendall(b"\x05\x00")
            w.recv(64)                                   # the CONNECT request
            for b in b"\x05\x00\x00\x03\x1e" + b"a" * 30 + b"\x01\xbb":   # a domain answer, one byte at a time
                w.sendall(bytes([b]))
                time.sleep(0.1)
        w.close()

    r, w = _socket.socketpair()
    r.settimeout(30)
    threading.Thread(target=proxy, args=(w,), daemon=True).start()
    t0 = time.monotonic()
    try:
        with pytest.raises(ConnectionError):
            exits._socks5_sync(r, exits.Upstream(kind="socks5", host="127.0.0.1", port=1), "1.2.3.4", 443)
    finally:
        r.close()
    assert time.monotonic() - t0 < 1.5


def test_since_changes_for_a_queued_turn_that_uses_the_browser_again(mx, monkeypatch):
    """A session that stays running (a queued message) keeps its Turn between two turns: `since` stayed the first
    turn's, so a browser line hidden during turn 1 stayed hidden while turn 2 used the browser (hidden.ts)."""
    from types import SimpleNamespace

    from maxxing import browser
    from maxxing.browser import pool as pool_mod, turns, unit
    from maxxing.sessions import store

    class _W:
        cdp = SimpleNamespace(closed=False)

        def watched(self, nav=None):
            return False

        def shown(self):
            return set()

        async def stop(self):
            pass

    async def active(_pid):
        return True
    sid = "a1b2c3d4e5f6"
    pid = browser.set_profile({"name": "A"})["id"]
    p = pool_mod.Pool()
    b = p.browsers[pid] = pool_mod.Browser(browser.profile(pid), p.tabs(pid))
    b.state, b.watcher = "running", _W()
    monkeypatch.setattr(unit, "unit_active", active)
    monkeypatch.setattr(browser, "feature_on", lambda: True)
    monkeypatch.setattr(store, "read", lambda s: {"state": "running", "updated": time.time()})
    turns.write_turn(sid, f"topic:{T}", pid)                       # turn 1 uses the browser
    t1 = b.turns[sid] = pool_mod.Turn(sid, f"topic:{T}")
    t1.child = SimpleNamespace(alive=True)
    first = p.summary()["since"][sid]
    assert asyncio.run(p._turn(b, sid, f"topic:{T}", None)).started == first   # same turn: unchanged
    time.sleep(0.05)
    turns.end_turn(sid)
    turns.write_turn(sid, f"topic:{T}", pid)                       # the queued turn 2 starts, still running
    asyncio.run(p._tidy(b))
    assert sid in p.summary()["turns"]
    assert asyncio.run(p._turn(b, sid, f"topic:{T}", None)) is t1
    assert p.summary()["since"][sid] > first


def test_since_follows_a_queued_turn_whose_folder_moved_to_another_profile(mx, monkeypatch):
    """Turn 1 on profile B, the folder moves to profile A, the queued turn 2 uses A: B's Turn of the session must end,
    else summary() may keep B and turn 1's `since` (a browser line hidden during turn 1 stays hidden)."""
    from types import SimpleNamespace

    from maxxing import browser
    from maxxing.browser import pool as pool_mod, turns, unit
    from maxxing.sessions import store

    class _W:
        cdp = SimpleNamespace(closed=False)

        def watched(self, nav=None):
            return False

        def shown(self):
            return set()

        async def stop(self):
            pass

    async def active(_pid):
        return True
    monkeypatch.setattr(unit, "unit_active", active)
    monkeypatch.setattr(browser, "feature_on", lambda: True)
    monkeypatch.setattr(store, "read", lambda s: {"state": "running", "updated": time.time()})
    p = pool_mod.Pool()
    a, b = [p.browsers.setdefault(pid, pool_mod.Browser(browser.profile(pid), p.tabs(pid)))
            for pid in (browser.set_profile({"name": n})["id"] for n in ("A", "B"))]
    for x in (a, b):
        x.state, x.watcher = "running", _W()
    sid, owner = "a1b2c3d4e5f6", f"topic:{T}"
    turns.write_turn(sid, owner, b.pid)                            # turn 1 on profile B (iterated last)
    t1 = b.turns[sid] = pool_mod.Turn(sid, owner)
    t1.child = SimpleNamespace(alive=True)
    time.sleep(0.05)
    turns.end_turn(sid)
    turns.write_turn(sid, owner, a.pid)                            # the queued turn 2, on profile A
    t2 = a.turns[sid] = pool_mod.Turn(sid, owner)
    t2.child = SimpleNamespace(alive=True)
    asyncio.run(p._tidy(b))
    s = p.summary()
    assert s["turns"][sid] == a.pid and s["since"][sid] == t2.started
    assert sid not in b.turns


@pytest.mark.parametrize("name,why,again", [("click", "the browser tools stopped", False),
                                            ("click", "sent", True), ("take_snapshot", "the browser tools stopped", True)])
def test_a_tools_child_dying_during_an_action_does_not_do_it_twice(mx, monkeypatch, name, why, again):
    """The tools child died while a click ran: the click may have been done; it is reported as uncertain, never sent
    again to a new child. A request that never reached the child, or a tool that changes nothing, is sent again."""
    from types import SimpleNamespace

    from maxxing import browser
    from maxxing.browser import cdm, pool as pool_mod, replays

    sent: list[str] = []

    class _Child:
        def __init__(self, first):
            self.first, self.alive = first, True

        async def call(self, method, params):
            if self.first:
                self.alive = False
                if why == "sent":
                    raise cdm.NotSent("the browser tools stopped (broken pipe)")
                sent.append(params["name"])
                raise RuntimeError(why)
            sent.append(params["name"])
            return {"content": [{"type": "text", "text": "done"}]}

    p = pool_mod.Pool()
    b = SimpleNamespace(trail={}, tabs=None, watcher=None, last_use=0, pid="main")
    children = iter([_Child(True), _Child(False)])

    async def turn(b_, sid, owner, sites):
        t = b.turns.get(sid) if hasattr(b, "turns") else None
        t = t or pool_mod.Turn(sid, owner)
        b.turns = {sid: t}
        if t.child is None or not t.child.alive:
            t.child = next(children)
        return t

    async def ensure(pid):
        return b

    async def nothing(*a, **k):
        return None
    monkeypatch.setattr(cdm, "shipped_tools", lambda: [])
    monkeypatch.setattr(pool_mod, "read_turn", lambda sid: {"owner": f"topic:{T}", "profile": "main"})
    monkeypatch.setattr(browser, "active_for", lambda *a, **k: True)
    monkeypatch.setattr(browser, "profile", lambda *a, **k: {"id": "main"})
    monkeypatch.setattr(replays, "log_action", lambda *a, **k: None)
    monkeypatch.setattr(p, "exit_ready", nothing)
    monkeypatch.setattr(p, "ensure", ensure)
    monkeypatch.setattr(p, "_turn", turn)
    monkeypatch.setattr(p, "_level", nothing)
    res = asyncio.run(p.call("sess01", name, {"uid": "1"}))
    if again:
        assert not res.get("isError") and sent == [name] * (1 if why == "sent" else 2)
    else:
        assert res["isError"] and "may have been done" in res["content"][0]["text"] and sent == [name]


def test_a_new_wireguard_config_stops_the_running_one(mx, monkeypatch):
    """A WireGuard exit given a new config: its running wireproxy (old config) is stopped, the next use starts the new
    one; a change of name alone leaves it running."""
    from maxxing.browser import exits
    stopped = []
    monkeypatch.setattr(exits, "stop_unit_sync", stopped.append)
    conf = "[Interface]\nPrivateKey = x\n"
    e = exits.set_exit({"name": "Box", "type": "wireguard"}, None, conf)
    assert stopped == []                                           # a new exit: nothing running yet
    exits.set_exit({"name": "Box 2"}, e["id"])
    assert stopped == []
    exits.set_exit({}, e["id"], conf + "# new\n")
    assert stopped == [e["id"]]


def test_a_proxy_exit_found_down_falls_back_to_the_server_when_the_profile_says_so(mx, monkeypatch):
    """A proxy exit is never found down by its upstream (only by its check): a profile set to use this server's address
    while its exit is down goes direct once the check marked it down; the other profiles keep the proxy."""
    from maxxing import browser
    from maxxing.browser import exits, pool as pool_mod
    monkeypatch.setattr(exits, "_runtime", exits.Runtime())
    e = exits.set_exit({"name": "Phone", "type": "proxy", "url": "socks5://127.0.0.1:9"})
    browser.set_profile({"name": "Shop", "exit": e["id"], "on_exit_down": "vps"})
    browser.set_profile({"name": "Bank", "exit": e["id"]})
    p = pool_mod.Pool()
    assert p._upstream("shop")[1] is not None                       # never checked: the proxy
    exits.runtime().mark(e["id"], False, "refused")
    assert p._upstream("shop") == (None, None)
    assert p._upstream("bank")[1] is not None                       # never this server's address
    exits.runtime().mark(e["id"], True)
    assert p._upstream("shop")[1] is not None


def test_tabs_not_written_stay_to_save(mx, monkeypatch):
    """A save that fails (a full disk) keeps the tabs to save: the next save writes them."""
    from maxxing import config
    from maxxing.browser.tabs import Tabs
    t = Tabs("shop")
    t.items["k1"] = {"key": "k1", "url": "https://shop.example.com/", "at": 1, "nav": "me", "target": None}
    t.dirty = True
    real = config.write_json

    def full(*a, **k):
        raise OSError(28, "No space left on device")
    monkeypatch.setattr(config, "write_json", full)
    t.save()
    assert t.dirty
    monkeypatch.setattr(config, "write_json", real)
    t.save()
    assert not t.dirty and json.loads(t.file().read_text())["tabs"][0]["key"] == "k1"


def test_two_first_calls_of_a_turn_start_one_tools_child(mx, monkeypatch):
    """Two tool calls of a turn at once (Claude Code sends them in parallel), the first of the turn: one tools child
    is started, never a second one left running unknown."""
    from types import SimpleNamespace

    from maxxing import browser
    from maxxing.browser import cdm, pool as pool_mod
    started = []

    async def start(url, secret):
        started.append(url)
        await asyncio.sleep(0.1)
        return SimpleNamespace(alive=True, tools=[])
    monkeypatch.setattr(cdm.Child, "start", start)
    monkeypatch.setattr(pool_mod, "read_turn", lambda sid: None)
    pid = browser.set_profile({"name": "A"})["id"]
    p = pool_mod.Pool()
    b = pool_mod.Browser(browser.profile(pid), p.tabs(pid))

    async def run():
        return await asyncio.gather(p._turn(b, "sess01", f"topic:{T}", None), p._turn(b, "sess01", f"topic:{T}", None))
    one, two = asyncio.run(run())
    assert one is two and len(started) == 1


@pytest.mark.parametrize("status,speed", [(b"200 OK", True), (b"403 Forbidden", False), (b"503 Busy", False)])
def test_the_speed_test_counts_only_a_page_that_came(monkeypatch, status, speed):
    """The speed of an exit: only from the 200 answer of the CDN; an error page (blocked by the proxy, a busy CDN)
    gives no speed, never its own size as one."""
    import socket
    from types import SimpleNamespace

    from maxxing.browser import exits
    ip = b'{"status": "success", "query": "203.0.113.7", "country": "France"}'
    answers = {80: b"HTTP/1.1 200 OK\r\n\r\n" + ip, 443: b"HTTP/1.1 " + status + b"\r\n\r\n" + b"x" * 200_000}

    class _S:
        def __init__(self, data):
            self.data = data

        def sendall(self, b):
            pass

        def settimeout(self, t):
            pass

        def recv(self, n):
            chunk, self.data = self.data[:n], self.data[n:]
            return chunk

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **k: [(None, None, None, None, ("127.0.0.1", a[1]))])
    monkeypatch.setattr(exits, "_sock", lambda up, ip, port: _S(answers[port]))
    monkeypatch.setattr(exits.ssl, "create_default_context", lambda: SimpleNamespace(wrap_socket=lambda raw, **k: raw))
    out = exits._test_sync(None, speed=True)
    assert out["ok"] and out["ip"] == "203.0.113.7"
    assert ("mbps" in out) is speed


def test_cli_says_a_device_exit_is_tested_from_the_page(mx, monkeypatch, capsys):
    """A device exit's connection lives in the server's process: the CLI says so instead of a false "down"."""
    from maxxing import cli
    from maxxing.browser import exits
    monkeypatch.setattr(exits, "get", lambda eid, s=None: {"id": eid, "type": "device", "device": "d1"})
    monkeypatch.setattr(exits, "runtime", lambda: pytest.fail("not tested from the CLI"))
    assert cli.main(["browser", "exit", "test", "phone"]) == 2
    assert "Settings -> Browser" in capsys.readouterr().err


# ---- the noVNC display (browser/vnc.py) ----------------------------------------------------------------------------
def test_one_browser_a_real_window_once_its_screen_is_there_and_no_setting(mx, monkeypatch, client):
    """No display setting: the browser has a real window (noVNC) once this server has its screen, else it runs
    headless with the live view; settings and profiles of before that held a choice lose it."""
    from maxxing import browser
    from maxxing.browser import unit
    monkeypatch.setattr(unit, "vnc_available", lambda fresh=False: {"ok": True, "missing": []})
    assert browser.display() == "vnc"
    monkeypatch.setattr(unit, "vnc_available", lambda fresh=False: {"ok": False, "missing": ["x11vnc"]})
    assert browser.display() == "stream"
    s = browser.clean_settings({"display": "vnc", "human": "on", "profiles": [{"id": "main", "display": "vnc", "human": "on"}]})
    assert "display" not in s and "human" not in s
    assert "display" not in s["profiles"][0] and "human" not in s["profiles"][0]
    client.put("/api/settings", json={"browser_feature": True})
    st = client.get("/api/browser").json()
    assert "display" not in st["settings"] and st["vnc"] == {"ok": False, "missing": ["x11vnc"]}
    assert {p["shown"] for p in st["profiles"]} == {"stream"}
    r = client.put("/api/browser/profiles/main", json={"display": "vnc"})        # no such field any more: ignored
    assert r.status_code == 200 and "display" not in r.json()


def test_a_vnc_profile_has_a_window_and_the_standard_one_stays_headless(monkeypatch):
    from maxxing.browser import unit
    monkeypatch.setattr(unit, "chrome_major", lambda chrome: "140")
    std = unit.chrome_args(Path("/x/chrome"))
    vnc = unit.chrome_args(Path("/x/chrome"), display="vnc")
    assert "--headless=new" in std and "--window-size=1280,800" in std
    assert "--headless=new" not in vnc and "--window-position=0,0" in vnc
    assert f"--window-size={unit.VNC_SCREEN[0]},{unit.VNC_SCREEN[1]}" in vnc
    assert [a for a in std if a != "--headless=new" and not a.startswith("--window-size")] == \
        [a for a in vnc if a in std and not a.startswith("--window-size")]     # everything else is the same browser


def test_a_stop_lets_chromium_write_its_sign_ins_before_its_screen_goes(mx, monkeypatch, tmp_path):
    """Stopped all at once, Chromium lost its screen (Xvfb) and died before writing its latest cookies: the unit asks
    Chromium alone first (KillMode=mixed), the rest is killed once it is gone."""
    from maxxing.browser import unit
    monkeypatch.delenv("MAXXING_BROWSER_LAUNCH", raising=False)
    monkeypatch.setattr(unit, "chrome_bin", lambda: tmp_path / "chrome")
    monkeypatch.setattr(unit, "chrome_major", lambda chrome: "140")
    seen: list[list[str]] = []

    class Done:
        returncode = 0

        async def communicate(self):
            return b"", b""

    async def fake_exec(*cmd, **kw):
        seen.append([str(c) for c in cmd])
        return Done()

    async def no_online(slug):
        return None
    monkeypatch.setattr(unit.asyncio, "create_subprocess_exec", fake_exec)
    monkeypatch.setattr(unit, "_online", no_online)
    (tmp_path / "run").mkdir()
    asyncio.run(unit.start("main", tmp_path / "p", tmp_path / "run", {}, None, display="vnc"))
    cmd = seen[0]
    assert cmd[0] == "systemd-run" and "KillMode=mixed" in cmd and "TimeoutStopSec=15" in cmd
    assert cmd[cmd.index("/bin/sh"):][:2] == ["/bin/sh", "/mxhost.sh"]          # host.sh execs Chromium: the main process
    assert "exec \"${MX_CHROME" in unit.HOST_SH.read_text()


def test_a_stop_asks_chromium_to_quit_first_so_its_sign_ins_are_written(mx, monkeypatch, tmp_path):
    """Chromium's network process writes the cookies it holds in memory (the sign-ins of the last minutes) only when
    the browser quits by itself: a stop sends Browser.close (a command of the server, past the rules that refuse it to
    clients) and waits for the unit to end, then stops it; a unit stop alone signals Chromium only (KillMode=mixed)."""
    from maxxing.browser import relay, unit
    run = tmp_path / "run"
    run.mkdir()
    (run / "cdp.sock").touch()
    calls: list = []
    alive = {"on": True}

    async def http_get(sock, path, timeout=5.0):
        return {"webSocketDebuggerUrl": "ws://localhost/devtools/browser/abc"}

    class FakeCdp:
        @classmethod
        async def open(cls, sock, path, on_event=None):
            calls.append(("open", path))
            return cls()

        async def call(self, method, params=None, session=None, timeout=30.0, *, own=False):
            calls.append((method, own))
            alive["on"] = False
            return {}

        async def close(self):
            calls.append("closed")

    async def unit_active(slug):
        return alive["on"]

    class Proc:
        async def wait(self):
            calls.append("systemctl stop")
            return 0

    async def fake_exec(*cmd, **kw):
        return Proc()
    monkeypatch.setattr(unit, "http_get", http_get)
    monkeypatch.setattr(relay, "Cdp", FakeCdp)
    monkeypatch.setattr(unit, "unit_active", unit_active)
    monkeypatch.setattr(unit.asyncio, "create_subprocess_exec", fake_exec)
    asyncio.run(unit.stop("main", None, run))
    assert calls == [("open", "/devtools/browser/abc"), ("Browser.close", True), "closed", "systemctl stop"]
    from maxxing.browser import rules
    assert rules.check_command('{"id": 1, "method": "Browser.close"}')[0]          # still refused to every client
    calls.clear()
    (run / "cdp.sock").unlink()                                                  # no DevTools: the plain stop
    asyncio.run(unit.stop("main", None, run))
    assert calls == ["systemctl stop"]


def test_the_vnc_link_of_a_navigator(mx):
    from maxxing import config
    from maxxing.browser import vnc
    assert vnc.link("main", "me") == ""                                       # no public address: no link to give
    config.update_config(public_url="https://h.example.com/")
    assert vnc.link("main", "session:abc123def") == "https://h.example.com/api/browser/vnc/main?nav=session:abc123def"


def test_novnc_files_never_leave_their_folder(mx, monkeypatch):
    from maxxing.browser import unit, vnc
    root = unit.novnc_dir()
    (root / "app").mkdir(parents=True)
    (root / "vnc.html").write_text("<html>")
    (root / "app" / "ui.js").write_text("x")
    (root.parent / "secret.txt").write_text("no")
    assert vnc.static_file("vnc.html") == (root / "vnc.html").resolve()
    assert vnc.static_file("app/ui.js") is not None
    for rel in ("../secret.txt", "app/../../secret.txt", "/etc/passwd", "app", "nothing.js", ""):
        assert vnc.static_file(rel) is None, rel
    assert set(unit.vnc_available(fresh=True)["missing"]) <= {"xvfb", "x11vnc", "xauth"}   # noVNC is there


def test_a_novnc_file_name_too_long_is_not_found_not_an_error(mx):
    from maxxing.browser import unit, vnc
    root = unit.novnc_dir()
    root.mkdir(parents=True, exist_ok=True)
    assert vnc.static_file("x" * 300) is None          # ENAMETOOLONG -> 404, never a 500
    assert vnc.static_file("app/" + "x" * 300 + ".js") is None

def test_only_keys_and_clicks_of_the_vnc_page_count_as_the_person_using_it():
    from maxxing.browser import vnc
    assert vnc.is_input(bytes([4, 1, 0, 0, 0, 0, 0, 97]))                     # a key down
    assert vnc.is_input(bytes([5, 1, 0, 10, 0, 20]))                          # the mouse, left button down
    assert not vnc.is_input(bytes([5, 0, 0, 10, 0, 20]))                      # the mouse moving
    assert not vnc.is_input(bytes([3, 1, 0, 0, 0, 0, 5, 160, 3, 132]))        # a picture request
    assert not vnc.is_input(b"RFB 003.008\n") and not vnc.is_input(b"")


def test_the_window_of_the_navigator_watched_is_on_the_screen_the_others_beside_it():
    from maxxing.browser import unit, vnc

    class Cdp:
        def __init__(self):
            self.bounds = {}

        async def call(self, method, params=None, timeout=0, **kw):
            if method == "Browser.getWindowForTarget":
                return {"windowId": {"t-me": 1, "t-s1": 2, "t-s1b": 2, "t-s2": 3}[params["targetId"]]}
            if method == "Browser.setWindowBounds":
                self.bounds[params["windowId"]] = params["bounds"]["left"]
            return {}

    class Watcher:
        cdp = Cdp()
        pages = {"t-me": {}, "t-s1": {}, "t-s1b": {}, "t-s2": {}}
        navs = {"t-me": "me", "t-s1": "session:one111", "t-s1b": "session:one111", "t-s2": "session:two222"}

        def nav_of(self, tid):
            return self.navs[tid]

        def front(self, nav):
            return next((t for t, n in self.navs.items() if n == nav), None)

    async def run():
        w = Watcher()
        lay = vnc.Layout(w)
        await lay.arrange()
        assert w.cdp.bounds == {}                                              # nobody ever watched: nothing moves
        await lay.join(1, "session:one111")
        width = unit.VNC_SCREEN[0]
        away = width * unit.VNC_TILES                                          # beside the screen
        assert w.cdp.bounds == {1: away, 2: 0, 3: away} and lay.watched() and lay.watched("session:one111")
        assert lay.front() == "t-s1" and not lay.watched("me")
        assert await lay.join(2, "me") == 1                                    # a second one watched: the next tile
        assert w.cdp.bounds == {1: width, 2: 0, 3: away} and sorted(lay.fronts()) == ["t-me", "t-s1"]
        assert await lay.join(3, "session:two222") == 2
        assert w.cdp.bounds == {1: width, 2: 0, 3: 2 * width}
        await lay.leave(1)
        await lay.leave(2)
        await lay.leave(3)
        assert not lay.watched() and lay.front() is None

    asyncio.run(run())


def test_a_window_opened_while_the_windows_are_being_arranged_is_placed_too():
    """soon() did nothing while a placing was running, and that placing worked on the windows open when it started:
    a window opened meanwhile stayed where Chromium put it (often on the tile someone watches)."""
    from maxxing.browser import unit, vnc
    slow = asyncio.Event()

    class Cdp:
        def __init__(self):
            self.bounds = {}
            self.asked = asyncio.Event()

        async def call(self, method, params=None, timeout=0, **kw):
            if method == "Browser.getWindowForTarget":
                if params["targetId"] == "t-a":                   # the first new window: the placing waits here
                    self.asked.set()
                    await slow.wait()
                return {"windowId": {"t-me": 1, "t-a": 2, "t-b": 3}[params["targetId"]]}
            if method == "Browser.setWindowBounds":
                self.bounds[params["windowId"]] = params["bounds"]["left"]
            return {}

    class Watcher:
        cdp = Cdp()
        pages = {"t-me": {}}
        navs = {"t-me": "me", "t-a": "session:one111", "t-b": "session:two222"}

        def nav_of(self, tid):
            return self.navs[tid]

        def front(self, nav):
            return next((t for t, n in self.navs.items() if n == nav and t in self.pages), None)

    async def run():
        w = Watcher()
        lay = vnc.Layout(w)
        await lay.join(1, "me")
        assert w.cdp.bounds == {1: 0}
        w.pages["t-a"] = {}
        lay.soon()
        await asyncio.wait_for(w.cdp.asked.wait(), 5)             # placing t-a
        w.pages["t-b"] = {}                                       # a window opens meanwhile
        lay.soon()
        slow.set()
        away = unit.VNC_SCREEN[0] * unit.VNC_TILES
        for _ in range(100):
            if 3 in w.cdp.bounds:
                break
            await asyncio.sleep(0.02)
        assert w.cdp.bounds == {1: 0, 2: away, 3: away}

    asyncio.run(run())


def test_more_navigators_watched_than_tiles_the_oldest_gives_its_place(monkeypatch):
    from maxxing.browser import unit, vnc
    monkeypatch.setattr(unit, "VNC_TILES", 2)

    class Watcher:
        cdp = None
        pages: dict = {}

        def front(self, nav):
            return None

    async def run():
        lay = vnc.Layout(Watcher())
        assert await lay.join(1, "session:a") == 0 and await lay.join(2, "session:b") == 1
        await lay.leave(2)                                                     # nobody watches b any more
        assert await lay.join(3, "session:c") == 1 and not lay.evicted         # c takes the tile nobody looks at
        kick = lay.kicks[1]
        assert await lay.join(4, "session:d") == 0                             # all watched: the oldest (a) leaves
        assert kick.is_set() and lay.evicted == {"session:a"} and 1 not in lay.viewers
        assert lay.tiles == ["session:d", "session:c"]
        assert await lay.join(5, "session:a") in (0, 1) and "session:a" not in lay.evicted   # opened again by the person

    asyncio.run(run())


def test_a_window_takes_the_shape_its_viewer_has_for_it_inside_the_tile():
    from maxxing.browser import unit, vnc

    class Watcher:
        cdp = None
        pages: dict = {}

    async def run():
        lay = vnc.Layout(Watcher())
        assert lay.size_of("me") == unit.VNC_SCREEN
        assert await lay.resize("me", 1400, 660) == (1400, 660)
        assert await lay.resize("me", 5000, 100) == (unit.VNC_SCREEN[0], vnc.VNC_MIN[1])    # never out of the tile
        assert await lay.resize("me", 0, 0) == unit.VNC_SCREEN and lay.size_of("session:x") == unit.VNC_SCREEN

    asyncio.run(run())


def test_a_turn_on_a_vnc_profile_is_given_its_screen_link(mx, monkeypatch):
    from maxxing import browser, browser_mcp, config
    from maxxing.browser import turns, unit
    config.update_config(public_url="https://h.example.com")
    monkeypatch.setattr(unit, "vnc_available", lambda fresh=False: {"ok": False, "missing": ["xvfb"]})
    f = turns.mcp_config("sess-vnc-1", f"topic:{T}", "main", browser.settings())
    env = json.loads(Path(f).read_text())["mcpServers"][browser.MCP_NAME]["env"]
    assert "MAXXING_BROWSER_VNC" not in env                                    # no screen on this server: no link
    monkeypatch.setattr(unit, "vnc_available", lambda fresh=False: {"ok": True, "missing": []})
    f = turns.mcp_config("sess-vnc-1", f"topic:{T}", "main", browser.settings())
    env = json.loads(Path(f).read_text())["mcpServers"][browser.MCP_NAME]["env"]
    assert env["MAXXING_BROWSER_VNC"] == "https://h.example.com/api/browser/vnc/main?nav=session:sess-vnc-1"
    os.environ["MAXXING_BROWSER_VNC"] = env["MAXXING_BROWSER_VNC"]
    try:
        assert env["MAXXING_BROWSER_VNC"] in browser_mcp.instructions()
    finally:
        os.environ.pop("MAXXING_BROWSER_VNC")
    assert browser_mcp.instructions() == browser_mcp.INSTRUCTIONS


def test_the_vnc_link_opens_the_browser_in_its_harness_window(client, mx):
    # signed in: the window of the app (the screen with Claude's request, the hand, copy / paste), not the bare noVNC page
    r = client.get("/api/browser/vnc/main", follow_redirects=False)
    assert r.status_code == 302 and r.headers["location"] == "/settings/browser?live=1"
    r = client.get("/api/browser/vnc/main?nav=session:abc123def", follow_redirects=False)
    assert r.status_code == 302 and r.headers["location"] == "/settings/browser?session=abc123def"
    assert client.get("/api/browser/vnc/no-such-profile", follow_redirects=False).status_code == 404


def test_the_bars_of_the_vnc_window_on_a_browser_that_is_not_running(client, mx):
    r = client.get("/api/browser/profiles/main/vnc-state")
    assert r.status_code == 200
    d = r.json()
    assert d["me"] is False and d["asks"] == [] and "browser" in d            # nobody has the hand, nothing asked
    assert client.get("/api/browser/profiles/no-such-profile/vnc-state").status_code == 404
    # letting go of a tab nobody holds is not an error; the actions on a page need a running browser
    assert client.post("/api/browser/profiles/main/vnc-do", json={"action": "release"}).status_code == 200
    for act in ("text", "copy", "chooser"):
        r = client.post("/api/browser/profiles/main/vnc-do", json={"action": act, "text": "abc"})
        assert r.status_code == 409 and r.json()["error"] == "not_running", act
    assert client.post("/api/browser/profiles/main/vnc-do", json={"action": "format-disk"}).status_code == 400
    assert client.post("/api/browser/profiles/main/vnc-do", json={"action": "text", "text": "x" * 2001}).status_code == 422


def test_typing_as_key_presses_is_ours_and_never_reaches_the_tools_child():
    # type_text types as key presses unless mode "fast"; fill / fill_form only with mode "keys"
    from maxxing.browser import cdm
    assert cdm.keyed("type_text", {"text": "a"}) and not cdm.keyed("type_text", {"text": "a", "mode": "fast"})
    assert cdm.keyed("fill", {"mode": "keys"}) and not cdm.keyed("fill", {"uid": "1", "value": "a"})
    assert cdm.keyed("fill_form", {"mode": "keys"}) and not cdm.keyed("click", {"mode": "keys"})
    # our arguments are dropped for the child; fill keeps its uid
    assert cdm.child_args("type_text", {"text": "a", "uid": "1", "mode": "fast", "delayMs": 5}) == {"text": "a"}
    assert cdm.child_args("fill", {"uid": "1", "value": "a", "mode": "fast"}) == {"uid": "1", "value": "a"}
    tools = cdm.offered([{"name": "type_text", "inputSchema": {"properties": {"text": {}}}},
                         {"name": "fill", "inputSchema": {"properties": {"uid": {}, "value": {}}}}])
    assert {"uid", "mode", "delayMs"} <= set(tools[0]["inputSchema"]["properties"])
    assert tools[0]["description"] == cdm.TYPE_DESCRIPTION
    assert tools[1]["inputSchema"]["properties"]["mode"]["default"] == "fast"


def test_every_character_gets_the_key_a_person_would_press():
    from maxxing.browser import keys
    assert keys.key_of("a") == ("KeyA", 65, False) and keys.key_of("A") == ("KeyA", 65, True)
    assert keys.key_of("!") == ("Digit1", 49, True) and keys.key_of("?") == ("Slash", 191, True)
    assert keys.key_of("é") == ("KeyE", 69, False) and keys.key_of("Ç") == ("KeyC", 67, True)
    assert keys.key_of("😀") is None and keys.key_of("€") is None   # typed without a key code
def test_the_human_like_driving_is_asked_by_the_call_never_a_setting(mx, monkeypatch):
    """`human: true` on click / hover / drag / fill: done by the hand (pool._human), never sent to the tools child;
    without it the child does it at once. The tools offered carry the argument."""
    from types import SimpleNamespace

    from maxxing import browser
    from maxxing.browser import cdm, pool as pool_mod, replays
    tools = {t["name"]: t for t in cdm.offered(cdm.shipped_tools())}
    for name in ("click", "hover", "drag", "fill"):
        assert tools[name]["inputSchema"]["properties"]["human"]["type"] == "boolean"
    assert "human" not in tools["navigate_page"]["inputSchema"].get("properties", {})
    sent: list[dict] = []
    handed: list[str] = []

    class _Child:
        alive = True

        async def call(self, method, params):
            sent.append(params)
            return {"content": [{"type": "text", "text": "done"}]}

    p = pool_mod.Pool()
    b = SimpleNamespace(trail={}, tabs=None, watcher=None, last_use=0, pid="main")
    t = pool_mod.Turn("sess01", f"topic:{T}")
    t.child = _Child()

    async def turn(*a):
        return t

    async def ensure(pid):
        return b

    async def nothing(*a, **k):
        return None

    async def hand(b_, t_, name, args):
        handed.append(name)
        assert "human" not in args
        return {"content": [{"type": "text", "text": "by hand"}]}
    monkeypatch.setattr(pool_mod, "read_turn", lambda sid: {"owner": f"topic:{T}", "profile": "main"})
    monkeypatch.setattr(browser, "active_for", lambda *a, **k: True)
    monkeypatch.setattr(browser, "profile", lambda *a, **k: {"id": "main"})
    monkeypatch.setattr(replays, "log_action", lambda *a, **k: None)
    for attr, fn in (("exit_ready", nothing), ("ensure", ensure), ("_turn", turn), ("_level", nothing), ("_human", hand)):
        monkeypatch.setattr(p, attr, fn)
    asyncio.run(p.call("sess01", "click", {"uid": "1_2", "human": True}))
    assert handed == ["click"] and sent == []
    asyncio.run(p.call("sess01", "click", {"uid": "1_2"}))
    asyncio.run(p.call("sess01", "click", {"uid": "1_2", "human": False}))
    assert handed == ["click"] and sent == [{"name": "click", "arguments": {"uid": "1_2"}}] * 2   # never "human"


def test_type_text_fast_with_a_uid_clicks_the_field_before_typing(mx, monkeypatch):
    """type_text mode "fast" goes to the tools child, whose type_text has no uid: the field of the uid is clicked
    first, so the text never lands in whatever field has the focus; a failed click types nothing."""
    from types import SimpleNamespace

    from maxxing import browser
    from maxxing.browser import pool as pool_mod, replays
    sent: list[dict] = []
    fail = {"click": False}

    class _Child:
        alive = True

        async def call(self, method, params):
            sent.append(params)
            if params["name"] == "click" and fail["click"]:
                return {"isError": True, "content": [{"type": "text", "text": "no such uid"}]}
            return {"content": [{"type": "text", "text": "done"}]}

    p = pool_mod.Pool()
    b = SimpleNamespace(trail={}, tabs=None, watcher=None, last_use=0, pid="main")
    t = pool_mod.Turn("sess01", f"topic:{T}")
    t.child = _Child()

    async def turn(*a):
        return t

    async def ensure(pid):
        return b

    async def nothing(*a, **k):
        return None
    monkeypatch.setattr(pool_mod, "read_turn", lambda sid: {"owner": f"topic:{T}", "profile": "main"})
    monkeypatch.setattr(browser, "active_for", lambda *a, **k: True)
    monkeypatch.setattr(browser, "profile", lambda *a, **k: {"id": "main"})
    monkeypatch.setattr(replays, "log_action", lambda *a, **k: None)
    for attr, fn in (("exit_ready", nothing), ("ensure", ensure), ("_turn", turn), ("_level", nothing)):
        monkeypatch.setattr(p, attr, fn)
    asyncio.run(p.call("sess01", "type_text", {"text": "hunter2", "uid": "1_5", "mode": "fast"}))
    assert sent == [{"name": "click", "arguments": {"uid": "1_5"}},
                    {"name": "type_text", "arguments": {"text": "hunter2"}}]
    sent.clear()
    fail["click"] = True
    res = asyncio.run(p.call("sess01", "type_text", {"text": "hunter2", "uid": "1_9", "mode": "fast"}))
    assert res["isError"] and sent == [{"name": "click", "arguments": {"uid": "1_9"}}]
    sent.clear()
    asyncio.run(p.call("sess01", "type_text", {"text": "hi", "mode": "fast"}))          # no uid: no click
    assert sent == [{"name": "type_text", "arguments": {"text": "hi"}}]


def test_the_human_like_hand_travels_presses_and_carries():
    import random
    from maxxing.browser import human
    pts = human.path((10, 10), (600, 400), random.Random(3))
    assert 8 <= len(pts) <= 48 and pts[-1] == (600, 400)                       # a travel, ending exactly on the target
    assert any(abs((y - 10) - (x - 10) * 390 / 590) > 3 for x, y in pts[:-1])  # a curve, not the straight line
    box = {"x": 100, "y": 200, "w": 80, "h": 30, "vw": 1000, "vh": 700}
    for seed in range(20):
        x, y = human.point_in(box, random.Random(seed))
        assert 116 <= x <= 164 and 206 <= y <= 224                             # in the element, never on its edge

    class Cdp:
        def __init__(self):
            self.sent = []

        async def call(self, method, params=None, **kw):
            assert method == "Input.dispatchMouseEvent"
            self.sent.append(params)
            return {}

    async def run():
        cdp = Cdp()
        hand = human.Hand(cdp, "s1", pos=(5, 5), rng=random.Random(1), speed=0)
        await hand.click(300, 200, count=2)
        kinds = [e["type"] for e in cdp.sent]
        assert kinds[-4:] == ["mousePressed", "mouseReleased", "mousePressed", "mouseReleased"]
        assert [e["clickCount"] for e in cdp.sent[-4:]] == [1, 1, 2, 2] and kinds.count("mouseMoved") >= 8
        assert hand.pos == (300, 200)
        cdp.sent.clear()
        await hand.wheel(900)
        assert all(e["type"] == "mouseWheel" for e in cdp.sent) and len(cdp.sent) >= 7
        assert 899 <= sum(e["deltaY"] for e in cdp.sent) <= 901                # notch after notch, the whole way
        cdp.sent.clear()
        await hand.drag((300, 200), (700, 500))
        kinds = [e["type"] for e in cdp.sent]
        assert kinds[-1] == "mouseReleased" and kinds.count("mousePressed") == 1
        carried = cdp.sent[kinds.index("mousePressed") + 1:-1]
        assert carried and all(e["type"] == "mouseMoved" and e["buttons"] == 1 for e in carried)   # the button held
        assert (cdp.sent[-1]["x"], cdp.sent[-1]["y"]) == (700, 500) and not hand.down

    asyncio.run(run())




def test_a_window_nobody_opened_goes_to_the_tab_claude_just_used(tmp_path, monkeypatch):
    """The Google sign-in window of a "Continue with Google" button (FedCM) says no opener: it is the session's when
    Claude acted on one of its tabs a moment ago, the person's otherwise."""
    import time
    from maxxing import browser
    from maxxing.browser.pool import Browser, POPUP_S
    from maxxing.browser.tabs import Tabs
    monkeypatch.setattr(browser, "tabs_dir", lambda: tmp_path)
    t = Tabs("main")
    b = Browser({"id": "main"}, t)
    t.claim({"kind": "session", "sid": "s1"}, nav="session:s1")
    assert t.resolve({"type": "page", "targetId": "A", "url": "https://shop.example/login"})["nav"] == "session:s1"
    # nobody acted: a page without an opener is the person's
    assert t.resolve({"type": "page", "targetId": "B", "url": "https://x.example/"})["nav"] != "session:s1"
    # Claude clicked in A a moment ago: the window that appears by itself is the session's
    b.claude_at["A"] = time.time()
    assert t.resolve({"type": "page", "targetId": "C", "url": "https://accounts.example/signin"})["nav"] == "session:s1"
    # long after: the person's again
    b.claude_at["A"] = time.time() - POPUP_S - 1
    assert t.resolve({"type": "page", "targetId": "D", "url": "https://y.example/"})["nav"] != "session:s1"


@pytest.mark.parametrize("case", ["picker", "hidden_field", "nothing", "stale_uid", "snapshot"])
def test_upload_file_is_done_by_harness_and_the_tools_child_never_gets_a_path(case):
    """upload_file: the tools child only gets a click on the uid (never a file path, so it keeps its own path checks);
    the picker that click opens is filled by Harness, else the page's only file field, else a clear error."""
    from types import SimpleNamespace

    from maxxing.browser import cdm, pool as pool_mod
    assert not [a for a in cdm.ARGS if "unrestricted" in a]

    child_calls: list[dict] = []
    given: list[tuple] = []

    class _Child:
        async def call(self, method, params):
            child_calls.append(params)
            if params["name"] == "take_snapshot":
                return {"content": [{"type": "text", "text": "the snapshot"}]}
            if case == "stale_uid":                      # the button is gone (the page changed)
                return {"isError": True, "content": [{"type": "text", "text": "No such element 1_4"}]}
            if case in ("picker", "snapshot"):           # the click opened the page's picker
                w.choosers["t1"] = {"tid": "t1", "node": 7, "multiple": True}
            return {"content": [{"type": "text", "text": "clicked"}]}

    class _Cdp:
        async def call(self, method, params, session=None, timeout=None):
            if method == "DOM.getDocument":
                return {"root": {"nodeId": 1}}
            if method == "DOM.querySelectorAll":
                return {"nodeIds": [5] if case in ("hidden_field", "stale_uid") else [5, 6]}
            if method == "DOM.getAttributes":
                return {"attributes": ["type", "file"]}
            if method == "DOM.setFileInputFiles":
                given.append(("field", tuple(params["files"]), params["nodeId"]))
            return {}

    class _W:
        cdp = _Cdp()
        choosers: dict = {}

        def front(self, nav):
            return "t1"

        def chooser_of(self, nav):
            return self.choosers.get("t1")

        async def _session(self, tid):
            return "s1"

        async def give_files(self, nav, paths):
            given.append(("picker", tuple(paths)))
            self.choosers.pop("t1", None)

    w = _W()
    p = pool_mod.Pool()
    b = SimpleNamespace(watcher=w, pid="main")
    t = SimpleNamespace(child=_Child(), last_target="t1", nav="session:s")
    staged = ["/mxrun/uploads/a/one.png", "/mxrun/uploads/a/two.png"]
    handed: dict = {"files": False}
    res = asyncio.run(p._upload(b, t, "1_4", staged, {}, snapshot=case == "snapshot", handed=handed))
    click = {"name": "click", "arguments": {"uid": "1_4"}}
    if case == "snapshot":                               # includeSnapshot: the page after the files
        assert child_calls == [click, {"name": "take_snapshot", "arguments": {}}]
        assert [c["text"] for c in res["content"]][-1] == "the snapshot"
    else:
        assert child_calls == [click]                    # no path ever reaches the child
    assert handed["files"] is (case in ("picker", "hidden_field", "snapshot"))
    if case in ("picker", "snapshot"):
        assert not res.get("isError") and given == [("picker", tuple(staged))]
    elif case == "hidden_field":
        assert not res.get("isError") and given == [("field", tuple(staged[:1]), 5)]   # not multiple: the first
        assert "only the first" in res["content"][0]["text"]
    elif case == "stale_uid":                            # never the page's other field instead
        assert res["isError"] and given == [] and "No such element" in res["content"][0]["text"]
    else:
        assert res["isError"] and given == [] and "No file picker" in res["content"][0]["text"]
    assert asyncio.run(p._upload(b, t, "", staged, {}))["isError"]


@pytest.mark.parametrize("case", ["restart", "missing_file", "no_picker", "given"])
def test_upload_file_through_pool_call_never_retries_with_paths_and_removes_unused_copies(mx, monkeypatch, tmp_path, case):
    """A tools child that stopped before the click: no retry with the staged paths (its uid is gone), a clear answer.
    Copies that no page got (a file missing, nothing opened, a restart) are removed at once; given ones stay."""
    from types import SimpleNamespace

    from maxxing import browser
    from maxxing.browser import cdm, pool as pool_mod, replays
    monkeypatch.setenv("MAXXING_BROWSER_LAUNCH", "direct")
    sent: list[dict] = []

    class _Child:
        alive = True

        async def call(self, method, params):
            if case == "restart":
                self.alive = False
                raise cdm.NotSent("the browser tools stopped (broken pipe)")
            sent.append(params)
            return {"content": [{"type": "text", "text": "clicked"}]}

    b = SimpleNamespace(trail={}, tabs=None, watcher=None, last_use=0, pid="main", run=tmp_path / "run")
    t = pool_mod.Turn("sess01", f"topic:{T}")
    t.child = _Child()

    def claude_file(b_, owner_path, raw):
        if raw == "missing.mp4":
            raise browser.BrowserError(404, "upload", "No such file: missing.mp4")
        return pool_mod.stage(b_, raw, data=b"x" * 10)

    async def turn(*a):
        return t

    async def ensure(pid):
        return b

    async def nothing(*a, **k):
        return None

    async def upload(b_, t_, uid, staged, before, snapshot=False, handed=None):
        await t_.child.call("tools/call", {"name": "click", "arguments": {"uid": uid}})
        if case == "given":
            handed["files"] = True
            return {"content": [{"type": "text", "text": "File picker filled"}]}
        return pool_mod._error("No file picker opened")
    p = pool_mod.Pool()
    monkeypatch.setattr(cdm, "shipped_tools", lambda: [])
    monkeypatch.setattr(pool_mod, "read_turn", lambda sid: {"owner": f"topic:{T}", "profile": "main"})
    monkeypatch.setattr(pool_mod, "claude_file", claude_file)
    monkeypatch.setattr(browser, "active_for", lambda *a, **k: True)
    monkeypatch.setattr(browser, "profile", lambda *a, **k: {"id": "main"})
    monkeypatch.setattr(replays, "log_action", lambda *a, **k: None)
    monkeypatch.setattr(p, "exit_ready", nothing)
    monkeypatch.setattr(p, "ensure", ensure)
    monkeypatch.setattr(p, "_turn", turn)
    monkeypatch.setattr(p, "_level", nothing)
    monkeypatch.setattr(p, "_upload", upload)
    files = ["one.mp4", "missing.mp4"] if case == "missing_file" else ["one.mp4", "two.mp4"]
    res = asyncio.run(p.call("sess01", cdm.UPLOAD_TOOL, {"uid": "1_4", "filePaths": files}))
    left = [x for x in (b.run / "uploads").rglob("*") if x.is_file()]
    assert not any("filePaths" in c.get("arguments", {}) for c in sent)        # never the child's own upload_file
    if case == "given":
        assert not res.get("isError") and len(left) == 2                       # the page may still read them
    else:
        assert res["isError"] and left == []
    if case == "restart":
        assert "take_snapshot" in res["content"][0]["text"]
    assert asyncio.run(p.call("sess01", cdm.UPLOAD_TOOL, {"filePaths": ["one.mp4"]}))["isError"]   # no uid: no copy
    assert [x for x in (b.run / "uploads").rglob("*") if x.is_file()] == left


def test_the_vnc_stream_needs_a_one_use_token_the_cookie_and_the_same_origin(client, mx, monkeypatch):
    """The noVNC stream drives a signed-in browser: like the live view and the terminal, it needs a fresh token of
    POST /live-token on top of the cookie and the page's own origin."""
    from starlette.websockets import WebSocketDisconnect

    from maxxing import browser, security
    from maxxing.api import browser as api_browser
    client.put("/api/settings", json={"browser_feature": True})
    monkeypatch.setattr(browser, "display", lambda: "stream")          # past the keys: a server without the screen
    origin = {"origin": "http://testserver"}

    def code(url, headers):
        opened = []
        with pytest.raises(WebSocketDisconnect) as e:
            with client.websocket_connect(url, headers=headers) as ws:
                opened.append(True)
                ws.receive_bytes()
        # always accepted then closed: a refused handshake reaches the page as 1006, which noVNC retries forever
        assert opened, e.value.code
        return e.value.code
    url = "/api/browser/vnc/main/ws?nav=me"
    assert code(url, origin) == 4403                                         # no token
    assert code(url + "&t=nope", origin) == 4403
    tok = client.post("/api/browser/live-token").json()["token"]
    assert code(f"{url}&t={tok}", {"origin": "https://evil.example.com"}) == 4403
    tok = client.post("/api/browser/live-token").json()["token"]
    assert code(f"{url}&t={tok}", origin) == 4409                            # past the keys: told the screen is missing
    assert code(f"{url}&t={tok}", origin) == 4403                            # used once
    tok = client.post("/api/browser/live-token").json()["token"]
    client.cookies.delete(security.COOKIE)
    assert code(f"{url}&t={tok}", origin) == 4403                            # a token without the signed-in cookie
    client.cookies.set(security.COOKIE, security.make_cookie())
    tok = client.post("/api/browser/live-token").json()["token"]
    assert code(f"/api/browser/vnc/nosuch/ws?nav=me&t={tok}", origin) == 4404   # an unknown profile: final
    tok = client.post("/api/browser/live-token").json()["token"]
    later = time.time() + api_browser.LIVE_TOKEN_S + 1
    monkeypatch.setattr(api_browser.time, "time", lambda: later)
    assert code(f"{url}&t={tok}", origin) == 4403                            # expired


def test_the_vnc_screen_is_opened_with_a_cookie_and_without_ac():
    """Without a unit (rootless install) the screen's socket /tmp/.X11-unix/X<N> is shared with every account."""
    sh = __import__("maxxing.browser.unit", fromlist=["HOST_SH"]).HOST_SH.read_text()
    xvfb = next(line for line in sh.splitlines() if line.strip().startswith("Xvfb "))
    assert " -ac" not in xvfb and '-auth "$XAUTHORITY"' in xvfb
    assert 'export XAUTHORITY="$R/Xauthority"' in sh
    from maxxing.browser import unit
    assert ("xauth", "xauth") in unit.VNC_TOOLS


def _free_port() -> int:
    import socket
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.mark.skipif(os.geteuid() != 0 or not all(shutil.which(b) for b in ("Xvfb", "xauth", "xdpyinfo", "runuser", "socat")),
                    reason="needs root, Xvfb, xauth, xdpyinfo, runuser and socat")
def test_another_account_of_the_server_cannot_reach_the_vnc_screen(tmp_path):
    """host.sh in direct mode: the browser (here a script) reaches the screen, the account nobody is refused."""
    import signal
    from maxxing.browser import unit
    n = next(i for i in range(150, 400) if not Path(f"/tmp/.X11-unix/X{i}").exists() and not Path(f"/tmp/.X{i}-lock").exists())
    run = tmp_path / "run"
    run.mkdir(mode=0o700)
    chrome = tmp_path / "chrome"
    chrome.write_text('#!/bin/sh\nxdpyinfo -display "$DISPLAY" >/dev/null 2>&1; echo "$? $XAUTHORITY" > "$MX_RUN/own"\nexec sleep 60\n')
    chrome.chmod(0o755)
    env = {k: v for k, v in os.environ.items() if k not in ("XAUTHORITY", "DISPLAY")}
    env.update(MX_RUN=str(run), MX_VNC="1", MX_DISPLAY=str(n), MX_SCREEN="640x480", MX_CHROME=str(chrome),
               MX_PROXY_PORT=str(_free_port()), MX_CDP_PORT=str(_free_port()))
    p = subprocess.Popen(["/bin/sh", str(unit.HOST_SH)], env=env, start_new_session=True,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        assert wait_for(lambda: (run / "own").exists(), timeout=20)
        other = subprocess.run(["runuser", "-u", "nobody", "--", "xdpyinfo", "-display", f":{n}"],
                               capture_output=True, text=True, timeout=20, cwd="/",
                               env={k: v for k, v in env.items() if not k.startswith("MX_")} | {"HOME": "/nonexistent"})
        assert other.returncode != 0, other.stdout[:200]
        assert (run / "own").read_text().split() == ["0", str(run / "Xauthority")]
        assert (run / "Xauthority").stat().st_mode & 0o077 == 0
    finally:
        with contextlib.suppress(ProcessLookupError):
            os.killpg(p.pid, signal.SIGTERM)
        p.wait(10)


def test_the_server_stopping_stops_every_browser_at_once_and_kills_what_is_cut_short(monkeypatch):
    """Server shutdown: every profile is stopped at the same time within one deadline; a browser whose graceful quit
    is cut short is killed at once, its tools child too, and its proxy no longer listens."""
    from types import SimpleNamespace

    from maxxing.browser import pool as pool_mod, unit

    killed: list[str] = []
    started: list[str] = []

    async def slow_stop(slug, proc, run=None):
        started.append(slug)
        try:
            await asyncio.sleep(30)                          # a profile that takes long to write its state
        except asyncio.CancelledError:
            unit.kill_now(slug, proc)
            raise
    monkeypatch.setattr(unit, "stop", slow_stop)
    monkeypatch.setattr(unit, "kill_now", lambda slug, proc: killed.append(slug))

    class _Proxy:
        def __init__(self):
            self.listening = True

        def close(self):
            self.listening = False

        async def stop(self):
            self.close()

    class _Proc:
        returncode = None

        def kill(self):
            self.returncode = -9

    async def go():
        p = pool_mod.Pool()
        bs = []
        for pid in ("a", "b", "c"):
            t = SimpleNamespace(child=SimpleNamespace(proc=_Proc()))

            async def turn_stop(t=t):
                pass
            t.stop = turn_stop
            b = SimpleNamespace(pid=pid, state="running", released=asyncio.Event(), turns={"s": t}, watcher=None,
                                proc=None, run=None, proxy=_Proxy(),
                                tabs=SimpleNamespace(all_asleep=lambda: None, save=lambda: None))
            p.browsers[pid] = b
            bs.append(b)
        t0 = time.monotonic()
        with contextlib.suppress(asyncio.TimeoutError):
            await asyncio.wait_for(p.stop_all(), 0.5)
        return bs, time.monotonic() - t0, p
    bs, took, p = asyncio.run(go())
    assert sorted(started) == ["a", "b", "c"] and set(killed) == {"a", "b", "c"}     # all asked, none left running
    assert took < 2 and not p.browsers
    assert all(not b.proxy.listening and b.turns["s"].child.proc.returncode == -9 for b in bs)


def test_installing_the_screen_stops_only_profiles_still_idle_once_the_start_lock_is_taken(monkeypatch):
    """After the screen install, a profile shown another way restarts at its next use - unless it is starting, busy,
    asked something, or became busy while another profile's start held the lock."""
    from types import SimpleNamespace

    from maxxing.browser import asks, pool as pool_mod

    stopped: list[str] = []
    monkeypatch.setattr(asks, "pending_for_profile", lambda pid: pid == "asked")

    def fake(pid, state="running", display="headless"):
        b = SimpleNamespace(pid=pid, state=state, display=display, turns={}, watcher=None, control={})
        b.busy = lambda: bool(b.turns or b.control)
        return b

    async def go():
        p = pool_mod.Pool()

        async def stop_locked(pid, why):
            stopped.append(pid)
            p.browsers.pop(pid, None)
        p._stop_locked = stop_locked
        for b in (fake("late"), fake("idle"), fake("starting", "starting"), fake("asked"), fake("shown", display="vnc")):
            p.browsers[b.pid] = b
        busy = fake("busy")
        busy.turns = {"s": object()}
        p.browsers["busy"] = busy
        async with p._start_lock:                            # another profile is starting
            task = asyncio.create_task(p.stop_other_display("vnc"))
            await asyncio.sleep(0.05)
            p.browsers["late"].turns = {"s2": object()}      # a turn took it meanwhile
        await task
    asyncio.run(go())
    assert stopped == ["idle"]


def test_a_screen_that_could_not_be_installed_says_why_in_settings(client, mx, monkeypatch):
    """The browser installed, its screen not (noVNC download, a package): the browser works headless, and Settings
    shows why next to the Install button of the screen."""
    from maxxing.api import browser as api_browser
    from maxxing.browser import unit

    def setup(log_line, screen_error=None):
        log_line("The screen of the browser was not installed (download failed): ...")
        screen_error("download failed")
        return []
    monkeypatch.setattr(unit, "setup", setup)
    monkeypatch.setattr(unit, "available", lambda fresh=False: {"ok": True, "missing": []})
    monkeypatch.setattr(unit, "vnc_available", lambda fresh=False: {"ok": False, "missing": ["noVNC"]})
    for k, v in (("running", True), ("error", None), ("screen_error", None), ("log", [])):
        monkeypatch.setitem(api_browser._setup, k, v)
    api_browser._run_setup(False)
    st = client.get("/api/browser").json()["setup"]
    assert st["error"] is None and st["screen_error"] == "download failed" and st["running"] is False


def test_the_server_stopping_while_a_profile_starts_still_kills_every_browser(monkeypatch):
    """Server shutdown while another profile is starting (the start lock is held up to READY_TIMEOUT, longer than the
    shutdown deadline): stop_all cut short while waiting for the lock still kills every profile, its tools child,
    and closes its proxy."""
    from types import SimpleNamespace

    from maxxing.browser import pool as pool_mod, unit

    killed: list[str] = []
    monkeypatch.setattr(unit, "kill_now", lambda slug, proc: killed.append(slug))

    class _Proxy:
        def __init__(self):
            self.listening = True

        def close(self):
            self.listening = False

        async def stop(self):
            self.close()

    class _Proc:
        returncode = None

        def kill(self):
            self.returncode = -9

    async def go():
        p = pool_mod.Pool()
        bs = []
        for pid in ("a", "b"):
            t = SimpleNamespace(child=SimpleNamespace(proc=_Proc()))
            b = SimpleNamespace(pid=pid, state="running", released=asyncio.Event(), turns={"s": t}, watcher=None,
                                proc=None, run=None, proxy=_Proxy())
            p.browsers[pid] = b
            bs.append(b)
        release = asyncio.Event()

        async def starting():                                # another profile's start, waiting for its browser
            async with p._start_lock:
                await release.wait()
        holder = asyncio.create_task(starting())
        await asyncio.sleep(0.01)
        with contextlib.suppress(asyncio.TimeoutError):
            await asyncio.wait_for(p.stop_all(), 0.3)
        release.set()
        await holder
        return bs, p
    bs, p = asyncio.run(go())
    assert not p.browsers and sorted(killed) == ["a", "b"]
    assert all(not b.proxy.listening and b.turns["s"].child.proc.returncode == -9 for b in bs)


def test_a_refused_upload_leaves_no_folder_in_uploads(monkeypatch, tmp_path):
    """A copy refused for its size (413) leaves nothing behind: neither the file nor the folder made for it, that
    unstage() never sees."""
    import io
    from types import SimpleNamespace

    from maxxing import browser
    from maxxing.browser import pool as pool_mod

    monkeypatch.setenv("MAXXING_BROWSER_LAUNCH", "direct")
    b = SimpleNamespace(run=tmp_path / "run" / "main")
    ok = pool_mod.stage(b, "a.txt", data=b"hello")
    with pytest.raises(browser.BrowserError) as e:
        pool_mod.stage(b, "big.bin", src=io.BytesIO(b"x" * 100), limit=10)
    assert e.value.status == 413
    pool_mod.unstage(b, [ok])
    assert list((b.run / "uploads").iterdir()) == []
