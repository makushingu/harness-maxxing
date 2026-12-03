"""Doctor checks: installed packages vs OSV, Claude Code behind its latest release, skill listing size."""
from __future__ import annotations

import json

from maxxing import cmd_core, depcheck
from maxxing.engines import contract


def test_lockfile_readers(tmp_path):
    uv = tmp_path / "uv.lock"
    uv.write_text('version = 1\n[[package]]\nname = "fastapi"\nversion = "0.143.0"\nsource = { registry = "https://pypi.org/simple" }\n'
                  '[[package]]\nname = "claude-maxxing"\nversion = "2.0.0a33"\nsource = { editable = "." }\n')
    assert depcheck.python_packages(uv) == [("fastapi", "0.143.0")]
    npm = tmp_path / "package-lock.json"
    npm.write_text(json.dumps({"packages": {"": {"name": "web"}, "node_modules/katex": {"version": "0.18.10"},
                                            "node_modules/a/node_modules/@scope/b": {"version": "1.0.0"},
                                            "node_modules/local": {"link": True, "version": "0.0.0"}}}))
    assert depcheck.npm_packages(npm) == [("@scope/b", "1.0.0"), ("katex", "0.18.10")]
    assert depcheck.npm_packages(tmp_path / "missing.json") == []


def test_osv_scan_and_doctor(monkeypatch, tmp_path):
    npm = tmp_path / "package-lock.json"
    npm.write_text(json.dumps({"packages": {"node_modules/katex": {"version": "0.16.47"},
                                            "node_modules/react": {"version": "19.3.1"}}}))
    monkeypatch.setattr(depcheck, "lockfiles", lambda: [("web", "npm", npm)])
    sent = []

    def post(url, body, timeout=30):
        sent.append(body)
        return {"results": [{"vulns": [{"id": "GHSA-238p-pmpm-9mq7"}]} if q["package"]["name"] == "katex" else {}
                            for q in body["queries"]]}
    monkeypatch.setattr(depcheck, "_post_json", post)
    r = depcheck.osv_scan()
    assert r["checked"] == 2 and r["vulnerable"] == [{"where": "web", "ecosystem": "npm", "name": "katex",
                                                      "version": "0.16.47", "ids": ["GHSA-238p-pmpm-9mq7"]}]
    c = cmd_core.check_deps()
    assert c["level"] == "warn" and "katex 0.16.47" in c["detail"]
    monkeypatch.setattr(depcheck, "_post_json", lambda *a, **k: (_ for _ in ()).throw(OSError("offline")))
    assert cmd_core.check_deps()["level"] == "info"


def test_claude_behind():
    assert depcheck.claude_behind("2.1.296", "2.1.302") == 6
    assert depcheck.claude_behind("2.1.302", "2.1.302") == 0
    assert depcheck.claude_behind("2.1.302", "2.1.296") == 0
    assert depcheck.claude_behind("2.1.296", "2.2.3") == 3
    assert depcheck.claude_behind("2.1.296", None) == 0


def test_skill_listing(tmp_path, monkeypatch):
    for i in range(3):
        d = tmp_path / "skills" / f"s{i}"
        d.mkdir(parents=True)
        d.joinpath("SKILL.md").write_text(f"---\nname: s{i}\ndescription: {'x' * 4000}\n  more words\nlicense: MIT\n---\nbody\n")
    hidden = tmp_path / "skills" / "h"
    hidden.mkdir()
    hidden.joinpath("SKILL.md").write_text("---\nname: h\ndescription: only by /h\ndisable-model-invocation: true\n---\n")
    st = depcheck.skill_listing([tmp_path / "skills", tmp_path / "none"])
    assert st["count"] == 3 and st["chars"] == 3 * (2 + 4000 + 11)       # the hidden one is not listed: not counted
    monkeypatch.setattr(cmd_core, "skills_target", lambda: tmp_path / "none")
    monkeypatch.setattr(cmd_core.config, "claude_dir", lambda: tmp_path / "claude")
    c = cmd_core.check_skill_listing({"workspace": str(tmp_path / "ws")})
    assert c is None                                                   # no skills in the workspace
    (tmp_path / "ws" / ".claude").mkdir(parents=True)
    (tmp_path / "ws" / ".claude" / "skills").symlink_to(tmp_path / "skills")
    c = cmd_core.check_skill_listing({"workspace": str(tmp_path / "ws")})
    assert c["level"] == "ok" and "3 skills" in c["title"]             # big, but no session says it was cut


def _listing(claude, text, name="a.jsonl"):
    import json
    d = claude / "projects" / "-p"
    d.mkdir(parents=True, exist_ok=True)
    att = {"type": "attachment", "attachment": {"type": "skill_listing", "isInitial": True, "content": text}}
    (d / name).write_text('{"type":"user"}\n' + json.dumps(att) + "\n")


def test_skill_listing_reads_what_the_last_session_got(tmp_path, monkeypatch):
    claude = tmp_path / "claude"
    assert depcheck.last_listing(claude / "projects") is None
    _listing(claude, "Skills:\n- memory: Update memory\n- maxxing-cron\n- mine (x)\n- rare")
    claude.joinpath("settings.json").write_text('{"skillOverrides": {"rare": "name-only"}}')
    live = depcheck.last_listing(claude / "projects")
    assert live["count"] == 4 and live["dropped"] == ["maxxing-cron", "mine"]   # "name-only" by choice: not dropped
    monkeypatch.setattr(cmd_core, "skills_target", lambda: tmp_path / "none")
    monkeypatch.setattr(cmd_core.config, "claude_dir", lambda: claude)
    c = cmd_core.check_skill_listing({"workspace": str(tmp_path / "ws")})
    assert c["level"] == "info" and "2 without their description" in c["title"]
    assert "maxxing-cron, mine" in c["detail"] and "skill_listing_fraction" in c["fix"]
    _listing(claude, "Skills:\n- memory: Update memory", "b.jsonl")
    import os
    os.utime(claude / "projects" / "-p" / "a.jsonl", (1, 1))            # the newest session got them all
    c = cmd_core.check_skill_listing({"workspace": str(tmp_path / "ws")})
    assert c["level"] == "ok" and "1 skills listed in the last session" in c["title"]


def test_turns_raise_the_skill_listing_budget(tmp_path, monkeypatch):
    import json
    from maxxing import config
    from maxxing.engines import claude_code
    monkeypatch.setattr(config, "claude_dir", lambda: tmp_path)
    frac = lambda cfg: claude_code.turn_settings(contract.Policy(), cfg).get("skillListingBudgetFraction")  # noqa: E731
    assert frac({}) == claude_code.SKILL_LISTING_FRACTION == 0.03
    assert frac({"skill_listing_fraction": 0.05}) == 0.05
    assert frac({"skill_listing_fraction": 0}) is None                  # 0 = Claude Code's own budget
    assert frac({"skill_listing_fraction": "bad"}) == 0.03
    tmp_path.joinpath("settings.json").write_text('{"skillListingBudgetFraction": 0.01}')
    assert frac({}) is None                                             # the user's own setting wins


def test_skill_listing_fraction_true_one_or_huge_is_not_the_whole_context(tmp_path, monkeypatch):
    from maxxing import config
    from maxxing.engines import claude_code
    monkeypatch.setattr(config, "claude_dir", lambda: tmp_path)
    frac = lambda cfg: claude_code.turn_settings(contract.Policy(), cfg).get("skillListingBudgetFraction")  # noqa: E731
    assert frac({"skill_listing_fraction": True}) == 0.03               # true is not 1.0
    assert frac({"skill_listing_fraction": 1}) is None
    assert frac({"skill_listing_fraction": "1"}) is None
    assert frac({"skill_listing_fraction": 0.2}) == 0.2
    assert frac({"skill_listing_fraction": 10 ** 400}) == 0.03          # no OverflowError: the turn still starts


def test_memory_check(tmp_path, monkeypatch):
    mi = tmp_path / "meminfo"
    monkeypatch.setattr(cmd_core, "MEMINFO", mi)
    mi.write_text("MemTotal:        2014000 kB\nSwapTotal:             0 kB\n")
    c = cmd_core.check_memory()
    assert c["level"] == "warn" and "no swap" in c["title"] and "mkswap" in c["fix"]
    mi.write_text("MemTotal:        2014000 kB\nSwapTotal:       2097148 kB\n")
    assert cmd_core.check_memory()["level"] == "ok"
    mi.write_text("MemTotal:        8000000 kB\nSwapTotal:             0 kB\n")
    assert cmd_core.check_memory()["level"] == "ok"
    mi.write_text("MemTotal:        3960000 kB\nSwapTotal:             0 kB\n")      # a "4 GB" VPS, no swap (audit 2.2)
    assert cmd_core.check_memory()["level"] == "warn"
    mi.write_text("MemTotal:        4194304 kB\nSwapTotal:             0 kB\n")
    assert cmd_core.check_memory()["level"] == "ok"


def test_answers_are_capped_in_size_and_time(monkeypatch):
    import threading
    import time
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    import pytest

    class H(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.end_headers()
            try:
                if self.path == "/big":
                    for _ in range(40):
                        self.wfile.write(b" " * (1 << 16))
                else:                                   # one byte every 0.1 s, forever
                    for _ in range(600):
                        self.wfile.write(b" ")
                        self.wfile.flush()
                        time.sleep(0.1)
            except OSError:
                pass

        def log_message(self, *a):
            pass
    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    srv.daemon_threads = True
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_port}"
    monkeypatch.setattr(depcheck, "ANSWER_MAX", 1 << 20)
    try:
        with pytest.raises(ValueError):
            depcheck._get_json(base + "/big", 2)
        t0 = time.monotonic()
        with pytest.raises(TimeoutError):
            depcheck._get_json(base + "/drip", 0.5)
        assert time.monotonic() - t0 < 5
    finally:
        srv.shutdown()
        srv.server_close()


def test_a_transcript_gone_between_the_list_and_its_date_does_not_hide_the_listing(tmp_path):
    import os
    claude = tmp_path / "claude"
    _listing(claude, "Skills:\n- memory: Update memory\n- maxxing-cron")
    os.symlink(claude / "projects" / "-p" / "gone.jsonl", claude / "projects" / "-p" / "b.jsonl")
    live = depcheck.last_listing(claude / "projects")
    assert live is not None and live["dropped"] == ["maxxing-cron"]


def test_a_settings_json_nested_too_deep_does_not_stop_every_turn(tmp_path, monkeypatch):
    from maxxing import config
    from maxxing.engines import claude_code
    monkeypatch.setattr(config, "claude_dir", lambda: tmp_path)
    tmp_path.joinpath("settings.json").write_text("[" * 100000 + "]" * 100000)
    assert claude_code.turn_settings(contract.Policy(), {})["skillListingBudgetFraction"] == 0.03


def test_skill_overrides_not_a_dict_still_reads_the_listing(tmp_path):
    claude = tmp_path / "claude"
    _listing(claude, "Skills:\n- memory: Update memory\n- maxxing-cron")
    for over in ('["maxxing-cron"]', '"maxxing-cron"'):
        claude.joinpath("settings.json").write_text('{"skillOverrides": %s}' % over)
        live = depcheck.last_listing(claude / "projects")
        assert live is not None and live["dropped"] == ["maxxing-cron"]


def test_a_bad_transcript_line_does_not_hide_the_listing_after_it(tmp_path):
    claude = tmp_path / "claude"
    _listing(claude, "Skills:\n- memory: Update memory\n- maxxing-cron")
    f = claude / "projects" / "-p" / "a.jsonl"
    deep = '{"type": "skill_listing", "x": ' + "[" * 200000 + "]" * 200000 + "}\n"
    for bad in (deep, '{"type": "attachment", "attachment": {"type": "skill_listing", "con\n',
                '{"attachment": "skill_listing"}\n'):
        f.write_text(bad + f.read_text())
        live = depcheck.last_listing(claude / "projects")
        assert live is not None and live["dropped"] == ["maxxing-cron"]
        _listing(claude, "Skills:\n- memory: Update memory\n- maxxing-cron")


def test_a_listing_line_with_non_text_content_is_skipped(tmp_path):
    claude = tmp_path / "claude"
    _listing(claude, "Skills:\n- memory: Update memory\n- maxxing-cron\n- pdf: Make a PDF")
    f = claude / "projects" / "-p" / "a.jsonl"
    for content in ('["- z"]', '{"a": 1}', "42"):
        bad = '{"type": "attachment", "attachment": {"type": "skill_listing", "content": %s}}\n' % content
        f.write_text(bad + f.read_text())
        live = depcheck.last_listing(claude / "projects")
        assert live is not None and live["count"] == 3 and live["dropped"] == ["maxxing-cron"]
        _listing(claude, "Skills:\n- memory: Update memory\n- maxxing-cron\n- pdf: Make a PDF")
