"""Claude sign-in state from real calls (turns, tests, background check), health and doctor."""
from __future__ import annotations

import asyncio
import os
import time
from datetime import datetime

import pytest

from maxxing import claude_auth, config, crons, health
from maxxing.engines import claude_doctor

from conftest import wait_idle

EXPIRED = "OAuth session expired and could not be refreshed"


def _creds(tmp_path, monkeypatch):
    home = tmp_path / "home"
    (home / ".claude").mkdir(parents=True)
    f = home / ".claude" / ".credentials.json"
    f.write_text('{"claudeAiOauth": {"accessToken": "x", "subscriptionType": "max"}}')
    os.utime(f, (time.time() - 60, time.time() - 60))
    monkeypatch.setenv("HOME", str(home))
    return f


def test_turn_with_expired_sign_in_flips_status(client, topic, tmp_path, monkeypatch):
    _creds(tmp_path, monkeypatch)
    st = client.get("/api/claude/status").json()["auth"]
    assert st["ok"] and st["method"] == "credentials" and st["checked_at"] is None   # not verified yet
    s = client.post("/api/sessions", json={"path": topic, "message": "hello AUTH_EXPIRED"}).json()
    s = wait_idle(client, s["id"])
    assert s["state"] == "error" and EXPIRED in s["error"]
    st = client.get("/api/claude/status").json()["auth"]
    assert st["ok"] is False and EXPIRED in st["error"] and st["checked_at"] > time.time() - 30
    assert st["detail"].startswith("Claude sign-in failed")
    h = client.get("/api/system/health?force=1").json()
    issue = next(i for i in h["issues"] if i["code"] == "claude_auth")
    assert issue["text"] == "Claude sign-in expired" and h["claude_auth"] is False      # short: the error is folded
    assert issue["detail"].startswith("Sign in again in Settings > Engine.") and EXPIRED in issue["detail"]
    assert EXPIRED in h["claude_auth_error"]
    assert client.get("/api/onboarding").json()["steps"]["claude"] is False
    # a successful turn afterwards = signed in again
    client.post(f"/api/sessions/{s['id']}/messages", json={"text": "fine NOTOOL"})
    wait_idle(client, s["id"])
    st = client.get("/api/claude/status").json()["auth"]
    assert st["ok"] is True and st["error"] is None and st["checked_at"]


def test_normal_answer_mentioning_auth_is_not_an_error(client, topic, tmp_path, monkeypatch):
    _creds(tmp_path, monkeypatch)
    s = client.post("/api/sessions", json={"path": topic, "message": "explain invalid api key NOTOOL"}).json()
    wait_idle(client, s["id"])
    assert client.get("/api/claude/status").json()["auth"]["ok"] is True


def test_new_login_clears_old_failure(client, tmp_path, monkeypatch):
    f = _creds(tmp_path, monkeypatch)
    claude_auth.record(False, EXPIRED, "turn")
    assert claude_auth.status()["ok"] is False
    os.utime(f, (time.time() + 1, time.time() + 1))    # `claude /login` rewrote the credentials
    st = claude_auth.status()
    assert st["ok"] is True and st["checked_at"] is None


def test_background_check(client, tmp_path, monkeypatch):
    import maxxing.api.claude as cl
    _creds(tmp_path, monkeypatch)
    monkeypatch.setattr(cl, "_last_attempt", 0.0)
    monkeypatch.setenv("FAKE_CLAUDE_AUTH_EXPIRED", "1")
    assert claude_auth.needs_check()
    r = cl.check_now()
    assert r is not None and r["ok"] is False
    st = claude_auth.status()
    assert st["ok"] is False and EXPIRED in st["error"]
    assert cl.check_now() is None                       # at most once every 6 h
    # a recent real result: no check needed
    monkeypatch.setattr(cl, "_last_attempt", 0.0)
    claude_auth.record(True, None, "turn")
    assert not claude_auth.needs_check() and cl.check_now() is None
    # stale (> 6 h): checked again, now fine
    rec = claude_auth.last()
    rec["at"] = time.time() - 7 * 3600
    config.write_json(claude_auth.state_file(), rec)
    monkeypatch.delenv("FAKE_CLAUDE_AUTH_EXPIRED")
    r = cl.check_now()
    assert r is not None and r["ok"] and claude_auth.status()["ok"]


def test_background_check_timeout_is_not_signed_out(client, tmp_path, monkeypatch):
    import maxxing.api.claude as cl
    _creds(tmp_path, monkeypatch)
    claude_auth.record(True, None, "turn")
    monkeypatch.setattr(cl, "TEST_PROMPT", "FAIL now")              # non-auth failure
    rec = claude_auth.last()
    rec["at"] = time.time() - 7 * 3600
    config.write_json(claude_auth.state_file(), rec)
    monkeypatch.setattr(cl, "_last_attempt", 0.0)
    assert cl.check_now()["ok"] is False
    assert claude_auth.status()["ok"] is True


def test_checker_runs_at_startup(mx, tmp_path, monkeypatch):
    import maxxing.api.claude as cl
    _creds(tmp_path, monkeypatch)
    monkeypatch.setattr(cl, "_last_attempt", 0.0)
    monkeypatch.setenv("MAXXING_AUTH_CHECK", "1")
    monkeypatch.setenv("MAXXING_AUTH_CHECK_DELAY", "0")
    monkeypatch.setenv("FAKE_CLAUDE_AUTH_EXPIRED", "1")

    async def go():
        await cl.startup()
        for _ in range(100):
            if claude_auth.last():
                break
            await asyncio.sleep(0.1)
        await cl.shutdown()
    asyncio.run(go())
    assert claude_auth.status()["ok"] is False


def test_doctor_reports_expired_sign_in(mx, tmp_path, monkeypatch):
    from maxxing import cmd_core
    _creds(tmp_path, monkeypatch)
    monkeypatch.setattr(claude_doctor, "home", lambda: tmp_path / "home")
    claude_auth.record(False, EXPIRED, "turn")
    c = claude_doctor.check_auth(False)
    assert c["level"] == "fail" and c["title"] == "Claude sign-in expired" and EXPIRED in c["detail"]
    assert health.claude_auth() is False


def test_stored_sign_in_about_to_end_is_told(mx, tmp_path, monkeypatch):
    """Claude Code 2.1.318+ says in each result when a stored sign-in ends: told 10 days ahead (bell, doctor)."""
    from maxxing import cmd_core
    _creds(tmp_path, monkeypatch)
    monkeypatch.setattr(claude_doctor, "home", lambda: tmp_path / "home")
    codes = lambda: [i["code"] for i in health.collect(True)["issues"]]
    far = time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime(time.time() + 40 * 86400))
    claude_auth.record(True, None, "turn", far)
    assert claude_auth.status()["ends_at"] and "claude_login_ends" not in codes()
    assert claude_doctor.check_auth(False)["level"] == "ok"
    soon = time.time() + 3 * 86400
    claude_auth.record(True, None, "turn", time.strftime("%Y-%m-%dT%H:%M:%S.730Z", time.gmtime(soon)))
    st = claude_auth.status()
    assert abs(st["ends_at"] - soon) < 2 and st["ok"]
    day = datetime.fromtimestamp(st["ends_at"], crons.tz()).strftime("%Y-%m-%d %H:%M")
    issue = next(i for i in health.collect(True)["issues"] if i["code"] == "claude_login_ends")
    assert issue["level"] == "warn" and day in issue["text"]
    c = claude_doctor.check_auth(False)
    assert c["level"] == "warn" and day in c["title"]
    claude_auth.record(True, None, "check", "not a date")          # an older Claude Code: nothing said
    assert claude_auth.status()["ends_at"] is None and "claude_login_ends" not in codes()


def test_a_token_has_no_end_date(mx, tmp_path, monkeypatch):
    config.set_secret("claude_oauth_token", "sk-ant-oat01-x")
    claude_auth.record(True, None, "turn", "2026-11-18T21:05:20.730Z")
    assert claude_auth.status()["ends_at"] is None


def test_a_damaged_state_file_breaks_nothing(mx, tmp_path, monkeypatch):
    _creds(tmp_path, monkeypatch)
    for bad in ("[" * 100000, '{"ok": true, "at": "x", "method": "credentials"}',
                '{"ok": true, "at": NaN, "method": "credentials", "ends": -Infinity}',
                '{"ok": true, "at": 1, "method": "credentials", "ends": NaN}'):
        claude_auth.state_file().write_text(bad)
        claude_auth.limits_file().write_text(bad)
        st = claude_auth.status()
        assert st["method"] == "credentials" and st["ends_at"] is None, bad
        assert claude_auth.ending(st) is None
        assert claude_auth.needs_check() is True
        claude_auth.limits()


def test_a_value_json_cannot_hold_leaves_no_temporary_file(mx):
    claude_auth._write(claude_auth.limits_file(), {"five_hour": object()})
    assert not list(claude_auth.limits_file().parent.glob("claude-limits.json.*.tmp"))


def test_doctor_reports_a_claude_code_behind_its_latest_release(monkeypatch):
    from maxxing import claude_update, depcheck
    monkeypatch.setattr(claude_doctor, "claude_bin", lambda: "/usr/bin/claude")
    monkeypatch.setattr(claude_doctor, "run", lambda *a, **k: (0, "2.1.0 (Claude Code)\n"))
    monkeypatch.setattr(depcheck, "claude_latest", lambda: "2.1.3")
    monkeypatch.setattr(depcheck, "claude_behind", lambda installed, latest: 3)
    monkeypatch.setattr(claude_update, "enabled", lambda: False)
    c = claude_doctor.check_version()
    assert c["level"] == "info" and "2.1.3 available" in c["title"]


def test_live_check_uses_the_claude_folder_of_harness(mx, tmp_path, monkeypatch):
    """The live test runs Claude Code with the same folder (config claude_dir) as the turns, not the default one."""
    from maxxing import config
    _creds(tmp_path, monkeypatch)
    monkeypatch.setattr(claude_doctor, "home", lambda: tmp_path / "home")
    config.update_config(claude_dir=str(tmp_path / "home" / ".claude"))
    seen = {}
    monkeypatch.setattr(claude_doctor, "run", lambda cmd, **k: (seen.update(k["env"]), (0, "ok"))[1])
    c = claude_doctor.check_auth(True)
    assert c["level"] == "ok", c
    assert seen["CLAUDE_CONFIG_DIR"] == str(tmp_path / "home" / ".claude")


def test_doctor_accepts_claude_code_through_a_provider(mx, tmp_path, monkeypatch):
    """No Claude account but the default model of Claude Code goes through a connected provider: not a failure."""
    from maxxing import engines, providers
    monkeypatch.setattr(claude_doctor, "home", lambda: tmp_path / "empty")
    monkeypatch.setattr(claude_doctor, "sign_in", lambda: (None, "no token, API key or CLI sign-in found"))
    monkeypatch.setattr(engines, "provider_of", lambda model: "zai")
    monkeypatch.setattr(providers, "connected", lambda cfg, pid: pid == "zai")
    c = claude_doctor.check_auth(False)
    assert c["level"] == "ok" and "zai" in c["title"]
    monkeypatch.setattr(providers, "connected", lambda cfg, pid: False)
    assert claude_doctor.check_auth(False)["level"] == "fail"


@pytest.fixture
def utc_server():
    """The server's own clock in UTC, so a workspace zone that differs from it shows."""
    previous = os.environ.get("TZ")
    os.environ["TZ"] = "UTC"
    time.tzset()
    yield
    if previous is None:
        os.environ.pop("TZ", None)
    else:
        os.environ["TZ"] = previous
    time.tzset()


def test_sign_in_end_is_told_in_the_workspace_time_zone(mx, tmp_path, monkeypatch, utc_server):
    _creds(tmp_path, monkeypatch)
    monkeypatch.setattr(claude_doctor, "home", lambda: tmp_path / "home")
    config.update_config(timezone="Asia/Tokyo")
    end = 1797000000.0                                   # 2026-12-11 14:40 UTC = 23:40 in Tokyo
    st = {"ok": True, "ends_at": end}
    assert claude_auth.ending(st, now=end - 86400) == "2026-12-11 23:40"
    claude_auth.record(True, None, "turn", time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime(time.time() + 86400)))
    st = claude_auth.status()
    tokyo = datetime.fromtimestamp(st["ends_at"], crons.tz()).strftime("%Y-%m-%d %H:%M")
    utc = time.strftime("%Y-%m-%d %H:%M", time.gmtime(st["ends_at"]))
    title = claude_doctor.check_auth(False)["title"]
    assert tokyo in title and utc not in title


def test_doctor_tells_the_last_check_in_the_workspace_time_zone(mx, tmp_path, monkeypatch, utc_server):
    _creds(tmp_path, monkeypatch)
    monkeypatch.setattr(claude_doctor, "home", lambda: tmp_path / "home")
    config.update_config(timezone="Asia/Tokyo")
    claude_auth.record(True, None, "check")
    at = claude_auth.status()["checked_at"]
    tokyo = datetime.fromtimestamp(at, crons.tz()).strftime("%Y-%m-%d %H:%M")
    utc = time.strftime("%Y-%m-%d %H:%M", time.gmtime(at))
    title = claude_doctor.check_auth(False)["title"]
    assert f"verified {tokyo}" in title and utc not in title
