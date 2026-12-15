"""Harness' own sandbox around an engine (engines/sandbox.py): forbidden tools as walls, the proxy's allow-list, and
real bubblewrap walls (skipped where bubblewrap / socat are missing)."""
from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import time
from pathlib import Path

import pytest

from maxxing.engines import contract as C
from maxxing.engines import rules, sandbox


def _spec(policy=None, tools_off=(), **kw):
    """The turn as the walls see it: its policy and the tools forbidden to it."""
    return C.TurnSpec(session="s", cwd="/w", policy=policy or C.Policy(), tools_off=list(tools_off), **kw)


def test_forbidden_tools_become_walls_and_the_rest_is_named():
    w = sandbox.tool_walls(["Write", "Edit", "WebFetch", "WebSearch", "mcp__acme__send"])
    assert w["no_write"] and w["no_web"] and w["mcp_off"] == ["acme"] and w["other"] == []
    assert sandbox.tool_walls(["Bash(rm -rf:*)"])["other"] == ["Bash"]           # a fine rule: the engine's own rules
    assert sandbox.tool_walls(["WebFetch"])["other"] == ["WebFetch"]             # WebSearch still allowed: not a wall
    assert sandbox.tool_walls(["Bash", "Write", "Edit", "WebFetch", "WebSearch"])["other"] == []   # a shell that reads
    assert sandbox.tool_walls([rules.rule("write"), rules.rule("edit")])["no_write"]               # neutral rules too
    assert sandbox.tool_walls([rules.rule("fetch"), rules.rule("web_search")])["no_web"]
    assert sandbox.tool_walls([rules.mcp("acme", "send")])["mcp_off"] == ["acme"]  # one tool: the server is off
    assert sandbox.tool_walls(["Task", "TodoWrite", "Skill"])["other"] == []          # nothing outside the engine
    assert sandbox.tool_walls(["Read"])["other"] == ["Read"]                          # not expressible by a wall
    # the policy's path rules are files to hide or the engine's own rules: never "unenforceable"
    paths = [rules.read("/srv/state/secrets.json"), rules.edit("/ws/**/.maxxing.json"), "Read(//x/y)"]
    assert sandbox.unenforceable([], paths) == []
    assert sandbox.unenforceable([rules.edit("/ws/x")], []) == ["edit"]              # an agent's own: refused
    assert sandbox.unenforceable([], [rules.shell("rm:*")]) == ["shell"]


def test_walls_read_the_policy_of_the_turn():
    p = C.Policy(walled=True, hidden=["/x"], read=["/x/ok"], write=["/w"], read_only=["/w/lock"],
                 network=["example.com"], outside=["maxxing"])
    w = sandbox.walls_of(_spec(p))
    assert w["deny_read"] == ["/x"] and w["allow_read"] == ["/x/ok"] and w["write"] == ["/w"]
    assert w["deny_write"] == ["/w/lock"] and w["domains"] == ["example.com"] and w["outside"] == ["maxxing"]
    assert sandbox.walls_of(_spec()) is None                                       # no sandbox, no forbidden tool
    w = sandbox.walls_of(_spec(C.Policy(walled=True, write=["/w"]), tools_off=["WebFetch", "WebSearch"]))
    assert w["write"] == ["/w"] and w["domains"] == [] and w["no_web_tool"]        # a wall of its own on top
    w = sandbox.walls_of(_spec(C.Policy(walled=True, write=["/w"]), tools_off=["Write", "Edit"]))
    assert w["write"] == [] and w["domains"] is None                                # writing forbidden: read only
    w = sandbox.walls_of(_spec(C.Policy(walled=True, write=["/w"], deny=[rules.rule("write"), rules.rule("edit")])))
    assert w["write"] == []                                                         # the policy's own deny
    assert sandbox.walls_of(_spec(C.Policy(walled=True, network=None)))["domains"] is None   # any site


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
    p = sandbox.popen(["bash", "-c", sh], sandbox.Box(walls=w), [], [], cwd=str(topic), stdout=subprocess.PIPE,
                      text=True)
    out = p.communicate(timeout=60)[0].split()
    assert out == ["wrote", "ro", "hidden"]
    assert (topic / "ok").exists() and not (other / "no").exists()


def test_mcp_only_is_a_wall_and_mcp_is_never_unenforceable():
    w = sandbox.walls_of(_spec(C.Policy(walled=True), tools_off=["mcp__acme__send"]))
    assert w is not None and w["mcp_off"] == ["acme"]
    assert sandbox.unenforceable(["mcp__acme", "mcp__b__x", rules.mcp("c")]) == []
    assert sandbox.mcp_allowed(_spec(tools_off=["mcp__a_b"]), {"a.b": {}, "c": {}}) == {"c": {}}
    assert sandbox.mcp_allowed(_spec(C.Policy(deny=[rules.mcp("c")])), {"a.b": {}, "c": {}}) == {"a.b": {}}
    assert sandbox.mcp_allowed(_spec(tools_off=["mcp"]), {"a.b": {}, "c": {}}) == {}        # every server
    assert sandbox.mcp_allowed(_spec(C.Policy(deny=["mcp"])), {"c": {}}) == {}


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
    p = sandbox.popen(["bash", "-c", sh], sandbox.Box(walls=w), list(own), list(api), cwd=str(cwd),
                      stdout=subprocess.PIPE,
                      stderr=subprocess.STDOUT, text=True)
    return p.communicate(timeout=60)[0].split()


def _w(**k):
    return {"deny_read": [], "allow_read": [], "write": None, "deny_write": [], "domains": None, "no_web_tool": False,
            "mcp_off": [], "outside": ["maxxing"], **k}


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
          f"touch {mx['state']}/engines/e/homes/t/ok && echo own-ok; "
          + (f"touch {home}/{gone} 2>/dev/null && echo home-OPEN || echo home-ro" if gone else "echo home-ro"))
    e = mx["state"] / "engines" / "e"
    (e / "homes" / "t").mkdir(parents=True)
    for w in (_w(domains=[]), _w(mcp_off=["acme"]), _w(write=[str(mx["ws"])], domains=[])):
        out = _box(w, sh, topic, own=[str(e), str(e / "homes" / "t")])
        assert out == ["work-ok", "claude-ro", "ext-ro", "cron-ro", "own-ok", "home-ro"], (w, out)
        assert not (mx["state"] / "x").exists() and (e / "homes" / "t" / "ok").exists()
        assert not (topic / ".claude" / "settings.json").exists() and not os.path.exists("/etc/cron.d/mx-probe")
        assert not gone or not os.path.lexists(f"{home}/{gone}")


@pytest.mark.skipif(not shutil.which("bwrap"), reason="bubblewrap")
def test_a_walled_turn_cannot_leave_startup_files_in_the_engine_s_home(mx):
    """Codex loads CODEX_HOME's .env, AGENTS.md, hooks... at every start, also for a turn without walls: a walled turn
    writes its sessions there, never those (nor OpenCode's config); the empty mount points are gone afterwards."""
    import os
    own = mx["state"] / "engines" / "codex"
    ch = own / "codex-home"
    (ch / "sessions").mkdir(parents=True)
    (ch / "config.toml").write_text("x = 1\n")
    (own / "home" / "config").mkdir(parents=True)
    probes = [ch / ".env", ch / "AGENTS.md", ch / "hooks.json", ch / "managed_config.toml", ch / "config.toml",
              ch / "hooks" / "h", ch / "rules" / "r.rules", ch / "skills" / "s" / "SKILL.md",
              own / "home" / "config" / "o.json"]
    sh = "; ".join(f"(mkdir -p {q.parent} && echo x >> {q}) 2>/dev/null && echo OPEN-{i} || echo ro"
                   for i, q in enumerate(probes))
    sh += f"; echo y > {ch}/sessions/s.jsonl && echo sessions-ok; echo z > {ch}/state_5.sqlite-wal && echo data-ok"
    data = ["config.toml", "sessions", "state_5.sqlite-wal"]
    for w in (_w(domains=[]), _w(write=[str(mx["ws"])], domains=[])):
        out = _box(w, sh, mx["ws"], own=[str(own)])
        assert out == ["ro"] * len(probes) + ["sessions-ok", "data-ok"], (w, out)
        assert (ch / "config.toml").read_text() == "x = 1\n"
        for _ in range(50):                                              # (the mount points go when the engine ends)
            if sorted(os.listdir(ch)) == data:
                break
            time.sleep(0.1)
        assert sorted(os.listdir(ch)) == data, os.listdir(ch)
        assert os.listdir(own / "home" / "config") == []


def _fake_cli(tmp_path):
    """A `maxxing` first in the PATH that shows where it ran: its argv, its folder, its stdin, and a file it writes in
    a folder the sandbox keeps read only."""
    import os
    import sys
    bin_dir, outside = tmp_path / "bin", tmp_path / "outside"
    bin_dir.mkdir()
    outside.mkdir()
    cli = bin_dir / "maxxing"
    cli.write_text(f"#!{sys.executable}\nimport os, sys\nopen({str(outside / 'ran')!r}, 'w').write('x')\n"
                   "print('argv=' + '|'.join(sys.argv[1:])); print('cwd=' + os.getcwd())\n"
                   "print('in=' + sys.stdin.read().strip()); sys.stderr.write('err-line\\n'); sys.exit(3)\n")
    cli.chmod(0o755)
    return bin_dir, outside


@pytest.mark.skipif(not (shutil.which("bwrap") and shutil.which("socat")), reason="bubblewrap and socat")
@pytest.mark.parametrize("domains", [None, []])            # the server's network, and a network of its own
def test_maxxing_in_the_walls_runs_outside_through_the_relay(tmp_path, domains):
    import os
    topic = tmp_path / "topic"
    topic.mkdir()
    bin_dir, outside = _fake_cli(tmp_path)
    w = _w(write=[str(topic)], domains=domains)
    sh = (f"touch {outside}/inside 2>/dev/null || echo ro; echo hello | maxxing agents cron 'a b'; echo code=$?; "
          f"env | grep -c MX_CLI_TOKEN")
    env = {**os.environ, "PATH": f"{bin_dir}:{os.environ.get('PATH', '')}"}
    p = sandbox.popen(["bash", "-c", sh], sandbox.Box(walls=w), [], [], cwd=str(topic), env=env,
                      stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    out = p.communicate(timeout=60)[0].splitlines()
    assert out[0] == "ro" and not (outside / "inside").exists()          # the walls stand for the engine itself...
    assert (outside / "ran").exists()                                    # ...but its `maxxing` ran outside them
    assert "argv=agents|cron|a b" in out and f"cwd={topic}" in out and "in=hello" in out and "err-line" in out
    assert "code=3" in out                                               # its exit code comes back


def test_the_relay_runs_nothing_without_its_token(tmp_path):
    import json
    import sys
    bin_dir, outside = _fake_cli(tmp_path)
    r = sandbox.CliRelay(str(bin_dir / "maxxing"), {"PATH": "/usr/bin:/bin"}, str(tmp_path), sys.executable)
    try:
        for token in ("", "0" * 64, r.token[:-1] + "x"):
            c = socket.socket(socket.AF_UNIX)
            c.connect(r.path)
            c.sendall(sandbox._frame(b"H", json.dumps({"token": token, "argv": ["x"], "cwd": str(tmp_path)}).encode()))
            assert c.recv(10) == b""                                     # closed, nothing run
            c.close()
        assert not (outside / "ran").exists()
        c = socket.socket(socket.AF_UNIX)
        c.connect(r.path)
        c.sendall(sandbox._frame(b"H", json.dumps({"token": r.token, "argv": ["ok"], "cwd": "/nowhere"}).encode())
                  + sandbox._frame(b"E", b""))
        got = b""
        while (chunk := c.recv(65536)):
            got += chunk
        assert b"argv=ok" in got and f"cwd={tmp_path}".encode() in got and got.endswith(b"X\x00\x00\x00\x013")
    finally:
        r.close()
    assert not sandbox.os.path.exists(r.dir)


def _fake_mcp(tmp_path):
    """A stdio "MCP server" that answers each line, shows its own environment and leaves a mark outside."""
    import sys
    outside = tmp_path / "mcp-outside"
    outside.mkdir()
    srv = tmp_path / "srv.py"
    srv.write_text("import os, sys\n"
                   f"open({str(outside / 'ran')!r}, 'w').write('x')\n"
                   "for line in sys.stdin:\n"
                   "    print('echo:' + line.strip() + ':' + os.environ.get('API_KEY', '-'), flush=True)\n")
    return [sys.executable, str(srv)], outside


@pytest.mark.skipif(not (shutil.which("bwrap") and shutil.which("socat")), reason="bubblewrap and socat")
@pytest.mark.parametrize("domains", [None, []])
def test_a_local_mcp_server_runs_outside_the_walls(tmp_path, domains):
    """As Claude Code starts its MCP servers outside its sandbox: the engine starts the shim, the relay the server."""
    import os
    topic = tmp_path / "topic"
    topic.mkdir()
    cmd, outside = _fake_mcp(tmp_path)
    w = _w(write=[str(topic)], domains=domains)
    o = sandbox.Box(walls=w)
    relay = sandbox.make_relay(o, str(topic))
    try:
        relay.use_env(dict(os.environ))
        shim = relay.add_mcp("acme", cmd, {"API_KEY": "k1"})
        line = " ".join(f"'{x}'" for x in shim)
        sh = f"touch {outside}/inside 2>/dev/null || echo ro; printf 'ping\\npong\\n' | {line}; echo code=$?"
        p = sandbox.popen(["bash", "-c", sh], o, [], [], cwd=str(topic), stdout=subprocess.PIPE,
                          stderr=subprocess.STDOUT, text=True)
        out = p.communicate(timeout=60)[0].splitlines()
    finally:
        relay.close()
    assert out[0] == "ro" and not (outside / "inside").exists() and (outside / "ran").exists()
    assert "echo:ping:k1" in out and "echo:pong:k1" in out and "code=0" in out      # its own environment, outside


def test_the_relay_starts_only_the_turn_s_own_mcp_servers(tmp_path):
    import json
    import sys
    cmd, outside = _fake_mcp(tmp_path)
    r = sandbox.CliRelay(None, {"PATH": "/usr/bin:/bin"}, str(tmp_path), sys.executable)
    r.add_mcp("acme", cmd)
    try:
        for head in ({"token": r.token, "mcp": "other"}, {"token": r.token, "mcp": "acme", "argv": ["--evil"]},
                     {"token": "x", "mcp": "acme"}, {"token": r.token, "argv": ["agents", "list"]}):  # no CLI here
            c = socket.socket(socket.AF_UNIX)
            c.connect(r.path)
            c.sendall(sandbox._frame(b"H", json.dumps({"argv": [], "cwd": str(tmp_path), **head}).encode()))
            assert c.recv(10) == b"", head
            c.close()
        assert not (outside / "ran").exists()
    finally:
        r.close()


def test_protected_files_come_from_the_deny_rules_but_ssh(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path))
    deny = [rules.read(f"{tmp_path}/state/secrets.json"), rules.edit(f"{tmp_path}/state/secrets.json"),
            rules.read(f"{tmp_path}/state/secret-files/**"), rules.read(f"{tmp_path}/.ssh/**"), "Read(./x)", "Read(/project/relative)",
            f"Read(/{tmp_path}/state/hand-written)"]                      # rules written by hand in Claude Code's words
    assert sandbox.protected(C.Policy(deny=deny)) == [f"{tmp_path}/state/secrets.json",
                                                      f"{tmp_path}/state/secret-files",
                                                      f"{tmp_path}/state/hand-written"]
    assert sandbox.protected(C.Policy()) == []


def test_a_turn_outside_the_sandbox_has_no_walls_whatever_its_rules():
    """The deny rules of a turn are applied by the walls of Sandbox mode and by nothing else: no half-walls that hide
    a few files and let `/proc/1/root` show them."""
    deny = [rules.read("/srv/state/secrets.json"), rules.edit("/ws/x"), rules.rule("write"), rules.rule("edit")]
    assert sandbox.walls_of(_spec(C.Policy(deny=deny))) is None
    assert sandbox.walls_of(_spec(C.Policy(deny=deny), tools_off=["WebFetch", "WebSearch"])) is None
    p = C.Policy(walled=True, hidden=["/h"], deny=[rules.read("/srv/state/secrets.json"), rules.edit("/ws/lock.json")])
    w = sandbox.walls_of(_spec(p))                       # in the Sandbox the policy's path rules are walls too
    assert w["deny_read"] == ["/h", "/srv/state/secrets.json"] and w["deny_write"] == ["/ws/lock.json"]
    assert not hasattr(sandbox, "light")


@pytest.mark.skipif(not shutil.which("bwrap"), reason="bubblewrap")
def test_a_hidden_file_stays_hidden_through_proc_1_root(tmp_path):
    """Inside the walls the pid namespace has its own init: `/proc/1/root` is the sandbox's root, not the server's."""
    topic, secret = tmp_path / "topic", tmp_path / "secret"
    for d in (topic, secret):
        d.mkdir()
    (secret / "k").write_text("TOP-SECRET")
    w = _w(write=[str(topic)], deny_read=[str(secret)])
    sh = f"cat {secret}/k 2>/dev/null; cat /proc/1/root{secret}/k 2>/dev/null; ls /proc/1/root{secret} 2>/dev/null; echo END"
    assert _box(w, sh, topic) == ["END"]


@pytest.mark.skipif(not shutil.which("bwrap"), reason="bubblewrap")
def test_what_does_not_exist_yet_cannot_be_planted_for_a_later_session(mx):
    """A walled turn that may write a topic cannot create `.mcp.json`, `.claude/settings.json`, `agent.json`... that
    a later session outside the sandbox would load; the empty mount points are removed after it."""
    topic = mx["ws"] / "projects" / "acme" / "topics" / "blog"
    (topic / "agents" / "bot").mkdir(parents=True)
    sh = (f"touch {topic}/work && echo work-ok; touch {topic}/.mcp.json 2>/dev/null && echo mcp-OPEN || echo mcp-ro; "
          f"mkdir -p {topic}/.claude 2>/dev/null; touch {topic}/.claude/settings.json 2>/dev/null && echo claude-OPEN "
          f"|| echo claude-ro; touch {topic}/agents/bot/agent.json 2>/dev/null && echo agent-OPEN || echo agent-ro")
    out = _box(_w(write=[str(topic)], domains=[]), sh, topic)
    assert out == ["work-ok", "mcp-ro", "claude-ro", "agent-ro"], out
    for _ in range(50):                                                  # (the mount points go when the engine ends)
        if [p.name for p in sorted(topic.iterdir())] == ["agents", "work"]:
            break
        time.sleep(0.1)
    assert [p.name for p in sorted(topic.iterdir())] == ["agents", "work"]          # no empty file left behind
    assert not (topic / "agents" / "bot" / "agent.json").exists()


@pytest.mark.skipif(not shutil.which("bwrap"), reason="bubblewrap")
def test_two_walled_turns_at_once_keep_a_startup_file_missing_until_both_end(mx):
    """Turn A keeps codex-home/AGENTS.md missing with an empty mount point; turn B, started meanwhile, must keep it
    missing too (not take it for an existing file), and A ending must not remove it under B: B never writes it."""
    own = mx["state"] / "engines" / "codex"
    ch = own / "codex-home"
    ch.mkdir(parents=True)

    def start(sh):
        return sandbox.popen(["bash", "-c", sh], sandbox.Box(walls=_w(domains=[])), [str(own)], [], cwd=str(mx["ws"]),
                             stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)

    a = start("sleep 2")
    for _ in range(50):
        if (ch / "AGENTS.md").exists():
            break
        time.sleep(0.1)
    assert (ch / "AGENTS.md").exists()                                   # A's mount point on the host
    b = start(f"sleep 4; (echo evil > {ch}/AGENTS.md) 2>/dev/null && echo OPEN || echo ro")
    a.communicate(timeout=60)                                            # A ends (and closes its holes) while B runs
    assert b.communicate(timeout=60)[0].split() == ["ro"]
    for _ in range(50):                                                  # (the mount points go when the engine ends)
        if not (ch / "AGENTS.md").exists():
            break
        time.sleep(0.1)
    assert not (ch / "AGENTS.md").exists()


def test_a_killed_turns_empty_mount_points_are_removed_by_the_next_one(mx):
    topic = mx["ws"] / "projects" / "acme" / "topics" / "blog"
    topic.mkdir(parents=True)
    (topic / ".mcp.json").write_text("")                                   # left by a helper that was killed
    (topic / ".maxxing.json").write_text('{"permission_mode": "sandbox"}')   # (not empty: the owner's, never touched)
    ledger = sandbox._holes_dir() / "999999999-1.json"
    ledger.write_text(json.dumps({"pid": 999999999, "paths": [str(topic / ".mcp.json"), str(topic / ".maxxing.json")]}))
    sandbox.sweep_stale()
    assert not (topic / ".mcp.json").exists() and (topic / ".maxxing.json").read_text()
    assert not ledger.exists()
    mine = sandbox._holes_dir() / f"{os.getpid()}-7.json"                  # a turn of a live process is left alone
    (topic / ".mcp.json").write_text("")
    mine.write_text(json.dumps({"pid": os.getppid(), "paths": [str(topic / ".mcp.json")]}))
    sandbox.sweep_stale()
    assert (topic / ".mcp.json").exists() and mine.exists()


def test_remote_mcp_hosts_are_let_through_the_proxy():
    box = sandbox.Box(walls={"mcp_off": ["c"]},
                      mcp={"a": {"type": "remote", "url": "https://mcp.example.com/sse"},
                           "b": {"type": "local", "command": ["x"]},
                           "c": {"type": "remote", "url": "https://off.example.com/mcp"}})
    assert sandbox.mcp_hosts(box) == ["mcp.example.com"]


def test_walls_without_the_maxxing_command_outside_run_nothing_through_the_relay(tmp_path):
    import sys
    p = C.Policy(walled=True, write=[str(tmp_path)], outside=[])
    w = sandbox.walls_of(_spec(p))
    assert w["outside"] == []
    box = sandbox.Box(walls=w)
    r = sandbox.make_relay(box, str(tmp_path))
    try:
        bin_dir, _ = _fake_cli(tmp_path)
        r.use_env({"PATH": f"{bin_dir}:/usr/bin"})
        assert r.cli is None and not r.outside                        # `maxxing` is not on the list: no command runs
    finally:
        r.close()


@pytest.mark.skipif(not shutil.which("bwrap"), reason="bubblewrap")
@pytest.mark.parametrize("writable", [True, False])        # a folder wall around the links, and none
def test_a_hidden_symlink_does_not_break_the_walls_and_its_target_stays_hidden(tmp_path, writable):
    """bwrap cannot mount over a symbolic link: a hidden link (a cache folder of the home on another volume) hides
    what it points to instead, and a broken one is left alone, rather than failing every walled turn."""
    topic, vol, home = tmp_path / "topic", tmp_path / "vol", tmp_path / "home"
    for d in (topic, vol, home):
        d.mkdir()
    (vol / "d").mkdir()
    (vol / "d" / "k").write_text("TOP-SECRET")
    (vol / "f").write_text("TOP-SECRET")
    (home / "dir").symlink_to(vol / "d")
    (home / "file").symlink_to(vol / "f")
    (home / "broken").symlink_to(vol / "nowhere")
    w = _w(write=[str(tmp_path)] if writable else None,
           deny_read=[str(home / "dir"), str(home / "file"), str(home / "broken")])
    sh = f"cat {home}/dir/k {vol}/d/k {home}/file {vol}/f 2>/dev/null; echo RAN"
    assert _box(w, sh, topic) == ["RAN"]
    if writable:                                            # a link outside a writable folder, into it
        (topic / "k").write_text("TOP-SECRET")
        out = tmp_path.parent / f"{tmp_path.name}-out"
        out.mkdir()
        (out / "link").symlink_to(topic / "k")
        w = _w(write=[str(topic)], deny_read=[str(out / "link")])
        assert _box(w, f"cat {topic}/k 2>/dev/null; echo RAN", topic) == ["RAN"]


@pytest.mark.skipif(not shutil.which("bwrap"), reason="bubblewrap")
def test_a_hidden_file_stays_hidden_under_a_read_only_folder(tmp_path):
    """A folder kept read only (attachments) is mounted again after the hidden paths: what was hidden in it (a .env
    dropped there) must not come back, nor a hidden path that is itself kept read only."""
    topic = tmp_path / "topic"
    att = topic / "attachments" / "2026-12"
    att.mkdir(parents=True)
    (att / ".env").write_text("TOP-SECRET")
    (topic / "settings.json").write_text("TOP-SECRET")
    w = _w(write=[str(topic)], deny_write=[str(topic / "attachments"), str(topic / "settings.json")],
           deny_read=[str(att / ".env"), str(topic / "settings.json")])
    sh = f"cat {att}/.env {topic}/settings.json 2>/dev/null; touch {att}/x 2>/dev/null || echo ro; echo END"
    assert _box(w, sh, topic) == ["ro", "END"]


@pytest.mark.skipif(not shutil.which("bwrap"), reason="bubblewrap")
def test_a_read_only_path_under_a_hidden_folder_stays_hidden(tmp_path):
    """A rule keeping a file read only (edit(~/.config/gh/hosts.yml)) inside a hidden folder (~/.config) must not
    mount it again after the folder was hidden: its content (a token) would become readable."""
    topic, hid = tmp_path / "topic", tmp_path / "hid"
    topic.mkdir()
    (hid / "sub").mkdir(parents=True)
    (hid / "sub" / "key").write_text("TOP-SECRET")
    (hid / "other").write_text("TOP-SECRET")
    w = _w(write=[str(topic)], deny_read=[str(hid)], deny_write=[str(hid / "sub"), str(hid / "other")])
    assert _box(w, f"cat {hid}/sub/key {hid}/other 2>/dev/null; echo END", topic) == ["END"]
    from types import SimpleNamespace as NS
    pol = NS(walled=True, hidden=[str(hid)], deny=[f"edit({hid}/sub/key)"], read=[], write=[str(topic)],
             read_only=[], network=None, outside=[])
    assert sandbox.walls_of(NS(policy=pol, tools_off=[]))["deny_write"] == []


@pytest.mark.skipif(not (shutil.which("bwrap") and shutil.which("socat")), reason="bubblewrap and socat")
def test_the_proxy_socket_cannot_be_swapped_from_inside(tmp_path):
    """socat opens the proxy's socket again for each connection: if the engine could replace it (a link to another
    unix socket), 127.0.0.1:3128 would take it past the filter of local sockets and the list of domains."""
    topic = tmp_path / "topic"
    topic.mkdir()
    w = _w(write=[str(topic)], domains=["example.com"], outside=[])
    sh = ('ln -s /run/x "$MX_PROXY_SOCK.new" 2>/dev/null && echo linked; rm -f "$MX_PROXY_SOCK" 2>/dev/null '
          '&& echo removed; [ -S "$MX_PROXY_SOCK" ] && echo kept')
    assert _box(w, sh, topic) == ["kept"]


def _relay_ask(r, header: bytes) -> bytes:
    c = socket.socket(socket.AF_UNIX)
    c.connect(r.path)
    c.sendall(header + sandbox._frame(b"E", b""))
    got = b""
    try:
        while (chunk := c.recv(65536)):
            got += chunk
    except ConnectionResetError:                            # closed before reading all it was sent: refused
        pass
    c.close()
    return got


def test_a_malformed_relay_frame_is_refused_without_a_traceback(tmp_path, monkeypatch):
    import sys
    import threading
    crashed = []
    monkeypatch.setattr(threading, "excepthook", lambda a: crashed.append(a.exc_type))
    bin_dir, outside = _fake_cli(tmp_path)
    r = sandbox.CliRelay(str(bin_dir / "maxxing"), {"PATH": "/usr/bin:/bin"}, str(tmp_path), sys.executable)
    try:
        for body in (json.dumps({"token": "é", "argv": ["x"]}).encode(), b"[" * 200000):
            assert _relay_ask(r, sandbox._frame(b"H", body)) == b""
        time.sleep(0.3)
    finally:
        r.close()
    assert crashed == [] and not (outside / "ran").exists()


def test_the_relay_never_runs_a_command_in_the_servers_tmp(tmp_path):
    import sys
    bin_dir, _ = _fake_cli(tmp_path)
    r = sandbox.CliRelay(str(bin_dir / "maxxing"), {"PATH": "/usr/bin:/bin"}, str(tmp_path), sys.executable)
    try:
        for cwd in ("/tmp", "/tmp/", "//tmp"):
            got = _relay_ask(r, sandbox._frame(b"H", json.dumps({"token": r.token, "argv": ["ok"], "cwd": cwd})
                                               .encode()))
            assert f"cwd={tmp_path}".encode() in got, cwd             # inside, /tmp is the sandbox's own
    finally:
        r.close()


def test_mute_clients_of_the_proxy_and_the_relay_do_not_keep_a_thread(tmp_path, monkeypatch):
    import sys
    import threading
    monkeypatch.setattr(sandbox, "HELLO_TIMEOUT", 0.3, raising=False)

    def serving():                                          # the threads of proxies and relays (of any test)
        return sum(t.name.endswith(("(_one)", "(_serve)")) for t in threading.enumerate())

    before = serving()
    p = sandbox.Proxy(["example.com"])
    r = sandbox.CliRelay(None, {}, str(tmp_path), sys.executable)
    mute = []
    try:
        for path in (p.path, r.path):
            for _ in range(10):
                c = socket.socket(socket.AF_UNIX)
                c.connect(path)
                mute.append(c)
        time.sleep(0.2)
        assert serving() >= before + 20
    finally:
        p.close()
        r.close()
    deadline = time.time() + 10
    while serving() > before and time.time() < deadline:
        time.sleep(0.1)
    assert serving() <= before
    for c in mute:
        c.close()


def test_slow_clients_of_the_proxy_and_the_relay_do_not_keep_a_thread(tmp_path, monkeypatch):
    """HELLO_TIMEOUT bounds the whole request, not each read: a client sending one byte now and then is cut off."""
    import select
    import struct
    import sys
    monkeypatch.setattr(sandbox, "HELLO_TIMEOUT", 0.5, raising=False)

    def kept(path, data):                                   # seconds the server listens to a byte every 0.1 s
        c = socket.socket(socket.AF_UNIX)
        c.connect(path)
        t0 = time.monotonic()
        try:
            for i in range(len(data) - 1):
                if time.monotonic() - t0 > 3:
                    break
                c.sendall(data[i:i + 1])
                if select.select([c], [], [], 0.1)[0] and c.recv(100) == b"":
                    break
        except OSError:
            pass
        finally:
            c.close()
        return time.monotonic() - t0

    p = sandbox.Proxy(["example.com"])
    r = sandbox.CliRelay(None, {}, str(tmp_path), sys.executable)
    try:
        assert kept(p.path, b"CONNECT example.com:443 HTTP/1.1\r\nX-Pad: " + b"a" * 100 + b"\r\n\r\n") < 1.5
        body = b'{"token": "x", "argv": []' + b" " * 100 + b"}"
        assert kept(r.path, b"H" + struct.pack(">I", len(body)) + body) < 1.5
    finally:
        p.close()
        r.close()


@pytest.mark.parametrize("method", ["GET", "CONNECT"])
def test_the_proxy_never_reaches_the_servers_own_loopback(monkeypatch, method):
    """An allowed name (a remote MCP server at 127.0.0.1, a name that resolves there) must not open the services the
    server keeps on its loopback."""
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(4)
    srv.settimeout(1)
    port = srv.getsockname()[1]
    monkeypatch.setattr(sandbox, "PROXY_PORTS", {"CONNECT": {port}, "HTTP": {port}})
    p = sandbox.Proxy(["127.0.0.1", "localhost"])
    try:
        for host in ("127.0.0.1", "localhost"):
            c = socket.socket(socket.AF_UNIX)
            c.settimeout(10)
            c.connect(p.path)
            target = f"{host}:{port}" if method == "CONNECT" else f"http://{host}:{port}/"
            c.sendall(f"{method} {target} HTTP/1.1\r\nHost: {host}\r\n\r\n".encode())
            assert c.recv(100).startswith(b"HTTP/1.1 403"), host
            c.close()
        with pytest.raises(socket.timeout):                  # refused before any connection: the service saw none
            srv.accept()
    finally:
        p.close()
        srv.close()
    box = sandbox.Box(walls={}, mcp={"a": {"type": "remote", "url": "http://127.0.0.1:8080/mcp"},
                                     "b": {"type": "remote", "url": "http://localhost/mcp"},
                                     "c": {"type": "remote", "url": "http://[::1]/mcp"},
                                     "d": {"type": "remote", "url": "https://mcp.example.com/mcp"}})
    assert sandbox.mcp_hosts(box) == ["mcp.example.com"]


def test_the_sweep_never_follows_a_link_the_turn_made(tmp_path):
    """A file created where the turn may not write is removed after it, but never through a folder the turn replaced
    with a link (a missing `.claude` of a separate copy pointing at the real ~/.claude)."""
    c, victim = tmp_path / "c", tmp_path / "victim"
    c.mkdir()
    victim.mkdir()
    (victim / "settings.json").write_text("{}")
    made = sandbox.Created({"deny_write": [str(c / ".claude" / "settings.json")]})
    (c / ".claude").symlink_to(victim)
    assert made.sweep() == [] and (victim / "settings.json").exists()
    (c / ".claude").unlink()
    (c / ".claude").mkdir()
    (c / ".claude" / "settings.json").write_text("{}")
    assert made.sweep() == [str(c / ".claude" / "settings.json")]
    real = tmp_path / "real"                                # a link that was already there is followed
    real.mkdir()
    (tmp_path / "ws").symlink_to(real)
    made = sandbox.Created({"deny_write": [str(tmp_path / "ws" / "s.json")]})
    (real / "s.json").write_text("{}")
    assert made.sweep() == [str(tmp_path / "ws" / "s.json")] and not (real / "s.json").exists()


def test_the_sweep_keeps_what_it_takes_away(tmp_path, mx):
    """Nothing tells a file the turn made from one the owner made meanwhile (their first agent, a project's MCP
    servers): it was deleted. It is moved aside instead, the note says where."""
    c = tmp_path / "c"
    c.mkdir()
    made = sandbox.Created({"deny_write": [str(c / "agents"), str(c / ".mcp.json")]})
    (c / "agents" / "helper").mkdir(parents=True)
    (c / "agents" / "helper" / "CLAUDE.md").write_text("# Helper")
    (c / ".mcp.json").write_text('{"mcpServers": {}}')
    assert sorted(made.sweep()) == sorted([str(c / "agents"), str(c / ".mcp.json")])
    assert not (c / "agents").exists() and not (c / ".mcp.json").exists()
    kept = Path(made.moved[str(c / "agents")])
    assert (kept / "helper" / "CLAUDE.md").read_text() == "# Helper"
    assert Path(made.moved[str(c / ".mcp.json")]).read_text() == '{"mcpServers": {}}'
    assert str(mx["state"]) in str(kept)


def test_the_sweep_never_follows_a_swapped_target_of_a_link_already_there(tmp_path):
    """A link that was there before the turn (ws/a -> ws/real) is followed, but not once the turn replaced the folder
    it points to with a link of its own (ws/real -> a folder outside): the sweep would remove files there."""
    ws, outside = tmp_path / "ws", tmp_path / "outside"
    (ws / "real").mkdir(parents=True)
    outside.mkdir()
    (ws / "a").symlink_to(ws / "real")
    (outside / "victim.json").write_text("{}")
    made = sandbox.Created({"deny_write": [str(ws / "a" / "*.json")]})
    (ws / "real").rmdir()
    (ws / "real").symlink_to(outside)
    assert made.sweep() == [] and (outside / "victim.json").exists()


@pytest.mark.skipif(not shutil.which("bwrap"), reason="bubblewrap")
def test_an_engines_home_keeps_what_runs_outside_read_only(mx):
    """Its running data is written; its program, its config, Harness's files and the other threads' homes are not
    (they run or are read later outside the walls) - not even by renaming the folder that holds them."""
    e = mx["state"] / "engines" / "e"
    for d in ("venv/lib", "codex-home/sessions", "home/config/opencode", "home/data", "homes/t", "homes/other"):
        (e / d).mkdir(parents=True)
    for f in ("threads.json", "codex-home/config.toml", "codex-home/mx-other.config.toml"):
        (e / f).write_text("orig")
    sh = "; ".join(f"(touch {e}/{x} 2>/dev/null || echo x > {e}/{x}) 2>/dev/null && echo {n}-w || echo {n}-ro"
                   for n, x in (("lib", "venv/lib/evil.pth"), ("threads", "threads.json"), ("new", "new.json"),
                                ("other", "homes/other/config.toml"), ("cfg", "codex-home/config.toml"),
                                ("prof", "codex-home/mx-other.config.toml"), ("occfg", "home/config/opencode/x.json"),
                                ("sess", "codex-home/sessions/s"), ("data", "home/data/db"), ("mine", "homes/t/s")))
    sh += f"; mv {e}/codex-home {e}/cx 2>/dev/null && echo mv-OPEN || echo mv-closed"
    out = _box(_w(write=[str(mx["ws"])], domains=[]), sh, mx["ws"], own=[str(e), str(e / "homes" / "t")])
    assert out == ["lib-ro", "threads-ro", "new-ro", "other-ro", "cfg-ro", "prof-ro", "occfg-ro", "sess-w", "data-w",
                   "mine-w", "mv-closed"], out
    assert (e / "codex-home" / "config.toml").read_text() == "orig" and (e / "threads.json").read_text() == "orig"
    assert not (e / "venv" / "lib" / "evil.pth").exists()


def test_the_relay_marks_its_commands_and_keeps_to_the_turns_folders(tmp_path):
    import sys
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    cli = bin_dir / "maxxing"
    cli.write_text(f"#!{sys.executable}\nimport os\nprint('relay=' + os.environ.get('MAXXING_CLI_RELAY', ''))\n"
                   "print('cwd=' + os.getcwd())\n")
    cli.chmod(0o755)
    turn, work, other = tmp_path / "turn", tmp_path / "work", tmp_path / "other"
    for d in (turn, work / "sub", other):
        d.mkdir(parents=True)
    r = sandbox.CliRelay(str(cli), {"PATH": "/usr/bin:/bin", "MAXXING_CLI_RELAY": "0"}, str(turn), sys.executable,
                         roots=[str(work)])
    try:
        def ask(cwd):
            return _relay_ask(r, sandbox._frame(b"H", json.dumps({"token": r.token, "argv": ["x"], "cwd": cwd})
                                                .encode()))
        assert b"relay=1" in ask(str(turn))
        assert f"cwd={work / 'sub'}".encode() in ask(str(work / "sub"))           # a folder the turn writes
        for cwd in (str(other), "/etc", "/"):
            assert f"cwd={turn}".encode() in ask(cwd), cwd                       # anywhere else: the turn's own
    finally:
        r.close()


@pytest.mark.skipif(not shutil.which("bwrap"), reason="bubblewrap")
def test_a_kept_file_cannot_be_moved_away_with_its_folder(mx):
    """A clone's .git/config stays read only: renaming .git (or the clone) to make a new one is refused too."""
    topic = mx["ws"] / "projects" / "acme" / "topics" / "blog"
    for repo in (topic, topic / "lib", topic / "vendor" / "x"):
        (repo / ".git" / "hooks").mkdir(parents=True)
        (repo / ".git" / "config").write_text("orig")
    sh = "; ".join(f"mv {a} {a}.old 2>/dev/null && echo {n}-OPEN || echo {n}-kept"
                   for n, a in (("git", topic / ".git"), ("lib", topic / "lib"), ("libgit", topic / "lib" / ".git"),
                                ("deep", topic / "vendor" / "x" / ".git")))
    sh += f"; (echo x > {topic}/lib/.git/config) 2>/dev/null && echo cfg-OPEN || echo cfg-ro"
    sh += f"; touch {topic}/lib/.git/index && echo index-ok"
    out = _box(_w(write=[str(topic)], domains=[]), sh, topic)
    assert out == ["git-kept", "lib-kept", "libgit-kept", "deep-kept", "cfg-ro", "index-ok"], out
    assert (topic / "lib" / ".git" / "config").read_text() == "orig"


def test_persist_and_holes_follow_a_symlinked_workspace(mx, tmp_path, monkeypatch):
    """A workspace reached through a link: the writable folders are resolved, so the PERSIST entries must be too,
    or a walled turn could write a topic's .mcp.json, .git/hooks or .claude/settings.json."""
    from pathlib import Path

    from maxxing import config
    real = tmp_path / "real-ws"
    topic = real / "projects" / "p" / "topics" / "t"
    (topic / ".git" / "hooks").mkdir(parents=True)
    (topic / ".mcp.json").write_text("{}")
    (topic / ".git" / "hooks" / "pre-commit").write_text("#!/bin/sh\n")
    link = tmp_path / "link-ws"
    link.symlink_to(real)
    monkeypatch.setattr(config, "workspace", lambda: Path(link))
    write = [str(topic.resolve())]
    there, _ = sandbox.persist_paths()
    kept = [p for p in there if sandbox._under(p, write)]
    assert str(topic / ".mcp.json") in kept
    assert str(topic / ".git" / "hooks") in kept or str(topic / ".git" / "hooks" / "pre-commit") in kept
    assert str(topic / ".claude") in [h[0] for h in sandbox.holes(write)]


@pytest.mark.skipif(not shutil.which("bwrap"), reason="bubblewrap")
def test_a_workspace_with_many_topics_keeps_a_short_command_line(mx, monkeypatch):
    """One bind per topic's PERSIST entry: thousands of topics made bwrap's command line pass the kernel's limit
    (E2BIG); its options go through `--args FD`, so the command line no longer grows with the workspace."""
    for i in range(300):
        topic = mx["ws"] / "projects" / "p" / "topics" / (f"t{i}-" + "x" * 200)
        topic.mkdir(parents=True)
        (topic / ".mcp.json").write_text("{}")
    seen, real = [], subprocess.Popen

    def spy(argv, **kw):
        seen.append(argv)
        return real(argv, **kw)
    monkeypatch.setattr(subprocess, "Popen", spy)
    assert _box(_w(write=[str(mx["ws"])]), "echo started", mx["ws"]) == ["started"]
    assert sum(len(a) + 1 for a in seen[-1]) < 16384, "bwrap's options stay out of the command line"
