"""Huge session logs: clipping at write time, backward paging, compact-logs, reset on rewrite."""
from __future__ import annotations

import json
import os
import time

from maxxing import cli
from maxxing.engines import contract as C
from maxxing.sessions import clip, service, store

from conftest import all_events, wait_idle


def _line(ev: dict) -> str:
    return json.dumps(ev) + "\n"


def _turn_lines(i: int, result_size: int = 0) -> str:
    """One synthetic turn as the runner writes it: user, assistant text, tool_use/result, result."""
    tid = f"toolu_{i:08d}"
    content = f"output {i}" + ("y" * result_size)
    return "".join([
        _line({"type": "mx_user", "text": f"message {i}", "attachments": [], "source": "web", "at": float(i)}),
        _line({"type": "assistant", "message": {"content": [{"type": "text", "text": f"answer {i}"}]},
               "mx_at": float(i)}),
        _line({"type": "assistant", "message": {"content": [{"type": "tool_use", "id": tid, "name": "Bash",
                                                              "input": {"command": f"echo {i}"}}]},
               "mx_at": float(i)}),
        _line({"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": tid,
                                                         "content": content}]}, "mx_at": float(i)}),
        _line({"type": "result", "subtype": "success", "total_cost_usd": 0, "mx_at": float(i)}),
    ])


def _session_with_log(topic: str, text: str) -> str:
    meta = store.new_meta(topic, "Long history")
    store.create(meta)
    store.log_path(meta["id"]).write_text(text)
    return meta["id"]


def test_runner_clips_tool_outputs(client, topic):
    s = client.post("/api/sessions", json={"path": topic, "message": "HUGE please"}).json()
    s = wait_idle(client, s["id"])
    assert s["state"] == "idle" and s["error"] is None
    size = store.log_size(s["id"])
    assert size < 200_000, size                        # 3 MB + 500 kB + 100 kB never reach the journal
    raw = [json.loads(x) for x in store.log_path(s["id"]).read_text().splitlines()]
    assert all("tool_use_result" not in ev for ev in raw)
    assert all(ev.get("v") == 2 for ev in raw if not ev["type"].startswith("mx_"))     # Harness events, not raw lines
    stored = [ev for ev in raw if ev["type"] == "tool_result" and isinstance(ev.get("text"), str)]
    big = [ev for ev in stored if ev["text"].startswith("xxx")]
    assert len(big) == 1 and len(big[0]["text"]) < C.TOOL_RESULT_MAX + 200 and "3000000 characters" in big[0]["text"]
    # what the engine printed is kept apart (debugging), clipped by the same rules
    rawlog = store.raw_log_path(s["id"])
    assert rawlog.exists() and rawlog.stat().st_size < 200_000, rawlog.stat().st_size
    printed = [json.loads(x) for x in rawlog.read_text().splitlines()]
    clipped = [b for ev in printed if ev.get("type") == "user"
               for b in (ev.get("message") or {}).get("content") or [] if b.get("mx_clipped")]
    assert {b["mx_clipped"] for b in clipped if isinstance(b["content"], str)} == {3_000_000}
    evs = all_events(client, s["id"])
    results = [e for e in evs if e["type"] == "tool_result"]
    huge = next(r for r in results if r["text"].startswith("xxx"))
    assert len(huge["text"]) < C.TOOL_RESULT_MAX + 200 and "3000000 characters" in huge["text"]
    assert any(r["text"] == "[image]" for r in results)
    write = next(e for e in evs if e["type"] == "tool_use" and e["name"] == "Write")
    assert len(write["input"]["content"]) < clip.INPUT_MAX + 200 and "100,000" in write["input"]["content"]
    assert write["input_lines"] == {"content": 1}                  # the real line count of the file written
    assert evs[-1]["type"] == "result" and evs[-1]["ok"]


def test_a_huge_tool_input_of_an_old_log_is_clipped_when_read():
    """A log written before the runner clipped inputs: a 400 kB Write / Edit no longer goes whole to the browser,
    and the Write card still gets the real line count."""
    from maxxing.sessions.normalize import normalize_lines
    content = "line of text\n" * 30_000
    blocks = [{"type": "tool_use", "id": "w", "name": "Write", "input": {"file_path": "/x", "content": content}},
              {"type": "tool_use", "id": "e", "name": "MultiEdit", "input": {"file_path": "/x", "edits": [
                  {"old_string": "a", "new_string": "b" * 50_000}]}},
              {"type": "tool_use", "id": "s", "name": "Write", "input": {"file_path": "/y", "content": "small"}}]
    w, e, small = normalize_lines([json.dumps({"type": "assistant", "message": {"content": blocks}})])
    assert len(w["input"]["content"]) < clip.INPUT_MAX + 200 and w["input_lines"] == {"content": 30_001}
    assert w["summary"].endswith("/x")
    assert len(e["input"]["edits"][0]["new_string"]) < clip.INPUT_MAX + 200 and "input_lines" not in e
    assert small["input"] == {"file_path": "/y", "content": "small"} and "input_lines" not in small
    assert len(blocks[0]["input"]["content"]) == len(content)       # the parsed line itself is not changed


def test_tail_and_before_paging(client, topic):
    sid = _session_with_log(topic, "".join(_turn_lines(i) for i in range(500)))
    size = store.log_size(sid)
    r = client.get(f"/api/sessions/{sid}/events", params={"tail": 20}).json()
    assert r["next"] == size and r["more_before"] is True and r["state"] == "idle"
    assert 20 <= len(r["events"]) < 30
    assert r["events"][-1]["type"] == "result"
    seen = r["events"]
    start = r["start"]
    pages = 0
    while start > 0:
        p = client.get(f"/api/sessions/{sid}/events", params={"before": start, "limit": 300}).json()
        assert p["start"] < start and p["next"] == start
        seen = p["events"] + seen
        start = p["start"]
        pages += 1
        assert p["more_before"] == (start > 0)
    assert pages >= 2
    users = [e["text"] for e in seen if e["type"] == "user"]
    assert users == [f"message {i}" for i in range(500)]      # every event exactly once, in order
    # forward reading from the same log gives the same events
    assert seen == all_events(client, sid)
    # an offset that is not a line boundary -> reset
    assert client.get(f"/api/sessions/{sid}/events", params={"before": start + 5}).json()["reset"] is True
    assert client.get(f"/api/sessions/{sid}/events", params={"from": size + 10}).json()["reset"] is True


def test_tail_of_50mb_log_is_fast(client, topic):
    text = "".join(_turn_lines(i, result_size=50_000) for i in range(1000))    # ~50 MB
    sid = _session_with_log(topic, text)
    assert store.log_size(sid) > 50_000_000
    t0 = time.perf_counter()
    r = client.get(f"/api/sessions/{sid}/events", params={"tail": 200}).json()
    elapsed = time.perf_counter() - t0
    assert elapsed < 1.0, elapsed
    assert len(r["events"]) >= 200 and r["events"][-1]["type"] == "result" and r["more_before"]
    assert r["next"] == store.log_size(sid)


def test_runner_slims_init_and_drops_thinking_tokens(client, topic):
    s = client.post("/api/sessions", json={"path": topic, "message": "hello NOTOOL"}).json()
    s = wait_idle(client, s["id"])
    raw = [json.loads(x) for x in store.log_path(s["id"]).read_text().splitlines()]
    assert not any(ev.get("subtype") == "thinking_tokens" or ev["type"] == "system" for ev in raw)
    init = next(ev for ev in raw if ev["type"] == "init")           # the big tools / skills / slash_commands lists: gone
    assert init["v"] == 2 and init["model"] and init["cwd"] and init["engine"]
    assert set(init) <= {"v", "type", "model", "cwd", "engine", "same", "at"}
    assert len(store.log_path(s["id"]).read_text()) < 20_000
    assert any(e["type"] == "init" and e["model"] for e in all_events(client, s["id"]))
    # the engine's raw lines are kept apart: thinking_tokens dropped (a small init is kept as it came)
    printed = [json.loads(x) for x in store.raw_log_path(s["id"]).read_text().splitlines()]
    assert not any(ev.get("subtype") == "thinking_tokens" for ev in printed)
    pinit = next(ev for ev in printed if ev.get("subtype") == "init")
    assert pinit["model"] and pinit["cwd"] and pinit["session_id"] and pinit["permissionMode"]


def test_compact_logs_slims_existing_system_lines(client, topic):
    init = {"type": "system", "subtype": "init", "cwd": "/w", "session_id": "c1", "model": "claude-x",
            "tools": ["Bash"] * 50, "skills": ["s" * 40] * 200, "slash_commands": ["/x"] * 300, "mx_at": 1.0}
    think = {"type": "system", "subtype": "thinking_tokens", "estimated_tokens": 40, "session_id": "c1"}
    sid = _session_with_log(topic, _line(init) + _line(think) * 30 + _turn_lines(0))
    before = store.log_size(sid)
    events_before = all_events(client, sid)
    r = service.compact_log(sid)
    assert r["status"] == "compacted" and r["after"] < before / 4
    raw = [json.loads(x) for x in store.log_path(sid).read_text().splitlines()]
    assert raw[0] == {"type": "system", "subtype": "init", "cwd": "/w", "session_id": "c1", "model": "claude-x",
                      "mx_at": 1.0}
    assert not any(ev.get("subtype") == "thinking_tokens" for ev in raw)
    assert all_events(client, sid) == events_before                # nothing the UI shows changed
    assert service.compact_log(sid)["status"] == "unchanged"


def test_compact_log_moves_the_marks_of_what_each_engine_has_seen(client, topic):
    """A session's meta keeps byte offsets of its journal (what each engine's thread has read: the catch-up of an
    engine that takes the session back): after the journal shrinks, each one is still the start of the same line."""
    init = {"type": "system", "subtype": "init", "cwd": "/w", "session_id": "c1", "model": "claude-x",
            "tools": ["Bash"] * 50, "skills": ["s" * 40] * 200, "slash_commands": ["/x"] * 300, "mx_at": 1.0}
    head = _line(init) + _turn_lines(0)
    mid = _line(init) + _turn_lines(1)
    sid = _session_with_log(topic, head + mid + _turn_lines(2))
    path = store.log_path(sid)
    raw = path.read_bytes()
    a, b, end = len(head.encode()), len((head + mid).encode()), len(raw)
    with store.edit(sid) as m:
        m["thread_log_at"] = b
        m["engine_threads"] = {"opencode": {"csid": "x", "log_at": a}, "codex": {"csid": "y", "log_at": end}}
    after_a, after_b = raw[a:].split(b"\n", 1)[0], raw[b:].split(b"\n", 1)[0]
    assert service.compact_log(sid)["status"] == "compacted"
    m, new = store.read(sid), path.read_bytes()
    na, nb = m["engine_threads"]["opencode"]["log_at"], m["thread_log_at"]
    assert na < a and nb < b and m["engine_threads"]["codex"]["log_at"] == len(new)
    assert json.loads(new[nb:].split(b"\n", 1)[0])["type"] == json.loads(after_b)["type"]
    assert new[nb:].split(b"\n", 1)[0] == after_b                 # (a turn's first line: not one compaction slims)
    assert new[:na].endswith(b"\n") and json.loads(new[na:].split(b"\n", 1)[0])["type"] == json.loads(after_a)["type"]


def test_compact_log_moves_catch_up_at_too(client, topic):
    """catch_up_at (where the catch-up of an engine switched to that has not answered yet starts) is a byte mark of
    the journal too: after the journal shrinks, it is still the start of the same line, not past the end."""
    init = {"type": "system", "subtype": "init", "cwd": "/w", "session_id": "c1", "model": "claude-x",
            "tools": ["Bash"] * 50, "skills": ["s" * 40] * 200, "slash_commands": ["/x"] * 300, "mx_at": 1.0}
    head = _line(init) + _turn_lines(0)
    mid = _line(init) + _turn_lines(1)
    sid = _session_with_log(topic, head + mid + _turn_lines(2))
    path = store.log_path(sid)
    raw = path.read_bytes()
    b = len((head + mid).encode())
    with store.edit(sid) as m:
        m["thread_log_at"] = m["catch_up_at"] = b
    after_b = raw[b:].split(b"\n", 1)[0]
    assert service.compact_log(sid)["status"] == "compacted"
    m, new = store.read(sid), path.read_bytes()
    for at in (m["thread_log_at"], m["catch_up_at"]):
        assert at < b and new[at:].split(b"\n", 1)[0] == after_b, (at, len(new))


def test_compact_log_keeps_what_the_server_appends_meanwhile(client, topic, monkeypatch):
    """A line the server appends while the log is being rewritten (a hidden message, a note) is not lost."""
    from maxxing.sessions import clip
    think = {"type": "system", "subtype": "thinking_tokens", "estimated_tokens": 40, "session_id": "c1"}
    sid = _session_with_log(topic, _line(think) * 30 + _turn_lines(0))
    real, done = clip.drop_line, []

    def drop_and_append(line):
        if not done:
            done.append(1)
            store.append_log(sid, {"type": "mx_hide", "ref": 1.0, "hidden": True, "at": 2.0})
        return real(line)
    monkeypatch.setattr(clip, "drop_line", drop_and_append)
    assert service.compact_log(sid)["status"] == "compacted"
    raw = [json.loads(x) for x in store.log_path(sid).read_text().splitlines()]
    assert raw[-1]["type"] == "mx_hide" and sum(ev["type"] == "mx_hide" for ev in raw) == 1
    assert not any(ev.get("subtype") == "thinking_tokens" for ev in raw)
    assert not store.compacting_path(sid).exists()


def test_compact_log_needs_free_space(client, topic, monkeypatch):
    import shutil
    from collections import namedtuple
    think = {"type": "system", "subtype": "thinking_tokens", "estimated_tokens": 40, "session_id": "c1"}
    sid = _session_with_log(topic, _line(think) * 30 + _turn_lines(0))
    before = store.log_path(sid).read_bytes()
    monkeypatch.setattr(shutil, "disk_usage", lambda p: namedtuple("u", "total used free")(10, 10, 0))
    assert service.compact_log(sid)["status"] == "no_space"
    assert store.log_path(sid).read_bytes() == before


def test_compact_log_writes_nothing_for_a_log_that_would_not_shrink(client, topic, monkeypatch):
    """An already compact log (the runner clips when it writes) is only read: no temporary copy, no free space asked."""
    import shutil
    from collections import namedtuple
    sid = _session_with_log(topic, _turn_lines(0))
    opened: list[str] = []
    real_open = open

    def spy(f, mode="r", *a, **k):
        if "w" in mode or "a" in mode:
            opened.append(str(f))
        return real_open(f, mode, *a, **k)
    monkeypatch.setattr("builtins.open", spy)
    monkeypatch.setattr(shutil, "disk_usage", lambda p: namedtuple("u", "total used free")(10, 10, 0))
    assert service.compact_log(sid)["status"] == "unchanged"
    assert not any("compact" in f for f in opened) and not store.compacting_path(sid).exists()


def test_log_shrinks_measures_a_long_non_ascii_line_in_bytes(client, topic):
    """A long line of non-ASCII text that clipping leaves as it is does not look shorter (characters vs bytes):
    the nightly compaction does not rewrite such a log for nothing."""
    note = json.dumps({"type": "mx_note", "text": "\u00e9" * clip.RESULT_MAX, "at": 1.0}, ensure_ascii=False) + "\n"
    sid = _session_with_log(topic, note)
    path = store.log_path(sid)
    assert service._log_shrinks(path, path.stat().st_size) is False


def test_tail_ignores_partial_last_line(client, topic):
    sid = _session_with_log(topic, _turn_lines(0) + '{"type": "assistant", "mess')
    r = client.get(f"/api/sessions/{sid}/events", params={"tail": 50}).json()
    assert r["next"] == len(_turn_lines(0).encode()) and r["start"] == 0 and r["more_before"] is False


def test_compact_logs_command(client, topic, capsys):
    sid = _session_with_log(topic, "".join(_turn_lines(i, result_size=100_000) for i in range(20)))
    before = store.log_size(sid)
    evs_before = [e["text"] for e in all_events(client, sid) if e["type"] == "user"]
    assert cli.main(["sessions", "compact-logs", "--dry-run"]) == 0
    assert "would save" in capsys.readouterr().out and store.log_size(sid) == before
    ino = os.stat(store.log_path(sid)).st_ino
    assert cli.main(["sessions", "compact-logs"]) == 0
    out = capsys.readouterr().out
    after = store.log_size(sid)
    assert after < before / 20 and sid in out and "saved" in out
    assert os.stat(store.log_path(sid)).st_ino != ino               # atomic replace
    assert oct(os.stat(store.log_path(sid)).st_mode & 0o777) == "0o600"
    assert [e["text"] for e in all_events(client, sid) if e["type"] == "user"] == evs_before
    # second run: nothing to do
    assert service.compact_log(sid)["status"] == "unchanged"


def test_compact_logs_skips_running_session(client, topic):
    s = client.post("/api/sessions", json={"path": topic, "message": "SLOW please"}).json()
    assert service.compact_log(s["id"])["status"] == "running"
    client.post(f"/api/sessions/{s['id']}/stop")
    wait_idle(client, s["id"], 15)


def test_stream_resets_when_log_shrinks(client, topic):
    sid = _session_with_log(topic, "".join(_turn_lines(i, result_size=10_000) for i in range(10)))
    size = store.log_size(sid)
    # stale offset (the log was rewritten since the client read it)
    with client.stream("GET", f"/api/sessions/{sid}/stream", params={"from": size + 100}) as r:
        body = "".join(r.iter_text())
    assert "event: reset" in body
    # rewritten while streaming
    import threading

    def rewrite():
        time.sleep(1.5)
        service.compact_log(sid)
    threading.Thread(target=rewrite, daemon=True).start()
    with client.stream("GET", f"/api/sessions/{sid}/stream", params={"from": size}) as r:
        body = ""
        for chunk in r.iter_text():
            body += chunk
            if "event: reset" in body:
                break
    assert "event: reset" in body


def test_meta_cache_follows_file_changes(client, topic):
    s = client.post("/api/sessions", json={"path": topic}).json()
    a = store.read_cached(s["id"])
    assert store.read_cached(s["id"]) is a                         # unchanged file: not parsed again
    store.update(s["id"], title="Changed")
    assert store.read_cached(s["id"])["title"] == "Changed"
    assert service.get_session(s["id"])["title"] == "Changed"
    store.remove(s["id"])
    assert store.read_cached(s["id"]) is None and service.get_session(s["id"]) is None
    service.list_sessions()
    assert not [k for k in store._cache if s["id"] in k]


def test_log_lines_with_fields_of_the_wrong_type_are_skipped():
    """A JSON object whose fields have odd types (a hand-edited or truncated log) is skipped, never a crash that
    would hide the whole session."""
    from maxxing.sessions.normalize import normalize_lines
    odd = [
        {"type": "assistant", "message": {"content": [{"type": "text", "text": 5}]}},
        {"type": "assistant", "message": {"content": [{"type": "thinking", "thinking": ["x"]}]}},
        {"type": "result", "usage": {"input_tokens": "x"}},
        {"type": "result", "modelUsage": {"m": 5}},
        {"type": "user", "message": {"content": [{"type": "tool_result", "content": [{"type": "text", "text": 3}]}]}},
        {"type": "mx_user", "text": "x", "attachments": 5},
        {"type": "mx_done", "code": 1, "stderr": 5},
    ]
    good = {"type": "mx_user", "text": "still here"}
    out = normalize_lines([json.dumps(e) for e in odd] + [json.dumps(good)])
    assert out[-1]["type"] == "user" and out[-1]["text"] == "still here"


def test_log_lines_with_huge_numbers_or_deep_nesting_are_skipped():
    """1e999 is valid JSON (it reads as inf) and a deeply nested array cannot be read without a RecursionError:
    such a line is skipped (or, for a number, reads as 0) like any other odd line, the session stays readable and
    what is served is valid JSON. Both formats: Claude's raw lines (old journals) and Harness events (`v: 2`)."""
    from maxxing.sessions.normalize import normalize_lines
    deep = "[" * 100_000 + "]" * 100_000
    odd = ['{"type":"result","duration_ms":1e999}',
           '{"type":"result","usage":{"input_tokens":1e999}}',
           '{"type":"system","subtype":"task_progress","task_id":"t","usage":{"total_tokens":1e999}}',
           '{"v":2,"type":"usage","input":1e999}',
           '{"v":2,"type":"tool_use","id":"a","name":"X","kind":"other","input":{"a":' + deep + "}}",
           '{"v":2,"type":"assistant","text":' + deep + "}",
           deep,
           '{"type":"mx_user","text":"x","attachments":' + deep + '}']
    out = normalize_lines(odd + [json.dumps({"type": "mx_user", "text": "still here"})])
    json.dumps(out, allow_nan=False)                                 # nothing that cannot be sent as JSON
    assert out[-1]["type"] == "user" and out[-1]["text"] == "still here"
    assert not any(e["type"] in ("tool_use", "assistant") for e in out)   # the nested lines gave nothing
    assert all(e["type"] in ("result", "user") for e in out)              # old results read as 0, never inf
    assert all(e["duration_ms"] == 0 and e["usage"]["input"] == 0 for e in out if e["type"] == "result")


def test_a_line_translate_gives_back_without_a_type_is_skipped():
    """#309: the loop after `legacy.translate` did `e["type"]` outside the try that wraps it: a dict without
    a `type` raised KeyError inside the generator, and `list_sessions` - whose `except Exception` caught it -
    dropped the session from the list. One odd line hid the whole session; now it skips itself."""
    from maxxing import engines
    from maxxing.sessions import journal

    class _Odd:
        def translate(self, ev, seen):
            return [{}, {"type": "note", "text": "still here"}]

    real = engines.legacy
    engines.legacy = lambda: _Odd()
    try:
        out = list(journal.events(['{"type": "system", "subtype": "x"}']))     # an old line, no `v`
    finally:
        engines.legacy = real
    assert [e.get("text") for e in out] == ["still here"]


def test_the_runner_appends_through_the_logs_lock(mx, monkeypatch):
    """#309: the runner's events went through a plain `open(path, "a")` while every server append takes the
    flock (`append_log`): a line over 8 KB is written in several `write()` calls, and a note landing between
    two of them tore it - the reader skipped the corrupted line and an event of the turn was lost."""
    from maxxing.sessions import runner as runner_mod
    meta = store.new_meta("", "t")
    store.create(meta)
    seen = []
    real = store.append_log_line

    def spy(sid, line):
        seen.append(line)
        return real(sid, line)

    monkeypatch.setattr(store, "append_log_line", spy)
    runner_mod.Runner(meta["id"])._write_line('{"v": 2, "type": "mx_note", "text": "x"}')
    assert seen and "mx_note" in seen[0]                                   # it went through the lock's path
    assert store.log_path(meta["id"]).read_text(encoding="utf-8").strip().endswith('"x"}')


def test_the_meta_reaches_the_disk_before_the_rename(mx, monkeypatch):
    """#309: `store._write` renamed the temp file with no fsync, while `config.write_json` does it and says
    why - "a power cut never leaves it empty". After a cut the meta read as None: the session vanished from
    the list with its log still on disk, and nothing repairs that."""
    meta = store.new_meta("", "t")
    store.create(meta)
    calls = []
    real = os.fsync

    def spy(fd):
        calls.append(fd)
        return real(fd)

    monkeypatch.setattr(os, "fsync", spy)
    store.update(meta["id"], title="x")
    assert calls                                                            # on disk before os.replace
    assert store.read(meta["id"])["title"] == "x"


def test_non_finite_times_and_costs_render_as_json():
    """NaN / Infinity in at or cost (valid for Python's json.loads) used to break the events response (500)."""
    from maxxing.sessions.normalize import normalize_lines
    lines = ['{"type":"mx_user","text":"x","at":NaN}', '{"type":"mx_user","text":"y","mx_at":1e999}',
             '{"type":"result","total_cost_usd":NaN,"at":5}', '{"type":"result","mx_turn_cost":-Infinity}']
    out = normalize_lines(lines)
    json.dumps(out, allow_nan=False)
    assert [e["at"] for e in out] == [None, None, 5.0, None]
    assert [e["cost_usd"] for e in out[2:]] == [0.0, 0.0]


def test_sub_agent_lines_are_dropped_without_changing_what_is_shown():
    """Sub-agent lines are recognised on the text (no parse of their big results); the result is exactly what the
    full parse gives, including the odd cases that must still be parsed (nested key, null, duplicate, mx_*)."""
    from maxxing.sessions import normalize as nz
    big = {"type": "tool_result", "tool_use_id": "t", "content": "x" * 50_000}
    text = {"type": "text", "text": 'quoted "parent_tool_use_id": "nope" inside'}
    lines = [
        json.dumps({"type": "user", "message": {"content": [big]}, "parent_tool_use_id": "toolu_1", "session_id": "s"}),
        json.dumps({"type": "user", "message": {"content": [big]}, "parent_tool_use_id": "toolu_1"},
                   separators=(",", ":")),
        json.dumps({"type": "user", "message": {"content": [big]}, "parent_tool_use_id": None}),
        json.dumps({"type": "user", "message": {"content": [big]}, "parent_tool_use_id": ""}),
        json.dumps({"type": "assistant", "message": {"content": [text]}, "parent_tool_use_id": None}),
        json.dumps({"type": "assistant", "message": {"content": [{"type": "tool_use", "id": "u", "name": "M",
                                                                  "input": {"parent_tool_use_id": "x"}}]}}),
        '{"type":"assistant","message":{"content":[]},"parent_tool_use_id":"a","parent_tool_use_id":null}',
        json.dumps({"type": "mx_note", "text": "kept", "parent_tool_use_id": "toolu_1"}),
        '{"type":"user","parent_tool_use_id":"toolu_1", broken',
    ]
    slow = []
    for line in lines:
        try:
            ev = json.loads(line)
        except ValueError:
            continue
        slow.extend(nz.normalize(ev))
    assert nz.normalize_lines(lines) == slow
    assert [nz._sub_agent_line(x) for x in lines[:5]] == [True, True, False, False, False]
    assert not any(nz._sub_agent_line(x) for x in lines[5:8])


def test_a_lone_surrogate_is_still_replaced():
    from maxxing.sessions.normalize import normalize_lines
    out = normalize_lines(['{"type":"mx_user","text":"a\\ud83d b \\ud83d\\ude00"}'])
    assert out[0]["text"] == "a\ufffd b \U0001f600"


def _task_lines() -> str:
    """A background sub-agent as Claude Code logs it: Agent call, "launched" result, progress, notification."""
    t = "toolu_agent0001"
    return "".join([
        _line({"type": "mx_user", "text": "review it", "attachments": [], "source": "web", "at": 1.0}),
        _line({"type": "assistant", "message": {"content": [{"type": "tool_use", "id": t, "name": "Agent", "input": {
            "description": "Review the diff", "prompt": "Review", "run_in_background": True}}]}, "mx_at": 2.0}),
        _line({"type": "system", "subtype": "task_started", "task_id": "a1", "tool_use_id": t, "task_type": "local_agent",
               "description": "Review the diff", "subagent_type": "general-purpose", "is_backgrounded": True,
               "prompt": "Review", "mx_at": 2.0}),
        _line({"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": t,
                                                         "content": "Async agent launched successfully."}]}, "mx_at": 2.1}),
        *[_line({"type": "system", "subtype": "task_progress", "task_id": "a1", "tool_use_id": t,
                 "description": f"Running step {i}", "last_tool_name": "Bash", "subagent_type": "general-purpose",
                 "usage": {"total_tokens": 1000 * i, "tool_uses": i, "duration_ms": 100 * i}, "mx_at": 3.0 + i})
          for i in range(1, 51)],
        # a command run by the sub-agent itself: part of its work, not shown on its own
        _line({"type": "system", "subtype": "task_started", "task_id": "b9", "tool_use_id": "toolu_inner",
               "task_type": "local_bash", "description": "ls", "is_backgrounded": False, "owned_by_subagent": True,
               "mx_at": 4.0}),
        _line({"type": "system", "subtype": "task_updated", "task_id": "a1", "patch": {"status": "completed",
                                                                                     "end_time": 1}, "mx_at": 60.0}),
        _line({"type": "system", "subtype": "task_notification", "task_id": "a1", "tool_use_id": t,
               "status": "completed", "summary": "All good.", "usage": {"total_tokens": 51000, "tool_uses": 51,
                                                                       "duration_ms": 58000}, "mx_at": 60.0}),
        _line({"type": "result", "subtype": "success", "total_cost_usd": 0, "mx_at": 61.0}),
    ])


def test_background_tasks_become_task_events(client, topic):
    sid = _session_with_log(topic, _task_lines())
    evs = all_events(client, sid)
    tasks = [e for e in evs if e["type"] == "task"]
    assert all(e["id"] == "a1" for e in tasks)                       # the sub-agent's own command is dropped
    start = tasks[0]
    assert start["state"] == "running" and start["kind"] == "agent" and start["background"] is True
    assert start["tool_use_id"] == "toolu_agent0001" and start["description"] == "Review the diff"
    assert start["agent_type"] == "general-purpose" and "prompt" not in start
    prog = tasks[50]
    assert prog["activity"] == "Running step 50" and prog["last_tool"] == "Bash"
    assert (prog["tokens"], prog["tools"], prog["duration_ms"]) == (50000, 50, 5000)
    upd, end = tasks[-2], tasks[-1]
    assert upd["state"] == "completed" and "tool_use_id" not in upd
    assert end["state"] == "completed" and end["summary"] == "All good." and end["tokens"] == 51000
    # task events are not thread rows: `tail` still returns that many rows, the task events come on top
    r = client.get(f"/api/sessions/{sid}/events", params={"tail": 4}).json()
    rows = [e for e in r["events"] if e["type"] != "task"]
    assert len(rows) >= 4 and rows[0]["type"] == "user"
    assert len(r["events"]) > 50


def test_a_page_without_the_task_start_still_knows_the_agent(client, topic):
    t = "toolu_agent0002"
    head = _line({"type": "system", "subtype": "task_started", "task_id": "a2", "tool_use_id": t,
                  "task_type": "local_agent", "description": "Audit", "subagent_type": "Explore",
                  "is_backgrounded": True, "mx_at": 1.0})
    body = "".join(_turn_lines(i) for i in range(400))
    tail = _line({"type": "system", "subtype": "task_progress", "task_id": "a2", "tool_use_id": t,
                  "description": "Reading", "mx_at": 500.0})
    sid = _session_with_log(topic, head + body + tail + _turn_lines(400))
    r = client.get(f"/api/sessions/{sid}/events", params={"tail": 20}).json()
    assert r["more_before"] is True
    tasks = [e for e in r["events"] if e["type"] == "task"]
    assert len(tasks) == 1 and tasks[0]["activity"] == "Reading"
    assert (tasks[0]["kind"], tasks[0]["background"], tasks[0]["description"], tasks[0]["agent_type"]) == \
        ("agent", True, "Audit", "Explore")


def test_task_event_states_and_noise():
    n = service.normalize.normalize
    assert n({"type": "system", "subtype": "task_updated", "task_id": "x", "patch": {"status": "killed"}})[0]["state"] == "stopped"
    assert n({"type": "system", "subtype": "task_updated", "task_id": "x", "patch": {"is_backgrounded": True}})[0]["background"] is True
    assert n({"type": "system", "subtype": "task_updated", "task_id": "x", "patch": {"end_time": 3}}) == []
    assert n({"type": "system", "subtype": "task_started", "task_type": "local_bash"}) == []            # no task id
    bash = n({"type": "system", "subtype": "task_started", "task_id": "b", "task_type": "local_bash", "description": "npm ci"})[0]
    assert bash["kind"] == "shell" and bash["background"] is False
    big = n({"type": "system", "subtype": "task_notification", "task_id": "a", "status": "failed", "summary": "z" * 50_000})[0]
    assert big["state"] == "failed" and len(big["summary"]) < 20_100


def test_turn_with_background_agents_streams_their_state(client, topic):
    s = client.post("/api/sessions", json={"path": topic, "message": "AGENTS please"}).json()
    s = wait_idle(client, s["id"])
    assert s["state"] == "idle" and s["error"] is None
    tasks = [e for e in all_events(client, s["id"]) if e["type"] == "task"]
    last: dict[str, dict] = {}
    for e in tasks:
        last.setdefault(e["id"], {}).update(e)
    assert set(last) == {"a1", "a2", "b1"}
    assert {k: (v["kind"], v["state"]) for k, v in last.items()} == {
        "a1": ("agent", "completed"), "a2": ("agent", "completed"), "b1": ("shell", "completed")}
    assert last["a1"]["summary"].startswith("**Review done.**") and last["a1"]["tools"] >= 1


class _CountingFile:
    """A log opened by read_back, counting the bytes it reads."""
    def __init__(self, f, counter):
        self.f, self.counter = f, counter

    def read(self, n=-1):
        b = self.f.read(n)
        self.counter[0] += len(b)
        return b

    def __getattr__(self, name):
        return getattr(self.f, name)

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.f.close()


def test_pages_of_a_long_agent_do_not_rescan_the_log_for_its_start(client, topic, monkeypatch):
    """_add_task_starts re-read up to 32 MB per page for a task whose task_started is far or gone, every time."""
    monkeypatch.setattr(service, "TASK_START_SCAN_MAX", 1024 * 1024)
    started = {"type": "system", "subtype": "task_started", "task_id": "near", "task_type": "local_agent",
               "description": "near agent", "is_backgrounded": True}
    filler = _turn_lines(0, result_size=3 * 1024 * 1024)                 # the start of "far" is beyond the window
    progress = "".join(_line({"type": "system", "subtype": "task_progress", "task_id": t, "description": "step"})
                       for t in ("far", "near"))
    sid = _session_with_log(topic, _line({**started, "task_id": "far", "description": "far agent"}) + filler
                            + _line(started) + "".join(_turn_lines(i) for i in range(1, 400)) + progress)
    read = [0]
    real_open = open
    monkeypatch.setattr(service, "open", lambda *a, **k: _CountingFile(real_open(*a, **k), read), raising=False)

    def page():
        read[0] = 0
        evs = client.get(f"/api/sessions/{sid}/events", params={"tail": 2, "limit": 2}).json()["events"]
        return {e["id"]: e.get("description") for e in evs if e["type"] == "task"}, read[0]
    tasks, first = page()
    assert tasks == {"far": None, "near": "near agent"} and first > 1024 * 1024
    tasks, again = page()
    assert tasks == {"far": None, "near": "near agent"} and again <= 2 * service.BACK_CHUNK < first, (again, first)


def test_a_line_longer_than_the_scan_does_not_stop_the_history(client, topic, monkeypatch):
    """A line over BACK_SCAN_MAX: ?before= answered the same empty page forever, the history before it unreachable."""
    monkeypatch.setattr(service, "BACK_SCAN_MAX", 1024 * 1024)
    sid = _session_with_log(topic, _turn_lines(0) + _turn_lines(1, result_size=3 * 1024 * 1024) + _turn_lines(2))
    r = client.get(f"/api/sessions/{sid}/events", params={"tail": 1, "limit": 3}).json()
    seen, start = [e.get("text") for e in r["events"] if e["type"] == "user"], r["start"]
    for _ in range(6):
        if not start:
            break
        p = client.get(f"/api/sessions/{sid}/events", params={"before": start, "limit": 3}).json()
        assert p["start"] < start
        seen += [e.get("text") for e in p["events"] if e["type"] == "user"]
        start = p["start"]
    assert start == 0 and "message 0" in seen


def test_clip_line_survives_a_lone_surrogate_and_deep_nesting():
    """A lone \\ud800 escape in a long tool result made the compaction fail to encode the clipped line; 100 000
    nested [ made json.loads raise RecursionError: the log was never compacted."""
    ev = {"type": "user", "message": {"content": [
        {"type": "tool_result", "content": "\ud800" + "x" * (clip.RESULT_MAX * 2)}]}}
    out = clip.clip_line(json.dumps(ev))
    assert len(out) < clip.RESULT_MAX * 2
    out.encode("utf-8")
    deep = "[" * 100_000 + "]" * 100_000
    assert clip.clip_line(deep) == deep
    shallow_deep = '{"thinking_tokens": 1, "a": ' + "[" * 2000 + "]" * 2000 + "}"
    assert len(shallow_deep) <= 4096 and clip.drop_line(shallow_deep) is False


def test_a_turn_the_api_refused_says_so_in_its_events():
    """The page shows the end of such a turn as one card: the line Claude Code wrote in place of an answer carries
    its reason, and the note of the failed process is marked as the end of the turn."""
    from maxxing.sessions.normalize import normalize_lines
    said = {"type": "assistant", "error": "rate_limit",
            "message": {"model": "<synthetic>", "content": [{"type": "text", "text": "You've reached your limit."}]}}
    lines = [said, {"type": "result", "is_error": True, "subtype": "success", "api_error_status": 429},
             {"type": "mx_done", "code": 1, "stderr": "[claude-code:x] {}", "stopped": False, "timed_out": False},
             {"type": "assistant", "message": {"content": [{"type": "text", "text": "A real answer."}]}},
             {"type": "mx_note", "text": "Something else", "level": "error"}]
    refused, result, end, answer, note = normalize_lines([json.dumps(e) for e in lines])
    assert refused["error"] == "rate_limit" and refused["text"] == "You've reached your limit."
    assert result["ok"] is False
    assert end["failed"] is True and end["level"] == "error" and end["text"].startswith("Turn failed: ")
    assert "error" not in answer and "failed" not in note


def test_a_stopped_turn_marks_its_note_stopped():
    """A turn cut after its result line (a background task it waited on, a restart): the note says so, so the
    result line above it is not shown as a clean end - new journals carry the flag, older ones by their fixed text."""
    from maxxing.sessions.normalize import normalize_lines
    lines = [{"type": "mx_note", "text": "Stopped.", "level": "warn", "stopped": True},
             {"type": "mx_note", "text": "Stopped.", "level": "warn"},
             {"type": "mx_note", "text": "Turn stopped after 600 s (timeout).", "level": "warn"},
             {"type": "mx_note", "text": "Stopped.", "level": "info"},
             {"type": "mx_note", "text": "Compacted.", "level": "warn"}]
    flags = [n.get("stopped") for n in normalize_lines([json.dumps(e) for e in lines])]
    assert flags == [True, True, True, None, None]

def test_context_windows_are_recorded_under_a_lock(mx, monkeypatch):
    """record_windows read and wrote the shared file with no lock: two turns ending at once on two models
    read the same content and one of the two windows was lost. The whole read-modify-write now runs under
    a lock of its own."""
    from maxxing.sessions import store
    real = store.fcntl.flock
    seen = []
    monkeypatch.setattr(store.fcntl, "flock",
                        lambda fd, op: (seen.append(op), real(fd, op))[1])
    store.record_windows({"a-model": 200_000})
    assert seen                                          # the cycle runs under a lock
    assert store.known_windows()["a-model"] == 200_000


def test_a_contract_tool_use_is_clipped_by_the_compaction():
    """clip_event only understood Claude's raw shape (`message.content` blocks): a `{"v": 2, "type":
    "tool_use", "input": {...}}` line was never shrunk, so the nightly compaction answered "unchanged" on
    a journal full of whole files written by another engine."""
    from maxxing.sessions import clip
    ev = {"v": 2, "type": "tool_use", "id": "t", "name": "Write", "kind": "write",
          "input": {"content": "y\n" * 50_000, "file_path": "/a"}}     # 100 000 characters, 50 000 lines
    line = json.dumps(ev).encode()
    assert clip.worth_clipping(line)                                 # the compaction considers it
    out = json.loads(clip.clip_line(line))
    assert len(out["input"]["content"]) <= 20_100 and out["mx_clipped"] is True
    assert out["input_lines"]["content"] > 1 and out["input"]["file_path"] == "/a"
    assert clip.clip_line(json.dumps(out).encode()) == json.dumps(out).encode()   # once is enough


def test_a_tool_use_clipped_as_it_was_written_is_not_clipped_again():
    """contract.tool_use already clips the input of a driver and records the real counts in input_lines:
    the compaction clipped it a second time, its marker then gave the length of the first marker instead of
    the size of the file."""
    from maxxing.engines import contract
    from maxxing.sessions import clip
    ev = contract.tool_use("t", "Write", "write", {"content": "y\n" * 50_000, "file_path": "/a"})
    assert ev["input_lines"]["content"] == 50_001
    line = json.dumps(ev).encode()
    assert clip.clip_line(line) == line


def test_a_line_after_a_torn_tail_is_kept(client, topic):
    """A runner killed (OOM) in the middle of a long line leaves it without its end: the repair note appended
    next is not glued to it (the merged line would be invalid JSON, dropped) - it stays in the thread."""
    s = client.post("/api/sessions", json={"path": topic}).json()
    with open(store.log_path(s["id"]), "a") as f:
        f.write('{"type": "assistant", "message": {"content": [{"type": "text", "text": "' + "x" * 9000)
    store.update(s["id"], state="running", spawned_at=time.time() - 3600, pid=None)
    client.get(f"/api/sessions/{s['id']}")                  # the read repairs the dead turn: a note
    evs, _ = service.read_events(s["id"], 0)
    assert [e for e in evs if e.get("type") == "note" and "unexpectedly" in (e.get("text") or "")]
    store.append_log(s["id"], {"type": "mx_note", "text": "next"})   # a log ending well: no blank line added
    assert not store.log_path(s["id"]).read_text().endswith("\n\n")
    assert '\n\n' not in store.log_path(s["id"]).read_text().split("x" * 9000, 1)[1]


def test_a_multiedit_clipped_once_keeps_its_real_size():
    """A MultiEdit whose only long field is an edit of `edits` (no line counts) is clipped once: neither the reading
    of a raw Claude journal nor the log compaction of a contract event cuts it again (the marker would give the
    size of the first cut, not the real one)."""
    from maxxing.engines import claude_code
    big = "x" * 25_000 + "\n" * 4

    def total(s: str) -> str:
        return s.rsplit("characters in total", 1)[0].rsplit(":", 1)[1].strip()
    raw = {"type": "assistant", "message": {"content": [
        {"type": "tool_use", "id": "t1", "name": "MultiEdit",
         "input": {"file_path": "/a", "edits": [{"old_string": "a", "new_string": big}]}}]}}
    assert clip.clip_event(raw)                                      # as the runner writes it
    b = raw["message"]["content"][0]
    assert total(b["input"]["edits"][0]["new_string"]) == "25,004"
    ev = claude_code._tool_use(json.loads(json.dumps(b)))            # read back from the journal
    assert total(ev["input"]["edits"][0]["new_string"]) == "25,004"
    ev = C.tool_use("t1", "edit", "edit", {"path": "/a", "edits": [{"old_string": "a", "new_string": big}]})
    assert total(ev["input"]["edits"][0]["new_string"]) == "25,004" and C.check(ev) == ""
    ev = json.loads(json.dumps(ev))
    clip.clip_event(ev)                                              # maxxing sessions compact-logs
    assert total(ev["input"]["edits"][0]["new_string"]) == "25,004"
