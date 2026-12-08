from __future__ import annotations

import json

from maxxing import changelog, config, memory, stats
from maxxing.sessions import store


def _session(path: str, title: str, *, tokens: bool = True, results: list[dict] | None = None) -> str:
    m = store.new_meta(path, title)
    if not tokens:
        m.pop("tokens")
    store.create(m)
    with open(store.log_path(m["id"]), "a") as f:
        for u in results or []:
            f.write(json.dumps({"type": "result", "total_cost_usd": 0.01, "usage": u}) + "\n")
    return m["id"]


def test_add_usage_and_stats(client, mx):
    a = _session("projects/acme/topics/blog", "A")
    with store.edit(a) as m:
        store.add_usage(m, {"input": 10, "output": 5, "cache_read": 100, "cache_write": 1}, 0.5, 1_700_000_000)
        m["cost_usd"], m["turns"] = 0.5, 1
    # an older session without counters: backfilled from its log
    b = _session("projects/acme/topics/shop", "B", tokens=False,
                 results=[{"input_tokens": 1, "output_tokens": 2}, {"input_tokens": 3, "output_tokens": 4}])
    _session("", "Root")
    r = client.get("/api/stats/tokens?force=1").json()
    assert r["totals"]["input"] == 14 and r["totals"]["output"] == 11 and r["totals"]["total"] == 126
    assert r["totals"]["sessions"] == 3
    acme = next(p for p in r["projects"] if p["name"] == "acme")
    assert acme["total"] == 126 and acme["sessions"] == 2
    assert [t["path"] for t in r["topics"]][:2] == ["projects/acme/topics/blog", "projects/acme/topics/shop"]
    assert r["sessions"][0]["id"] == a and r["sessions"][0]["cost_usd"] == 0.5
    assert r["days"] and r["days"][0]["tokens"] == 116
    assert store.read(b)["tokens"] == {"input": 4, "output": 6, "cache_read": 0, "cache_write": 0}
    assert stats.tokens()["at"] == r["at"]                     # cached


def test_usage_split_between_subscriptions_and_api_keys(client, mx):
    """Settings -> Usage: each turn says who paid (a subscription, or a key provider: its real cost); a session
    counted before that goes to its model's key provider, else to its engine's subscription."""
    from maxxing import providers
    cfg = config.load_config()
    assert providers.billing(cfg, "claude-code", "") == "claude"            # no key: the Claude sign-in
    assert providers.billing(cfg, "codex", "") == "chatgpt"
    a = _session("projects/acme/topics/blog", "A")
    with store.edit(a) as m:
        store.add_usage(m, {"input": 10, "output": 5}, 0.5, 1_700_000_000, via="claude")
        store.add_usage(m, {"input": 2, "output": 1}, 0.25, 1_700_000_000, via="openrouter")
        m["cost_usd"] = 0.75
    b = _session("projects/acme/topics/shop", "B")                          # older: no `billing`, an OpenRouter model
    with store.edit(b) as m:
        store.add_usage(m, {"input": 4}, 0.1, 1_700_000_000)
        m["cost_usd"], m["model"] = 0.1, "openrouter/qwen/qwen3-coder"
    rows = {x["id"]: x for x in client.get("/api/stats/tokens?force=1").json()["billing"]}
    assert rows["claude"]["kind"] == "subscription" and rows["claude"]["total"] == 15 and rows["claude"]["cost_usd"] == 0.5
    assert rows["openrouter"]["kind"] == "key" and rows["openrouter"]["total"] == 7
    assert abs(rows["openrouter"]["cost_usd"] - 0.35) < 1e-9 and rows["openrouter"]["sessions"] == 2


def test_every_result_of_a_steered_turn_counts_and_older_sessions_are_counted_again(client, mx):
    """A turn steered by a new message ends more than once: each result counts its part (only the last one did);
    a session counted before that takes its counters again from its log, once."""
    from maxxing.sessions import runner
    a = runner.Attempt()
    r = runner.Runner.__new__(runner.Runner)
    for u in ({"input": 1, "output": 10, "cache_read": 100, "cache_write": 5}, {"input": 2, "output": 20, "cache_read": 200}):
        r._observe({"type": "result", "usage": u}, a)
    assert a.usage == {"input": 3, "output": 30, "cache_read": 300, "cache_write": 5}
    old = _session("projects/acme/topics/blog", "Old",
                   results=[{"input_tokens": 1, "output_tokens": 10}, {"input_tokens": 2, "output_tokens": 20}])
    with store.edit(old) as m:                       # what the counters said: the last result only
        m["tokens"], m["turns"] = {"input": 2, "output": 20, "cache_read": 0, "cache_write": 0}, 1
        m.pop("tokens_v", None)
    r = client.get("/api/stats/tokens?force=1").json()
    assert r["totals"]["input"] == 3 and r["totals"]["output"] == 30
    assert store.read(old)["tokens_v"] == store.TOKENS_V and store.read(old)["tokens"]["output"] == 30


def test_a_surrogate_in_updated_does_not_break_the_usage_page(client, mx):
    a = _session("projects/acme/topics/blog", "A")
    f = store._path(a, ".json")  # noqa: SLF001 - a hand edit, escaped as \\ud800 in the file
    f.write_text(json.dumps({**json.loads(f.read_text()), "updated": "\ud800x"}))
    json.dumps(stats.compute(), ensure_ascii=False).encode("utf-8")
    assert client.get("/api/stats/tokens").status_code == 200


def test_day_keys_that_are_not_dates_do_not_take_the_place_of_real_days(client, mx):
    a = _session("projects/acme/topics/blog", "A")
    with store.edit(a) as m:
        m["days"] = {"2026-01-02": {"tokens": 5, "cost": 0.1}, "zzz": {"tokens": 9}, "9999-99-99x": {"tokens": 1},
                     **{f"~{i}": {"tokens": 1} for i in range(store.DAYS_KEPT)}}
    assert [d["date"] for d in stats.compute()["days"]] == ["2026-01-02"]


def test_memory_files_limit_and_settings(client, mx):
    ws = config.workspace()
    (ws / "memory.md").write_text("# Global\n" + "- x\n" * 10)
    t = ws / "projects" / "acme" / "topics" / "blog"
    t.mkdir(parents=True)
    (t / "memory.md").write_text("line\n" * 250)
    r = client.get("/api/memory").json()
    assert r["max_lines"] == 100
    by = {f["path"]: f for f in r["files"]}
    assert by["memory.md"]["lines"] == 11 and not by["memory.md"]["over"]
    assert by["projects/acme/topics/blog/memory.md"]["over"] and by["projects/acme/topics/blog/memory.md"]["level"] == "topic"
    assert r["max_bytes"] == 10 * 1024 and not by["projects/acme/topics/blog/memory.md"]["heavy"]
    (t / "memory.md").write_text(("- " + "x" * 2000 + "\n") * 12)   # few lines, very long bullets: as heavy to load
    heavy = {f["path"]: f for f in client.get("/api/memory").json()["files"]}["projects/acme/topics/blog/memory.md"]
    assert heavy["lines"] == 12 and heavy["over"] and heavy["heavy"]

    assert client.put("/api/settings", json={"memory_max_lines": 10}).status_code == 400
    assert client.put("/api/settings", json={"memory_max_lines": 0}).json()["memory_max_lines"] == 0
    assert not any(f["over"] for f in client.get("/api/memory").json()["files"])
    assert "No line limit" in memory.compact_prompt(0) and "at most 300 lines and 30 KB" in memory.compact_prompt(300)


def test_memory_files_skip_what_is_not_a_regular_file_and_read_a_bounded_part(mx, monkeypatch):
    import os
    ws = config.workspace()
    for name, make in (("zero", lambda p: p.symlink_to("/dev/zero")), ("fifo", lambda p: os.mkfifo(p)),
                       ("big", lambda p: p.write_bytes(b"x\n" * 100))):
        t = ws / "projects" / name / "topics" / "t"
        t.mkdir(parents=True)
        make(t / "memory.md")
    monkeypatch.setattr(memory, "READ_MAX", 50)
    by = {f["path"]: f for f in memory.files()}
    assert "projects/zero/topics/t/memory.md" not in by and "projects/fifo/topics/t/memory.md" not in by
    big = by["projects/big/topics/t/memory.md"]
    assert big["bytes"] == 200 and big["lines"] == 25



def test_a_project_folder_named_in_another_encoding_does_not_break_the_memory_list(client, mx):
    import os
    ws = config.workspace()
    bad = os.path.join(os.fsencode(ws), b"projects", b"bad\xff")
    os.makedirs(bad)
    with open(os.path.join(bad, b"memory.md"), "wb") as f:
        f.write(b"- x\n")
    (ws / "projects" / "ok").mkdir()
    (ws / "projects" / "ok" / "memory.md").write_text("- y\n")
    r = client.get("/api/memory")
    assert r.status_code == 200
    assert [f["path"] for f in r.json()["files"] if f["level"] == "project"] == ["projects/ok/memory.md"]

def test_changelog_parse():
    assert changelog.normalize("2.0.0-alpha.6") == changelog.normalize("2.0.0a6") == "2.0.0a6"
    assert changelog.normalize("v2.1.0") == "2.1.0"
    e = changelog.parse("# Changelog\n\nintro\n\n## 2.0.0-alpha.6 - unreleased\n\n- **A**: b\n\n## 2.0.0-alpha.5\n\n- c\n")
    assert [x["version"] for x in e] == ["2.0.0-alpha.6", "2.0.0-alpha.5"]
    assert e[0]["label"] == "unreleased" and e[0]["body"] == "- **A**: b" and e[1]["label"] == ""


def test_changelog_endpoint(client):
    r = client.get("/api/system/changelog?limit=2").json()
    assert r["version"] and 1 <= len(r["entries"]) <= 2 and r["entries"][0]["body"]


def test_context_window_backfilled_from_log(client, mx):
    from maxxing.sessions import service
    m = store.new_meta("", "Old")
    m["turns"] = 1
    store.create(m)
    with open(store.log_path(m["id"]), "a") as f:
        f.write(json.dumps({"type": "result", "usage": {}, "modelUsage": {
            "claude-x": {"costUSD": 0.1, "contextWindow": 1000000},
            "claude-haiku": {"costUSD": 0.01, "contextWindow": 200000}}}) + "\n")
    assert service.get_session(m["id"])["context_window"] == 1000000
    assert store.read(m["id"])["context_window"] == 1000000
    assert store.context_window_of({"windows": {"a": 200000}}, "a") == 200000
    assert store.context_window_of({}) is None


def test_damaged_context_window_in_log_keeps_session_list(client, mx):
    m = store.new_meta("", "Damaged")
    m["turns"] = 1
    store.create(m)
    with open(store.log_path(m["id"]), "a") as f:
        f.write('{"type": "result", "usage": {}, "context_window": 1e999}\n')
    r = client.get("/api/sessions")
    assert r.status_code == 200
    assert store.context_window_of({"context_window": float("inf")}) is None
    assert store.context_window_of({"windows": {"m": float("inf")}}, "m") is None
    assert store.context_window_of({"context_window": True}) is None
    assert store.context_window_of({"context_window": 10**12}) is None
    assert store.context_window_of({"windows": {"m": float("nan")}, "context_window": 200000}, "m") == 200000

def test_known_windows_per_model(client, mx):
    from maxxing.sessions import service
    store.record_windows({"claude-a": 1000000, "claude-b": 200000, "x": "bad"})
    store.record_windows({"claude-b": 400000})
    assert store.known_windows() == {"claude-a": 1000000, "claude-b": 400000}
    # the window of a session's next turn: its model's (else the default model's), else its last turn's
    assert store.window_for({"model": "claude-b", "context_window": 1000000}, {}) == 400000
    assert store.window_for({"model": "", "context_window": 200000}, {"default_model": "claude-a"}) == 1000000
    assert store.window_for({"model": "claude-new", "context_window": 200000}, {}) == 200000
    assert store.window_for({"model": "claude-new"}, {}) is None and store.window_for({"context_window": "x"}, {}) is None
    service._models_cache = (0, [])
    by = {m["id"]: m for m in service.models()}
    assert all("context_window" in m for m in by.values())


def test_models_learn_windows_from_logs(client, mx):
    from maxxing.sessions import service
    sid = _session("", "W")
    with open(store.log_path(sid), "a") as f:
        f.write(json.dumps({"type": "assistant", "message": {"model": "claude-zeta-9"}}) + "\n")
        f.write(json.dumps({"type": "result", "modelUsage": {"claude-zeta-9": {"costUSD": 1, "contextWindow": 1000000}}}) + "\n")
    service._models_cache = (0, [])
    assert next(m for m in service.models() if m["id"] == "claude-zeta-9")["context_window"] == 1000000


def test_models_scan_only_new_bytes(client, mx, monkeypatch):
    from maxxing.sessions import service
    sid = _session("", "Inc")
    log = store.log_path(sid)
    with open(log, "a") as f:
        f.write(json.dumps({"type": "assistant", "message": {"model": "claude-eta-1"}}) + "\n")
    service._models_cache = (0, [])
    assert "claude-eta-1" in {m["id"] for m in service.models()}
    reads = []
    real = open
    monkeypatch.setattr("builtins.open", lambda f, *a, **k: (reads.append(str(f)), real(f, *a, **k))[1])
    service._models_cache = (0, [])
    assert "claude-eta-1" in {m["id"] for m in service.models()}      # remembered, log not reopened
    assert str(log) not in reads
    monkeypatch.setattr("builtins.open", real)
    with open(log, "a") as f:
        f.write(json.dumps({"type": "assistant", "message": {"model": "claude-eta-2"}}) + "\n")
    service._models_cache = (0, [])
    assert {"claude-eta-1", "claude-eta-2"} <= {m["id"] for m in service.models()}
    log.write_text(json.dumps({"type": "assistant", "message": {"model": "claude-eta-3"}}) + "\n")   # rewritten, shorter
    service._models_cache = (0, [])
    ids = {m["id"] for m in service.models()}
    assert "claude-eta-3" in ids and "claude-eta-2" not in ids


def test_stats_do_not_reparse_unchanged_sessions(client, mx, monkeypatch):
    monkeypatch.setattr(stats, "FORCE_MIN_S", 0.0)              # every forced call recomputes here
    ids = [_session("projects/acme/topics/blog", f"S{i}") for i in range(5)]
    assert client.get("/api/stats/tokens?force=1").json()["totals"]["sessions"] == 5
    loads = {"n": 0}
    real = store.read

    def counting(sid):
        import sys
        f = sys._getframe(1)
        callers = {f.f_code.co_filename, f.f_back.f_code.co_filename if f.f_back else ""}
        if any(c.endswith("stats.py") for c in callers):        # only the stats' own reads (other threads may run)
            loads["n"] += 1
        return real(sid)
    monkeypatch.setattr(store, "read", counting)
    assert client.get("/api/stats/tokens?force=1").json()["totals"]["sessions"] == 5
    assert loads["n"] == 0                                      # every meta came from the cache
    with store.edit(ids[0]) as m:
        m["title"] = "renamed"
    loads["n"] = 0
    r = client.get("/api/stats/tokens?force=1").json()
    assert loads["n"] <= 2 and any(s["title"] == "renamed" for s in r["sessions"])


def test_stats_survive_non_numeric_meta_values(client, mx):
    bad = _session("projects/acme/topics/blog", "Bad")
    with store.edit(bad) as m:
        m["tokens"] = {"input": "abc", "output": 5}
        m["cost_usd"], m["turns"] = "1,5", "x"
        m["days"] = {"2026-10-19": {"tokens": "n/a", "cost": float("nan")}}
    _session("projects/acme/topics/shop", "Good")
    r = client.get("/api/stats/tokens?force=1")
    assert r.status_code == 200
    t = r.json()["totals"]
    assert t["sessions"] == 2 and t["input"] == 0 and t["output"] == 5 and t["cost_usd"] == 0.0


def test_stats_survive_badly_typed_meta_fields(client, mx):
    """One hand-edited meta (days as a list, path as a number, NaN latency / title / date) must not break the page."""
    cases = [{"days": [1, 2]}, {"days": "x"}, {"path": 5}, {"path": ["a"]}, {"latency": 5},
             {"latency": [[float("nan"), 1]]}, {"latency": [[float("inf"), float("inf")]]}, {"latency": [[True, 1]]},
             {"title": float("nan")}, {"title": [1]}, {"updated": float("nan")}, {"updated": [1]}]
    for over in cases:
        with store.edit(_session("projects/acme/topics/blog", "Bad")) as m:
            m.update(over)
    _session("projects/acme/topics/shop", "Good")
    r = client.get("/api/stats/tokens?force=1")
    assert r.status_code == 200, r.text[:200]
    d = r.json()
    assert d["totals"]["sessions"] == len(cases) + 1 and d["latency"]["turns"] == 0
    assert all(isinstance(s["title"], str) and isinstance(s["path"], str) for s in d["sessions"])


def test_a_huge_integer_in_a_session_meta_does_not_break_the_statistics(client, mx):
    a = _session("projects/acme/topics/blog", "A")
    with store.edit(a) as m:
        m["cost_usd"] = 10 ** 400
        m["latency"] = [[10 ** 400, 1]]
        m["started"] = 10 ** 400
    r = client.get("/api/stats/tokens?force=1")
    assert r.status_code == 200, r.text


def test_a_lone_surrogate_in_a_meta_does_not_break_usage(mx):
    import json
    import uuid
    from maxxing import stats
    from maxxing.sessions import store
    sid = str(uuid.uuid4())
    m = {"id": sid, "path": "projects/a/topics/b", "title": "\ud800x", "turns": 1, "days": {"\ud800": {"tokens": 1}},
         "tokens": {k: 0 for k, _ in store.TOKEN_KEYS}}
    (store.sessions_dir() / f"{sid}.json").write_text(json.dumps(m))
    json.dumps(stats.compute(), ensure_ascii=False).encode("utf-8")



def test_a_session_id_with_a_trailing_newline_is_not_valid():
    from maxxing.sessions import store
    sid = "11111111-2222-3333-4444-555555555555"
    assert store.is_valid_id(sid) and not store.is_valid_id(sid + "\n")


def test_an_unchanged_memory_file_is_not_read_again(client, mx, monkeypatch):
    ws = mx["ws"]
    (ws / "memory.md").write_text("- x\n" * 5)
    assert memory.files()[0]["lines"] == 5
    real, opened = open, []
    monkeypatch.setattr("builtins.open", lambda f, *a, **k: (opened.append(str(f)), real(f, *a, **k))[1])
    assert memory.files()[0]["lines"] == 5
    assert not [f for f in opened if f.endswith("memory.md")]
    (ws / "memory.md").write_text("- x\n" * 7)
    assert memory.files()[0]["lines"] == 7


def test_a_forced_refresh_never_blocks_cached_reads_and_is_shared(client, mx, monkeypatch):
    """Refresh on the Usage page: a fresh cache is returned, the recomputation runs outside the lock (cached reads
    do not wait for it) and concurrent calls share it instead of starting another one."""
    import threading
    import time as _t
    _session("projects/acme/topics/blog", "A")
    first = stats.tokens(force=True)
    assert stats.tokens(force=True) is first                    # a forced refresh younger than FORCE_MIN_S: cache
    calls, started, release = {"n": 0}, threading.Event(), threading.Event()
    real = stats.compute

    def slow():
        calls["n"] += 1
        started.set()
        release.wait(5)
        return real()
    monkeypatch.setattr(stats, "compute", slow)
    monkeypatch.setattr(stats, "FORCE_MIN_S", 0.0)
    out: list = []
    threads = [threading.Thread(target=lambda: out.append(stats.tokens(force=True))) for _ in range(3)]
    for t in threads:
        t.start()
    assert started.wait(5)
    t0 = _t.monotonic()
    assert stats.tokens() is first                              # a cached read while the refresh runs: no wait
    assert _t.monotonic() - t0 < 0.5
    release.set()
    for t in threads:
        t.join(5)
    assert calls["n"] == 1 and len(out) == 3 and out[0] is out[1] is out[2] and out[0] is not first


def test_journal_of_the_contract_feeds_stats_windows_and_models(client, mx):
    """The same readers on a journal written as Harness events (`"v": 2`)."""
    from maxxing.engines import contract
    from maxxing.sessions import service
    sid = _session("", "V2")
    store.update(sid, turns=1)
    with open(store.log_path(sid), "a") as f:
        f.write(json.dumps(contract.ev("usage", model="claude-omega-3", input=1, output=2, cache_read=3, cache_write=4)) + "\n")
        f.write(json.dumps(contract.ev("result", ok=True, model="claude-omega-3", windows={"claude-omega-3": 500000},
                                       usage=contract.usage(1, 2, 3, 4), final_text="done")) + "\n")
    from maxxing import stats
    assert stats._scan_log(sid) == {"input": 1, "output": 2, "cache_read": 3, "cache_write": 4}
    service._models_cache = (0, [])
    assert next(m for m in service.models() if m["id"] == "claude-omega-3")["context_window"] == 500000
    store.update(sid, real_model="claude-omega-3")
    assert service.get_session(sid)["context_window"] == 500000


def test_known_windows_ignores_an_infinite_huge_or_bool_window(client, mx):
    store.windows_path().write_text('{"inf": Infinity, "huge": 1e999, "yes": true, "ok": 200000}')
    assert store.known_windows() == {"ok": 200000}
    assert store.window_for({"model": "inf", "context_window": 1000}, {}) == 1000
    store.record_windows({"a": float("inf"), "b": True, "c": 400000})
    assert store.known_windows() == {"ok": 200000, "c": 400000}


def test_an_older_session_counted_again_fixes_its_days_too(client, mx):
    """_recount took the tokens again from the log but left `days` with the last result of each steered turn."""
    when = 1_764_590_400                              # 2025-12-01 12:00 UTC
    m = store.new_meta("projects/acme/topics/blog", "Old days")
    store.create(m)
    with open(store.log_path(m["id"]), "a") as f:
        for u in ({"input_tokens": 0, "output_tokens": 50}, {"input_tokens": 0, "output_tokens": 100}):
            f.write(json.dumps({"type": "result", "total_cost_usd": 0.01, "usage": u, "mx_at": when}) + "\n")
    day = store.day_of(when)
    with store.edit(m["id"]) as cur:                  # what the counters said: the last result only
        cur["tokens"], cur["turns"] = {"input": 0, "output": 100, "cache_read": 0, "cache_write": 0}, 1
        cur["days"] = {day: {"tokens": 100, "cost": 0.01}}
        cur.pop("tokens_v", None)
    client.get("/api/stats/tokens?force=1")
    after = store.read(m["id"])
    assert after["tokens"]["output"] == 150
    assert after["days"][day]["tokens"] == 150


def test_one_day_lists_who_used_its_tokens(client, mx):
    a = _session("projects/acme/topics/blog", "A")
    b = _session("projects/acme/topics/shop", "B")
    c = _session("", "Root")
    with store.edit(a) as m:
        m["days"] = {"2026-01-02": {"tokens": 500, "cost": 0.5}, "2026-01-03": {"tokens": 7, "cost": 0.01}}
    with store.edit(b) as m:
        m["days"] = {"2026-01-02": {"tokens": 100, "cost": 0.2}, "2026-01-04": {"tokens": 9}}
    with store.edit(c) as m:
        m["days"] = {"2026-01-02": {"tokens": 0, "cost": 0}, "2026-01-03": {"tokens": 3}}   # nothing that day: not listed
    r = client.get("/api/stats/day?date=2026-01-02").json()
    assert r["date"] == "2026-01-02"
    assert r["totals"] == {"total": 600, "cost_usd": 0.7, "sessions": 2}
    assert [p["name"] for p in r["projects"]] == ["acme"] and r["projects"][0]["total"] == 600
    assert [(t["path"], t["total"], t["label"]) for t in r["topics"]] == [
        ("projects/acme/topics/blog", 500, "acme / blog"), ("projects/acme/topics/shop", 100, "acme / shop")]
    assert [s["id"] for s in r["sessions"]] == [a, b] and r["sessions"][0]["cost_usd"] == 0.5
    assert r["agents"] == []
    assert client.get("/api/stats/day?date=2026-01-05").json()["totals"]["sessions"] == 0
    for bad in ("2026-1-2", "../x", "zzz"):
        assert client.get(f"/api/stats/day?date={bad}").status_code == 400
    with store.edit(b) as m:                        # cached, until the stats are invalidated
        m["days"]["2026-01-02"] = {"tokens": 1000, "cost": 1}
    assert client.get("/api/stats/day?date=2026-01-02").json()["totals"]["total"] == 600
    stats.invalidate()
    assert client.get("/api/stats/day?date=2026-01-02").json()["totals"]["total"] == 1500


def test_one_day_names_the_agent_of_an_agent_folder(client, mx):
    path = "projects/acme/topics/blog/agents/writer"
    a = _session(path, "Run")
    with store.edit(a) as m:
        m["days"] = {"2026-01-02": {"tokens": 42, "cost": 0.1}}
    r = stats.day("2026-01-02")
    assert [(x["path"], x["name"], x["total"]) for x in r["agents"]] == [(path, "writer", 42)]


def test_a_result_dated_out_of_range_in_an_older_log_does_not_break_the_usage_page(client, mx):
    """_scan_log took the day of any finite `at`: 1e300 raised OverflowError on every call (tokens_v never saved)."""
    m = store.new_meta("projects/acme/topics/blog", "Bad date")
    store.create(m)
    with open(store.log_path(m["id"]), "a") as f:
        for at in (1e300, -1e300, 1_764_590_400):
            f.write(json.dumps({"type": "result", "usage": {"input_tokens": 0, "output_tokens": 10}, "mx_at": at}) + "\n")
    with store.edit(m["id"]) as cur:
        cur["days"] = {store.day_of(1_764_590_400): {"tokens": 0, "cost": 0.0}}
        cur.pop("tokens_v", None)
    r = client.get("/api/stats/tokens?force=1")
    assert r.status_code == 200
    after = store.read(m["id"])
    assert after["tokens"]["output"] == 30
    assert after["days"][store.day_of(1_764_590_400)]["tokens"] == 10
