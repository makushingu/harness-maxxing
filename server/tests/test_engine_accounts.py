"""Several subscription accounts per engine (engines/accounts.py): the store, the hooks of Claude Code and Codex, the
API, the CLI and the automatic switch through real runner turns (fake CLI that hits the limit under one token)."""
import base64
import json
import time

import pytest

from conftest import all_events, wait_for, wait_idle
from maxxing import agents, config, crons
from maxxing.engines import accounts, claude_code, codex

T1, T2, T3 = "sk-ant-oat01-first-token", "sk-ant-oat01-second-token", "sk-ant-oat01-third-token"


@pytest.fixture(autouse=True)
def _claude_folder(mx):
    config.update_config(claude_dir=str(mx["tmp"] / "claude-folder"))


def _sign_in(token: str, label: str | None = None) -> None:
    """What POST /api/claude/auth does: one stored token, then the account store is told."""
    if label is not None:
        accounts.begin_add("claude-code", label)
    config.set_secrets({"claude_oauth_token": token, "anthropic_api_key": None})
    accounts.signed_in("claude-code")


def _two() -> dict:
    _sign_in(T1)
    _sign_in(T2, "Work")
    return {a["label"]: a["id"] for a in accounts.public("claude-code")["accounts"]}


def _calls(mx) -> list[dict]:
    try:
        return [json.loads(x) for x in (mx["fake_dir"] / "calls.jsonl").read_text().splitlines()]
    except OSError:
        return []


def _tokens(mx) -> list[str]:
    return [c["env"]["CLAUDE_CODE_OAUTH_TOKEN"] for c in _calls(mx) if c["env"].get("CLAUDE_CODE_OAUTH_TOKEN")]


# ---- the store ----------------------------------------------------------------------------------------------------
def test_the_live_credential_becomes_account_1_and_a_new_sign_in_replaces_it_without_the_marker(mx):
    assert accounts.public("claude-code")["accounts"] == []
    _sign_in(T1)
    got = accounts.public("claude-code")
    assert [(a["label"], a["active"]) for a in got["accounts"]] == [("Account 1", True)]
    assert got["auto"] is False and got["can_add"] is True
    _sign_in(T2)                                        # no "Add an account": same behaviour as with one account
    got = accounts.public("claude-code")["accounts"]
    assert len(got) == 1 and config.get_secret("claude_oauth_token") == T2


def test_add_an_account_keeps_the_first_and_activates_the_new_one(mx):
    ids = _two()
    got = accounts.public("claude-code")["accounts"]
    assert [(a["label"], a["active"]) for a in got] == [("Account 1", False), ("Work", True)]
    assert config.get_secret("claude_oauth_token") == T2
    accounts.use("claude-code", ids["Account 1"])
    assert config.get_secret("claude_oauth_token") == T1
    assert [a["active"] for a in accounts.public("claude-code")["accounts"]] == [True, False]


def test_the_marker_lives_fifteen_minutes_and_can_be_cancelled(mx, monkeypatch):
    _sign_in(T1)
    accounts.begin_add("claude-code", "Late")
    rec = accounts._all()["claude-code"]
    rec["pending"]["until"] = time.time() - 1            # expired: the sign-in is a replacement again
    config.set_secret(accounts.KEY, {"claude-code": rec})
    _sign_in(T2)
    assert [a["label"] for a in accounts.public("claude-code")["accounts"]] == ["Account 1"]
    accounts.begin_add("claude-code", "x")
    assert accounts.public("claude-code")["pending"] is True
    accounts.cancel_add("claude-code")
    assert accounts.public("claude-code")["pending"] is False
    _sign_in(T3)
    assert len(accounts.public("claude-code")["accounts"]) == 1


def test_signing_in_again_with_a_stored_account_activates_it_instead_of_duplicating(mx):
    ids = _two()
    accounts.begin_add("claude-code", "Again")
    _sign_in(T1)
    got = accounts.public("claude-code")["accounts"]
    assert len(got) == 2 and [a["id"] for a in got if a["active"]] == [ids["Account 1"]]


def test_rename_remove_and_the_last_one_signs_out(mx):
    ids = _two()
    accounts.rename("claude-code", ids["Work"], "  Team\n account \x00 ")
    assert accounts.public("claude-code")["accounts"][1]["label"] == "Team account"
    accounts.rename("claude-code", ids["Work"], "x" * 500)
    assert len(accounts.public("claude-code")["accounts"][1]["label"]) == accounts.LABEL_MAX
    with pytest.raises(accounts.AccountError):
        accounts.rename("claude-code", ids["Work"], "  ")
    accounts.remove("claude-code", ids["Work"])           # the active one: the other takes its place
    got = accounts.public("claude-code")["accounts"]
    assert [a["active"] for a in got] == [True] and config.get_secret("claude_oauth_token") == T1
    accounts.remove("claude-code", got[0]["id"])          # the last: signed out
    assert accounts.public("claude-code")["accounts"] == []
    assert not config.get_secret("claude_oauth_token") and accounts.KEY not in config.load_secrets()
    with pytest.raises(accounts.AccountError):
        accounts.use("claude-code", "a_nope")


def test_ids_are_random_and_not_derived_from_the_token(mx):
    ids = _two()
    assert all(T1[-8:] not in i and T2[-8:] not in i for i in ids.values()) and len(set(ids.values())) == 2


# ---- the engines' hooks ------------------------------------------------------------------------------------------
def test_claude_code_capture_apply_and_precedence(mx):
    assert claude_code.account_capture() is None
    config.set_secrets({"anthropic_api_key": "sk-ant-api03-key-key-key"})
    assert claude_code.account_capture() is None            # an API key is no subscription
    claude_code.account_apply({"kind": "token", "token": T1})
    s = config.load_secrets()
    assert s["claude_oauth_token"] == T1 and "anthropic_api_key" not in s     # exactly one live credential
    file_cred = {"claudeAiOauth": {"accessToken": "a", "refreshToken": "r", "subscriptionType": "max"}}
    claude_code.account_apply({"kind": "file", "content": json.dumps(file_cred)})
    f = config.claude_dir() / ".credentials.json"
    assert json.loads(f.read_text()) == file_cred and (f.stat().st_mode & 0o777) == 0o600
    assert "claude_oauth_token" not in config.load_secrets()                  # the token would win: gone
    assert json.loads(claude_code.account_capture()["content"]) == file_cred
    with pytest.raises(ValueError):
        claude_code.account_apply({"kind": "?"})


def test_a_hand_made_login_file_is_an_account_too(mx):
    cred = {"claudeAiOauth": {"accessToken": "a", "refreshToken": "r"}}
    config.claude_dir().mkdir(parents=True)
    (config.claude_dir() / ".credentials.json").write_text(json.dumps(cred))
    assert [a["label"] for a in accounts.public("claude-code")["accounts"]] == ["Account 1"]
    accounts.begin_add("claude-code", "Token")
    _sign_in(T2)
    ids = {a["label"]: a["id"] for a in accounts.public("claude-code")["accounts"]}
    assert set(ids) == {"Account 1", "Token"}
    accounts.use("claude-code", ids["Account 1"])
    assert "claude_oauth_token" not in config.load_secrets()
    assert json.loads((config.claude_dir() / ".credentials.json").read_text()) == cred


def _login(who: str, turn: int = 1, org: str = "org-1") -> dict:
    """The content of the `claude` login file; `turn`: each renewal gives new tokens."""
    return {"claudeAiOauth": {"accessToken": f"{who}-access-{turn}", "refreshToken": f"{who}-refresh-{turn}",
                              "accountUuid": f"uuid-{who}", "organizationUuid": org}}


def test_claude_code_tells_accounts_apart():
    def cred(doc):
        return {"kind": "file", "content": json.dumps(doc)}
    same = claude_code.account_same
    assert same(cred(_login("a")), cred(_login("a", turn=2)))
    assert not same(cred(_login("a")), cred(_login("b")))
    assert not same(cred(_login("a")), cred(_login("a", org="org-2")))     # their own plan and a team's seat
    old = {"claudeAiOauth": {"accessToken": "x", "refreshToken": "r"}}       # names nobody
    assert same(cred(old), cred({"claudeAiOauth": {"accessToken": "y", "refreshToken": "r"}}))
    assert not same(cred(old), cred(_login("a")))
    assert same({"kind": "token", "token": T1}, {"kind": "token", "token": T1})
    assert not same({"kind": "token", "token": T1}, cred(old)) and not same({}, {})


def test_a_renewal_by_the_previous_claude_account_goes_back_to_it(mx):
    """A turn started before the switch renews its tokens after it: they are kept for its own account and the chosen
    one is put back (they used to replace the chosen account's copy, which was lost)."""
    f = config.claude_dir() / ".credentials.json"
    f.parent.mkdir(parents=True)
    f.write_text(json.dumps(_login("home")))
    accounts.sync("claude-code")
    accounts.begin_add("claude-code", "Work")
    f.write_text(json.dumps(_login("work")))
    ids = {a["label"]: a["id"] for a in accounts.public("claude-code")["accounts"]}
    accounts.use("claude-code", ids["Account 1"])
    f.write_text(json.dumps(_login("work", turn=2)))
    accounts.ensure("claude-code")                                          # what each launch does
    assert json.loads(f.read_text()) == _login("home")
    got = accounts._rec("claude-code")
    assert got["active"] == ids["Account 1"]
    assert {i["label"]: json.loads(i["cred"]["content"]) for i in got["items"]} == {
        "Account 1": _login("home"), "Work": _login("work", turn=2)}


def _auth(who: str, refresh: str = "r1") -> dict:
    def part(d):
        return base64.urlsafe_b64encode(json.dumps(d).encode()).decode().rstrip("=")
    return {"auth_mode": "chatgpt", "OPENAI_API_KEY": None,
            "tokens": {"id_token": f"{part({})}.{part({'sub': who})}.sig", "access_token": "acc",
                       "refresh_token": refresh, "account_id": "ws-1"}}


def test_codex_capture_apply_same_and_the_file_mode(mx):
    f = codex.codex_home() / "auth.json"
    assert codex.account_capture() is None
    codex.codex_home().mkdir(parents=True)
    f.write_text(json.dumps({"auth_mode": "apikey", "OPENAI_API_KEY": "sk-x", "tokens": None}))
    assert codex.account_capture() is None
    a, a2, b = _auth("user-a"), _auth("user-a", "r2"), _auth("user-b")      # the same workspace id for both people
    codex.account_apply(a)
    assert codex.account_capture() == a and (f.stat().st_mode & 0o777) == 0o600
    assert codex.account_same(a, a2) and not codex.account_same(a, b)       # by the id token, not the workspace
    no_jwt = {"tokens": {"refresh_token": "same", "account_id": ""}}
    assert codex.account_same(no_jwt, {"tokens": {"refresh_token": "same"}})   # fallback: the refresh token
    assert not codex.account_same({"tokens": {}}, {"tokens": {}})
    codex.account_clear()
    assert not f.exists()


def test_codex_accounts_and_ensure_put_the_active_one_back_after_a_foreign_refresh(mx):
    a, b = _auth("user-a"), _auth("user-b")
    codex.codex_home().mkdir(parents=True)
    codex.account_apply(a)
    accounts.sync("codex")                                  # Account 1
    accounts.begin_add("codex", "Second")
    codex.account_apply(b)                                  # the device-code sign-in wrote another auth.json
    accounts.signed_in("codex")
    ids = {x["label"]: x["id"] for x in accounts.public("codex")["accounts"]}
    assert set(ids) == {"Account 1", "Second"} and accounts.public("codex")["accounts"][1]["active"]
    accounts.use("codex", ids["Account 1"])
    assert codex.account_capture() == a
    # a turn of the previous account (b) refreshes its tokens into the shared file after the switch
    b2 = _auth("user-b", "rotated")
    (codex.codex_home() / "auth.json").write_text(json.dumps(b2))
    accounts.ensure("codex")
    assert codex.account_capture() == a                     # the active account is back...
    accounts.use("codex", ids["Second"])
    assert codex.account_capture() == b2                    # ...and the other one kept its rotated tokens
    # a refresh of the ACTIVE account is captured, not undone
    b3 = _auth("user-b", "rotated-again")
    (codex.codex_home() / "auth.json").write_text(json.dumps(b3))
    accounts.ensure("codex")
    assert codex.account_capture() == b3
    accounts.use("codex", ids["Account 1"])
    assert codex.account_capture() == a


# ---- the API, the CLI, the settings ------------------------------------------------------------------------------
def test_api_shapes_404_and_no_credential_in_any_body(client, mx):
    bodies = []

    def ok(r):
        assert r.status_code == 200, r.text
        bodies.append(r.text)
        return r.json()
    config.set_secrets({"claude_oauth_token": T1})
    got = ok(client.get("/api/engines/claude-code/accounts"))
    assert set(got) == {"accounts", "auto", "can_add", "pending"} and set(got["accounts"][0]) == \
        {"id", "label", "active", "limited_until", "added"}
    assert ok(client.post("/api/engines/claude-code/accounts", json={"label": "Work"}))["pending"] is True
    config.set_secrets({"claude_oauth_token": T2})
    accounts.signed_in("claude-code")
    got = ok(client.get("/api/engines/claude-code/accounts"))
    first = next(a for a in got["accounts"] if not a["active"])
    ok(client.patch(f"/api/engines/claude-code/accounts/{first['id']}", json={"label": "Home"}))
    got = ok(client.post(f"/api/engines/claude-code/accounts/{first['id']}/use"))
    assert [a["label"] for a in got["accounts"] if a["active"]] == ["Home"]
    ok(client.get("/api/engines"))
    assert next(e for e in client.get("/api/engines").json()["engines"] if e["id"] == "claude-code")["accounts"] is True
    ok(client.delete(f"/api/engines/claude-code/accounts/{got['accounts'][1]['id']}"))
    for r in (client.get("/api/engines/opencode/accounts"), client.post("/api/engines/nope/accounts", json={}),
              client.post("/api/engines/claude-code/accounts/a_nope/use"),
              client.patch("/api/engines/claude-code/accounts/a_nope", json={"label": "x"}),
              client.delete("/api/engines/claude-code/accounts/a_nope")):
        assert r.status_code == 404, r.text
        bodies.append(r.text)
    assert all(T1 not in b and T2 not in b for b in bodies)
    assert all("token" not in b.replace("oauth_token", "") or "sk-ant" not in b for b in bodies)


def test_auto_switch_is_a_setting_off_by_default(client):
    assert client.get("/api/settings").json()["account_auto_switch"] is False
    assert client.put("/api/settings", json={"account_auto_switch": True}).status_code == 200
    assert client.get("/api/settings").json()["account_auto_switch"] is True
    config.set_secrets({"claude_oauth_token": T1})
    assert client.get("/api/engines/claude-code/accounts").json()["auto"] is True


def test_the_credentials_never_reach_a_backup_or_the_config(mx):
    from maxxing import backup
    _two()
    assert T1 not in json.dumps(config.load_config()) and T2 not in json.dumps(config.load_config())
    import re
    assert any(re.fullmatch(p, "secrets.json") for p in backup.DENY_FILES)


def test_the_cli_lists_and_switches_without_printing_a_credential(mx, capsys):
    import argparse

    from maxxing import cmd_engines
    ids = _two()

    def run(*words, json_out=False):
        capsys.readouterr()
        rc = cmd_engines._accounts(argparse.Namespace(words=list(words), json=json_out))
        out = capsys.readouterr()
        return rc, out.out, out.err
    rc, out, _ = run()
    assert rc == 0 and "Account 1" in out and "Work  [active]" in out and T1 not in out and T2 not in out
    assert run("claude-code", json_out=True)[0] == 0 and "cred" not in run("claude-code", json_out=True)[1]
    assert run("use", "claude-code", "account 1")[0] == 0         # its name works as well as its id
    assert config.get_secret("claude_oauth_token") == T1
    assert run("use", "claude-code", ids["Work"])[0] == 0 and config.get_secret("claude_oauth_token") == T2
    assert run("use", "claude-code", "nope")[0] == 2 and run("opencode")[0] == 2 and run("use")[0] == 2


# ---- the automatic switch ----------------------------------------------------------------------------------------
def _limit_on(mx, monkeypatch, *tokens, auto=True):
    monkeypatch.setenv("FAKE_CLAUDE_LIMITED_TOKENS", ",".join(tokens))
    config.update_config(account_auto_switch=auto)


def _notes(client, sid):
    return [e["text"] for e in all_events(client, sid) if e["type"] == "note"]


def _texts(client, sid):
    return [e["text"] for e in all_events(client, sid) if e["type"] == "assistant"]


def test_a_turn_stopped_by_the_limit_runs_again_under_the_other_account(client, topic, mx, monkeypatch):
    ids = _two()
    accounts.use("claude-code", ids["Account 1"])
    _limit_on(mx, monkeypatch, T1)
    sid = client.post("/api/sessions", json={"path": topic, "message": "Hello NOTOOL"}).json()["id"]
    wait_idle(client, sid)
    assert _tokens(mx) == [T1, T2]                             # the same message, once more, under the new account
    users = [e for e in all_events(client, sid) if e["type"] == "user"]
    assert len(users) == 1                                      # the message is not written twice
    assert any("Usage limit reached on Account 1: switched to Work" in n for n in _notes(client, sid))
    assert client.get(f"/api/sessions/{sid}").json().get("error") in (None, "")
    got = {a["label"]: a for a in accounts.public("claude-code")["accounts"]}
    assert got["Work"]["active"] and got["Account 1"]["limited_until"] > time.time()
    assert config.get_secret("claude_oauth_token") == T2
    from maxxing import feed
    ev = feed.list_events(source="accounts")["events"]
    assert ev and ev[0]["title"] == "Switched to another account" and T1 not in json.dumps(ev) and T2 not in json.dumps(ev)


def test_the_limit_goes_to_the_account_the_turn_ran_on(mx):
    """Two turns started on Account 1; the first hit the limit and switched to Work. The second one's limit used to be
    put on the active account - Work, wrongly - and switched back."""
    ids = _two()
    accounts.use("claude-code", ids["Account 1"])
    config.update_config(account_auto_switch=True)
    limit = "You've hit your session limit · resets 4pm (UTC)"
    assert accounts.on_limit("claude-code", limit, account=ids["Account 1"])["switched"]
    got = accounts.on_limit("claude-code", limit, account=ids["Account 1"])            # the second turn
    assert got["switched"] and got["to"] == "Work"                                     # it runs again on Work
    st = {a["label"]: a for a in accounts.public("claude-code")["accounts"]}
    assert st["Work"]["active"] and not st["Work"].get("limited_until")
    assert st["Account 1"]["limited_until"] > time.time()


def test_a_late_limit_takes_a_third_free_account_when_the_active_one_is_limited_too(mx):
    """Turn 1 on Account 1 hit the limit and switched to Work, its retry on Work hit it too (no switch on a retry).
    Turn 2, started on Account 1 before, hits the limit now: it used to neither switch to the free Spare nor report
    every account limited, so it stopped without a word."""
    _sign_in(T1)
    _sign_in(T2, "Work")
    _sign_in(T3, "Spare")
    ids = {a["label"]: a["id"] for a in accounts.public("claude-code")["accounts"]}
    accounts.use("claude-code", ids["Account 1"])
    config.update_config(account_auto_switch=True)
    limit = "You've hit your session limit · resets 4pm (UTC)"
    assert accounts.on_limit("claude-code", limit, account=ids["Account 1"])["to"] == "Work"
    assert accounts.on_limit("claude-code", limit, account=ids["Work"], switch=False)["switched"] is False
    got = accounts.on_limit("claude-code", limit, account=ids["Account 1"])             # the late turn
    assert got["switched"] and got["to"] == "Spare", got
    assert {a["label"]: a for a in accounts.public("claude-code")["accounts"]}["Spare"]["active"]


def test_option_off_is_todays_behaviour(client, topic, mx, monkeypatch):
    ids = _two()
    accounts.use("claude-code", ids["Account 1"])
    _limit_on(mx, monkeypatch, T1, auto=False)
    sid = client.post("/api/sessions", json={"path": topic, "message": "Hello NOTOOL"}).json()["id"]
    s = wait_idle(client, sid)
    assert _tokens(mx) == [T1] and config.get_secret("claude_oauth_token") == T1
    assert s.get("error") and not any("switched" in n for n in _notes(client, sid))


def test_no_ping_pong_and_every_account_limited(client, topic, mx, monkeypatch):
    ids = _two()
    accounts.use("claude-code", ids["Account 1"])
    _limit_on(mx, monkeypatch, T1, T2)
    sid = client.post("/api/sessions", json={"path": topic, "message": "Hello NOTOOL"}).json()["id"]
    s = wait_idle(client, sid)
    assert _tokens(mx) == [T1, T2]                              # one automatic switch per message, never a third try
    assert s.get("error")
    got = {a["label"]: a for a in accounts.public("claude-code")["accounts"]}
    assert got["Account 1"]["limited_until"] and got["Work"]["limited_until"]
    # the next message: every account is limited, nobody to switch to: it runs on the live one, says so, and stops
    sid2 = client.post("/api/sessions", json={"path": topic, "message": "Again NOTOOL"}).json()["id"]
    wait_idle(client, sid2)
    assert _tokens(mx) == [T1, T2, T2]
    assert any("every other account is limited" in n for n in _notes(client, sid2))


def test_a_single_account_is_never_switched(client, topic, mx, monkeypatch):
    _sign_in(T1)
    _limit_on(mx, monkeypatch, T1)
    sid = client.post("/api/sessions", json={"path": topic, "message": "Hello NOTOOL"}).json()["id"]
    wait_idle(client, sid)
    assert _tokens(mx) == [T1] and not any("every other" in n for n in _notes(client, sid))


def test_the_switch_happens_before_the_launch_when_the_active_account_is_known_limited(client, topic, mx, monkeypatch):
    ids = _two()
    accounts.use("claude-code", ids["Account 1"])
    accounts.mark_limited("claude-code", time.time() + 7200)
    _limit_on(mx, monkeypatch)
    sid = client.post("/api/sessions", json={"path": topic, "message": "Hello NOTOOL"}).json()["id"]
    wait_idle(client, sid)
    assert _tokens(mx) == [T2]                                  # no failed try under Account 1
    assert any("reached its usage limit" in n and "runs on Work" in n for n in _notes(client, sid))
    config.update_config(account_auto_switch=False)             # off: nothing moves before the launch
    accounts.use("claude-code", ids["Account 1"])
    sid = client.post("/api/sessions", json={"path": topic, "message": "Hello NOTOOL"}).json()["id"]
    wait_idle(client, sid)
    assert _tokens(mx)[-1] == T1


def test_a_limit_that_has_passed_is_not_a_limit(mx):
    ids = _two()
    accounts.mark_limited("claude-code", time.time() - 5)
    assert all(a["limited_until"] == 0 for a in accounts.public("claude-code")["accounts"])
    config.update_config(account_auto_switch=True)
    assert accounts.pre_launch("claude-code") is None and ids


def test_a_running_turn_keeps_its_account(client, topic, mx, monkeypatch):
    ids = _two()
    accounts.use("claude-code", ids["Account 1"])
    config.update_config(account_auto_switch=True)
    sid = client.post("/api/sessions", json={"path": topic, "message": "Hello SLOW"}).json()["id"]
    wait_for(lambda: _tokens(mx))
    accounts.use("claude-code", ids["Work"])                    # switched while it runs
    assert _tokens(mx) == [T1]                                  # nothing was restarted under the new account
    client.post(f"/api/sessions/{sid}/stop")
    wait_idle(client, sid)
    assert _tokens(mx) == [T1]


def test_an_agent_run_switches_without_waiting_for_the_reset(client, topic, mx, monkeypatch):
    assert client.put("/api/settings", json={"agents_page": True}).status_code == 200
    r = client.post("/api/agents", json={"topic_path": topic, "name": "writer"})
    assert r.status_code == 200, r.text
    path = f"{topic}/agents/writer"
    ids = _two()
    accounts.use("claude-code", ids["Account 1"])
    _limit_on(mx, monkeypatch, T1)
    agents.fire(path, trigger="manual", prompt="NOTOOL hello", source="command line")
    wait_for(lambda: len(_tokens(mx)) >= 2)
    wait_for(lambda: [m for m in agents.thread(path) if m["kind"] == "result" and m["ok"]], timeout=15)
    assert _tokens(mx) == [T1, T2]
    assert "limit_retry" not in agents._read_state(path)        # it did not also wait for 4pm


def test_a_cron_run_switches_without_a_retry_in_waiting(client, topic, mx, monkeypatch):
    monkeypatch.setattr(crons, "tick_alive", lambda now=None: True)
    ids = _two()
    accounts.use("claude-code", ids["Account 1"])
    _limit_on(mx, monkeypatch, T1)
    j = crons.create_job({"name": "Digest", "kind": "claude", "topic_path": topic, "prompt": "Summarise NOTOOL"})
    r = crons.run_job(j["id"], trigger="schedule")
    assert r["ok"] and r["session_id"], r
    assert _tokens(mx) == [T1, T2] and crons._read_retries() == {}
    # option off: the same limit is a failure that waits for the reset, as before
    accounts.use("claude-code", ids["Account 1"])
    config.update_config(account_auto_switch=False)
    r = crons.run_job(j["id"], trigger="schedule")
    assert not r["ok"] and crons._read_retries().get(j["id"], {}).get("reason") == "limit"


def test_a_new_account_never_takes_the_name_of_another(mx, capsys):
    from maxxing import cli, cmd_engines  # noqa: F401
    rec = {"items": [{"id": "a_2", "label": "Account 2"}]}
    assert accounts._new(rec, {})["label"] == "Account 1"
    assert accounts._new(rec, {})["label"] == "Account 3"
    rec2 = {"items": [{"id": "a_x", "label": "Work"}, {"id": "a_y", "label": "work"}]}
    import unittest.mock as um
    with um.patch.object(accounts, "supported", lambda e: True), \
            um.patch.object(accounts, "public", lambda e: {"accounts": rec2["items"]}), \
            um.patch.object(accounts, "use", lambda e, i: (_ for _ in ()).throw(AssertionError("used"))):
        assert cli.main(["engines", "accounts", "use", "claude-code", "Work"]) == 2
    assert "a_x, a_y" in capsys.readouterr().err


@pytest.fixture
def utc_server():
    """The server's own clock in UTC, so a workspace zone that differs from it shows."""
    import os
    previous = os.environ.get("TZ")
    os.environ["TZ"] = "UTC"
    time.tzset()
    yield
    if previous is None:
        os.environ.pop("TZ", None)
    else:
        os.environ["TZ"] = previous
    time.tzset()


def test_the_cli_tells_when_a_limit_ends_in_the_workspace_time_zone(mx, capsys, utc_server):
    import argparse
    from datetime import datetime

    from maxxing import cmd_engines
    _two()
    config.update_config(timezone="Asia/Tokyo")
    until = time.time() + 3600
    accounts.mark_limited("claude-code", until)
    capsys.readouterr()
    assert cmd_engines._accounts(argparse.Namespace(words=["claude-code"], json=False)) == 0
    out = capsys.readouterr().out
    tokyo = datetime.fromtimestamp(until, crons.tz()).strftime("%H:%M")
    utc = time.strftime("%H:%M", time.gmtime(until))
    assert f"limit reached, back at {tokyo}" in out and utc not in out


def test_the_switch_note_tells_the_hour_in_the_workspace_time_zone(client, topic, mx, monkeypatch, utc_server):
    """The turn's runner runs with the server's clock (UTC here): the "back at" hour of its note is the workspace's."""
    from datetime import datetime
    ids = _two()
    accounts.use("claude-code", ids["Account 1"])
    config.update_config(timezone="Asia/Tokyo")
    until = time.time() + 7200
    accounts.mark_limited("claude-code", until)
    _limit_on(mx, monkeypatch)
    sid = client.post("/api/sessions", json={"path": topic, "message": "Hello NOTOOL"}).json()["id"]
    wait_idle(client, sid)
    tokyo = datetime.fromtimestamp(until, crons.tz()).strftime("%H:%M")
    utc = time.strftime("%H:%M", time.gmtime(until))
    note = next(n for n in _notes(client, sid) if "reached its usage limit" in n)
    assert f"back at {tokyo}" in note and utc not in note, note
