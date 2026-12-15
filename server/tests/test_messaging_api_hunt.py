"""Settings -> Messaging, the API, CLI and doctor pieces (api/messaging.py, cmd_messaging.py, cmd_core.check_messaging):
auth on every route, the public webhook and relay, secrets never echoed, settings filtering. No network: a fake app
stands in for the platforms, the relay of the CLI is monkeypatched (never the real server on 8787)."""
from __future__ import annotations

import argparse
import json
import os
import stat

import pytest
from fastapi.testclient import TestClient

from maxxing import config
from maxxing.messaging import base, notify, store
from maxxing.messaging import core as mcore

TOKEN = "s3cr3t-T0KEN-abcdefghijklmnop"


class FakeApp(base.Channel):
    id = "discord"
    name = "Fake"
    started = 0
    hook_calls: list = []

    @classmethod
    def fields(cls):
        return [base.Field("token", "Bot token", secret=True), base.Field("server", "Server", required=False)]

    async def check(self, values):
        if values.get("token") == "refuse":
            raise base.ChannelError(f"bad token {values['token']}", "refused")
        if values.get("token", "").startswith("boom"):
            raise RuntimeError(f"Illegal header value b'Bot {values['token']}'")
        return {"name": "bot"}

    async def start(self):
        FakeApp.started += 1

    async def send(self, chat, text, **kw):
        return base.Sent("1", chat, None)

    async def on_webhook(self, method, headers, query, body):
        FakeApp.hook_calls.append((method, len(body)))
        if query.get("crash"):
            raise RuntimeError("secret detail /var/lib/x")
        if method == "GET":
            return 200, query.get("hub.challenge", "")
        return 200, {"n": len(body)}


@pytest.fixture
def fake(client, monkeypatch):
    import maxxing.api.messaging as api
    import maxxing.messaging as m
    FakeApp.started = 0
    FakeApp.hook_calls = []
    monkeypatch.setattr(api, "adapter_class", lambda cid: FakeApp)
    monkeypatch.setattr(mcore, "adapter_class", lambda cid: FakeApp)
    monkeypatch.setattr(m, "adapter_class", lambda cid: FakeApp)
    return client


def _anon(client) -> TestClient:
    c = TestClient(client.app)
    c.headers["X-Maxxing"] = "1"
    return c


# ---- auth ------------------------------------------------------------------------------------
ROUTES = [("GET", "/api/messaging"), ("GET", "/api/messaging/discord"), ("PUT", "/api/messaging/discord/setup"),
          ("PUT", "/api/messaging/discord/settings"), ("POST", "/api/messaging/discord/link"),
          ("POST", "/api/messaging/discord/test"), ("POST", "/api/messaging/discord/restart"),
          ("DELETE", "/api/messaging/discord"), ("GET", "/api/messaging/teams/manifest"),
          ("HEAD", "/api/messaging"), ("GET", "/api/messaging/"), ("GET", "/api/messaging/discord/"),
          ("GET", "/api/messaging/hook/../discord"), ("GET", "/api/messaging/hook/%2e%2e/discord"),
          ("PUT", "/api/messaging/hook/../discord/setup"), ("PUT", "/api/messaging/hook/%2e%2e/discord/setup"),
          ("DELETE", "/api/messaging/relay"), ("GET", "/api/messaging/relay")]


@pytest.mark.parametrize("method,path", ROUTES)
def test_every_route_but_hook_and_relay_needs_sign_in(client, method, path):
    store.update("discord", enabled=True, owners=["1"], home="1")
    config.set_secret("msg_discord_token", TOKEN)
    r = _anon(client).request(method, path, json={"values": {"token": "x"}})
    assert r.status_code in (401, 404, 405), (method, path, r.status_code, r.text)
    assert TOKEN not in r.text
    assert store.settings("discord")["enabled"] is True          # nothing changed


def test_options_preflight_does_not_change_anything(client):
    r = _anon(client).options("/api/messaging/discord")
    assert r.status_code in (401, 404, 405)


# ---- relay -----------------------------------------------------------------------------------
def _local(client, host="127.0.0.1") -> TestClient:
    c = TestClient(client.app, client=(host, 40000))
    c.headers["X-Maxxing"] = "1"
    return c


def test_relay_local_with_the_key_works(client):
    r = _local(client).post("/api/messaging/relay", json={"what": "health"},
                            headers={"X-Maxxing-Relay": notify.relay_key()})
    assert r.status_code == 200 and "apps" in r.json()


@pytest.mark.parametrize("key", ["", "x", "wrong" * 10])
def test_relay_needs_the_right_key_even_from_127(client, key):
    r = _local(client).post("/api/messaging/relay", json={"what": "health"}, headers={"X-Maxxing-Relay": key})
    assert r.status_code == 403


def test_relay_refuses_what_came_through_the_proxy(client):
    """Caddy adds X-Forwarded-For: a public request it forwards is not this server's own process (security.loopback)."""
    r = _local(client).post("/api/messaging/relay", json={"what": "health"},
                            headers={"X-Maxxing-Relay": notify.relay_key(), "X-Forwarded-For": "203.0.113.9"})
    assert r.status_code == 403


def test_relay_refuses_other_hosts(client):
    r = _local(client, "10.0.0.5").post("/api/messaging/relay", json={"what": "health"},
                                         headers={"X-Maxxing-Relay": notify.relay_key()})
    assert r.status_code == 403


def test_relay_key_file_is_private(mx):
    k = notify.relay_key()
    p = config.state_dir("messaging") / "relay.key"
    assert len(k) >= 32 and stat.S_IMODE(p.stat().st_mode) == 0o600 and notify.relay_key() == k


@pytest.mark.parametrize("content", ["", "short", "x" * 31])
def test_a_damaged_relay_key_is_replaced(client, content):
    """An empty or cut-short relay.key (power cut, disk full, hand edit) is replaced, not kept forever."""
    p = config.state_dir("messaging") / "relay.key"
    p.write_text(content)
    k = notify.relay_key()
    assert len(k) >= 32 and p.read_text() == k and notify.relay_key() == k
    p.write_text(content)
    r = TestClient(client.app, client=("127.0.0.1", 40000), raise_server_exceptions=False).post(
        "/api/messaging/relay", json={"what": "health"}, headers={"X-Maxxing-Relay": "a" * 43, "X-Maxxing": "1"})
    assert r.status_code == 403


def test_relay_bad_json(client):
    r = _local(client).post("/api/messaging/relay", content=b"{", headers={"X-Maxxing-Relay": notify.relay_key()})
    assert r.status_code == 400


# ---- webhook ---------------------------------------------------------------------------------
def _hook_on(fake):
    store.update("discord", enabled=True)
    FakeApp.webhook = True
    try:
        assert fake.post("/api/messaging/discord/restart").json()["ok"]
    finally:
        pass


def test_hook_off_is_404_and_unknown_is_404(fake):
    a = _anon(fake)
    assert a.post("/api/messaging/hook/discord", content=b"{}").status_code == 404
    assert a.post("/api/messaging/hook/nope", content=b"{}").status_code == 404


def test_hook_body_cap_with_and_without_length(fake, monkeypatch):
    monkeypatch.setattr(FakeApp, "webhook", True)
    _hook_on(fake)
    a = _anon(fake)
    big = b"x" * (2 * 1024 * 1024 + 1)
    assert a.post("/api/messaging/hook/discord", content=big).status_code == 413

    def gen():
        for _ in range(3):
            yield b"y" * (1024 * 1024)
    assert a.post("/api/messaging/hook/discord", content=gen()).status_code == 413
    r = a.post("/api/messaging/hook/discord", content=b"ok")
    assert r.status_code == 200 and r.json() == {"n": 2}


def test_hook_get_and_crash(fake, monkeypatch):
    monkeypatch.setattr(FakeApp, "webhook", True)
    _hook_on(fake)
    a = _anon(fake)
    r = a.get("/api/messaging/hook/discord", params={"hub.challenge": "42"})
    assert r.status_code == 200 and r.text == "42"
    r = a.post("/api/messaging/hook/discord?crash=1", content=b"{}")
    assert r.status_code == 500 and "secret" not in r.text


# ---- setup -----------------------------------------------------------------------------------
@pytest.mark.parametrize("token", ["refuse", "boom-" + TOKEN])
def test_setup_errors_never_echo_the_secret(fake, token):
    r = fake.put("/api/messaging/discord/setup", json={"values": {"token": token}})
    assert r.status_code in (400, 502)
    msg = r.json()["detail"]["message"] if "detail" in r.json() else r.json()["message"]
    assert token not in msg and "***" in msg, msg


def test_setup_stores_secret_in_vault_and_never_returns_it(fake):
    r = fake.put("/api/messaging/discord/setup",
                 json={"values": {"token": TOKEN, "server": "a", "junk": "zzz", "options": {"token": "x"}}})
    assert r.status_code == 200, r.text
    assert config.get_secret("msg_discord_token") == TOKEN
    st = store.settings("discord")
    assert st["options"] == {"server": "a"} and st["enabled"]
    for txt in (r.text, fake.get("/api/messaging").text, fake.get("/api/messaging/discord").text):
        assert TOKEN not in txt
    # an empty secret keeps the stored one
    assert fake.put("/api/messaging/discord/setup", json={"values": {"token": ""}}).status_code == 200
    assert config.get_secret("msg_discord_token") == TOKEN


@pytest.mark.parametrize("value", [["a", "b"], {"a": 1}, 12, "x" * 100_000])
def test_setup_odd_types_do_not_crash(fake, value):
    r = fake.put("/api/messaging/discord/setup", json={"values": {"token": TOKEN, "server": value}})
    assert r.status_code in (200, 400, 422), r.text


@pytest.mark.parametrize("token", [TOKEN[:8] + "\n" + TOKEN[8:], TOKEN + "\r\nX-Evil: 1", "a\tb\x00c"])
def test_setup_refuses_control_characters_in_secrets(fake, token):
    r = fake.put("/api/messaging/discord/setup", json={"values": {"token": token}})
    assert r.status_code == 400 and "bad_value" in r.text and TOKEN not in r.text
    assert not config.get_secret("msg_discord_token")


def test_setup_unknown_app_404(fake):
    assert fake.put("/api/messaging/nope/setup", json={"values": {}}).status_code == 404


# ---- settings --------------------------------------------------------------------------------
def test_settings_filters_notify_and_secret_options(fake):
    config.set_secret("msg_discord_token", TOKEN)
    r = fake.put("/api/messaging/discord/settings",
                 json={"notify": {"alerts": False, "evil": True}, "options": {"token": "pwned", "server": "s"}})
    assert r.status_code == 200
    st = store.settings("discord")
    assert "evil" not in st["notify"] and st["notify"]["alerts"] is False
    assert "token" not in st["options"] and config.get_secret("msg_discord_token") == TOKEN
    r = fake.put("/api/messaging/discord/settings", json={"options": {"base_url": "http://169.254.169.254", "voice_reply": "on"}})
    st = store.settings("discord")
    assert "base_url" not in st["options"] and st["options"]["voice_reply"] == "on" and st["options"]["server"] == "s"


def test_two_factor_needs_a_link(fake):
    assert fake.put("/api/messaging/discord/settings", json={"two_factor": True}).status_code == 409


def test_enabling_an_app_that_is_not_set_up_is_refused(fake):
    r = fake.put("/api/messaging/discord/settings", json={"enabled": True})
    assert r.status_code == 409
    assert store.settings("discord")["enabled"] is False


def test_restart_does_not_start_an_app_that_is_off(fake):
    config.set_secret("msg_discord_token", TOKEN)
    store.update("discord", enabled=False)
    r = fake.post("/api/messaging/discord/restart")
    assert r.status_code == 200 and r.json()["ok"] is False
    assert "discord" not in mcore.core().channels and FakeApp.started == 0


def test_link_requires_setup(fake):
    assert fake.post("/api/messaging/discord/link").status_code == 409


def test_link_refuses_an_app_that_is_off(fake):
    config.set_secret("msg_discord_token", TOKEN)
    store.update("discord", enabled=False)
    r = fake.post("/api/messaging/discord/link")
    assert r.status_code == 409 and '"off"' in r.text and store.pending_link("discord") is None


# ---- delete ----------------------------------------------------------------------------------
def test_delete_forgets_settings_secrets_and_state(fake):
    assert fake.put("/api/messaging/discord/setup", json={"values": {"token": TOKEN}}).status_code == 200
    config.set_secret("msg_discord_extra", "e")
    config.set_secret("msg_discordx_token", "other")       # another app's prefix must survive
    store.new_link("discord")
    assert fake.delete("/api/messaging/discord").json() == {"ok": True}
    assert not config.get_secret("msg_discord_token") and not config.get_secret("msg_discord_extra")
    assert config.get_secret("msg_discordx_token") == "other"
    assert store.load("discord") == {} and store.settings("discord")["enabled"] is False
    assert "discord" not in mcore.core().channels


def test_teams_manifest_needs_setup(fake):
    assert fake.get("/api/messaging/teams/manifest").status_code == 409


# ---- CLI -------------------------------------------------------------------------------------
def _cli(argv):
    from maxxing import cli, cmd_messaging  # noqa: F401
    p = argparse.ArgumentParser()
    cmd_messaging._configure(p)
    return cmd_messaging._handler(p.parse_args(argv))


@pytest.fixture
def no_server(mx, monkeypatch):
    calls = []

    def ask(what, app, timeout=60):
        calls.append((what, app))
        return {"error": "connection refused"}
    monkeypatch.setattr(notify, "ask", ask)
    return calls


def test_cli_status_server_down(no_server, capsys):
    assert _cli(["status"]) == 0
    assert "server not reached" in capsys.readouterr().out
    assert _cli(["status", "--json"]) == 0
    out = capsys.readouterr().out
    assert json.loads(out)[0]["health"] is None


def test_cli_unknown_app_and_link(no_server, capsys):
    assert _cli(["test", "nope"]) == 2
    assert _cli(["link", "discord"]) == 1                     # not set up: no code
    assert store.pending_link("discord") is None
    config.set_secret("msg_discord_token", TOKEN)
    assert _cli(["link", "discord"]) == 1 and store.pending_link("discord") is None   # off: it would never read it
    assert "maxxing messaging on discord" in capsys.readouterr().out
    store.update("discord", enabled=True)
    assert _cli(["link", "discord"]) == 0
    assert store.pending_link("discord")["code"] in capsys.readouterr().out


def test_cli_on_off_and_test_exit_codes(no_server, capsys):
    assert _cli(["on", "discord"]) == 1 and store.settings("discord")["enabled"] is False   # not set up
    assert _cli(["off", "discord"]) == 0
    assert _cli(["test", "discord"]) == 1
    assert _cli(["restart", "discord"]) == 1
    assert "connection refused" in capsys.readouterr().out


# ---- doctor ----------------------------------------------------------------------------------
from maxxing.cmd_core import OK as cmd_core_OK
from maxxing.cmd_core import WARN as cmd_core_WARN


def _doctor(monkeypatch, answer):
    from maxxing import cmd_core
    seen = []
    monkeypatch.setattr(notify, "ask", lambda what, app, timeout=60: seen.append(timeout) or answer)
    return cmd_core.check_messaging(config.load_config()), seen


def test_doctor_messaging(mx, monkeypatch):
    c, seen = _doctor(monkeypatch, {"error": "down"})
    assert "No messaging app" in c["title"] and seen == []
    store.update("discord", enabled=True)
    c, seen = _doctor(monkeypatch, {"error": "down"})
    assert c["level"] == cmd_core_WARN and "not linked" in c["detail"] and seen == [5]
    store.update("discord", owners=["1"], home="1", home_name="me")
    c, _ = _doctor(monkeypatch, {"error": "down"})
    assert "server not reached" in c["title"]
    c, _ = _doctor(monkeypatch, {"apps": {}})
    assert c["level"] == cmd_core_WARN and "not running" in c["detail"]
    c, _ = _doctor(monkeypatch, {"apps": {"discord": {"ok": False, "error": "gateway closed"}}})
    assert "gateway closed" in c["detail"]
    c, _ = _doctor(monkeypatch, {"apps": {"discord": {"ok": True, "error": None}}})
    assert c["level"] == cmd_core_OK


# ---- deps ------------------------------------------------------------------------------------
def test_deps_whatsapp_bridge_without_its_lockfile_is_reported_not_a_crash(mx):
    from maxxing import deps
    d = config.STATE / "messaging" / "whatsapp-web"
    pkg = d / "node_modules" / "@whiskeysockets" / "baileys"
    pkg.mkdir(parents=True)
    (pkg / "package.json").write_text('{"version": "6.7.24"}')
    os.chmod(d, 0o755)
    rows = deps.verify(["whatsapp-web"], fresh=True)           # a failed `npm ci` removed package-lock.json
    assert rows[0]["level"] == "fail" and "lockfile" in rows[0]["text"]
    (d / "package-lock.json").write_bytes(deps.lock_path(deps.get("whatsapp-web")).read_bytes())
    assert deps.verify(["whatsapp-web"], fresh=True)[0]["level"] == "ok"


def test_deps_listing_on_aarch64_shows_signal_without_a_build(mx, monkeypatch):
    from maxxing import deps
    monkeypatch.setattr(deps, "machine", lambda: "aarch64")
    rows = {r["name"]: r for r in deps.status()}
    assert rows["signal-cli"]["state"] == "not installed" and rows["whatsapp-web"]["state"] == "not installed"
    assert deps.get("signal-cli")["machines"] == ["x86_64"]
    with pytest.raises(deps.DepError):
        deps.url_of(deps.get("signal-cli"))
    cur = config.STATE / "tools" / "signal-cli" / "0.14.10"
    cur.mkdir(parents=True)
    (cur / "signal-cli").write_text("")
    (cur.parent / "current").symlink_to(cur)
    assert deps.installed("signal-cli")["version"] == "0.14.10"


def test_delete_still_forgets_when_the_adapter_breaks(fake, monkeypatch):
    config.set_secret("msg_discord_token", TOKEN)
    store.update("discord", enabled=True)

    def broken(self, core):
        raise RuntimeError("adapter broken")
    monkeypatch.setattr(FakeApp, "__init__", broken)
    assert fake.delete("/api/messaging/discord").json() == {"ok": True}
    assert not config.get_secret("msg_discord_token") and store.settings("discord")["enabled"] is False
