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
