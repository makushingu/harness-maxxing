from __future__ import annotations

import json
import time

import pytest

from maxxing.engines import claude_code
from maxxing.sessions import normalize, service, store

from conftest import all_events, wait_for, wait_idle


def calls(mx) -> list[dict]:
    f = mx["fake_dir"] / "calls.jsonl"
    return [json.loads(x) for x in f.read_text().splitlines()] if f.exists() else []


def test_create_runs_first_turn(client, topic, mx):
    r = client.post("/api/sessions", json={"path": topic, "message": "Hello there", "model": "claude-haiku-4-5"})
    assert r.status_code == 200, r.text
    s = r.json()
    assert s["state"] == "running" and s["title"] == "Hello there" and s["model"] == "claude-haiku-4-5"
    s = wait_idle(client, s["id"])
    assert s["state"] == "idle" and s["turns"] == 1 and s["error"] is None
    assert s["real_model"] == "claude-haiku-4-5" and s["cost_usd"] == pytest.approx(0.0123)
    assert s["context_tokens"] == 3 + 1200 + 300 and s["context_window"] == 1000000
    assert s["last_text"] == "Echo: Hello there" and s["unread"] is True
    evs = all_events(client, s["id"])
    types = [e["type"] for e in evs]
    assert types[0] == "user" and "init" in types and types[-1] == "result"
    tool = next(e for e in evs if e["type"] == "tool_use")
    assert tool["summary"] == "Bash: ls -la" and tool["name"] == "Bash"
    res = next(e for e in evs if e["type"] == "tool_result")
    assert res["tool_use_id"] == tool["id"] and "CLAUDE.md" in res["text"] and res["is_error"] is False
    result = evs[-1]
    assert result["ok"] and result["model"] == "claude-haiku-4-5" and result["usage"]["cache_read"] == 2400
    assert all(isinstance(e["at"], float) for e in evs)
    c = calls(mx)[-1]
    assert "--session-id" in c["argv"] and "--model" in c["argv"]
    assert c["prompt"] == "Hello there" and c["cwd"] == str(mx["ws"] / topic)
    # seen clears unread
    client.post(f"/api/sessions/{s['id']}/seen")
    assert client.get(f"/api/sessions/{s['id']}").json()["unread"] is False
    # "Mark as unread" until read again, counted by the topic
    assert client.post(f"/api/sessions/{s['id']}/seen", json={"seen": False}).json() == {"ok": True}
    assert client.get(f"/api/sessions/{s['id']}").json()["unread"] is True
    tp = next(t for p in client.get("/api/workspace/tree").json()["projects"] for t in p["topics"] if t["path"] == topic)
    assert tp["unread"] == 1
    client.post(f"/api/sessions/{s['id']}/seen", json={"seen": True})
    assert client.get(f"/api/sessions/{s['id']}").json()["unread"] is False


def test_result_names_the_main_model_not_a_costlier_subagent(client, topic):
    # Claude Code's result lists every model of the turn; a sub-agent on another model may have cost more
    s = client.post("/api/sessions", json={"path": topic, "message": "SUBCOSTLY", "model": "claude-opus-5-5"}).json()
    s = wait_idle(client, s["id"])
    assert s["real_model"] == "claude-opus-5-5"
    result = all_events(client, s["id"])[-1]
    assert result["type"] == "result" and result["model"] == "claude-opus-5-5"
    assert result["context_window"] == 1000000


def test_hide_message_appends_a_hide_event(client, topic):
    s = client.post("/api/sessions", json={"path": topic, "message": "oops NOTOOL"}).json()
    wait_idle(client, s["id"])
    user = next(e for e in all_events(client, s["id"]) if e["type"] == "user")
    assert client.post(f"/api/sessions/{s['id']}/hide", json={"at": user["at"]}).json() == {"ok": True}
    assert client.post(f"/api/sessions/{s['id']}/hide", json={"at": user["at"], "hidden": False}).status_code == 200
    client.post(f"/api/sessions/{s['id']}/hide", json={"at": user["at"], "hidden": False})  # already shown: no line
    hides = [e for e in all_events(client, s["id"]) if e["type"] == "hide"]
    assert [(h["ref"], h["hidden"]) for h in hides] == [(user["at"], True), (user["at"], False)]
    assert client.post("/api/sessions/nope/hide", json={"at": 1.0}).status_code == 404
    assert client.post(f"/api/sessions/{s['id']}/hide", json={"at": 1.5}).status_code == 404     # no such message
    assert client.post(f"/api/sessions/{s['id']}/hide", json={"at": "x"}).status_code == 422
    assert normalize.normalize({"type": "mx_hide", "ref": "bad"}) == []


def test_a_summary_turn_keeps_its_kind_in_the_thread():
    """The thread folds the answer of a compaction / handoff into its request, not the answer to any message of Harness."""
    user = lambda kind: normalize.normalize({"type": "mx_user", "text": "x", "source": "system", "kind": kind, "at": 1})[0]
    assert [user(k).get("kind") for k in ("compact", "handoff", "seed", "user")] == ["compact", "handoff", "seed", None]


def test_second_turn_resumes_and_list(client, topic, mx):
    s = client.post("/api/sessions", json={"path": topic, "message": "one NOTOOL"}).json()
    wait_idle(client, s["id"])
    r = client.post(f"/api/sessions/{s['id']}/messages", json={"text": "two NOTOOL"}).json()
    assert r["queued"] is False
    s2 = wait_idle(client, s["id"])
    assert s2["turns"] == 2
    argv = calls(mx)[-1]["argv"]
    assert argv[argv.index("--resume") + 1] == s["id"]
    lst = client.get("/api/sessions", params={"path": topic}).json()
    assert [x["id"] for x in lst] == [s["id"]]
    assert client.get("/api/sessions", params={"path": "projects/other"}).json() == []


def test_queue_of_two_messages(client, topic, mx):
    s = client.post("/api/sessions", json={"path": topic, "message": "first PAUSE NOTOOL"}).json()
    # PAUSE keeps the first turn running ~1.5 s: the next two messages are queued behind it
    r1 = client.post(f"/api/sessions/{s['id']}/messages", json={"text": "second NOTOOL"}).json()
    r2 = client.post(f"/api/sessions/{s['id']}/messages", json={"text": "third NOTOOL"}).json()
    assert r1["queued"] and r2["queued"] and r2["session"]["queue"] >= 1
    s = wait_idle(client, s["id"], 40)
    assert s["turns"] == 3
    users = [e["text"] for e in all_events(client, s["id"]) if e["type"] == "user"]
    assert users == ["first PAUSE NOTOOL", "second NOTOOL", "third NOTOOL"]


def test_stop_and_clear_queue(client, topic):
    s = client.post("/api/sessions", json={"path": topic, "message": "SLOW please"}).json()
    client.post(f"/api/sessions/{s['id']}/messages", json={"text": "queued"})
    wait_for(lambda: any(e["type"] == "init" for e in all_events(client, s["id"])), 10)
    assert client.delete(f"/api/sessions/{s['id']}/queue").json() == {"ok": True}
    assert client.get(f"/api/sessions/{s['id']}").json()["queue"] == 0
    t0 = time.time()
    assert client.post(f"/api/sessions/{s['id']}/stop").json() == {"ok": True}
    s = wait_idle(client, s["id"], 15)
    assert time.time() - t0 < 12
    assert s["state"] == "idle" and s["error"] is None
    notes = [e for e in all_events(client, s["id"]) if e["type"] == "note"]
    assert any(n["text"] == "Stopped." for n in notes)
    # the session keeps working after a stop
    client.post(f"/api/sessions/{s['id']}/messages", json={"text": "after stop NOTOOL"})
    assert wait_idle(client, s["id"])["last_text"] == "Echo: after stop NOTOOL"


def test_failed_turn_sets_error(client, topic):
    s = client.post("/api/sessions", json={"path": topic, "message": "please FAIL"}).json()
    s = wait_idle(client, s["id"])
    assert s["state"] == "error" and "simulated failure" in s["error"]
    evs = all_events(client, s["id"])
    assert any(e["type"] == "note" and e["level"] == "error" for e in evs)
    assert any(e["type"] == "result" and e["ok"] is False for e in evs)


@pytest.mark.parametrize("fail", ["RESUME_FAIL", "RESUME_FAIL0"])    # 0: exit code 0, nothing on stderr (Claude 2.1.3xx)
def test_resume_failure_falls_back_to_new_thread(client, topic, mx, fail):
    s = client.post("/api/sessions", json={"path": topic, "message": "start NOTOOL"}).json()
    wait_idle(client, s["id"])
    client.post(f"/api/sessions/{s['id']}/messages", json={"text": f"{fail} NOTOOL"})
    s2 = wait_idle(client, s["id"])
    assert s2["state"] == "idle" and s2["turns"] == 2
    meta = store.read(s["id"])
    assert meta["csid"] != s["id"] and meta["fresh"] is False
    evs = all_events(client, s["id"])
    assert any(e["type"] == "note" and e["level"] == "warn" and "new thread" in e["text"] for e in evs)
    assert not any(e["type"] == "result" and not e["ok"] for e in evs)   # failed attempt hidden
    argv = calls(mx)[-1]["argv"]
    assert argv[argv.index("--session-id") + 1] == meta["csid"]


def test_a_thread_created_by_a_killed_turn_is_resumed(client, topic, mx):
    """A turn killed (server restart) after Claude created its new thread but before Harness recorded it: the next
    message resumes that thread instead of failing on "Session ID ... is already in use" forever."""
    s = client.post("/api/sessions", json={"path": topic, "message": "start NOTOOL"}).json()
    wait_idle(client, s["id"])
    store.update(s["id"], fresh=True)              # what the killed turn left: the thread exists, still "fresh"
    client.post(f"/api/sessions/{s['id']}/messages", json={"text": "again NOTOOL"})
    s2 = wait_idle(client, s["id"])
    assert s2["state"] == "idle" and s2["error"] is None and s2["last_text"] == "Echo: again NOTOOL"
    meta = store.read(s["id"])
    assert meta["csid"] == s["id"] and meta["fresh"] is False
    argv = calls(mx)[-1]["argv"]
    assert argv[argv.index("--resume") + 1] == s["id"]


def test_resuming_a_thread_of_a_killed_turn_frees_its_dead_process_claim(client, topic, mx, monkeypatch, tmp_path):
    """The killed turn's process left its claim on the thread: it is freed before that resume, as on every resume."""
    import json as _json
    import subprocess as _sp
    import sys as _sys
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "cc"))
    s = client.post("/api/sessions", json={"path": topic, "message": "start NOTOOL"}).json()
    wait_idle(client, s["id"])
    dead = _sp.Popen([_sys.executable, "-c", "pass"])
    dead.wait()
    claim = tmp_path / "cc" / "sessions" / f"{dead.pid}.json"
    claim.parent.mkdir(parents=True, exist_ok=True)
    claim.write_text(_json.dumps({"pid": dead.pid, "sessionId": s["id"], "procStart": "1"}))
    store.update(s["id"], fresh=True)
    client.post(f"/api/sessions/{s['id']}/messages", json={"text": "again NOTOOL"})
    assert wait_idle(client, s["id"])["error"] is None
    assert not claim.exists()


def test_attachments_and_uploads(client, topic, mx):
    r = client.post("/api/uploads", params={"path": topic},
                    files=[("file", ("a b.txt", b"hello", "text/plain")), ("file", ("a b.txt", b"x", "text/plain"))])
    assert r.status_code == 200, r.text
    files = r.json()["files"]
    assert files[0]["name"] == "a b.txt" and files[1]["name"] == "a b-1.txt" and files[0]["size"] == 5
    assert f"/{topic}/attachments/" in files[0]["path"]
    s = client.post("/api/sessions", json={"path": topic, "message": "see file NOTOOL",
                                           "attachments": [files[0]["path"]]}).json()
    s = wait_idle(client, s["id"])
    assert "(1 attachment received)" in s["last_text"]
    assert f"Attached files:\n- {files[0]['path']}" in calls(mx)[-1]["prompt"]
    user = all_events(client, s["id"])[0]
    assert user["attachments"] == [files[0]["path"]]
    bad = client.post("/api/sessions", json={"path": topic, "message": "x", "attachments": ["/nope/x"]})
    assert bad.status_code == 400


def test_a_session_created_muted_never_rings_the_phones(client, topic):
    s = client.post("/api/sessions", json={"path": topic, "message": "hi NOTOOL", "push": False}).json()
    assert s["push"] is False
    wait_idle(client, s["id"])
    assert client.get(f"/api/sessions/{s['id']}").json()["push"] is False


def test_search_patch_delete(client, topic):
    s = client.post("/api/sessions", json={"path": topic, "message": "find the zebra NOTOOL"}).json()
    wait_idle(client, s["id"])
    hits = client.get("/api/sessions/search", params={"q": "ZEBRA"}).json()
    assert hits and hits[0]["id"] == s["id"] and "zebra" in hits[0]["snippet"].lower()
    assert set(hits[0]) == {"id", "title", "path", "snippet", "at"}
    assert client.get("/api/sessions/search", params={"q": "nothing-like-this"}).json() == []
    p = client.patch(f"/api/sessions/{s['id']}", json={"title": "Renamed", "archived": True, "notify": True,
                                                       "model": "claude-opus-5-5"}).json()
    assert p["title"] == "Renamed" and p["archived"] and p["notify"] and p["model"] == "claude-opus-5-5"
    assert p["favorite"] is False
    fav = client.patch(f"/api/sessions/{s['id']}", json={"favorite": True}).json()
    assert fav["favorite"] is True and fav["title"] == "Renamed"          # other fields untouched
    assert client.get(f"/api/sessions/{s['id']}").json()["favorite"] is True
    assert client.patch(f"/api/sessions/{s['id']}", json={"favorite": False}).json()["favorite"] is False
    assert p["push"] is True                                         # rings the phones unless muted
    assert client.patch(f"/api/sessions/{s['id']}", json={"push": False}).json()["push"] is False
    assert client.get(f"/api/sessions/{s['id']}").json()["push"] is False
    assert client.get("/api/sessions", params={"archived": 0}).json() == []
    assert len(client.get("/api/sessions", params={"archived": 1}).json()) == 1
    tp = next(t for p in client.get("/api/workspace/tree").json()["projects"] for t in p["topics"] if t["path"] == topic)
    assert (tp["session_count"], tp["archived_count"]) == (0, 1)     # the tree's archived fold counts without the list
    assert client.delete(f"/api/sessions/{s['id']}").json() == {"ok": True}
    assert client.get(f"/api/sessions/{s['id']}").status_code == 404
    assert client.get("/api/sessions/not-a-uuid").status_code == 404


def test_compact_and_handoff(client, topic, mx):
    s = client.post("/api/sessions", json={"path": topic, "message": "work NOTOOL"}).json()
    assert client.post(f"/api/sessions/{s['id']}/compact").status_code in (400, 409)  # running or empty
    wait_idle(client, s["id"])
    assert client.post(f"/api/sessions/{s['id']}/compact").json() == {"ok": True}
    s2 = wait_idle(client, s["id"])
    assert s2["turns"] == 2                     # the summary turn only: no turn answers the summary
    meta = store.read(s["id"])
    assert meta["csid"] != s["id"] and meta["fresh"] and meta["seed"].startswith("Context of this session")
    assert "Summarize this conversation" in calls(mx)[-1]["prompt"]
    client.post(f"/api/sessions/{s['id']}/messages", json={"text": "go on NOTOOL"})
    wait_for(lambda: client.get(f"/api/sessions/{s['id']}").json()["turns"] == 3, 20)
    wait_idle(client, s["id"])
    last = calls(mx)[-1]                        # the next message starts the fresh thread and carries the summary
    assert "--session-id" in last["argv"] and last["prompt"].startswith("Context of this session")
    assert last["prompt"].endswith("go on NOTOOL")
    meta = store.read(s["id"])
    assert "seed" not in meta and not meta["fresh"]
    users = [e for e in all_events(client, s["id"]) if e["type"] == "user"]
    assert users[-1]["text"] == "go on NOTOOL"  # the summary is not displayed in the message
    new = client.post(f"/api/sessions/{s['id']}/handoff").json()
    assert new["title"].endswith("(cont.)") and new["id"] != s["id"]
    wait_for(lambda: client.get(f"/api/sessions/{s['id']}").json()["archived"], 20)
    n = wait_for(lambda: (lambda x: x if x["turns"] == 1 and x["state"] == "idle" else None)(
        client.get(f"/api/sessions/{new['id']}").json()), 20)
    assert n["path"] == topic
    users = [e for e in all_events(client, new["id"]) if e["type"] == "user"]
    assert users[0]["text"].startswith("Context carried over") and users[0]["source"] == "system"
    assert not n["last_text"]                   # the seed turn's acknowledgement is not shown as the last answer


def test_sse_stream(client, topic):
    """SSE needs a real server: TestClient buffers the whole (endless) body."""
    import socket
    import threading

    import httpx
    import uvicorn

    from maxxing import security
    from maxxing.app import create_app

    s = client.post("/api/sessions", json={"path": topic, "message": "stream me NOTOOL"}).json()
    wait_idle(client, s["id"])
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    server = uvicorn.Server(uvicorn.Config(create_app(), host="127.0.0.1", port=port, log_level="error",
                                           timeout_graceful_shutdown=2))
    th = threading.Thread(target=server.run, daemon=True)
    th.start()
    try:
        wait_for(lambda: server.started, 10)
        frames: list[tuple[str, dict]] = []
        cookies = {security.COOKIE: security.make_cookie()}
        with httpx.Client(base_url=f"http://127.0.0.1:{port}", cookies=cookies, timeout=10) as hc:
            with hc.stream("GET", f"/api/sessions/{s['id']}/stream", params={"from": 0}) as r:
                assert r.headers["content-type"].startswith("text/event-stream")
                event = None
                for line in r.iter_lines():
                    if line.startswith("event: "):
                        event = line[7:]
                    elif line.startswith("data: "):
                        frames.append((event, json.loads(line[6:])))
                        if len(frames) == 2:
                            assert [f[0] for f in frames] == ["events", "state"]
                            # a meta change (and only that) brings a new state frame
                            client.patch(f"/api/sessions/{s['id']}", json={"title": "Renamed"})
                        elif len(frames) > 2:
                            break
    finally:
        server.should_exit = True
        th.join(10)
    ev = next(d for e, d in frames if e == "events")
    st = next(d for e, d in frames if e == "state")
    assert ev["events"][0]["type"] == "user" and ev["next"] > 0
    assert st["id"] == s["id"] and st["state"] == "idle"
    assert frames[2][0] == "state" and frames[2][1]["title"] == "Renamed"


def test_turn_end_seen_quickly_while_running(client, topic):
    """While a session runs the watcher passes every WATCH_RUNNING_S: a turn end (Telegram reply, cron result) is
    reported well under the idle 1 s pass."""
    import time as _t
    lags: list[float] = []

    async def cb(session, result):
        lags.append(_t.time() - (store.read(session["id"]) or {}).get("finished_at", _t.time()))
    service.on_turn_end(cb)
    try:
        service.create_session(topic, message="wait PAUSE NOTOOL")
        wait_for(lambda: lags, 15)
        assert lags[0] < 0.75, lags
    finally:
        service._turn_cbs.clear()


def test_turn_latency_recorded_for_stats(client, topic):
    from maxxing import stats
    s = client.post("/api/sessions", json={"path": topic, "message": "lat NOTOOL"}).json()
    wait_idle(client, s["id"])
    lat = store.read(s["id"])["latency"]
    assert len(lat) == 1 and 0 <= lat[0][0] <= lat[0][1] < 30
    r = stats.compute()["latency"]
    assert r["turns"] >= 1 and r["start_s"] is not None and r["first_answer_s"] >= r["start_s"]


def test_turn_end_callback_and_wait_turn(client, topic):
    got: list = []

    async def cb(session, result):
        got.append((session["id"], result))
    service.on_turn_end(cb)
    try:
        s = service.create_session(topic, message="cb NOTOOL", source="cron", cron=True,
                                   env={"MX_TEST_VAR": "42"}, timeout_s=60)
        done = service.wait_turn(s["id"], 20)
        assert done["state"] == "idle" and done["archived"] is True     # cron success folds away
        wait_for(lambda: got, 10)
        sid, result = got[0]
        assert sid == s["id"] and result["ok"] and result["type"] == "result"
        assert service.last_assistant_text(s["id"]) == "Echo: cb NOTOOL"
    finally:
        service._turn_cbs.clear()


def test_env_and_vault_and_permission(client, topic, mx):
    from maxxing import config
    config.set_secret("vault", {"MX_TEST_VAR": {"value": "secret-1", "expose": True},
                                "HIDDEN": {"value": "x", "expose": False}})
    config.set_secret("claude_oauth_token", "tok-123456789")
    config.update_config(permission_mode="acceptEdits", default_model="claude-sonnet-5-5")
    s = client.post("/api/sessions", json={"path": topic, "message": "env NOTOOL"}).json()
    wait_idle(client, s["id"])
    c = calls(mx)[-1]
    assert c["env"]["MX_TEST_VAR"] == "secret-1" and c["env"]["CLAUDE_CODE_OAUTH_TOKEN"] == "tok-123456789"
    assert "--permission-mode" in c["argv"] and "--dangerously-skip-permissions" not in c["argv"]
    assert c["argv"][c["argv"].index("--model") + 1] == "claude-sonnet-5-5"


def test_topic_permission_deny_rules_and_turn_env(client, topic, mx):
    """A topic's own permission mode wins over the global one; every turn gets the deny rules protecting the
    secrets, the compaction window (threshold + margin) and the quiet start."""
    from maxxing import config
    from maxxing.sessions import spawn
    project, name = topic.split("/")[1], topic.split("/")[3]
    t = client.patch(f"/api/workspace/projects/{project}/topics/{name}", json={"permission_mode": "default"}).json()
    assert t["permission_mode"] == "default"
    assert client.patch(f"/api/workspace/projects/{project}/topics/{name}",
                        json={"permission_mode": "yolo"}).status_code == 400
    s = client.post("/api/sessions", json={"path": topic, "message": "env NOTOOL"}).json()
    wait_idle(client, s["id"])
    c = calls(mx)[-1]
    argv = c["argv"]
    assert argv[argv.index("--permission-mode") + 1] == "default" and "--dangerously-skip-permissions" not in argv
    rules = json.loads(argv[argv.index("--settings") + 1])["permissions"]["deny"]
    assert f"Read(/{config.STATE}/secrets.json)" in rules and any(r.startswith("Read(//") and ".ssh/**" in r for r in rules)
    assert c["env"]["CLAUDE_CODE_AUTO_COMPACT_WINDOW"] == str(300000 + claude_code.COMPACT_WINDOW_MARGIN)
    assert c["env"]["CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC"] == "1"
    # back to the global mode; protection, compaction and quiet start can be turned off
    client.patch(f"/api/workspace/projects/{project}/topics/{name}", json={"permission_mode": ""})
    config.update_config(protect_secrets=False, auto_compact_tokens=0, claude_quiet_start=False)
    client.post(f"/api/sessions/{s['id']}/messages", json={"text": "again NOTOOL"})
    wait_idle(client, s["id"])
    c = calls(mx)[-1]
    assert "--dangerously-skip-permissions" in c["argv"]
    # folder settings stay out of Claude's reach even with the protection off (a topic could relax its own mode)
    rules = json.loads(c["argv"][c["argv"].index("--settings") + 1])["permissions"]["deny"]
    assert rules == [f"Edit(/{config.workspace()}/**/.maxxing.json)", f"Edit(/{config.workspace()}/infra.json)"]
    assert c["env"]["CLAUDE_CODE_AUTO_COMPACT_WINDOW"] is None
    assert c["env"]["CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC"] is None
    config.update_config(claude_deny=["Bash(rm -rf /*)"])
    assert claude_code.policy_settings(spawn.base_policy(config.load_config()))["permissions"]["deny"][2:] == ["Bash(rm -rf /*)"]
    config.update_config(claude_deny="Bash(rm:*)")      # one rule written as a string, not split per character
    assert claude_code.policy_settings(spawn.base_policy(config.load_config()))["permissions"]["deny"][2:] == ["Bash(rm:*)"]


def test_dead_runner_is_repaired(client, topic):
    s = client.post("/api/sessions", json={"path": topic}).json()
    assert s["state"] == "idle" and s["turns"] == 0
    store.update(s["id"], state="running", spawned_at=time.time() - 3600, pid=None)
    s2 = client.get(f"/api/sessions/{s['id']}").json()
    assert s2["state"] == "error" and "unexpectedly" in s2["error"]


def test_dead_runner_out_of_memory_says_so(client, topic, monkeypatch):
    """A turn unit the kernel OOM-killed is reported as such, not as a reboot or a crash."""
    from types import SimpleNamespace
    from maxxing.sessions import spawn
    s = client.post("/api/sessions", json={"path": topic}).json()
    store.update(s["id"], state="running", spawned_at=time.time() - 3600, pid=None, unit="maxxing-deadbeef")
    seen = []
    monkeypatch.setattr(spawn.shutil, "which", lambda name: "/usr/bin/" + name)
    monkeypatch.setattr(spawn.subprocess, "run", lambda cmd, **k: seen.append(cmd) or SimpleNamespace(
        returncode=0, stdout="maxxing-deadbeef.service: Failed with result 'oom-kill'.\n", stderr=""))
    s2 = client.get(f"/api/sessions/{s['id']}").json()
    assert s2["state"] == "error" and "ran out of memory" in s2["error"]
    assert seen[0][:3] == ["journalctl", "-u", "maxxing-deadbeef"]
    assert spawn.unit_end_reason("pid:123") is None and spawn.unit_end_reason(None) is None
    # an older run of the same unit name ran out of memory, the last one did not: not reported as OOM
    monkeypatch.setattr(spawn.subprocess, "run", lambda cmd, **k: SimpleNamespace(returncode=0, stderr="", stdout=(
        "Started x.\nx: Failed with result 'oom-kill'.\nStarted x.\nx: Main process exited, code=killed\n")))
    assert spawn.unit_end_reason("maxxing-deadbeef") is None
    # OOMPolicy=continue (systemd 259): no "oom-kill" result, only this line, then a clean deactivation
    monkeypatch.setattr(spawn.subprocess, "run", lambda cmd, **k: SimpleNamespace(returncode=0, stderr="", stdout=(
        "Started x.\nx: The kernel OOM killer killed some processes in this unit.\nx: Deactivated successfully.\n")))
    assert spawn.unit_end_reason("maxxing-deadbeef") == "oom"


def test_a_queue_left_by_a_dead_turn_runs_again(client, topic, monkeypatch):
    """#305: a turn that dies with messages waiting (crash, OOM, kill) leaves them queued with nothing ever
    to run them - the repair starts a runner for them instead of waiting for a new message. A spawn that
    keeps failing is tried a bounded number of times, then the error state is the truth (no spawn storm)."""
    from maxxing.sessions import service
    s = client.post("/api/sessions", json={"path": topic}).json()
    store.update(s["id"], state="running", spawned_at=time.time() - 3600, pid=None,
                 queue=[{"text": "one", "attachments": []}, {"text": "two", "attachments": []}])
    spawned = []
    # a spawn that fails: _spawn clears the start grace (spawned_at), as the real one does on an error
    monkeypatch.setattr(service, "_spawn", lambda sid: spawned.append(sid) or store.update(sid, spawned_at=None))
    got = client.get(f"/api/sessions/{s['id']}").json()          # the read repairs the session
    assert got["state"] == "error" and spawned == [s["id"]]      # ...and starts a runner for its queue
    m = store.read(s["id"])
    assert m["respawn_attempts"] == 1 and len(m["queue"]) == 2   # one try used, its messages still there
    for _ in range(service.RESPAWN_MAX - 1):                     # the spawn failed: the next reads try again
        client.get(f"/api/sessions/{s['id']}")
    assert len(spawned) == service.RESPAWN_MAX
    client.get(f"/api/sessions/{s['id']}")
    assert len(spawned) == service.RESPAWN_MAX                    # the cap: a spawn that keeps failing stops


def test_a_repair_spawn_that_started_is_not_redone(client, topic, monkeypatch):
    """A repair spawn that worked (unit started, its runner not holding the run lock yet) is not done again by
    the next reads of the session (UI poll, list, another tab): one runner, one try counted."""
    import threading
    from maxxing.sessions import service, spawn
    s = client.post("/api/sessions", json={"path": topic}).json()
    store.update(s["id"], state="running", spawned_at=time.time() - 3600, pid=None,
                 queue=[{"text": "one", "attachments": []}])
    started = []
    monkeypatch.setattr(spawn, "start", lambda sid: started.append(sid) or "maxxing-unit")
    monkeypatch.setattr(spawn, "unit_end_reason", lambda u: None)
    for _ in range(3):
        client.get(f"/api/sessions/{s['id']}")
    m = store.read(s["id"])
    assert len(started) == 1 and m["respawn_attempts"] == 1 and m["state"] == "error"
    # the same with reads in parallel, all of them having seen the dead turn before any repairs it
    s = client.post("/api/sessions", json={"path": topic}).json()
    store.update(s["id"], state="running", spawned_at=time.time() - 3600, pid=None,
                 queue=[{"text": "one", "attachments": []}])
    started.clear()
    gate = threading.Barrier(4)
    monkeypatch.setattr(spawn, "unit_end_reason", lambda u: (gate.wait(10), None)[1])
    stale = store.read(s["id"])
    ts = [threading.Thread(target=service._effective, args=(dict(stale),)) for _ in range(4)]
    [t.start() for t in ts]
    [t.join(10) for t in ts]
    assert len(started) == 1 and store.read(s["id"])["respawn_attempts"] == 1


def test_a_surplus_runner_keeps_the_error_of_the_turn(client, topic):
    """A runner that gets the run lock with nothing in the queue (a surplus spawn) after a turn failed does not
    write idle over the error of that turn."""
    from maxxing.sessions import runner
    s = client.post("/api/sessions", json={"path": topic}).json()
    store.update(s["id"], state="error", error="Claude failed", queue=[], pid=None, spawned_at=None)
    assert runner.Runner(s["id"]).run() == 0
    m = store.read(s["id"])
    assert m["state"] == "error" and m["error"] == "Claude failed"


def test_a_held_message_left_by_a_dead_summary_is_plain_again(client, topic, monkeypatch):
    """#305: a message held behind an idle-compaction summary whose runner died is invisible - not counted
    as waiting, not shown as sent - and never runs, although the thread shows it as sent. The repair drops
    the flag: the summary that held it is gone with its runner."""
    from maxxing.sessions import service
    s = client.post("/api/sessions", json={"path": topic}).json()
    store.update(s["id"], state="running", spawned_at=time.time() - 3600, pid=None,
                 queue=[{"text": "mine", "attachments": [], "held": True}])
    monkeypatch.setattr(service, "_spawn", lambda sid: None)
    got = client.get(f"/api/sessions/{s['id']}").json()
    assert got["queue"] == 1 and got["queue_items"][0]["text"] == "mine"   # visible: counted as waiting
    assert store.read(s["id"])["queue"][0].get("held") is None             # the summary is gone


def test_stop_releases_a_held_message_when_no_runner_is_left(client, topic):
    """#305: a Stop on a session with no runner left (its summary died, or it never ran) leaves the held
    message as a plain queued one instead of invisible for ever."""
    s = client.post("/api/sessions", json={"path": topic}).json()
    store.update(s["id"], state="idle", queue=[{"text": "mine", "attachments": [], "held": True}])
    client.post(f"/api/sessions/{s['id']}/stop")
    m = store.read(s["id"])
    assert m["queue"] and m["queue"][0].get("held") is None
def test_the_compaction_marker_exists_while_the_lock_is_held(mx, monkeypatch):
    """#307: a runner arriving during a compaction waits on the marker (runner.run); compact_log held the
    run lock before touching it - never in dry_run - so the runner gave up in silence and its message was
    dropped. The marker is touched as soon as the lock is taken."""
    from maxxing.sessions import service
    meta = store.new_meta("", "t")
    store.create(meta)
    sid = meta["id"]
    store.log_path(sid).write_text('{"v": 2, "type": "mx_user", "text": "x"}\n' * 50, encoding="utf-8")
    seen = {}
    real = service._log_marks

    def spy(m):
        seen["marker"] = store.compacting_path(sid).exists()   # the lock is held right here
        return real(m)

    monkeypatch.setattr(service, "_log_marks", spy)
    service.compact_log(sid, dry_run=True)                     # the exact window: lock taken, no copy at all
    assert seen.get("marker") is True


def test_a_failed_voice_turn_records_its_own_end(mx, monkeypatch):
    """#307: a transcription failure (or a Stop during it) returned from turn() without _record, unlike the
    five other error paths: state `error` while `error`, `last_turn` and `finished_at` still described the
    turn before it - the watcher then reported a died end for THAT turn (notifications again, a usage-limit
    retry planned again for it)."""
    from maxxing.sessions import runner as runner_mod
    meta = store.new_meta("", "t")
    store.create(meta)
    sid = meta["id"]
    r = runner_mod.Runner(sid)
    monkeypatch.setattr(r, "_voice", lambda item, voices: (None, "could not transcribe"))
    item = {"text": "", "attachments": [], "source": "web", "kind": "user",
            "voice": [{"id": "v1", "path": "/x.ogg"}]}
    assert r.turn(item) == "could not transcribe"
    m = store.read(sid)
    assert m["turns"] == 1                                     # its own end was recorded...
    assert "could not transcribe" in (m.get("error") or "")    # ...with its own error


def test_bad_path(client):
    assert client.post("/api/sessions", json={"path": "projects/nope/topics/x"}).status_code == 400
    assert client.post("/api/sessions", json={"path": "../etc"}).status_code == 400


def test_normalize_summaries():
    s = normalize.tool_summary
    assert s("Read", {"file_path": "src/app.py"}) == "Read src/app.py"
    assert s("Edit", {"file_path": "file.py"}) == "Edit file.py"
    assert s("Grep", {"pattern": "foo"}) == "Grep 'foo'"
    assert s("WebFetch", {"url": "https://example.com"}) == "WebFetch https://example.com"
    assert s("Task", {"description": "Explore code"}) == "Task: Explore code"
    assert s("Bash", {"command": "ls -la"}) == "Bash: ls -la"
    big = {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "t",
                                                    "content": [{"type": "text", "text": "x" * 30000}]}]}}
    ev = normalize.normalize(big)[0]
    assert len(ev["text"]) < 20_100 and "truncated" in ev["text"]
    assert normalize.normalize({"type": "assistant", "parent_tool_use_id": "x",
                                "message": {"content": [{"type": "text", "text": "sub"}]}}) == []


def test_steer_interrupts_and_continues(client, topic):
    s = client.post("/api/sessions", json={"path": topic, "message": "SLOW long job"}).json()
    sid = s["id"]
    wait_for(lambda: any(e["type"] == "init" for e in all_events(client, sid)), 10)
    assert client.post(f"/api/sessions/{sid}/steer").json()["steered"] is False      # nothing queued yet
    client.post(f"/api/sessions/{sid}/messages", json={"text": "also check X NOTOOL"})
    client.post(f"/api/sessions/{sid}/messages", json={"text": "and Y NOTOOL"})
    t0 = time.time()
    r = client.post(f"/api/sessions/{sid}/steer").json()
    assert r["steered"] is True and r["session"]["queue"] == 1                        # two messages -> one
    s = wait_idle(client, sid, 20)
    assert time.time() - t0 < 15                                                      # the SLOW turn was cut short
    assert s["state"] == "idle" and s["error"] is None and s["turns"] == 2
    evs = all_events(client, sid)
    assert [e["text"] for e in evs if e["type"] == "user"] == ["SLOW long job", "also check X NOTOOL\n\nand Y NOTOOL"]
    assert any(e["type"] == "note" and e["text"].startswith("Interrupted to take your new message") for e in evs)
    assert not any(e["type"] == "note" and e["text"] == "Stopped." for e in evs)
    last = [e["text"] for e in evs if e["type"] == "assistant"][-1]                   # fake claude echoes the prompt
    assert "interrupted your previous turn" in last


def test_queue_preview_keeps_the_last_twenty():
    from maxxing.sessions import service
    q = [{"text": f"m{i}", "attachments": [], "source": "web", "kind": "user"} for i in range(30)]
    items = service.public({"id": "s1", "state": "running", "pid": 1, "queue": q})["queue_items"]
    assert [i["text"] for i in items] == [f"m{i}" for i in range(10, 30)]
    assert service.public({"id": "s1", "state": "running", "pid": 1, "queue": q})["queue"] == 30


def test_message_held_by_an_idle_summary_is_not_counted_as_waiting():
    """The message held at the head during an idle compaction is already shown as sent: not in the queue stack too."""
    from maxxing.sessions import service
    q = [{"text": "sent", "attachments": [], "source": "web", "kind": "user", "held": True},
         {"text": "next", "attachments": [], "source": "web", "kind": "user"}]
    pub = service.public({"id": "s1", "state": "running", "pid": 1, "queue": q})
    assert pub["queue"] == 1 and [i["text"] for i in pub["queue_items"]] == ["next"]


def test_held_head_while_a_turn_starts_hides_only_itself():
    """A runner restarting with the held message at the head (running, no pid yet): that head is what is being
    sent; the next message is still waiting and counted."""
    from maxxing.sessions import service
    q = [{"text": "sent", "attachments": [], "source": "web", "kind": "user", "held": True},
         {"text": "next", "attachments": [], "source": "web", "kind": "user"}]
    pub = service.public({"id": "s1", "state": "running", "pid": None, "queue": q})
    assert pub["queue"] == 1 and [i["text"] for i in pub["queue_items"]] == ["next"]


def test_message_held_by_a_summary_is_listed_as_sent():
    """A page reloaded (or another window) while the summary runs first still shows the held message in the
    thread: the session lists it in `sent_items` (with its files and ids), never a summary or a waiting message."""
    from maxxing.sessions import service
    q = [{"text": "sent", "attachments": ["/w/a.png"], "source": "web", "kind": "user", "held": True,
          "client_ids": ["c1"]},
         {"text": "next", "attachments": [], "source": "web", "kind": "user"}]
    pub = service.public({"id": "s1", "state": "running", "pid": 1, "queue": q})
    assert pub["sent_items"] == [{"text": "sent", "attachments": ["/w/a.png"], "source": "web", "client_ids": ["c1"]}]
    starting = service.public({"id": "s1", "state": "running", "pid": None, "queue": q[1:]})
    assert [i["text"] for i in starting["sent_items"]] == ["next"] and starting["queue"] == 0
    summary = [{"text": "Summarize", "attachments": [], "source": "system", "kind": "compact"}, q[1]]
    assert service.public({"id": "s1", "state": "running", "pid": None, "queue": summary})["sent_items"] == []
    assert service.public({"id": "s1", "state": "idle", "queue": q})["sent_items"] == []


def test_take_queue_for_editing(client, topic):
    s = client.post("/api/sessions", json={"path": topic, "message": "SLOW long job"}).json()
    sid = s["id"]
    wait_for(lambda: any(e["type"] == "init" for e in all_events(client, sid)), 10)
    client.post(f"/api/sessions/{sid}/messages", json={"text": "first draft"})
    client.post(f"/api/sessions/{sid}/messages", json={"text": "second"})
    # every tab (a reload, another device) sees what is waiting, not only how many
    items = client.get(f"/api/sessions/{sid}").json()["queue_items"]
    assert items == [{"text": "first draft", "attachments": 0, "source": "web", "kind": "user"},
                     {"text": "second", "attachments": 0, "source": "web", "kind": "user"}]
    r = client.post(f"/api/sessions/{sid}/queue/take").json()
    assert [m["text"] for m in r["messages"]] == ["first draft", "second"] and r["session"]["queue"] == 0
    assert r["session"]["queue_items"] == []
    assert client.post(f"/api/sessions/{sid}/queue/take").json()["messages"] == []
    client.post(f"/api/sessions/{sid}/stop")


def test_steer_twice_in_a_row(client, topic):
    s = client.post("/api/sessions", json={"path": topic, "message": "SLOW first"}).json()
    sid = s["id"]
    wait_for(lambda: any(e["type"] == "init" for e in all_events(client, sid)), 10)
    client.post(f"/api/sessions/{sid}/messages", json={"text": "SLOW second"})
    assert client.post(f"/api/sessions/{sid}/steer").json()["interrupted"] is True
    # the steered turn is running (its own init) - steer it again
    wait_for(lambda: sum(e["type"] == "init" for e in all_events(client, sid)) >= 2 or
             [e["text"] for e in all_events(client, sid) if e["type"] == "user"][-1] == "SLOW second", 15)
    wait_for(lambda: client.get(f"/api/sessions/{sid}").json()["queue"] == 0, 15)
    time.sleep(1.0)
    client.post(f"/api/sessions/{sid}/messages", json={"text": "third NOTOOL"})
    assert client.post(f"/api/sessions/{sid}/steer").json()["steered"] is True
    s = wait_idle(client, sid, 25)
    evs = all_events(client, sid)
    assert [e["text"] for e in evs if e["type"] == "user"] == ["SLOW first", "SLOW second", "third NOTOOL"]
    assert sum(1 for e in evs if e["type"] == "note" and e["text"].startswith("Interrupted")) == 2


def test_plan_mode_then_approve(client, topic, mx):
    s = client.post("/api/sessions", json={"path": topic, "message": "add a greet function NOTOOL", "plan_mode": True}).json()
    sid = s["id"]
    assert s["plan_mode"] is True and s["plan_ready"] is False
    s = wait_idle(client, sid, 20)
    assert s["plan_mode"] is True and s["plan_ready"] is True                # a plan is waiting for the user
    first = calls(mx)[-1]
    assert first["argv"][first["argv"].index("--permission-mode") + 1] == "plan"
    assert "--dangerously-skip-permissions" not in first["argv"]
    assert first["prompt"].startswith("[Plan mode is on")
    # feedback: still plan mode
    client.post(f"/api/sessions/{sid}/messages", json={"text": "also handle empty names NOTOOL"})
    wait_for(lambda: client.get(f"/api/sessions/{sid}").json()["turns"] == 2, 20)
    s = wait_idle(client, sid, 20)
    assert s["plan_ready"] is True and "plan" in calls(mx)[-1]["argv"]
    # validation: plan mode off, Claude told to implement it, the conversation shows the user's text
    r = client.post(f"/api/sessions/{sid}/plan/approve", json={"text": "Plan validé : vas-y. NOTOOL"}).json()
    assert r["session"]["plan_mode"] is False and r["session"]["plan_ready"] is False
    wait_for(lambda: client.get(f"/api/sessions/{sid}").json()["turns"] == 3, 20)
    s = wait_idle(client, sid, 20)
    assert s["plan_mode"] is False and s["plan_ready"] is False
    last = calls(mx)[-1]
    assert "plan" not in last["argv"] and "validated your plan" in last["prompt"]
    assert "Plan mode is on" not in last["prompt"]
    users = [e["text"] for e in all_events(client, sid) if e["type"] == "user"]
    assert users[-1] == "Plan validé : vas-y. NOTOOL"
    # toggled from the header
    assert client.patch(f"/api/sessions/{sid}", json={"plan_mode": True}).json()["plan_mode"] is True
    off = client.patch(f"/api/sessions/{sid}", json={"plan_mode": False}).json()
    assert off["plan_mode"] is False and off["plan_ready"] is False


def test_side_question_answers_without_touching_the_session(client, topic, mx):
    empty = client.post("/api/sessions", json={"path": topic}).json()
    r = client.post(f"/api/sessions/{empty['id']}/ask", json={"question": "what now?"})
    assert r.status_code == 409 and r.json()["error"] == "no_thread"                 # nothing to ask about yet
    s = client.post("/api/sessions", json={"path": topic, "message": "build the thing NOTOOL"}).json()
    sid = s["id"]
    s = wait_idle(client, sid, 20)
    events_before = all_events(client, sid)
    r = client.post(f"/api/sessions/{sid}/ask", json={"question": "  where are you at?  "})
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["answer"].startswith("Echo: [Side question") and "duration_ms" in d and "cost_usd" in d
    call = calls(mx)[-1]
    argv = call["argv"]
    assert argv[argv.index("--resume") + 1] == sid                                        # the session's own thread
    assert "--fork-session" in argv and "--no-session-persistence" in argv                 # a throwaway copy
    from maxxing.sessions import store as _store
    with _store.edit(sid) as m:                         # a thread key, not an engine id: Claude Code through a provider
        m["csid_engine"] = "claude-code@openrouter"
    assert client.post(f"/api/sessions/{sid}/ask", json={"question": "still there?"}).status_code == 200
    with _store.edit(sid) as m:
        m["csid_engine"] = "claude-code"
    assert argv[argv.index("--permission-mode") + 1] == "plan"                            # read-only
    assert call["prompt"].endswith("where are you at?")
    after = client.get(f"/api/sessions/{sid}").json()
    assert after["turns"] == s["turns"] and after["queue"] == 0                           # the session is untouched
    assert all_events(client, sid) == events_before                                       # nothing logged
    assert client.post(f"/api/sessions/{sid}/ask", json={"question": " "}).status_code == 400


def test_side_question_during_the_first_turn_of_a_thread(client, topic, mx):
    """`fresh` is cleared when a turn ends: a session at work on its first turn (or on the first turn after a
    compaction) can already be asked about; before its thread exists the answer is "starting", not "never
    answered"."""
    from maxxing.sessions import store
    sid = client.post("/api/sessions", json={"path": topic, "message": "build the thing SLOW"}).json()["id"]
    wait_for(lambda: any("SLOW" in c["prompt"] for c in calls(mx)), 20)
    m = store.read(sid)
    assert m["state"] == "running" and m["fresh"] is True
    r = client.post(f"/api/sessions/{sid}/ask", json={"question": "where are you at?"})
    assert r.status_code == 200, r.text
    assert r.json()["answer"].startswith("Echo: [Side question")
    argv = calls(mx)[-1]["argv"]
    assert argv[argv.index("--resume") + 1] == sid and "--fork-session" in argv
    store.update(sid, csid="0" * 8 + "-0000-4000-8000-" + "0" * 12)       # a thread Claude has not written yet
    r = client.post(f"/api/sessions/{sid}/ask", json={"question": "and now?"})
    assert r.status_code == 409 and r.json()["error"] == "no_thread" and "starting" in r.json()["message"]
    store.update(sid, csid=sid)
    client.post(f"/api/sessions/{sid}/stop")
    wait_idle(client, sid, 20)


@pytest.mark.parametrize("out,status", [("[1]", 502), ("123", 502),
                                        (json.dumps({"result": "hi", "total_cost_usd": "n/a", "duration_ms": "x"}), 200)])
def test_side_question_with_an_odd_answer_line(client, tmp_path, monkeypatch, out, status):
    """A last line that is not an object is a failed question (502), a cost that is not a number counts as 0."""
    from maxxing import config
    from maxxing.engines import claude_code
    from maxxing.sessions import aside, spawn
    fake = tmp_path / "claude"
    fake.write_text(f"#!/bin/sh\ncat >/dev/null\necho '{out}'\n")
    fake.chmod(0o755)
    monkeypatch.setattr(claude_code, "claude_bin", lambda: str(fake))
    try:
        r = aside._run({"id": "s", "model": ""}, "c", str(tmp_path), config.load_config(), "q")
    except service.SessionError as e:
        assert (e.status, e.code) == (status, "ask_failed")
    else:
        assert status == 200 and r["answer"] == "hi" and r["cost_usd"] == 0 and r["duration_ms"] >= 0


def test_a_side_question_over_the_limit_is_refused_not_cut(client, monkeypatch):
    """Over QUESTION_MAX characters the question is refused with a message (shown in the side panel): the end of
    the queued messages sent as a side question was silently dropped."""
    from maxxing.sessions import aside
    asked = []
    monkeypatch.setattr(aside, "_require", lambda sid: {"id": sid, "csid": "c", "fresh": False, "state": "idle"})
    monkeypatch.setattr(aside, "_run", lambda m, csid, cwd, cfg, q, first=False: asked.append(q) or {"answer": "a"})
    r = client.post("/api/sessions/s1/ask", json={"question": "x" * aside.QUESTION_MAX + "END"})
    assert r.status_code == 413 and r.json()["error"] == "too_long" and str(aside.QUESTION_MAX) in r.json()["message"]
    assert asked == []
    r = client.post("/api/sessions/s1/ask", json={"question": "x" * (aside.QUESTION_MAX - 3) + "END"})
    assert r.status_code == 200 and asked == ["x" * (aside.QUESTION_MAX - 3) + "END"]


def test_queued_messages_asked_as_a_side_question_come_back_when_it_fails():
    """The side question takes the queue (server and client) before /ask: a 413 / 409 / 429 / 504 lost the messages.
    A failed /ask now puts them back in the composer (web sources, no browser here)."""
    import re
    from pathlib import Path
    web = Path(__file__).resolve().parents[2] / "web" / "src" / "pages" / "sessions"
    side = (web / "Aside.tsx").read_text(encoding="utf-8")
    start = side[side.index("const start = React.useCallback"):side.index("const close = React.useCallback")]
    assert re.search(r"\(question: string, onFail\?: \(\) => void\)", start)
    assert re.search(r"\.catch\(\(e\) => \{[^}]*error: errorMessage\(e\)[^}]*\}\)\s*onFail\?\.\(\)", start)
    col = (web / "Column.tsx").read_text(encoding="utf-8")
    on_ask = col[col.index("const onAsk = async"):col.index("const compact = useCompactSession")]
    back = re.search(r"const back = \(\) =>\s*composer\.current\?\.bringBack\(\{ text: r\.messages[^\n]*"
                     r"attachments: r\.messages\.flatMap\(\(m\) => m\.attachments\)", on_ask)
    assert back and re.search(r"aside\.start\([\s\S]*, back\)\n", on_ask)


def test_side_question_timeout_stops_the_children_of_claude_too(client, tmp_path, monkeypatch):
    """On a timeout the whole process group goes: MCP servers and shells Claude started are not left orphaned."""
    import os
    from maxxing import config
    from maxxing.sessions import aside
    pids = tmp_path / "pids"
    fake = tmp_path / "claude"
    fake.write_text(f"#!/bin/sh\nsleep 61 & echo $! >> {pids}\nsleep 62 & echo $! >> {pids}\nwait\n")
    fake.chmod(0o755)
    monkeypatch.setattr(claude_code, "claude_bin", lambda: str(fake))
    monkeypatch.setattr(aside, "ASK_TIMEOUT_S", 2)
    with pytest.raises(service.SessionError) as e:
        aside._run({"id": "s", "model": ""}, "c", str(tmp_path), config.load_config(), "q")
    assert e.value.status == 504

    def running(pid: str) -> bool:                       # a zombie waiting for its new parent to reap it is gone
        try:
            with open(f"/proc/{pid}/stat") as f:
                return f.read().rsplit(")", 1)[1].split()[0] != "Z"
        except OSError:
            return False
    left = pids.read_text().split()
    for _ in range(30):
        if not any(running(p) for p in left):
            break
        time.sleep(0.1)
    alive = [p for p in left if running(p)]
    for p in alive:
        os.kill(int(p), 9)                               # (the test leaves nothing behind either way)
    assert alive == []


def test_side_question_timeout_returns_even_if_a_detached_child_keeps_the_pipes(tmp_path, monkeypatch):
    """A descendant that left the process group (setsid, detached) and keeps stdout open is not killed by the
    timeout: the call must still return soon after it instead of waiting for that descendant to exit."""
    import os
    from maxxing import config
    from maxxing.sessions import aside
    pidf = tmp_path / "pid"
    fake = tmp_path / "claude"
    fake.write_text(f"#!/bin/sh\nsetsid sleep 30 & echo $! > {pidf}\nsleep 60\n")
    fake.chmod(0o755)
    monkeypatch.setattr(claude_code, "claude_bin", lambda: str(fake))
    monkeypatch.setattr(aside, "ASK_TIMEOUT_S", 1)
    t0 = time.monotonic()
    try:
        with pytest.raises(service.SessionError) as e:
            aside._run({"id": "s", "model": ""}, "c", str(tmp_path), config.load_config(), "q")
    finally:
        try:
            os.kill(int(pidf.read_text()), 9)
        except (OSError, ValueError):
            pass
    assert e.value.status == 504 and time.monotonic() - t0 < 15


def test_one_shot_answer_is_kept_when_a_detached_child_keeps_stdout_open(tmp_path):
    """Claude answered and exited, but a descendant that left its process group (setsid) still holds stdout:
    the call returns the answer already read, it does not wait the whole timeout and report "No answer"."""
    import os
    import signal
    pidf = tmp_path / "pid"
    fake = tmp_path / "claude"
    fake.write_text(f"#!/bin/sh\nsetsid sleep 20 & echo $! > {pidf}\n"
                    "echo '{\"type\":\"result\",\"result\":\"hello\",\"total_cost_usd\":0.01}'\n")
    fake.chmod(0o755)
    t0 = time.monotonic()
    try:
        r = claude_code.Driver()._oneshot([str(fake)], "q", str(tmp_path), dict(os.environ), 6)
    finally:
        try:
            os.killpg(int(pidf.read_text()), signal.SIGKILL)   # setsid: the sleep leads its own group
        except (OSError, ValueError):
            pass
    assert not r.get("timeout") and r["ok"] and r["text"] == "hello"
    assert time.monotonic() - t0 < 5


def test_one_shot_kills_what_claude_left_in_its_process_group(tmp_path):
    """Claude answered and exited while a child of its own group (an MCP server, a shell) still holds stdout: the
    answer is returned and that child does not outlive the call."""
    import os
    pidf = tmp_path / "pid"
    fake = tmp_path / "claude"
    fake.write_text(f"#!/bin/sh\nsleep 20 & echo $! > {pidf}\n"
                    "echo '{\"type\":\"result\",\"result\":\"hello\",\"total_cost_usd\":0.01}'\n")
    fake.chmod(0o755)
    r = claude_code.Driver()._oneshot([str(fake)], "q", str(tmp_path), dict(os.environ), 6)
    pid = int(pidf.read_text())
    try:
        assert r["ok"] and r["text"] == "hello"

        def gone():
            try:
                return " Z" in open(f"/proc/{pid}/stat").read().rsplit(")", 1)[1][:3]      # (a zombie is gone)
            except OSError:
                return True
        wait_for(gone, 3)
    finally:
        try:
            os.kill(pid, 9)
        except OSError:
            pass


def test_move_session_to_another_topic(client, topic, mx):
    from pathlib import Path
    from maxxing import workspace
    from maxxing.engines import claude_code
    from maxxing.sessions import spawn
    client.post("/api/workspace/projects/acme/topics", json={"name": "shop"})
    s = client.post("/api/sessions", json={"path": topic, "message": "hello"}).json()
    wait_idle(client, s["id"])
    csid = store.read(s["id"]).get("csid") or s["id"]
    projects = Path(spawn.base_env()["HOME"]) / ".claude" / "projects"
    old = projects / claude_code.project_slug(workspace.root() / topic) / f"{csid}.jsonl"
    old.parent.mkdir(parents=True, exist_ok=True)
    old.write_text("{}\n")
    p = client.patch(f"/api/sessions/{s['id']}", json={"path": "projects/acme/topics/shop"}).json()
    assert p["path"] == "projects/acme/topics/shop"
    new = projects / claude_code.project_slug(workspace.root() / "projects/acme/topics/shop") / f"{csid}.jsonl"
    assert new.is_file() and not old.exists()                   # --resume still finds the conversation
    assert [x["id"] for x in client.get("/api/sessions", params={"path": "projects/acme/topics/shop"}).json()] == [s["id"]]
    assert client.patch(f"/api/sessions/{s['id']}", json={"path": "projects/acme/topics/nope"}).status_code == 400
    # the next turn runs in the new folder
    client.post(f"/api/sessions/{s['id']}/messages", json={"text": "again"})
    wait_idle(client, s["id"])
    assert client.get(f"/api/sessions/{s['id']}").json()["path"] == "projects/acme/topics/shop"
    # refused while a turn runs
    slow = client.post("/api/sessions", json={"path": topic, "message": "SLOW please"}).json()
    r = client.patch(f"/api/sessions/{slow['id']}", json={"path": "projects/acme/topics/shop"})
    assert r.status_code == 409 and r.json()["error"] == "busy"
    client.post(f"/api/sessions/{slow['id']}/stop")


def test_move_rechecks_the_session_is_idle_under_the_lock(client, topic, mx, monkeypatch):
    """A turn starts (message queued) between the idle check and the move: refused, the session stays put."""
    from maxxing import workspace
    client.post("/api/workspace/projects/acme/topics", json={"name": "shop"})
    s = client.post("/api/sessions", json={"path": topic, "message": "hello"}).json()
    wait_idle(client, s["id"])
    real = workspace.topic_dir

    def racing(p):
        d = real(p)
        store.update(s["id"], state="running", queue=[{"text": "hi", "attachments": [], "source": "web"}])
        return d
    monkeypatch.setattr(workspace, "topic_dir", racing)
    with pytest.raises(service.SessionError) as e:
        service.move_session(s["id"], "projects/acme/topics/shop")
    assert e.value.status == 409 and store.read(s["id"])["path"] == topic
    store.update(s["id"], state="idle", queue=[])


def test_auto_compact_after_a_big_context(client, topic, mx):
    from maxxing import config
    assert client.get("/api/claude/status").json()["auto_compact_tokens"] == 300000
    assert client.put("/api/claude/settings", json={"auto_compact_tokens": 100000}).json() == {"ok": True}
    s = client.post("/api/sessions", json={"path": topic, "message": "long work BIGCTX NOTOOL"}).json()
    s2 = wait_for(lambda: (lambda x: x if x["turns"] == 2 and x["state"] == "idle" else None)(
        client.get(f"/api/sessions/{s['id']}").json()), 30)
    assert s2 is not None                       # the turn and the summary turn: nothing answers the summary
    evs = all_events(client, s["id"])
    notes = [e["text"] for e in evs if e["type"] == "note"]
    assert any("150k tokens" in n for n in notes) and any(n.startswith("Context compacted") for n in notes)
    said = [e["text"] for e in evs if e["type"] == "assistant"]
    assert said[-1].startswith("Summary:")             # the preview keeps the real answer, not the summary
    assert s2["last_text"] and s2["last_text"] in said[:-1]
    meta = store.read(s["id"])
    assert meta["csid"] != s["id"] and meta["seed"] and (meta["context_tokens"] or 0) < 100000   # the gauge starts again
    time.sleep(1)
    assert client.get(f"/api/sessions/{s['id']}").json()["turns"] == 2
    client.post(f"/api/sessions/{s['id']}/messages", json={"text": "and then NOTOOL"})
    wait_for(lambda: client.get(f"/api/sessions/{s['id']}").json()["turns"] == 3, 20)
    wait_idle(client, s["id"])
    last = calls(mx)[-1]                        # the next message carries the summary into the fresh thread
    assert last["prompt"].startswith("Context of this session") and last["prompt"].endswith("and then NOTOOL")
    assert "seed" not in store.read(s["id"])
    # below the threshold, or off: nothing happens
    config.update_config(auto_compact_tokens=0)
    s3 = client.post("/api/sessions", json={"path": topic, "message": "again BIGCTX NOTOOL"}).json()
    assert wait_idle(client, s3["id"])["turns"] == 1


def test_auto_compact_follows_the_model_window(client, topic, mx, monkeypatch):
    """300k is out of reach of a 200k model: its sessions are summarized from 130k (window - 70k), not left to
    Claude Code's own compaction in the middle of a turn."""
    monkeypatch.setenv("FAKE_CLAUDE_WINDOW", "200000")
    assert client.get("/api/claude/status").json()["auto_compact_tokens"] == 300000
    s = client.post("/api/sessions", json={"path": topic, "message": "long work BIGCTX NOTOOL"}).json()
    s2 = wait_for(lambda: (lambda x: x if x["turns"] == 2 and x["state"] == "idle" else None)(
        client.get(f"/api/sessions/{s['id']}").json()), 30)
    assert s2 is not None and s2["context_window"] == 200000
    notes = [e["text"] for e in all_events(client, s["id"]) if e["type"] == "note"]
    assert any("150k tokens" in n and "this model's window is 200k" in n for n in notes)
    # the same context on a 1M model stays under the 300k asked
    monkeypatch.setenv("FAKE_CLAUDE_WINDOW", "1000000")
    s3 = client.post("/api/sessions", json={"path": topic, "message": "again BIGCTX NOTOOL"}).json()
    assert wait_idle(client, s3["id"])["turns"] == 1


def test_damaged_session_file_never_stops_turn_ends(client, topic):
    """A hand-edited session file (turns "x", finished_at "?") is skipped by the watcher; the other sessions'
    turn ends are still reported (C5)."""
    bad = service.create_session(topic, message="bad NOTOOL")
    service.wait_turn(bad["id"], 20)
    store.update(bad["id"], turns="x", finished_at="?", cost_usd=None)
    assert service.public(store.read(bad["id"]))["turns"] == 0
    got: list = []

    async def cb(session, result):
        got.append(session["id"])
    service.on_turn_end(cb)
    try:
        s = service.create_session(topic, message="ok NOTOOL")
        wait_for(lambda: s["id"] in got, 15)
    finally:
        service._turn_cbs.clear()


def test_turn_ends_when_a_background_program_keeps_the_output_open(client, topic, monkeypatch):
    """Claude exits but a program it started in its own session holds stdout: the turn still ends (C6)."""
    monkeypatch.setenv("MAXXING_STDOUT_GRACE_S", "1")
    t0 = time.time()
    s = client.post("/api/sessions", json={"path": topic, "message": "orphan ORPHAN NOTOOL"}).json()
    wait_idle(client, s["id"], 15)
    assert time.time() - t0 < 12
    assert service.last_assistant_text(s["id"]).startswith("Echo:")


def test_turn_ends_when_a_background_program_keeps_writing(client, topic, monkeypatch):
    """Same with a program that keeps printing (`npm run dev`): the lines never let the queue go quiet."""
    monkeypatch.setenv("MAXXING_STDOUT_GRACE_S", "1")
    t0 = time.time()
    s = client.post("/api/sessions", json={"path": topic, "message": "chatty CHATTY NOTOOL"}).json()
    wait_idle(client, s["id"], 20)
    assert time.time() - t0 < 15


def _calls(mx) -> list[dict]:
    f = mx["fake_dir"] / "calls.jsonl"
    return [json.loads(x) for x in f.read_text().splitlines()] if f.exists() else []


def _idle_session(client, topic, text="long work BIGCTX NOTOOL", **kw) -> str:
    s = client.post("/api/sessions", json={"path": topic, "message": text, **kw}).json()
    assert wait_idle(client, s["id"])["turns"] == 1
    # back two hours later (the cache expired); the session grew over turns: its thread started at 20k (CLAUDE.md...)
    store.update(s["id"], finished_at=time.time() - 2 * 3600, base_tokens=20000)
    return s["id"]


def test_idle_compaction_runs_before_the_message_of_a_big_session(client, topic, mx):
    st = client.get("/api/claude/status").json()
    assert st["idle_compact_tokens"] == 200000 and st["idle_compact_after_s"] == 3600
    assert client.put("/api/claude/settings", json={"idle_compact_tokens": 100000, "smart_resume_tokens": 0}).json() \
        == {"ok": True}                                      # smart resume (test_resume.py) would take it first
    sid = _idle_session(client, topic)                       # 150k tokens of context
    csid = store.read(sid)["csid"]
    client.post(f"/api/sessions/{sid}/messages", json={"text": "back again NOTOOL"})
    m = wait_for(lambda: (lambda x: x if x["turns"] == 3 and x["state"] == "idle" else None)(
        client.get(f"/api/sessions/{sid}").json()), 30)
    assert m is not None                         # the turn, the summary turn, the message (it carries the seed)
    notes = [e["text"] for e in all_events(client, sid) if e["type"] == "note"]
    assert any(n.startswith("Back after 2 h") and "150k tokens" in n for n in notes)
    assert any(n.startswith("Context compacted") for n in notes)
    prompts = [c["prompt"] for c in _calls(mx)]
    assert "Summarize this conversation" in prompts[-2]
    assert prompts[-1].startswith("Context of this session before compaction") and prompts[-1].endswith("back again NOTOOL")
    meta = store.read(sid)
    assert meta["csid"] != csid and not meta["fresh"] and meta["context_tokens"] < 60000
    users = [e for e in all_events(client, sid) if e["type"] == "user"]
    assert users[-1]["text"] == "back again NOTOOL"          # the seed is not displayed in the message


@pytest.mark.parametrize("case", ["recent", "small", "off", "cron", "aside"])
def test_idle_compaction_skipped(client, topic, mx, case):
    from maxxing import config
    config.update_config(idle_compact_tokens=100000, smart_resume_tokens=0)   # < BIGCTX: only `case` skips it
    sid = _idle_session(client, topic, "short NOTOOL" if case == "small" else "long work BIGCTX NOTOOL")
    if case == "recent":
        store.update(sid, finished_at=time.time() - 600)
    elif case == "off":
        assert client.put("/api/claude/settings", json={"idle_compact_tokens": 0}).json() == {"ok": True}
        assert config.load_config()["idle_compact_tokens"] == 0
    elif case == "aside":
        store.update(sid, cache_at=time.time() - 60)           # a side question warmed the cache meanwhile
    if case == "cron":
        service.send_message(sid, "cron run NOTOOL", source="cron")
    else:
        client.post(f"/api/sessions/{sid}/messages", json={"text": "back NOTOOL"})
    m = wait_idle(client, sid)
    assert m["turns"] == 2
    assert not any("Summarize this conversation" in c["prompt"] for c in _calls(mx))


def test_stop_during_the_idle_summary_keeps_the_waiting_message(client, topic, mx, monkeypatch):
    """Stop while the idle-compaction summary runs cancels the summary only: the message behind it still runs."""
    from maxxing import config
    config.update_config(idle_compact_tokens=100000, smart_resume_tokens=0)   # below the 150k of BIGCTX
    sid = _idle_session(client, topic)
    monkeypatch.setenv("FAKE_CLAUDE_DELAY", "0.5")
    client.post(f"/api/sessions/{sid}/messages", json={"text": "my important message NOTOOL"})
    wait_for(lambda: (store.read(sid) or {}).get("turn_kind") == "compact" and store.read(sid).get("pid"), 10)
    assert client.get(f"/api/sessions/{sid}").json()["queue"] == 0       # sent, not "1 waiting" on top of it
    client.post(f"/api/sessions/{sid}/stop")
    wait_for(lambda: any("my important message" in c["prompt"] for c in _calls(mx)), 20)
    wait_idle(client, sid)
    users = [e["text"] for e in all_events(client, sid) if e["type"] == "user"]
    assert users[-1] == "my important message NOTOOL"
    assert not store.read(sid).get("queue")


def test_side_question_on_a_session_deleted_meanwhile_is_not_a_500(client, topic, monkeypatch):
    """A side question whose session is deleted while Claude answers returns normally (was a KeyError -> 500)."""
    from maxxing.sessions import aside
    s = client.post("/api/sessions", json={"path": topic, "message": "hello NOTOOL"}).json()
    wait_idle(client, s["id"])
    real = aside._run

    def run_then_delete(*a, **kw):
        out = real(*a, **kw)
        service.delete_session(s["id"])
        return out
    monkeypatch.setattr(aside, "_run", run_then_delete)
    r = client.post(f"/api/sessions/{s['id']}/ask", json={"question": "what did we do?"})
    assert r.status_code in (200, 404)


def test_idle_compaction_settings_validation(client):
    from maxxing import config
    assert client.put("/api/claude/settings", json={"idle_compact_tokens": -1}).status_code == 422
    assert client.put("/api/claude/settings", json={"idle_compact_after_s": 10}).status_code == 422
    assert client.put("/api/claude/settings", json={"idle_compact_tokens": 5000, "idle_compact_after_s": 7200}).json() == {"ok": True}
    cfg = config.load_config()
    assert cfg["idle_compact_tokens"] == 5000 and cfg["idle_compact_after_s"] == 7200


def test_idle_compaction_rule():
    from maxxing.sessions.runner import _idle_compact
    cfg = {"idle_compact_tokens": 5000, "idle_compact_after_s": 3600}
    m = {"context_tokens": 25000, "finished_at": 1000.0, "fresh": False}
    user = {"kind": "user", "source": "web"}
    assert _idle_compact(m, user, cfg, 1000 + 7200) == ("2 h", 25)    # a low threshold is raised to 20k
    assert _idle_compact({**m, "context_tokens": 19000}, user, cfg, 1000 + 7200) is None
    assert _idle_compact(m, user, cfg, 1000 + 3000) is None
    assert _idle_compact(m, user, cfg, 1000 + 3700) == ("62 min", 25)
    assert _idle_compact({**m, "fresh": True}, user, cfg, 9000) is None          # no thread yet / just compacted
    assert _idle_compact({**m, "plan_ready": True}, user, cfg, 9000) is None
    for item in ({"kind": "seed", "source": "system"}, {"kind": "compact", "source": "system"},
                 {"kind": "user", "source": "web", "steer": True}, {"kind": "user", "source": "web", "plan_approved": True}):
        assert _idle_compact(m, item, cfg, 9000) is None
    assert _idle_compact(m, {"kind": "user", "source": "telegram"}, cfg, 9000) == ("2 h", 25)
    # a context that is mostly the fixed part of every thread (CLAUDE.md, memory): nothing to save
    assert _idle_compact({**m, "base_tokens": 24000}, user, cfg, 9000) is None
    assert _idle_compact({**m, "base_tokens": 12000}, user, cfg, 9000) == ("2 h", 25)
    # a threshold out of reach of the model's window (200k) is brought to window - 70k
    big, far = {**m, "context_tokens": 140000}, {**cfg, "idle_compact_tokens": 200000}
    assert _idle_compact(big, user, far, 9000) is None and _idle_compact(big, user, far, 9000, 1000000) is None
    assert _idle_compact(big, user, far, 9000, 200000) == ("2 h", 140)
    assert _idle_compact({**big, "context_tokens": 125000}, user, far, 9000, 200000) is None


def test_queue_preview_skips_the_message_being_sent_and_cuts_long_texts():
    from maxxing.sessions import service
    long = "x" * 1000
    m = {"state": "running", "pid": None, "queue": [{"text": "starting"}, {"text": long, "attachments": ["/a", "/b"], "source": "telegram"},
                                                  "junk", {"text": "summary", "source": "system", "kind": "compact"}]}
    p = service._queue_preview(m)
    assert [q["text"][:7] for q in p] == ["x" * 7, "summary"] and len(p[0]["text"]) == service.QUEUE_PREVIEW_CHARS
    assert p[0]["attachments"] == 2 and p[0]["source"] == "telegram" and p[1]["kind"] == "compact"
    assert p[0]["files"] == ["/a", "/b"] and "files" not in p[1]          # opened in the viewer from the queue card
    assert service._waiting(m) == 3 and service._queue_preview({"queue": "bad"}) == []


def test_turns_ask_for_foreground_agents(client, topic, mx):
    """Claude Code sends subagents to the background by default (the turn then waits for them): every turn asks
    for foreground ones, unless config `background_agents` is on."""
    from maxxing import config
    s = client.post("/api/sessions", json={"path": topic, "message": "Hi NOTOOL"}).json()
    wait_idle(client, s["id"])
    argv = calls(mx)[-1]["argv"]
    assert "run_in_background: false" in argv[argv.index("--append-system-prompt") + 1]
    config.update_config(background_agents=True)
    client.post(f"/api/sessions/{s['id']}/messages", json={"text": "Again NOTOOL"})
    wait_for(lambda: len(calls(mx)) >= 2)
    wait_idle(client, s["id"])
    last = calls(mx)[-1]["argv"]                              # background agents allowed: only the recall sentence
    assert "run_in_background" not in last[last.index("--append-system-prompt") + 1]


def test_a_lone_surrogate_in_a_request_is_a_422_not_a_500(client, topic, mx):
    def send(method, url, raw):
        return client.request(method, url, content=raw, headers={"content-type": "application/json"})
    sid = client.post("/api/sessions", json={"path": topic, "title": "ok"}).json()["id"]
    cut = '"\\ud800x"'
    for method, url, raw in [("POST", "/api/sessions", f'{{"path": "{topic}", "title": {cut}}}'),
                             ("POST", "/api/sessions", f'{{"path": "{topic}", "message": {cut}}}'),
                             ("POST", f"/api/sessions/{sid}/messages", f'{{"text": {cut}}}'),
                             ("POST", f"/api/sessions/{sid}/messages", f'{{"text": "a", "attachments": [{cut}]}}'),
                             ("PATCH", f"/api/sessions/{sid}", f'{{"title": {cut}}}'),
                             ("PATCH", f"/api/sessions/{sid}", f'{{"model": {cut}}}')]:
        r = send(method, url, raw)
        assert r.status_code == 422 and r.json()["error"] == "invalid", (url, raw, r.status_code)
    assert client.get(f"/api/sessions/{sid}").json()["title"] == "ok"
    emoji = send("PATCH", f"/api/sessions/{sid}", '{"title": "\\ud83d\\ude00 ok"}')
    assert emoji.status_code == 200 and emoji.json()["title"] == "😀 ok"


def test_a_model_id_is_checked_before_it_reaches_the_command_line(client, topic, mx):
    sid = client.post("/api/sessions", json={"path": topic, "title": "ok"}).json()["id"]
    for bad in ("a\x00b", "--dangerously-skip-permissions", "opus sonnet", "x" * 101):
        r = client.patch(f"/api/sessions/{sid}", json={"model": bad})
        assert r.status_code == 400 and r.json()["error"] == "bad_model", bad
        r = client.post("/api/sessions", json={"path": topic, "model": bad})
        assert r.status_code == 400 and r.json()["error"] == "bad_model", bad
    for good in ("claude-opus-5-5[1m]", "sonnet", " opus ", ""):
        r = client.patch(f"/api/sessions/{sid}", json={"model": good})
        assert r.status_code == 200 and r.json()["model"] == good.strip()


def test_the_effort_of_a_session_reaches_claude(client, topic, mx):
    s = client.post("/api/sessions", json={"path": topic, "message": "Hi NOTOOL", "effort": "high"}).json()
    assert s["effort"] == "high"
    wait_idle(client, s["id"])
    argv = calls(mx)[-1]["argv"]
    assert argv[argv.index("--effort") + 1] == "high"
    for bad in ("turbo", "--model", "high max"):
        assert client.patch(f"/api/sessions/{s['id']}", json={"effort": bad}).json()["error"] == "bad_effort"
    assert client.patch(f"/api/sessions/{s['id']}", json={"effort": " MAX "}).json()["effort"] == "max"
    assert client.patch(f"/api/sessions/{s['id']}", json={"effort": ""}).json()["effort"] == ""
    client.post(f"/api/sessions/{s['id']}/messages", json={"text": "Again NOTOOL"})
    wait_for(lambda: len(calls(mx)) >= 2)
    wait_idle(client, s["id"])
    assert "--effort" not in calls(mx)[-1]["argv"]                        # back to Claude Code's default


def test_the_web_page_finds_its_message_ids_in_the_queue_and_the_log(client, topic):
    """A page reloaded mid-send looks for its own ids (`client_ids`), not for the same text at about the same time:
    two identical messages stay two, and the browser's clock does not matter."""
    s = client.post("/api/sessions", json={"path": topic, "message": "SLOW long job", "client_id": "c-first"}).json()
    sid = s["id"]
    wait_for(lambda: any(e["type"] == "init" for e in all_events(client, sid)), 10)
    client.post(f"/api/sessions/{sid}/messages", json={"text": "continue NOTOOL", "client_id": "c1"})
    client.post(f"/api/sessions/{sid}/messages", json={"text": "continue NOTOOL", "client_id": "c2"})
    items = client.get(f"/api/sessions/{sid}").json()["queue_items"]
    assert [i.get("client_ids") for i in items] == [["c1"], ["c2"]]
    assert client.post(f"/api/sessions/{sid}/steer").json()["session"]["queue_items"][0]["client_ids"] == ["c1", "c2"]
    wait_idle(client, sid, 20)
    users = [e for e in all_events(client, sid) if e["type"] == "user"]
    assert [u.get("client_ids") for u in users] == [["c-first"], ["c1", "c2"]]
    assert client.post(f"/api/sessions/{sid}/messages", json={"text": "x", "client_id": "bad id!"}).status_code == 422


def test_the_open_sessions_are_shared_between_the_browsers(client, topic):
    # nothing shared yet: a phone must not take that for "everything was closed"
    assert client.get("/api/sessions/open").json() == {"ids": None, "rev": 0}
    first = client.post("/api/sessions/open", json={"open": ["a", "b", "c"]}).json()
    rev = first["rev"]                     # a clock value: the file may have been removed while the server was off
    assert first == {"ids": ["a", "b", "c"], "rev": rev} and rev > 0
    # the same list again changes nothing (no event, no new rev): two browsers cannot answer each other for ever
    assert client.post("/api/sessions/open", json={"open": ["b"]}).json()["rev"] == rev
    assert client.post("/api/sessions/open", json={"open": ["d", "bad id!"], "close": ["a"]}).json() == {"ids": ["b", "c", "d"], "rev": rev + 1}
    assert client.post("/api/sessions/open", json={"open": ["d\n", "e\n"]}).json()["ids"] == ["b", "c", "d"]
    # an order names what it knows; the rest keeps its place, after
    assert client.post("/api/sessions/open", json={"order": ["d", "b"]}).json()["ids"] == ["d", "b", "c"]
    # a deleted session is open nowhere
    s = client.post("/api/sessions", json={"path": topic, "message": "Hello NOTOOL"}).json()
    wait_idle(client, s["id"], 20)
    assert client.post("/api/sessions/open", json={"open": [s["id"]]}).json()["ids"][-1] == s["id"]
    assert client.delete(f"/api/sessions/{s['id']}").status_code == 200
    assert client.get("/api/sessions/open").json()["ids"] == ["d", "b", "c"]


def test_the_mode_and_the_session_in_front_follow_the_last_device(client):
    # chosen on the computer, found again on the phone (and back): Tabs or Zones, and the session in front
    rev = client.post("/api/sessions/open", json={"open": ["a", "b"]}).json()["rev"]
    r = client.post("/api/sessions/open", json={"tabs": False, "front": "b"}).json()
    assert r == {"ids": ["a", "b"], "rev": rev + 1, "tabs": False, "front": "b"}
    assert client.post("/api/sessions/open", json={"tabs": False}).json()["rev"] == rev + 1     # the same view: no new rev
    assert client.post("/api/sessions/open", json={"open": ["c"]}).json()["tabs"] is False  # kept by other changes
    assert client.post("/api/sessions/open", json={"tabs": True, "front": "bad id!"}).json()["front"] == "b"
    assert client.get("/api/sessions/open").json() == {"ids": ["a", "b", "c"], "rev": rev + 3, "tabs": True, "front": "b"}


def test_a_damaged_or_removed_open_sessions_file_never_takes_the_rev_back(client):
    from maxxing.sessions import opened
    for x in "abcde":
        r = client.post("/api/sessions/open", json={"open": [x]}).json()
    last = r["rev"]
    opened._file().write_text('{"ids": ["a", ')                 # truncated
    r = client.post("/api/sessions/open", json={"open": ["f"]}).json()
    assert r["ids"] == ["f"] and r["rev"] > last
    opened._file().unlink()
    assert client.post("/api/sessions/open", json={"open": ["g"]}).json()["rev"] > r["rev"]
    # removed while the server was off: this process never wrote it, the browsers still hold the old rev
    held = client.get("/api/sessions/open").json()["rev"]
    opened._file().unlink()
    opened._high.clear()
    assert client.post("/api/sessions/open", json={"open": ["h"]}).json()["rev"] > held


def test_a_session_moved_into_a_sandboxed_topic_follows_its_mode(client, topic):
    from maxxing import config, workspace
    from maxxing.sessions import runner
    client.post("/api/workspace/projects/acme/topics", json={"name": "safe"})
    workspace.update_topic("acme", "safe", permission_mode="sandbox")
    s = client.post("/api/sessions", json={"path": topic, "message": "hello"}).json()
    wait_idle(client, s["id"])
    with store.edit(s["id"]) as m:                    # a cron's or an agent's session: a mode of its own
        m["permission_mode"] = "bypass"
    assert client.patch(f"/api/sessions/{s['id']}", json={"path": "projects/acme/topics/safe"}).status_code == 200
    assert runner.effective_mode(store.read(s["id"]), config.load_config()) == "sandbox"


def test_old_archived_sessions_go_to_the_trash(client, topic):
    """archive_keep_days: archived and untouched that long -> trash; recent, favorite or live ones stay; 0 = never."""
    ids = {}
    for name in ("old", "recent", "fav", "open"):
        ids[name] = service.create_session(topic, title=name)["id"]
    now = time.time()
    for name in ("old", "recent", "fav"):
        assert client.patch(f"/api/sessions/{ids[name]}", json={"archived": True}).status_code == 200
    assert store.read(ids["old"])["archived_at"] >= now - 5
    store.update(ids["old"], archived_at=now - 100 * 86400, updated=now - 120 * 86400, created=now - 130 * 86400)
    store.update(ids["fav"], favorite=True, archived_at=now - 100 * 86400, updated=now - 120 * 86400, created=now - 130 * 86400)
    store.update(ids["recent"], updated=now - 120 * 86400, created=now - 130 * 86400)   # archived just now
    store.update(ids["open"], updated=now - 120 * 86400, created=now - 130 * 86400)     # not archived
    assert service.purge_archived(0) == []
    assert service.purge_archived(90) == [ids["old"]]
    assert store.read(ids["old"]) is None
    assert all(store.read(ids[n]) for n in ("recent", "fav", "open"))
    from maxxing import trash
    assert any(i.get("kind") == "session" and i.get("name") == "old" for i in trash.list_items(purge=False))
    client.patch(f"/api/sessions/{ids['recent']}", json={"archived": False})
    assert "archived_at" not in store.read(ids["recent"])


def test_a_session_unarchived_during_the_purge_stays(mx, monkeypatch):
    """The purge read the session as old and archived, the owner unarchives it right then: it is decided again under
    the meta lock and stays out of the trash."""
    now = time.time()
    meta = store.new_meta("", "late")
    meta.update(archived=True, archived_at=now - 100 * 86400, updated=now - 100 * 86400, created=now - 100 * 86400,
                state="idle")
    store.create(meta)
    real, done = store.read, []

    def racing(sid, *a, **k):
        m = real(sid, *a, **k)
        if sid == meta["id"] and not done:
            done.append(1)
            store.update(sid, archived=False)                         # after the purge's read
        return m
    monkeypatch.setattr(store, "read", racing)
    assert service.purge_archived(90, now=now) == []
    monkeypatch.setattr(store, "read", real)
    assert store.read(meta["id"]) is not None


@pytest.mark.parametrize("bad", ["nan", float("nan")])
def test_a_nan_archive_date_does_not_send_a_fresh_archive_to_the_trash(mx, bad):
    """archived_at read as nan (damaged or hand-edited file) next to a recent update: the session waits for the delay
    like any other, nan no longer slips past the cutoff."""
    now = time.time()
    meta = store.new_meta("", "nan")
    meta.update(archived=True, archived_at=bad, updated=now, created=now, state="idle")
    store.create(meta)
    assert service.purge_archived(30, now=now) == []
    assert store.read(meta["id"]) is not None


def test_approving_a_plan_twice_queues_it_once(client, topic, monkeypatch):
    from maxxing.sessions import service, store
    sid = client.post("/api/sessions", json={"path": topic}).json()["id"]
    store.update(sid, plan_mode=True, plan_ready=True)
    queued = []
    monkeypatch.setattr(service, "_enqueue", lambda s, item: queued.append(item) or True)
    first = client.post(f"/api/sessions/{sid}/plan/approve", json={"text": ""}).json()
    second = client.post(f"/api/sessions/{sid}/plan/approve", json={"text": ""}).json()   # a double click
    assert first["queued"] is True and second["queued"] is False and len(queued) == 1
    store.update(sid, plan_mode=True, plan_ready=False)                 # a new plan under way, an old tab clicks
    client.post(f"/api/sessions/{sid}/plan/approve", json={"text": ""})
    assert store.read(sid)["plan_mode"] is True and len(queued) == 1


def test_a_summary_of_a_plan_mode_session_stays_read_only(client, topic, mx):
    """Compaction and hand-off re-read what a plan-mode session read (an outside pull request): never with more rights
    than plan mode, and the continuation keeps it."""
    s = client.post("/api/sessions", json={"path": topic, "message": "read it NOTOOL", "plan_mode": True}).json()
    wait_idle(client, s["id"], 20)
    assert client.post(f"/api/sessions/{s['id']}/compact").json() == {"ok": True}
    s2 = wait_idle(client, s["id"], 20)
    c = calls(mx)[-1]
    assert "Summarize this conversation" in c["prompt"]
    assert c["argv"][c["argv"].index("--permission-mode") + 1] == "plan"
    assert "--dangerously-skip-permissions" not in c["argv"] and s2["plan_ready"] is False
    new = client.post(f"/api/sessions/{s['id']}/handoff").json()
    assert store.read(new["id"])["plan_mode"] is True


def test_a_model_id_never_reads_as_an_option(client, topic):
    """A model id goes after `--model` on the engine's command line, its provider prefix taken off: no part of it
    starts with "-"."""
    from maxxing import config, engines
    for bad in ("--settings", "openrouter/--mcp-config=/x", "a/-b"):
        r = client.post("/api/sessions", json={"path": topic, "message": "hi NOTOOL", "model": bad})
        assert r.status_code == 400, bad
        assert not config.MODEL_RE.fullmatch(bad) and not engines._MODEL_REF.fullmatch(bad)
    assert config.MODEL_RE.fullmatch("openrouter/z-ai/glm-4.6") and engines._MODEL_REF.fullmatch("claude-opus-4-1")


def test_a_side_question_in_a_sandboxed_topic_reads_inside_its_walls(client, topic, mx, monkeypatch):
    from maxxing import agent_guard
    from maxxing.sessions import store
    sid = client.post("/api/sessions", json={"path": topic, "message": "build the thing NOTOOL"}).json()["id"]
    wait_idle(client, sid, 20)
    seen = []
    real = agent_guard.topic_policy
    monkeypatch.setattr(agent_guard, "topic_policy", lambda p, c="": seen.append(p) or real(p, c))
    monkeypatch.setattr(agent_guard, "available", lambda fresh=False: {"ok": True, "missing": []})
    store.update(sid, permission_mode="sandbox")
    assert client.post(f"/api/sessions/{sid}/ask", json={"question": "where?"}).status_code == 200
    assert seen == [topic]
    argv = calls(mx)[-1]["argv"]
    assert argv[argv.index("--permission-mode") + 1] == "plan" and "sandbox" in " ".join(argv)
    monkeypatch.setattr(agent_guard, "available", lambda fresh=False: {"ok": False, "missing": ["bwrap"]})
    r = client.post(f"/api/sessions/{sid}/ask", json={"question": "where?"})
    assert r.status_code == 409 and r.json()["error"] == "sandbox_unavailable"


def test_a_session_never_moves_into_an_agents_folder_nor_keeps_its_agent_out_of_it(client, topic, mx):
    from maxxing import workspace
    agent = f"{topic}/agents/writer"
    (workspace.root() / agent).mkdir(parents=True)
    s = client.post("/api/sessions", json={"path": topic}).json()
    r = client.patch(f"/api/sessions/{s['id']}", json={"path": agent})
    assert r.status_code == 400 and store.read(s["id"])["path"] == topic
    store.update(s["id"], path=agent, env={"MAXXING_AGENT": agent, "MAXXING_AGENT_CHAT": "1", "X": "1"})
    assert client.patch(f"/api/sessions/{s['id']}", json={"path": topic}).status_code == 200
    assert store.read(s["id"])["env"] == {"X": "1"}


def test_an_agents_next_message_keeps_its_session_an_agents(client, topic, mx):
    from maxxing.sessions import service
    s = service.create_session(topic, message="run NOTOOL", source="agent", cron=True)
    wait_idle(client, s["id"])
    service.send_message(s["id"], "again NOTOOL", source="agent")
    assert store.read(s["id"])["cron"] is True                      # never mirrored as a person's session
    wait_idle(client, s["id"])
    service.send_message(s["id"], "me NOTOOL", source="web")
    assert store.read(s["id"])["cron"] is False                     # the owner talks to it: a normal one
    wait_idle(client, s["id"])
@pytest.mark.parametrize("bad", ["nan", "inf", "-inf", "1e999"])
def test_stop_and_list_survive_non_finite_counters(client, topic, bad):
    """turns / pid / cost_usd read as nan or infinity (damaged or hand-edited file) no longer make the session list
    and Stop fail with a 500: they count as 0."""
    sid = client.post("/api/sessions", json={"path": topic, "message": "hello NOTOOL"}).json()["id"]
    wait_idle(client, sid)
    with store.edit(sid) as m:
        m.update(state="running", spawned_at=None, turns=bad, pid=bad, cost_usd=bad)
    r = client.get("/api/sessions")
    assert r.status_code == 200 and any(x["id"] == sid for x in r.json())
    service.stop(sid)
    assert store.read(sid)["state"] != "running"


def test_a_huge_integer_counter_does_not_break_the_session_list(mx):
    """turns / pid / cost_usd written as an integer too large for a float (hand-edited file) count as 0 instead of
    making the session list fail with OverflowError."""
    meta = store.new_meta("", "huge")
    store.create(meta)
    p = store.meta_path(meta["id"])
    m = json.loads(p.read_text())
    m.update(turns=10 ** 400, pid=10 ** 400, cost_usd=10 ** 400)
    p.write_text(json.dumps(m))
    assert service._num(10 ** 400) == 0
    s = service.public(store.read(meta["id"]))
    assert s["turns"] == 0 and s["cost_usd"] == 0


def _damaged_meta(**kw) -> str:
    """A session file written by hand next to a normal one."""
    meta = store.new_meta("", "damaged")
    store.create(meta)
    p = store.meta_path(meta["id"])
    m = json.loads(p.read_text())
    m.update(kw)
    p.write_text(json.dumps(m).replace('"__BIG__"', "1" + "0" * 400).replace('"__INF__"', "1e999"))
    return meta["id"]


def test_an_updated_that_is_not_a_number_does_not_break_the_session_list(mx):
    """"updated": "yesterday" next to numbers made the sort fail (TypeError): GET /api/sessions answered 500."""
    ok = store.new_meta("", "ok")
    store.create(ok)
    bad = _damaged_meta(updated="yesterday")
    assert [s["id"] for s in service.list_sessions()] == [ok["id"], bad]

@pytest.mark.parametrize("bad", [{"path": 5}, {"code_repos": 5}, {"worktree": {"path": "/x", "prepare": "running"}}])
def test_a_field_of_the_wrong_type_does_not_break_the_session_list(mx, bad):
    """path not a text, code_repos not a list, worktree.prepare not an object (hand-edited file): the session is
    listed with that field empty instead of making GET /api/sessions answer 500."""
    ok = store.new_meta("", "ok")
    store.create(ok)
    sid = _damaged_meta(**bad)
    got = {s["id"]: s for s in service.list_sessions()}
    assert set(got) == {ok["id"], sid}
    assert got[sid]["path"] == "" and got[sid]["code_repos"] == []
    assert not (got[sid]["worktree"] or {}).get("preparing")

@pytest.mark.parametrize("spawned", ["__BIG__", "__INF__", "time.time() + 86400"])
def test_a_running_session_with_a_damaged_spawned_at_is_repaired(mx, spawned):
    """spawned_at too large for a float made the session list fail (OverflowError); infinite or far in the future it
    kept the session running with no runner forever (its queue blocked). Both are repaired like no spawned_at."""
    ref = _damaged_meta(state="running")                  # no runner, no spawned_at: repaired to error
    sid = _damaged_meta(state="running", spawned_at=time.time() + 86400 if spawned.startswith("time") else spawned)
    assert {s["id"] for s in service.list_sessions()} == {ref, sid}
    assert service.get_session(ref)["state"] == "error"
    assert service.get_session(sid)["state"] == "error"

@pytest.mark.parametrize("action", ["inject", "steer"])
def test_inject_and_steer_survive_unreadable_pid(client, topic, action):
    """A pid that is not a number (damaged or hand-edited file) no longer makes Inject / Steer fail with a 500."""
    sid = client.post("/api/sessions", json={"path": topic, "message": "hello NOTOOL"}).json()["id"]
    wait_idle(client, sid)
    with store.edit(sid) as m:
        m.update(state="running", spawned_at=None, pid="abc", turn_id="t1", runner_caps=["inject"],
                 queue=[{"text": "more", "kind": "user", "source": "web"}])
    r = getattr(service, action)(sid)
    assert r["session"]["id"] == sid


def test_stop_survives_an_unreadable_pid_while_the_runner_lives(client, topic, monkeypatch):
    """A pid that is not a number while a runner still holds the run lock: after the wait, Stop no longer fails with
    a 500 on it (nothing was signalled, nothing is killed)."""
    import fcntl
    import os

    from maxxing.sessions import spawn
    sid = client.post("/api/sessions", json={"path": topic, "message": "hello NOTOOL"}).json()["id"]
    wait_idle(client, sid)
    with store.edit(sid) as m:
        m.update(state="running", spawned_at=None, pid="abc")
    monkeypatch.setattr(service, "STOP_WAIT_S", 0.5)
    monkeypatch.setattr(spawn, "stop_unit", lambda *a, **k: None)
    fd = os.open(store._path(sid, ".run"), os.O_RDWR | os.O_CREAT)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        service.stop(sid)
    finally:
        os.close(fd)


@pytest.mark.parametrize("bad", [{"queue": "abc"}, {"queue": ["x"]}, {"turns": "abc"}, {"pid": "abc"}])
def test_stop_and_delete_survive_malformed_metadata(client, topic, bad):
    """A hand-edited or damaged meta (queue not a list of objects, turns/pid not numbers) no longer makes Stop and
    Delete fail with a 500 while the session stays running: the turn is stopped and the session deleted."""
    s = client.post("/api/sessions", json={"path": topic, "message": "hello NOTOOL"}).json()
    sid = s["id"]
    wait_idle(client, sid)
    with store.edit(sid) as m:
        m.update(state="running", spawned_at=None, **bad)
    service.stop(sid)
    m = store.read(sid)
    assert m["state"] == "idle" and m["queue"] == []
    with store.edit(sid) as m:
        m.update(state="running", spawned_at=None, **bad)
    service.delete_session(sid)
    assert store.read(sid) is None


@pytest.mark.parametrize("bad", [{"unit": 5}, {"voice": 5}])
def test_a_damaged_unit_or_voice_does_not_break_the_session_endpoints(client, topic, bad):
    """A "unit" that is not a string (running session, no runner) or the "voice" of a queued message that is not a
    list made public() fail: GET /api/sessions/{id}, the Agents page and the Claude update check answered 500."""
    from maxxing import agents, claude_update
    if "unit" in bad:
        sid = _damaged_meta(state="running", spawned_at=None, pid=None, unit=5)
    else:
        sid = _damaged_meta(state="running", spawned_at=time.time(), pid=None,
                            queue=[{"text": "x", "held": True, "voice": 5}])
    assert sid in {s["id"] for s in client.get("/api/sessions").json()}
    assert client.get(f"/api/sessions/{sid}").status_code == 200
    agents._session_stats({"": [store.read(sid)]})
    claude_update.busy_reason()


def test_a_session_public_cannot_read_is_not_found_not_a_500(client, topic, monkeypatch):
    """Whatever field breaks public(), the single session, the agents' stats and the update check skip it, like the
    session list does."""
    from maxxing import agents, claude_update
    sid = _damaged_meta()

    def boom(m):
        raise AttributeError("damaged")
    monkeypatch.setattr(service, "_queue_preview", boom)
    assert service.get_session(sid) is None
    assert client.get(f"/api/sessions/{sid}").status_code == 404
    assert agents._session_stats({"": [store.read(sid)]})[""]["sessions"] == 0
    claude_update.busy_reason()


@pytest.mark.parametrize("field, bad, want", [
    ("title", 5, "Untitled"), ("title", ["a"], "Untitled"), ("state", {"a": 1}, "idle"), ("last_text", 7, ""),
    ("permission_mode", ["x"], ""), ("model", 3, ""), ("effort", {"x": 1}, ""),
    ("created", "yesterday", None), ("updated", "yesterday", None)])
def test_a_text_or_date_of_the_wrong_type_is_not_sent_raw(client, topic, field, bad, want):
    """public() returned title, state, last_text, permission_mode, model, effort, created and updated as found in
    the file: a number as title reached the browser (title.toLowerCase() threw in the sidebar)."""
    sid = _damaged_meta(**{field: bad})
    row = next(s for s in client.get("/api/sessions").json() if s["id"] == sid)
    assert row[field] == want
    assert client.get(f"/api/sessions/{sid}").json()[field] == row[field]


def test_find_session_and_handoff_work_with_a_numeric_title(client, topic):
    """A numeric title made find_session (unicodedata.normalize) and handoff (re.sub) raise TypeError."""
    sid = client.post("/api/sessions", json={"path": topic, "message": "hello NOTOOL"}).json()["id"]
    wait_idle(client, sid)
    with store.edit(sid) as m:
        m["title"] = 5
    assert service.find_session("Untitled")["id"] == sid
    with pytest.raises(service.SessionError):
        service.find_session("some other title")
    new = service.handoff(sid)
    assert new["title"].startswith("Untitled (cont.")


def test_a_session_that_cannot_reach_the_trash_keeps_its_history(mx, monkeypatch, tmp_path):
    """Deleting a topic: when the move to the trash fails (disk full), the session's files are not erased."""
    sid = "12345678-1234-1234-1234-1234567890ab"
    store._path(sid, ".json").parent.mkdir(parents=True, exist_ok=True)
    store._path(sid, ".json").write_text("{}")
    store._path(sid, ".log").write_text('{"type": "mx_note"}\n')
    real = service.shutil.move

    def full(src, dst):
        if src.endswith(".log"):
            raise OSError(28, "No space left on device")
        return real(src, dst)
    monkeypatch.setattr(service.shutil, "move", full)
    service.trash_sessions([sid], tmp_path / "trash")
    assert store._path(sid, ".log").read_text() == '{"type": "mx_note"}\n'

def test_the_oom_check_does_not_hold_the_meta_lock(mx, monkeypatch):
    """`unit_end_reason` runs journalctl (up to 5 s): inside `store.edit` every write of that session - its
    end, an appended note, a Stop - waited behind it. The check now runs before the lock is taken."""
    import threading
    from maxxing.sessions import service, spawn
    meta = store.new_meta("", "t")
    meta.update(state="running", spawned_at=time.time() - 3600, pid=None, unit="maxxing-x.service")
    store.create(meta)
    sid = meta["id"]
    started, release = threading.Event(), threading.Event()

    def slow(unit):
        started.set()
        release.wait(5)                                    # journalctl "runs"
        return None

    monkeypatch.setattr(spawn, "unit_end_reason", slow)
    passed = threading.Event()

    def repair():
        service.public(store.read(sid))

    def write():
        store.update(sid, title="x")
        passed.set()

    t, w = threading.Thread(target=repair), None
    t.start()
    try:
        assert started.wait(5)                             # the check is under way
        w = threading.Thread(target=write)
        w.start()
        ok = passed.wait(1.0)                              # the meta lock must be free meanwhile
    finally:
        release.set()
        t.join(5)
        if w is not None:
            w.join(5)
    assert ok, "the meta lock was held while journalctl ran"
