"""Harness' own sandbox around an engine (engines/sandbox.py): forbidden tools as walls, the proxy's allow-list, and
real bubblewrap walls (skipped where bubblewrap / socat are missing)."""
from __future__ import annotations

import shutil
import socket
import subprocess

import pytest

from maxxing.engines import sandbox


def test_forbidden_tools_become_walls_and_the_rest_is_named():
    w = sandbox.tool_walls("Write,Edit,WebFetch,WebSearch,mcp__acme__send")
    assert w["no_write"] and w["no_web"] and w["mcp_off"] == ["acme"] and w["other"] == []
    assert sandbox.tool_walls("Bash(rm -rf:*)")["other"] == ["Bash"]            # a fine rule: the engine's own rules
    assert sandbox.tool_walls("WebFetch")["other"] == ["WebFetch"]              # WebSearch still allowed: not a wall
    assert sandbox.tool_walls("Bash,Write,Edit,WebFetch,WebSearch")["other"] == []   # a shell that only reads
    assert sandbox.tool_walls(None, "Read,Grep")["no_write"]                     # --tools: only those
    assert sandbox.tool_walls(None, "")["no_web"]                                # --tools "": none at all


def test_walls_read_the_sandbox_block_of_the_settings():
    o = {"--settings": '{"sandbox": {"enabled": true, "filesystem": {"denyRead": ["/x"], "allowWrite": ["/w"]},'
                       ' "network": {"allowedDomains": ["example.com"]}}}'}
    w = sandbox.walls(o)
    assert w["deny_read"] == ["/x"] and w["write"] == ["/w"] and w["domains"] == ["example.com"]
    assert sandbox.walls({"--settings": '{"permissions": {}}'}) is None          # no sandbox, no forbidden tool
    w = sandbox.walls({"--disallowedTools": "WebFetch,WebSearch"})
    assert w["write"] is None and w["domains"] == [] and w["no_web_tool"]


def test_host_allow_list():
    assert sandbox.host_allowed("api.example.com", ["*.example.com"])
    assert sandbox.host_allowed("example.com", ["*.example.com", "x"])
    assert not sandbox.host_allowed("evil-example.com", ["*.example.com"])
    assert not sandbox.host_allowed("example.org", ["example.com"])


def test_the_proxy_refuses_a_host_off_the_list():
    p = sandbox.Proxy(["example.com"])
    try:
        c = socket.socket(socket.AF_UNIX)
        c.connect(p.path)
        c.sendall(b"CONNECT evil.test:443 HTTP/1.1\r\nHost: evil.test\r\n\r\n")
        assert c.recv(100).startswith(b"HTTP/1.1 403")
        assert p.denied == ["evil.test"]
    finally:
        p.close()


@pytest.mark.skipif(not shutil.which("bwrap"), reason="bubblewrap")
def test_real_walls(tmp_path):
    topic, secret, other = tmp_path / "topic", tmp_path / "secret", tmp_path / "other"
    for d in (topic, secret, other):
        d.mkdir()
    (secret / "k").write_text("s")
    w = {"deny_read": [str(secret)], "allow_read": [], "write": [str(topic)], "deny_write": [], "domains": None,
         "no_web_tool": False, "mcp_off": []}
    sh = f"touch {topic}/ok && echo wrote; touch {other}/no 2>/dev/null || echo ro; cat {secret}/k 2>/dev/null || echo hidden"
    p = sandbox.popen(["bash", "-c", sh], {"_walls": w}, [], [], cwd=str(topic), stdout=subprocess.PIPE, text=True)
    out = p.communicate(timeout=60)[0].split()
    assert out == ["wrote", "ro", "hidden"]
    assert (topic / "ok").exists() and not (other / "no").exists()


def test_mcp_only_is_a_wall_and_mcp_is_never_unenforceable():
    w = sandbox.walls({"--disallowedTools": "mcp__acme__send"})
    assert w is not None and w["mcp_off"] == ["acme"]
    assert sandbox.unenforceable("mcp__acme,mcp__b__x") == []
    assert sandbox.mcp_allowed({"--disallowedTools": ["mcp__a.b"]}, {"a.b": {}, "c": {}}) == {"c": {}}


def test_the_proxy_opens_only_https_and_plain_http_ports():
    p = sandbox.Proxy(["example.com"])
    try:
        for req in (b"CONNECT example.com:22 HTTP/1.1\r\n\r\n", b"GET http://example.com:25/ HTTP/1.1\r\n\r\n",
                    b"CONNECT example.com:x HTTP/1.1\r\n\r\n"):
            c = socket.socket(socket.AF_UNIX)
            c.connect(p.path)
            c.sendall(req)
            assert c.recv(100).startswith(b"HTTP/1.1 403"), req
        for i in range(sandbox.DENIED_MAX + 20):                  # the list of refused names stays small
            c = socket.socket(socket.AF_UNIX)
            c.connect(p.path)
            c.sendall(f"CONNECT h{i}.test:443 HTTP/1.1\r\n\r\n".encode())
            c.recv(100)
        assert len(p.denied) == sandbox.DENIED_MAX
    finally:
        p.close()


def test_persist_list_names_harness_folders(mx):
    there, _ = sandbox.persist_paths()
    code = str(sandbox.Path(sandbox.__file__).resolve().parents[3])       # Harness's code
    for p in (str(mx["state"]), "/etc", "/usr", code):
        assert p in there


def _box(w, sh, cwd, own=(), api=()):
    p = sandbox.popen(["bash", "-c", sh], {"_walls": w}, list(own), list(api), cwd=str(cwd), stdout=subprocess.PIPE,
                      stderr=subprocess.STDOUT, text=True)
    return p.communicate(timeout=60)[0].split()


def _w(**k):
    return {"deny_read": [], "allow_read": [], "write": None, "deny_write": [], "domains": None, "no_web_tool": False,
            "mcp_off": [], **k}


ESCAPES = """
busctl --system list >/dev/null 2>&1 && echo bus-OPEN || echo bus-closed
python3 -c "import socket; socket.socket(socket.AF_UNIX).connect('/run/systemd/private')" 2>/dev/null \
  && echo systemd-OPEN || echo systemd-closed
python3 -c "import socket; socket.socket(socket.AF_UNIX)" 2>/dev/null && echo unix-OPEN || echo unix-closed
python3 -c "import socket; a, b = socket.socketpair(); a.send(b'x'); print('pair-' + b.recv(1).decode())"
[ -e /proc/{pid}/environ ] && echo proc-OPEN || echo proc-closed
ls -d /run/dbus /run/docker.sock /run/systemd/private /run/user 2>/dev/null | grep -q . && echo run-OPEN \
  || echo run-closed
mount -t tmpfs none /mnt 2>/dev/null && echo mount-OPEN || echo mount-closed
python3 -c "print('python-ok')"
"""


@pytest.mark.skipif(not shutil.which("bwrap") or not shutil.which("busctl"), reason="bubblewrap")
def test_no_way_out_through_local_services_or_the_servers_processes(mx):
    import os
    sh = ESCAPES.format(pid=os.getpid())
    for w in (_w(), _w(write=[str(mx["ws"])]), _w(write=[], domains=[])):
        out = _box(w, sh, mx["ws"])
        assert out == ["bus-closed", "systemd-closed", "unix-closed", "pair-x", "proc-closed", "run-closed",
                       "mount-closed", "python-ok"], (w, out)


@pytest.mark.skipif(not shutil.which("bwrap") or not shutil.which("socat"), reason="bubblewrap, socat")
def test_the_engine_reaches_the_proxy_through_the_bridge_under_the_filter(mx):
    sh = ("exec 3<>/dev/tcp/127.0.0.1/3128; printf 'CONNECT evil.test:443 HTTP/1.1\\r\\n\\r\\n' >&3; "
          "head -c 12 <&3; echo; curl -s -o /dev/null -w '%{http_code}' https://evil.test/ ; echo")
    out = _box(_w(write=[], domains=["example.com"]), sh, mx["ws"])
    assert out[:3] == ["HTTP/1.1", "403", "000"] or out[:2] == ["HTTP/1.1", "403"], out


@pytest.mark.skipif(not shutil.which("bwrap"), reason="bubblewrap")
def test_writing_allowed_but_not_where_it_would_run_later(mx):
    import os
    topic = mx["ws"] / "projects" / "acme" / "topics" / "blog"
    (topic / ".claude").mkdir(parents=True)
    (mx["ws"] / "extensions").mkdir()
    home = os.environ.get("HOME") or "/root"
    gone = next((n for n in (".bash_login", ".zlogin", ".zshenv", ".pam_environment")
                 if not os.path.lexists(f"{home}/{n}")), "")
    sh = (f"touch {topic}/work && echo work-ok; touch {topic}/.claude/settings.json 2>/dev/null && echo claude-OPEN "
          f"|| echo claude-ro; touch {mx['ws']}/extensions/x 2>/dev/null && echo ext-OPEN || echo ext-ro; "
          f"touch /etc/cron.d/mx-probe 2>/dev/null && echo cron-OPEN || echo cron-ro; "
          f"touch {mx['state']}/x 2>/dev/null; "
          f"touch {mx['state']}/engines/e/ok && echo own-ok; "
          + (f"touch {home}/{gone} 2>/dev/null && echo home-OPEN || echo home-ro" if gone else "echo home-ro"))
    (mx["state"] / "engines" / "e").mkdir(parents=True)
    for w in (_w(domains=[]), _w(mcp_off=["acme"]), _w(write=[str(mx["ws"])], domains=[])):
        out = _box(w, sh, topic, own=[str(mx["state"] / "engines" / "e")])
        assert out == ["work-ok", "claude-ro", "ext-ro", "cron-ro", "own-ok", "home-ro"], (w, out)
        assert not (mx["state"] / "x").exists() and (mx["state"] / "engines" / "e" / "ok").exists()
        assert not (topic / ".claude" / "settings.json").exists() and not os.path.exists("/etc/cron.d/mx-probe")
        assert not gone or not os.path.lexists(f"{home}/{gone}")
