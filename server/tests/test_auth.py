from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from maxxing import security


def _app():
    from maxxing.app import create_app
    return create_app()


def test_setup_login_logout(mx):
    with TestClient(_app()) as c:
        st = c.get("/api/auth/state").json()
        assert st["setup_required"] is True and st["authenticated"] is False
        tok = security.ensure_setup_token()
        h = {"X-Maxxing": "1"}
        assert c.post("/api/auth/setup", json={"token": "bad", "password": "longenough-pass"}, headers=h).status_code == 403
        assert c.post("/api/auth/setup", json={"token": tok, "password": "short"}, headers=h).status_code == 400
        assert c.post("/api/auth/setup", json={"token": tok, "password": "longenough-pass"}, headers=h).json() == {"ok": True}
        assert c.get("/api/auth/state").json()["authenticated"] is True
        assert c.get("/api/workspace/tree").status_code == 200
        assert c.post("/api/auth/setup", json={"token": tok, "password": "another1"}, headers=h).status_code == 409
        c.post("/api/auth/logout", headers=h)
        c.cookies.clear()
        assert c.get("/api/workspace/tree").status_code == 401
        assert c.post("/api/auth/login", json={"password": "longenough-pass"}, headers=h).json() == {"ok": True}
        assert c.get("/api/workspace/tree").status_code == 200


def test_csrf_header_required(client):
    r = client.post("/api/workspace/projects", json={"name": "x"}, headers={"X-Maxxing": "0"})
    assert r.status_code == 403 and r.json()["error"] == "csrf"


def test_wrong_password_delayed(mx):
    import time
    security.set_password("rightpassword")
    security._fails.clear()
    with TestClient(_app()) as c:
        t0 = time.time()
        r = c.post("/api/auth/login", json={"password": "wrong"}, headers={"X-Maxxing": "1"})
        assert r.status_code == 401 and r.json()["error"] == "bad_password"
        assert time.time() - t0 >= 0.9
        assert c.post("/api/auth/login", json={"password": "rightpassword"},
                      headers={"X-Maxxing": "1"}).status_code == 200


def test_password_change_is_throttled_and_needs_12_characters(mx, monkeypatch):
    """A signed-in browser (maybe a stolen cookie) cannot use the password change to guess the current password."""
    security.set_password("rightpassword")
    security._fails.clear()
    monkeypatch.setattr(security, "FAIL_MAX", 3)
    real_end = security.end_attempt
    monkeypatch.setattr(security, "end_attempt", lambda key, ok: real_end(key, ok) and 0.0)   # no 1-8 s waits
    h = {"X-Maxxing": "1"}
    with TestClient(_app()) as c:
        assert c.post("/api/auth/login", json={"password": "rightpassword"}, headers=h).status_code == 200
        r = c.post("/api/auth/password", json={"current": "rightpassword", "new": "elevenchars"}, headers=h)
        assert r.status_code == 400 and r.json()["error"] == "weak_password"
        codes = [c.post("/api/auth/password", json={"current": f"guess{i}", "new": "a-long-new-passphrase"},
                        headers=h).status_code for i in range(4)]
        assert codes == [401, 401, 401, 429]
        assert c.post("/api/auth/password", json={"current": "rightpassword", "new": "a-long-new-passphrase"},
                      headers=h).status_code == 429                      # still blocked for this client
        security._fails.clear()
        assert c.post("/api/auth/password", json={"current": "rightpassword", "new": "a-long-new-passphrase"},
                      headers=h).json() == {"ok": True}
        assert c.get("/api/workspace/tree").status_code == 200           # the new cookie works


def test_logout_revokes_only_that_cookie(mx):
    security.set_password("rightpassword")
    security._fails.clear()
    h = {"X-Maxxing": "1"}
    with TestClient(_app()) as a, TestClient(_app()) as b:
        assert a.post("/api/auth/login", json={"password": "rightpassword"}, headers=h).status_code == 200
        assert b.post("/api/auth/login", json={"password": "rightpassword"}, headers=h).status_code == 200
        stolen = a.cookies.get(security.COOKIE)
        assert stolen != b.cookies.get(security.COOKIE)        # each sign-in gets its own cookie
        a.post("/api/auth/logout", headers=h)
        assert b.get("/api/workspace/tree").status_code == 200  # the other browser stays signed in
        a.cookies.set(security.COOKIE, stolen)                  # replaying the old cookie: refused
        assert a.get("/api/workspace/tree").status_code == 401
        assert a.get("/api/auth/state").json()["authenticated"] is False


def test_legacy_cookie_still_valid_and_revocable(mx):
    import hashlib
    import hmac
    import time
    security.set_password("rightpassword")
    ts = str(int(time.time()))
    legacy = f"{ts}.{hmac.new(security._cookie_key(), ts.encode(), hashlib.sha256).hexdigest()}"
    assert security.cookie_valid(legacy)
    assert security.revoke_cookie(legacy)
    assert not security.cookie_valid(legacy)
    assert not security.revoke_cookie("123.forged")          # forged cookies never fill the list


def test_revocation_list_is_bounded(mx, monkeypatch):
    from maxxing import config
    security.set_password("rightpassword")
    monkeypatch.setattr(security, "REVOKED_MAX", 3)
    import time
    keep = security.make_cookie()
    real = time.time
    monkeypatch.setattr(time, "time", lambda: real() + 5)    # the overflow comes a few seconds later
    for _ in range(4):
        security.revoke_cookie(security.make_cookie())
    assert not security.cookie_valid(keep)                    # overflow -> every older cookie refused
    assert len(config.load_secrets().get("revoked_sessions") or {}) <= 3
    assert config.get_secret("sessions_not_before")



@pytest.mark.parametrize("bad", [float("nan"), float("inf"), int("1" + "0" * 400), "garbage"])
def test_a_damaged_sign_out_time_refuses_cookies_instead_of_reviving_them(mx, bad, monkeypatch):
    """A damaged or hand-edited sessions_not_before (NaN made every comparison false: revoked cookies were valid
    again; a 400-digit integer raised a 500): read as now, so every cookie issued before this second is refused."""
    import time
    from maxxing import config
    from maxxing import twofactor
    security.set_password("rightpassword")
    old = security.make_cookie()
    assert security.cookie_valid(old)
    real = time.time
    monkeypatch.setattr(time, "time", lambda: real() + 2)     # the damage is read a few seconds later
    config.set_secrets({"sessions_not_before": bad, "challenges_not_before": bad})
    assert not security.cookie_valid(old)
    assert twofactor._not_before() >= int(old.split(".")[0])


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), int("1" + "0" * 400), "garbage"])
def test_a_damaged_sign_out_time_does_not_lock_the_owner_out(mx, bad, monkeypatch):
    """Read as "now" on every request, a damaged sessions_not_before moved with the clock: the sign-in answered 200
    with a cookie and then every request was 401, for good. It is now repaired once, in whole seconds."""
    import time
    from maxxing import config
    security.set_password("rightpassword")
    security._fails.clear()
    config.set_secrets({"sessions_not_before": bad, "challenges_not_before": bad})
    with TestClient(_app()) as c:
        assert c.post("/api/auth/login", json={"password": "rightpassword"},
                      headers={"X-Maxxing": "1"}).status_code == 200
        real = time.time
        monkeypatch.setattr(time, "time", lambda: real() + 2)  # the next request comes a few seconds later
        assert c.get("/api/workspace/tree").status_code == 200
    nb = config.get_secret("sessions_not_before")
    assert isinstance(nb, int) and nb <= time.time()


def test_a_password_change_clears_a_damaged_sign_out_time(mx):
    """`maxxing password`, the usual repair, clears the limit too (the old cookies die with the old key anyway)."""
    from maxxing import config
    security.set_password("rightpassword")
    config.set_secrets({"sessions_not_before": "garbage"})
    security.set_password("anotherpassword1")
    assert not config.get_secret("sessions_not_before")
    assert security.cookie_valid(security.make_cookie())


def test_expired_revocations_pruned_and_password_change_clears(mx, monkeypatch):
    import time
    from maxxing import config
    security.set_password("rightpassword")
    old = security.make_cookie()
    security.revoke_cookie(old)
    real = time.time
    monkeypatch.setattr(time, "time", lambda: real() + security.COOKIE_MAX_AGE + 10)
    security.revoke_cookie(security.make_cookie())
    assert len(config.load_secrets()["revoked_sessions"]) == 1
    monkeypatch.setattr(time, "time", real)
    security.set_password("anotherpassword")
    assert "revoked_sessions" not in config.load_secrets()


def test_cookie_lifetime_is_30_days():
    assert security.COOKIE_MAX_AGE == 30 * 24 * 3600


def test_look_shared_with_the_sign_in_page(client):
    assert client.get("/api/auth/state").json()["look"] is None
    assert client.put("/api/settings/look", json={"theme": "light", "accent": "teal"}).status_code == 422
    r = client.put("/api/settings/look", json={"theme": "light", "accent": "rose", "tint": "tinted"})
    assert r.json() == {"ok": True, "look": {"theme": "light", "accent": "rose", "tint": "tinted"}}
    client.cookies.clear()                                  # signed out: still readable, no longer writable
    assert client.get("/api/auth/state").json()["look"] == {"theme": "light", "accent": "rose", "tint": "tinted"}
    assert client.put("/api/settings/look", json={"theme": "dark", "accent": "blue"}).status_code == 401


def test_set_password_failure_midway_leaves_old_cookies_alive(mx, monkeypatch):
    """Disk full while changing the password: either nothing changed, or every old cookie died too."""
    import errno

    from maxxing import config
    security.set_password("rightpassword")
    old = security.make_cookie()
    real = config._atomic_write
    calls = {"n": 0}

    def flaky(path, data, mode=None):
        calls["n"] += 1
        if calls["n"] == 2:
            raise OSError(errno.ENOSPC, "No space left on device")
        return real(path, data, mode)

    monkeypatch.setattr(config, "_atomic_write", flaky)
    try:
        security.set_password("a whole new password")    # a 2nd write to secrets.json fails
    except OSError:
        pass
    monkeypatch.setattr(config, "_atomic_write", real)
    changed = security.verify_password("a whole new password", config.get_secret("password_hash"))
    assert not (changed and security.cookie_valid(old)), "password changed but old cookies still sign in"


def test_non_ascii_session_cookie_is_refused_not_500(mx):
    security.set_password("rightpassword")
    with TestClient(_app(), raise_server_exceptions=False) as c:
        r = c.get("/api/auth/state", headers={"cookie": b"mx_session=1.\xc3\xa9"})
        assert r.status_code == 200 and r.json()["authenticated"] is False, (r.status_code, r.text)
        assert c.get("/api/workspace/tree", headers={"cookie": b"mx_session=1.\xc3\xa9"}).status_code == 401


def test_non_ascii_setup_token_is_refused_not_500(mx):
    security.ensure_setup_token()
    with TestClient(_app(), raise_server_exceptions=False) as c:
        r = c.post("/api/auth/setup", json={"token": "é", "password": "longenough-pass"}, headers={"X-Maxxing": "1"})
        assert r.status_code == 403, (r.status_code, r.text)


def test_setup_token_with_a_lone_surrogate_is_refused_not_500(mx):
    security.ensure_setup_token()
    assert security.check_setup_token("\ud800") is False
    with TestClient(_app(), raise_server_exceptions=False) as c:
        body = b'{"token": "\\ud800", "password": "longenough-pass"}'
        r = c.post("/api/auth/setup", content=body, headers={"X-Maxxing": "1", "Content-Type": "application/json"})
        assert r.status_code == 403, (r.status_code, r.text)


def test_logout_with_corrupted_cookie_key_is_not_a_500(mx):
    from maxxing import config, twofactor
    security.set_password("rightpassword")
    cookie = security.make_cookie()
    s = config.load_secrets()
    s.update(cookie_key=12345, device_key=678)              # secrets.json restored or edited by hand
    config.write_json(config.secrets_path(), s)
    assert twofactor.make_device_cookie()
    with TestClient(_app(), raise_server_exceptions=False) as c:
        c.cookies.set(security.COOKIE, cookie)
        r = c.post("/api/auth/logout", headers={"X-Maxxing": "1"})
        assert r.status_code == 200, (r.status_code, r.text)


async def test_logout_does_not_freeze_the_event_loop(mx, monkeypatch):
    """Another process holds the config lock: logout (revoke_cookie: flock, fsync) waits in a thread, the rest of the
    server keeps answering."""
    import asyncio
    import subprocess
    import sys
    import time

    import httpx
    from maxxing import config
    monkeypatch.setattr(config, "FLOCK_WAIT_S", 1.5)
    security.set_password("correct horse battery")
    cookie = security.make_cookie()                 # before the lock is held: listing a signed-in browser writes
    holder = subprocess.Popen([sys.executable, "-c",
                               "import fcntl,os,sys,time;fd=os.open(sys.argv[1],os.O_RDWR|os.O_CREAT);"
                               "fcntl.flock(fd,fcntl.LOCK_EX);print('held',flush=True);time.sleep(4)",
                               str(config.STATE / ".config.lock")], stdout=subprocess.PIPE, text=True)
    try:
        holder.stdout.readline()
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=_app()), base_url="http://t",
                                     headers={"X-Maxxing": "1"}) as ac:
            async def ticker():
                worst, last = 0.0, time.perf_counter()
                for _ in range(30):
                    await asyncio.sleep(0.05)
                    now = time.perf_counter()
                    worst, last = max(worst, now - last - 0.05), now
                return worst
            tk = asyncio.create_task(ticker())
            await asyncio.sleep(0.1)
            r = await ac.post("/api/auth/logout", cookies={security.COOKIE: cookie})
            assert r.status_code == 200
            assert await tk < 0.2
    finally:
        holder.kill()


def test_a_password_with_a_lone_surrogate_is_a_400(mx):
    with TestClient(_app(), raise_server_exceptions=False) as c:
        tok = security.ensure_setup_token()
        h = {"X-Maxxing": "1", "Content-Type": "application/json"}
        body = '{"token": "%s", "password": "longenough-\\ud800-pass"}' % tok
        r = c.post("/api/auth/setup", content=body.encode(), headers=h)
        assert r.status_code == 400 and r.json()["error"] == "invalid_password"
        assert security.password_is_set() is False


def test_a_new_password_that_cannot_be_stored_is_not_a_wrong_current_one(mx):
    security.set_password("rightpassword")
    security._fails.clear()
    h = {"X-Maxxing": "1", "Content-Type": "application/json"}
    with TestClient(_app(), raise_server_exceptions=False) as c:
        assert c.post("/api/auth/login", json={"password": "rightpassword"}, headers=h).status_code == 200
        body = '{"current": "rightpassword", "new": "longenough-\\ud800-pass"}'
        r = c.post("/api/auth/password", content=body.encode(), headers=h)
        assert r.status_code == 400 and r.json()["error"] == "invalid_password"


def test_setup_links_made_at_once_share_one_token(mx, monkeypatch):
    import threading
    import time as _time
    real = security.secrets.token_urlsafe
    monkeypatch.setattr(security.secrets, "token_urlsafe", lambda n: _time.sleep(0.05) or real(n))
    gate, got = threading.Barrier(8), []

    def one():
        gate.wait()
        got.append(security.ensure_setup_token())
    threads = [threading.Thread(target=one) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(set(got)) == 1 and security.check_setup_token(got[0])


def test_cookies_made_at_once_while_the_keys_are_missing_all_stay_valid(mx, monkeypatch):
    import secrets
    import threading
    import time as _time

    from maxxing import config, twofactor
    security.set_password("rightpassword")
    config.set_secrets({"cookie_key": None, "device_key": None})       # password changed / browsers forgotten
    real = secrets.token_hex
    monkeypatch.setattr(secrets, "token_hex", lambda n=None: _time.sleep(0.05) or real(n))
    for make, valid in ((security.make_cookie, security.cookie_valid),
                        (twofactor.make_device_cookie, twofactor.device_trusted)):
        gate, got = threading.Barrier(8), []

        def one():
            gate.wait()
            got.append(make())
        threads = [threading.Thread(target=one) for _ in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        assert len(got) == 8 and all(valid(v) for v in got), make.__name__


def test_a_cookie_issued_in_the_second_of_the_overflow_still_works(mx, monkeypatch):
    import time
    from maxxing import config
    security.set_password("rightpassword")
    monkeypatch.setattr(security, "REVOKED_MAX", 3)
    old = [security.make_cookie() for _ in range(3)]
    for v in old:
        security.revoke_cookie(v)
    real = time.time
    monkeypatch.setattr(time, "time", lambda: real() + 5)
    last = security.make_cookie()
    security.revoke_cookie(last)                              # overflow
    assert config.get_secret("sessions_not_before")
    fresh = security.make_cookie()                            # signed in again within the same second
    assert security.cookie_valid(fresh)
    assert not any(security.cookie_valid(v) for v in [*old, last])   # this second's revocation is kept


def test_a_huge_signins_file_is_trimmed_in_one_pass(mx):
    """A copied signins.json with thousands of browsers: one sort, not one scan per browser removed, under the lock."""
    import time
    now = int(time.time())
    security._write_signins({"devices": {f"d{i}": {"created": now, "seen": now - 5000 + i} for i in range(5000)}})
    t = time.monotonic()
    security.make_cookie()
    assert time.monotonic() - t < 1.0
    devs = security._signins()["devices"]
    assert len(devs) == security.SIGNINS_MAX
    assert f"d{5000 - security.SIGNINS_MAX + 1}" in devs and f"d{5000 - security.SIGNINS_MAX}" not in devs


def test_a_damaged_signins_file_is_reported_and_kept(mx, caplog):
    """A damaged list signs every recent browser out: logged, its copy kept before the next sign-in, shown by doctor."""
    import logging
    from maxxing import cmd_core, config
    security.make_cookie()
    security.signins_path().write_text("{")
    with caplog.at_level(logging.ERROR, logger="maxxing.security"):
        security.make_cookie()
    assert "signins.json is damaged" in caplog.text
    kept = config.damaged_copy_of(security.signins_path())
    assert kept and kept.read_text() == "{"
    assert cmd_core.check_state_files()["level"] == cmd_core.WARN



def test_a_signins_file_without_a_devices_object_is_kept_too(mx):
    """{"devices": []} parses as an object but is no list: announced as kept, it was overwritten without a copy."""
    from maxxing import config
    security.make_cookie()
    security.signins_path().write_text('{"devices": []}')
    security.make_cookie()
    kept = config.damaged_copy_of(security.signins_path())
    assert kept and kept.read_text() == '{"devices": []}'


@pytest.mark.parametrize("bad", [["en"], {"a": 1}, 12, "x" * 100000, "klingon"])
def test_auth_state_gives_a_known_language_whatever_config_json_holds(client, bad):
    from maxxing import config
    config.update_config(language=bad)
    assert client.get("/api/auth/state").json()["language"] == "en"


def test_a_deeply_nested_secrets_file_falls_back_to_defaults(client):
    """A damaged secrets.json nested too deep for the JSON parser: the server keeps running on defaults."""
    from maxxing import config
    config.secrets_path().write_text("[" * 200000)
    config._forget_secrets()
    r = TestClient(client.app, raise_server_exceptions=False).get("/api/auth/state")
    assert r.status_code == 200


def _race_password_change(monkeypatch):
    """The password is changed (other tab, `maxxing password`) right after the scrypt of a sign-in with the old one."""
    real = security.verify_password

    def verify_then_change(pw, stored):
        ok = real(pw, stored)
        monkeypatch.setattr(security, "verify_password", real)
        security.set_password("brand new password")
        return ok
    monkeypatch.setattr(security, "verify_password", verify_then_change)


def test_login_racing_a_password_change_gets_no_cookie(mx, monkeypatch):
    security.set_password("old long password!")
    security._fails.clear()
    _race_password_change(monkeypatch)
    with TestClient(_app()) as c:
        r = c.post("/api/auth/login", json={"password": "old long password!"}, headers={"X-Maxxing": "1"})
        assert r.status_code == 401, r.text
        assert not c.cookies.get(security.COOKIE)
        assert c.get("/api/auth/state").json()["authenticated"] is False


def test_login_racing_a_password_change_gets_no_second_step(mx, monkeypatch):
    import time

    from maxxing import config, twofactor
    secret = "JBSWY3DPEHPK3PXP"
    config.set_secret("totp", {"secret": secret})
    security.set_password("old long password!")
    security._fails.clear()
    twofactor.reset()
    _race_password_change(monkeypatch)
    with TestClient(_app()) as c:
        h = {"X-Maxxing": "1"}
        r = c.post("/api/auth/login", json={"password": "old long password!"}, headers=h)
        if r.status_code == 200 and r.json().get("two_factor"):       # without the check: a request to approve
            code = twofactor.totp_at(secret, int(time.time() // twofactor.TOTP_STEP))
            c.post("/api/auth/two-factor", json={"challenge": r.json()["two_factor"]["challenge"], "code": code},
                   headers=h)
        else:
            assert r.status_code == 401, r.text
        assert c.get("/api/auth/state").json()["authenticated"] is False


def test_change_password_racing_a_cli_password_change_is_refused(mx, monkeypatch):
    """`maxxing password` runs while a request with the old password changes it from the UI (a stolen cookie): the
    owner's new password is kept and the request gets a 401, no cookie."""
    from maxxing import config
    security.set_password("old long password!")
    security._fails.clear()
    with TestClient(_app()) as c:
        c.cookies.set(security.COOKIE, security.make_cookie())
        _race_password_change(monkeypatch)
        r = c.post("/api/auth/password", json={"current": "old long password!", "new": "attacker password!"},
                   headers={"X-Maxxing": "1"})
        assert r.status_code == 401, r.text
        assert security.verify_password("brand new password", config.get_secret("password_hash"))
        assert c.get("/api/auth/state").json()["authenticated"] is False


def test_second_step_collected_racing_a_password_change_gets_no_cookie(mx, monkeypatch):
    """Signed in with the old password + an app code: the password changes as the approved request is collected
    (its revocation comes too late for it). No cookie for the old password."""
    import time

    from maxxing import config, twofactor
    secret = "JBSWY3DPEHPK3PXP"
    config.set_secret("totp", {"secret": secret})
    security.set_password("old long password!")
    security._fails.clear()
    twofactor.reset()
    with TestClient(_app()) as c:
        h = {"X-Maxxing": "1"}
        r = c.post("/api/auth/login", json={"password": "old long password!"}, headers=h)
        assert r.status_code == 200 and r.json().get("two_factor"), r.text
        real = twofactor.check

        def check_then_change(cid, code=None):
            out = real(cid, code)
            security.set_password("brand new password")
            return out
        monkeypatch.setattr(twofactor, "check", check_then_change)
        code = twofactor.totp_at(secret, int(time.time() // twofactor.TOTP_STEP))
        r = c.post("/api/auth/two-factor", json={"challenge": r.json()["two_factor"]["challenge"], "code": code},
                   headers=h)
        assert r.status_code == 401, r.text
        assert c.get("/api/auth/state").json()["authenticated"] is False


def test_a_future_sign_out_time_does_not_lock_the_owner_out(mx):
    """"Sign out everywhere" done while the server clock was a day ahead (NTP fixed it since): the limit is in the
    future, the sign-in answered 200 and then every request 401 until then. It is repaired to now."""
    import time

    from maxxing import config, twofactor
    security.set_password("rightpassword")
    security._fails.clear()
    ahead = int(time.time()) + 86400
    config.set_secrets({"sessions_not_before": ahead, "challenges_not_before": ahead})
    with TestClient(_app()) as c:
        assert c.post("/api/auth/login", json={"password": "rightpassword"},
                      headers={"X-Maxxing": "1"}).status_code == 200
        assert c.get("/api/workspace/tree").status_code == 200
    assert config.get_secret("sessions_not_before") <= time.time()
    assert twofactor._not_before() <= time.time()


def test_a_failed_repair_of_the_sign_out_time_is_not_a_500(mx, monkeypatch):
    """The repair of a damaged sessions_not_before writes secrets.json while a cookie is checked: a write error there
    (disk full) refused nothing and answered 500 on every route. Now the cookie is just refused."""
    import time

    from maxxing import config
    security.set_password("rightpassword")
    cookie = security.make_cookie()
    config.set_secrets({"sessions_not_before": "garbage"})
    real = time.time
    monkeypatch.setattr(time, "time", lambda: real() + 2)     # the damage is read a few seconds later

    def full(values):
        raise OSError(28, "No space left on device")
    monkeypatch.setattr(config, "set_secrets", full)
    with TestClient(_app(), raise_server_exceptions=False) as c:
        c.cookies.set(security.COOKIE, cookie)
        r = c.get("/api/auth/state")
        assert r.status_code == 200 and r.json()["authenticated"] is False
        assert c.get("/api/workspace/tree").status_code == 401
