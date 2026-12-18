"""A topic's sessions on another server over SSH (remote_run.py): off by default, the engine's launch untouched, the
environment through stdin (filtered: no vault key, the Claude sign-in only when asked), refused rather than weakened.
A fake `ssh` runs the remote command here, in a folder that stands for the other server."""
from __future__ import annotations

import json
import os
import shlex
import stat
import sys
from pathlib import Path

import pytest

from conftest import FAKE_CLAUDE, all_events, wait_idle
from maxxing import config, remote_run, vault, workspace
from maxxing.engines import contract as C
from maxxing.infra import registry


@pytest.fixture
def far(mx, monkeypatch, topic):
    """A server `gpu` in Infra whose ssh runs here: HOME and the folder are a temp dir, `claude` is the fake one."""
    there = mx["tmp"] / "far"
    (there / "home").mkdir(parents=True)
    (there / "work").mkdir()
    bin_ = mx["tmp"] / "far-bin"
    bin_.mkdir()
    (bin_ / "claude").symlink_to(FAKE_CLAUDE)
    log = mx["tmp"] / "ssh.jsonl"
    ssh = bin_ / "ssh"
    ssh.write_text(f"""#!{sys.executable}
import json, os, subprocess, sys
a = sys.argv[1:]
cmd = a[a.index("--") + 2:]
with open({str(log)!r}, "a") as f:
    f.write(json.dumps({{"argv": a}}) + "\\n")
env = {{"HOME": {str(there / 'home')!r}, "PATH": {str(bin_)!r} + ":/usr/bin:/bin",
        "FAKE_CLAUDE_DIR": {os.environ.get('FAKE_CLAUDE_DIR', '')!r}}}
sys.exit(subprocess.call(["sh", "-c", " ".join(cmd)], env=env))
""")
    ssh.chmod(ssh.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setenv("PATH", f"{bin_}:{os.environ['PATH']}")
    monkeypatch.setenv("MAXXING_REMOTE_PATH", "")              # never a real `claude` of this machine
    key = mx["tmp"] / "id_test"
    key.write_text("not a real key")
    registry.add_server("gpu", "10.0.0.9", key=str(key))
    return {"dir": there / "work", "log": log}


def _calls(mx) -> list[dict]:
    try:
        return [json.loads(x) for x in (mx["fake_dir"] / "calls.jsonl").read_text().splitlines()]
    except OSError:
        return []


def test_off_by_default_and_checked(client, topic, far):
    assert remote_run.setting(topic) == {} and remote_run.target(topic) is None
    r = client.get("/api/infra/remote", params={"path": topic}).json()
    assert r["remote"] == {} and [s["name"] for s in r["servers"]] == ["gpu"]
    for bad in ({"server": "nope", "dir": "/w"}, {"server": "gpu", "dir": "relative"},
                {"server": "gpu", "dir": "/a b"}, {"server": "gpu", "dir": "/x/../etc"}):
        assert client.put("/api/infra/remote", json={"path": topic, **bad}).status_code == 400, bad
    r = client.put("/api/infra/remote", json={"path": topic, "server": "gpu", "dir": str(far["dir"])})
    assert r.status_code == 200 and r.json()["remote"] == {"server": "gpu", "dir": str(far["dir"]), "credentials": False}
    meta = json.loads((workspace.topic_dir(topic) / ".maxxing.json").read_text())
    assert meta["remote"]["server"] == "gpu"
    assert client.put("/api/infra/remote", json={"path": topic, "server": ""}).json()["remote"] == {}
    assert remote_run.setting(topic) == {}


def test_what_cannot_go_there_is_refused():
    assert "only Claude Code" in remote_run.unsupported("codex", "bypass", approvals=False, sandbox=False, guard=False)
    assert "Sandbox" in remote_run.unsupported("claude-code", "sandbox", approvals=False, sandbox=True, guard=False)
    assert "asking" in remote_run.unsupported("claude-code", "default", approvals=True, sandbox=False, guard=False)
    assert remote_run.unsupported("claude-code", "bypass", approvals=False, sandbox=False, guard=False) == ""
    assert remote_run.unsupported("claude-code", "acceptEdits", approvals=False, sandbox=False, guard=False) == ""


def test_wrap_keeps_the_launch_and_sends_only_the_claude_environment():
    plan = C.LaunchPlan(argv=["/root/.local/bin/claude", "-p", "--model", "x y"], cwd="/tmp",
                        env={"CLAUDE_CODE_OAUTH_TOKEN": "tok", "ANTHROPIC_BASE_URL": "u", "STRIPE_KEY": "sk",
                             "MAXXING_SESSION": "s1", "PATH": "/bin", "IS_SANDBOX": "1"}, first="")
    srv = {"name": "gpu", "host": "10.0.0.9", "user": "root", "port": 22, "key": ""}
    w = remote_run.wrap(plan, {"server": srv, "dir": "/w", "credentials": False}, "claude-code")
    assert w.argv[0] == "ssh" and "root@10.0.0.9" in w.argv and "tok" not in " ".join(w.argv)
    assert "STRIPE_KEY" not in w.env and "STRIPE_KEY" not in w.first and "sk" not in w.first.split("\n")[0]
    assert "CLAUDE_CODE_OAUTH_TOKEN" not in w.first                 # credentials off: the server's own sign-in
    assert "export ANTHROPIC_BASE_URL=u" in w.first and "export IS_SANDBOX=1" in w.first
    assert "claude -p --model 'x y'" in shlex.split(w.argv[-1])[-1]
    w = remote_run.wrap(plan, {"server": srv, "dir": "/w", "credentials": True}, "claude-code")
    assert "export CLAUDE_CODE_OAUTH_TOKEN=tok" in w.first
    with pytest.raises(remote_run.RemoteError):
        remote_run.wrap(plan, {"server": srv, "dir": "/w"}, "codex")
    assert "export CLAUDE_CODE_OAUTH_TOKEN=tok" in w.first


def test_a_turn_runs_there_with_the_topic_context(client, topic, mx, far):
    vault.put("STRIPE_KEY", "sk_live_secret")
    (workspace.topic_dir(topic) / "memory.md").write_text("# memo\n- the code word is PLUM\n")
    remote_run.save(topic, "gpu", str(far["dir"]), credentials=True)
    sid = client.post("/api/sessions", json={"path": topic, "message": "Hello NOTOOL"}).json()["id"]
    wait_idle(client, sid)
    s = client.get(f"/api/sessions/{sid}").json()
    assert s.get("error") in (None, ""), [e for e in all_events(client, sid) if e["type"] == "note"]
    calls = _calls(mx)
    assert len(calls) == 1 and calls[0]["cwd"] == str(far["dir"])            # in the folder of the other server
    argv = calls[0]["argv"]
    system = argv[argv.index("--append-system-prompt") + 1]
    assert "PLUM" in system and "runs on the server gpu" in system
    assert "--mcp-config" not in argv
    ssh = [json.loads(x) for x in far["log"].read_text().splitlines()]
    assert ssh and "sk_live_secret" not in json.dumps(ssh)
    assert any(e["type"] == "assistant" for e in all_events(client, sid))
    # a second message goes on in the same thread there
    client.post(f"/api/sessions/{sid}/messages", json={"text": "Again NOTOOL"})
    wait_idle(client, sid)
    assert len(_calls(mx)) == 2 and "--resume" in _calls(mx)[1]["argv"]


def test_a_sandboxed_topic_is_refused_not_weakened(client, topic, mx, far):
    remote_run.save(topic, "gpu", str(far["dir"]))
    workspace.set_topic_permission_mode(topic, "ask")
    sid = client.post("/api/sessions", json={"path": topic, "message": "Hello NOTOOL"}).json()["id"]
    wait_idle(client, sid)
    notes = [e["text"] for e in all_events(client, sid) if e["type"] == "note"]
    assert any("This topic runs on the server gpu" in n and "asking before actions" in n for n in notes), notes
    assert _calls(mx) == [] and not far["log"].exists()


def test_a_server_removed_from_infra_stops_the_turn(client, topic, mx, far):
    remote_run.save(topic, "gpu", str(far["dir"]))
    registry.remove_server("gpu")
    sid = client.post("/api/sessions", json={"path": topic, "message": "Hello NOTOOL"}).json()["id"]
    wait_idle(client, sid)
    notes = [e["text"] for e in all_events(client, sid) if e["type"] == "note"]
    assert any("no longer in Infra" in n for n in notes) and _calls(mx) == []


def test_check_and_the_cli(client, topic, mx, far, capsys):
    from maxxing import cli
    r = client.post("/api/infra/remote/check", json={"path": topic, "server": "gpu", "dir": str(far["dir"])}).json()
    assert r["ok"] is False and "not signed in" in r["error"]          # its own sign-in: none in that HOME
    r = client.post("/api/infra/remote/check", json={"path": topic, "server": "gpu", "dir": str(far["dir"]),
                                                     "credentials": True}).json()
    assert r["ok"] is True, r
    r = client.post("/api/infra/remote/check", json={"path": topic, "server": "gpu", "dir": "/nope/x"}).json()
    assert r["ok"] is False and "no folder" in r["error"]
    assert cli.main(["infra", "remote", topic, "gpu", str(far["dir"]), "--credentials"]) == 0
    assert "runs on gpu" in capsys.readouterr().out
    assert cli.main(["infra", "remote", topic, "--off"]) == 0
    assert remote_run.setting(topic) == {}
    assert cli.main(["infra", "remote", topic, "nope", "/w"]) == 2


def test_the_workspace_root_cannot_run_elsewhere(client, far):
    for path in ("/", ""):
        r = client.put("/api/infra/remote", json={"path": path, "server": "gpu", "dir": str(far["dir"])})
        assert r.status_code == 400 and r.json().get("code", "invalid_remote") == "invalid_remote", r.text
    assert remote_run.setting("") == {}

def test_context_of_a_topic_never_reads_a_link_or_a_fifo(tmp_path):
    """remote_run.context read CLAUDE.md/memory.md with a bare read_text: a FIFO named memory.md blocked
    the turn for ever, and a link put any file of the server in the prompt sent to the other server. It
    reads through spawn._read_head now - non-blocking, regular files only, never outside the workspace."""
    import threading
    ws = tmp_path / "ws"
    cwd = ws / "projects" / "p" / "topics" / "t"
    cwd.mkdir(parents=True)
    secret = tmp_path / "secret.txt"
    secret.write_text("TOPSECRET", encoding="utf-8")
    (cwd / "memory.md").symlink_to(secret)                          # a file of the server, outside the workspace
    assert "TOPSECRET" not in remote_run.context(str(cwd), str(ws))
    (cwd / "memory.md").unlink()
    os.mkfifo(cwd / "memory.md")                                    # a reader that never answers: must not block
    out = {}

    def run():
        out["text"] = remote_run.context(str(cwd), str(ws))

    t = threading.Thread(target=run, daemon=True)
    t.start()
    t.join(5)
    assert not t.is_alive(), "context() blocked on a FIFO"
    assert out.get("text") in ("", None)
