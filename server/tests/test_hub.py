"""Accounts (maxxing/hub) and the managed side (maxxing/managed.py), with a fake `incus` (tests/fake_incus.py) whose
`exec <name> -- maxxing managed ...` runs the real command on the instance's own state folder."""
from __future__ import annotations

import json
import os
import stat
import sys
from pathlib import Path

import pytest

from maxxing import config, hub, managed, security, vault

FAKE = Path(__file__).parent / "fake_incus.py"
PW = "a good password"


@pytest.fixture
def box(mx, tmp_path, monkeypatch):
    """Accounts on, a fake Incus and a fake Caddy, the organization on example.com."""
    FAKE.chmod(FAKE.stat().st_mode | stat.S_IXUSR)
    monkeypatch.setenv("MAXXING_INCUS_BIN", str(FAKE))
    monkeypatch.setenv("MAXXING_FAKE_INCUS", str(tmp_path / "incus"))
    monkeypatch.setenv("MAXXING_HUB_NOWAIT", "1")
    monkeypatch.setenv("PYTHONPATH", str(Path(__file__).parent.parent))
    d = tmp_path / "caddy"
    d.mkdir()
    (d / "Caddyfile").write_text("import " + str(d / "claude-maxxing.caddy") + "\n")
    (d / "claude-maxxing.caddy").write_text("ui.example.com {\n\treverse_proxy 127.0.0.1:8787\n}\n")
    binary = tmp_path / "fake-caddy"
    binary.write_text("#!/bin/sh\nexit 0\n")
    binary.chmod(binary.stat().st_mode | stat.S_IXUSR)
    for k, v in (("MAXXING_CADDY_DIR", str(d)), ("MAXXING_CADDY_BIN", str(binary)), ("MAXXING_CADDY_RELOAD", "true"),
                 ("MAXXING_CADDY_API", "http://127.0.0.1:9"), ("MAXXING_CADDYFILE", str(d / "nothing"))):
        monkeypatch.setenv(k, v)
    config.update_config(public_url="https://ui.example.com", accounts_feature=True)
    hub.set_org({"name": "Acme", "domain": "example.com"})
    return {"incus": tmp_path / "incus", "caddy": d, **mx}


def inside(box, aid: str) -> Path:
    return box["incus"] / "instances" / f"hm-{aid}"


def inner(box, aid: str, name: str = "managed.json") -> dict:
    return json.loads((inside(box, aid) / "state" / name).read_text())


def instance(box, aid: str) -> dict:
    return json.loads((inside(box, aid) / "state.json").read_text())


def make(aid: str = "alice", **kw) -> dict:
    hub.create(aid, password=PW, **kw)
    return hub.provision(aid)


def test_an_account_is_built_end_to_end(box):
    a = make("alice", name="Alice")
    assert a["status"] == "running" and a["step"] == "done"
    inst = instance(box, "alice")
    assert inst["config"]["limits.cpu"] == "2" and inst["config"]["limits.memory"] == "3GiB"
    assert inst["config"]["security.nesting"] == "true"
    assert inst["devices"]["root"]["size"] == "30GiB"
    assert inst["devices"]["ui"] == {"type": "proxy", "listen": f"tcp:127.0.0.1:{a['port']}", "connect": "tcp:127.0.0.1:8787"}
    assert (inside(box, "alice") / "code.tar").stat().st_size > 0          # the host's own code was pushed
    site = (box["caddy"] / "sites" / "account-alice.caddy").read_text()
    assert "alice.example.com {" in site and f"reverse_proxy 127.0.0.1:{a['port']}" in site
    doc = inner(box, "alice")
    assert doc["account"] == "alice" and doc["org"] == "Acme" and doc["display"] == "Alice"
    secrets_ = inner(box, "alice", "secrets.json")
    assert security.verify_password(PW, secrets_["password_hash"])            # the administrator's password works inside
    assert json.loads((inside(box, "alice") / "state" / "config.json").read_text())["public_url"] == "https://alice.example.com"
    assert not (hub.root() / "pending" / "alice.json").exists()             # the password did not stay on the host
    assert PW not in (hub.root() / "accounts.json").read_text()


def test_names_and_passwords_are_checked(box):
    for bad in ("A", "1abc", "www", "a", "has space", "x" * 40, "admin"):
        with pytest.raises(hub.HubError):
            hub.create(bad, password=PW)
    with pytest.raises(hub.HubError) as e:
        hub.create("bob", password="short")
    assert e.value.code == "weak_password"
    hub.create("bob", password=PW)
    with pytest.raises(hub.HubError) as e:
        hub.create("bob", password=PW)
    assert e.value.code == "exists"


def test_no_account_without_a_domain(mx, monkeypatch):
    config.update_config(accounts_feature=True)
    with pytest.raises(hub.HubError) as e:
        hub.create("alice", password=PW)
    assert e.value.code == "no_domain"


def test_the_dns_record_of_the_accounts_is_checked(box):
    here = {"ui.example.com": ["203.0.113.7"]}
    d = hub.dns(lambda n: here.get(n, []))                       # nothing answers under the domain
    assert d["record"] == "*.example.com" and d["ok"] is False and d["expected"] == ["203.0.113.7"]
    d = hub.dns(lambda n: ["203.0.113.7"])                       # the wildcard reaches this server
    assert d["ok"] is True
    d = hub.dns(lambda n: here.get(n, ["198.51.100.1"]))         # it points somewhere else
    assert d["ok"] is False and d["found"] == ["198.51.100.1"]
    d = hub.dns(lambda n: [] if n == "ui.example.com" else ["198.51.100.1"])   # our own name unknown: cannot tell
    assert d["ok"] is None
    hub.set_org({"domain": ""})
    assert hub.dns(lambda n: ["203.0.113.7"])["ok"] is None


def test_feature_rules_all_account_free(box):
    hub.set_org({"features": {"browser_feature": {"mode": "all", "value": False},
                              "infra_page": {"mode": "account", "value": False}}})
    make("alice", features={"infra_page": True})
    make("bob")
    assert inner(box, "alice")["features"] == {"browser_feature": {"value": False, "locked": True},
                                               "infra_page": {"value": True, "locked": True}}
    assert inner(box, "bob")["features"]["infra_page"] == {"value": False, "locked": True}
    cfg = json.loads((inside(box, "alice") / "state" / "config.json").read_text())
    assert cfg["infra_page"] is True and not cfg.get("browser_feature")
    hub.update("bob", {"features": {"infra_page": True}})                    # the administrator, account by account
    assert inner(box, "bob")["features"]["infra_page"]["value"] is True
    hub.set_org({"features": {"browser_feature": {"mode": "free"}}})
    hub.sync_all()
    assert "browser_feature" not in inner(box, "alice")["features"]             # free again: the account decides


def test_organization_keys_and_claude_reach_the_accounts(box):
    vault.put("ACME_API_KEY", "sk-acme-123456", expose=True)
    hub.set_org({"keys": ["ACME_API_KEY"]})
    hub.set_org_claude("api_key", "sk-ant-api-" + "x" * 30)
    make("alice", claude="org")
    make("bob")
    s = inner(box, "alice", "secrets.json")
    assert s["vault"]["ACME_API_KEY"]["value"] == "sk-acme-123456" and s["anthropic_api_key"].startswith("sk-ant-api-")
    assert inner(box, "alice")["keys"] == ["ACME_API_KEY"] and inner(box, "alice")["claude"] == "api_key"
    assert "anthropic_api_key" not in inner(box, "bob", "secrets.json")      # bob signs in with his own
    assert "sk-ant" not in (inside(box, "alice") / "state" / "managed.json").read_text()
    hub.set_org({"keys": []})
    hub.update("alice", {"claude": "own"})
    hub.sync_all()
    s = inner(box, "alice", "secrets.json")
    assert "ACME_API_KEY" not in (s.get("vault") or {}) and not s.get("anthropic_api_key")
    with pytest.raises(hub.HubError) as e:
        hub.set_org({"keys": ["NOT_THERE"]})
    assert e.value.code == "unknown_key"


def test_limits_change_at_once_and_a_plain_folder_pool_is_a_note(box, monkeypatch):
    make("alice")
    hub.update("alice", {"limits": {"cpu": 4, "memory_gb": 8}})
    inst = instance(box, "alice")
    assert inst["config"]["limits.cpu"] == "4" and inst["config"]["limits.memory"] == "8GiB"
    with pytest.raises(hub.HubError):
        hub.update("alice", {"limits": {"cpu": 0}})
    monkeypatch.setenv("FAKE_POOL", "dir")
    assert hub.apply_limits(hub.account("alice"))                              # a note, not a failure
    assert "no_disk_quota" in hub.check()["problems"] and hub.check()["ready"]


def test_a_failed_installation_is_kept_and_run_again(box):
    (box["incus"]).mkdir(exist_ok=True)
    (box["incus"] / "fail-install").write_text("")
    hub.create("alice", password=PW)
    with pytest.raises(hub.HubError):
        hub.provision("alice")
    a = hub.account("alice")
    assert a["status"] == "error" and a["step"] == "install" and a["error"]
    assert (hub.root() / "pending" / "alice.json").exists()                 # the password waits for the retry
    assert "failed at install" in hub.log_tail("alice")
    (box["incus"] / "fail-install").unlink()
    assert hub.provision("alice")["status"] == "running"
    assert security.verify_password(PW, inner(box, "alice", "secrets.json")["password_hash"])


def test_suspend_resume_password_delete(box):
    make("alice")
    assert hub.suspend("alice")["status"] == "stopped"
    assert instance(box, "alice")["status"] == "Stopped" and instance(box, "alice")["config"]["boot.autostart"] == "false"
    with pytest.raises(hub.HubError):
        hub.set_password("alice", "another password")
    assert hub.resume("alice")["status"] == "running"
    hub.set_password("alice", "another password")
    assert security.verify_password("another password", inner(box, "alice", "secrets.json")["password_hash"])
    hub.delete("alice")
    assert not inside(box, "alice").exists() and not (box["caddy"] / "sites" / "account-alice.caddy").exists()
    assert hub.accounts() == []
    assert [e["action"] for e in hub.journal_tail()][:3] == ["delete", "password", "resume"]


def test_update_puts_the_snapshot_back_when_it_fails(box):
    make("alice")
    make("bob")
    assert [r["ok"] for r in hub.update_all()] == [True, True]
    assert "before-update" in instance(box, "alice")["snapshots"]
    (box["incus"] / "fail-install").write_text("")
    res = hub.update_all()
    assert len(res) == 1 and not res[0]["ok"]                                # stops at the first account it breaks
    assert instance(box, "alice")["restored"] == 1 and instance(box, "alice")["status"] == "Running"
    assert "restored" not in instance(box, "bob")


def test_setup_gives_incus_a_pool(box, monkeypatch):
    box["incus"].mkdir(exist_ok=True)
    (box["incus"] / "no-pool").write_text("")
    monkeypatch.setattr(hub.shutil, "disk_usage", lambda p: type("U", (), {"free": 500 * 2**30})())
    assert "no_pool" in hub.check()["problems"]

    class R:
        returncode, stdout, stderr = 0, "Status: inactive", ""
    done = hub.setup(pool_gb=20, run=lambda *a, **k: R())
    assert any("storage pool (btrfs, 20 GB)" in d for d in done)
    pre = (box["incus"] / "preseed.yaml").read_text()
    assert "driver: btrfs" in pre and "size: 20GiB" in pre and "incusbr0" in pre
    assert hub.check()["ready"]


def test_setup_adds_the_network_when_a_pool_is_there(box):
    box["incus"].mkdir(exist_ok=True)
    (box["incus"] / "no-network").write_text("")
    assert "no_network" in hub.check()["problems"]

    class R:
        returncode, stdout, stderr = 0, "Status: inactive", ""
    assert hub.setup(run=lambda *a, **k: R()) == ["network incusbr0"]
    assert "ipv4.nat=true" in (box["incus"] / "network-created").read_text()
    assert "device add default eth0 nic network=incusbr0" in (box["incus"] / "profile.log").read_text()
    assert not (box["incus"] / "preseed.yaml").exists() and hub.check()["ready"]


def test_a_container_of_that_name_not_made_by_the_account_is_refused(box):
    box["incus"].mkdir(exist_ok=True)
    (box["incus"] / "instances" / "hm-alice").mkdir(parents=True)
    (box["incus"] / "instances" / "hm-alice" / "state.json").write_text(json.dumps(
        {"status": "Running", "image": "x", "config": {}, "devices": {}, "snapshots": {}}))
    hub.create("alice", password=PW)
    with pytest.raises(hub.HubError) as e:
        hub.provision("alice")
    assert e.value.code == "container_taken" and hub.account("alice")["status"] == "error"
    assert "code.tar" not in os.listdir(inside(box, "alice"))                   # nothing was installed in it
    hub.delete("alice")                                                         # the record goes, that container stays
    assert inside(box, "alice").exists() and hub.accounts() == []
    # its own container (marked at the launch) is taken again by a retry and deleted with it
    hub.create("bob", password=PW)
    (box["incus"] / "fail-install").write_text("")
    with pytest.raises(hub.HubError):
        hub.provision("bob")
    assert instance(box, "bob")["config"]["user.harness-account"] == hub.account("bob")["tag"]
    (box["incus"] / "fail-install").unlink()
    assert hub.provision("bob")["status"] == "running"
    with pytest.raises(hub.HubError) as e:
        hub.provision("bob")                                                    # built: retry refused (CLI too)
    assert e.value.code == "not_failed"


def test_delete_keeps_the_account_when_incus_fails(box):
    make("alice")
    for flag in ("incus-down", "fail-delete"):
        (box["incus"] / flag).write_text("")
        with pytest.raises(hub.IncusError):
            hub.delete("alice")
        (box["incus"] / flag).unlink()
        assert hub.account("alice")["status"] == "running" and inside(box, "alice").exists()
        assert (box["caddy"] / "sites" / "account-alice.caddy").exists()       # still reachable
    hub.delete("alice")
    assert not inside(box, "alice").exists() and hub.accounts() == []


def test_one_long_action_at_a_time_and_stuck_creations_resume(box, monkeypatch):
    import fcntl
    hub.create("alice", password=PW)
    d = hub.root() / "locks"
    d.mkdir(exist_ok=True)
    with open(d / "alice.lock", "w") as f:                                     # a creation running in another process
        fcntl.flock(f, fcntl.LOCK_EX)
        for fn in (hub.provision, hub.delete):
            with pytest.raises(hub.HubError) as e:
                fn("alice")
            assert e.value.code == "busy"
    assert hub.account("alice")["status"] == "creating"
    started = []
    monkeypatch.setattr(hub, "spawn_provision", started.append)
    make("bob")
    assert hub.resume_creations() == ["alice"] and started == ["alice"]          # left in `creating` by a restart


def test_resume_says_when_the_container_does_not_start(box):
    make("alice")
    hub.suspend("alice")
    (box["incus"] / "incus-down").write_text("")
    with pytest.raises(hub.IncusError):
        hub.resume("alice")
    (box["incus"] / "incus-down").unlink()
    assert hub.account("alice")["status"] == "stopped"


def test_limits_are_recorded_only_once_applied(box):
    make("alice")
    (box["incus"] / "incus-down").write_text("")
    with pytest.raises(hub.IncusError):
        hub.update("alice", {"limits": {"cpu": 4}})
    (box["incus"] / "incus-down").unlink()
    assert hub.account("alice")["limits"]["cpu"] == 2


def test_an_update_keeps_the_time_zone_and_stops_the_service_first(box):
    config.update_config(timezone="Europe/Paris")
    make("alice")
    calls = [json.loads(line) for line in (box["incus"] / "calls.log").read_text().splitlines()]
    first = [c for c in calls if "bash" in c]
    assert "TIMEZONE=Europe/Paris" in first[0]                                  # the creation: the host's zone
    (box["incus"] / "calls.log").write_text("")
    assert hub.update_account("alice")["ok"]
    calls = [json.loads(line) for line in (box["incus"] / "calls.log").read_text().splitlines()]
    assert not any(a.startswith("TIMEZONE=") for c in calls for a in c)           # an update: the account keeps its own
    stop = next(i for i, c in enumerate(calls) if c[-3:] == ["systemctl", "stop", "claude-maxxing"])
    snap = next(i for i, c in enumerate(calls) if c[:2] == ["snapshot", "create"])
    assert stop < snap                                                          # nothing written after the snapshot


def test_shown_account_has_its_tag_but_not_its_key(box):
    a = make("alice")
    assert "enter_key" not in hub.shown(a) and a["tag"]


def test_the_cli_creates_with_the_normalized_id(box, monkeypatch):
    from maxxing import cli, cmd_hub
    monkeypatch.setattr(cmd_hub, "_stdin_secret", lambda *_: PW)
    assert cli.main(["hub", "create", "Alice"]) == 0
    assert hub.account("alice")["status"] == "running"


# ---- the managed side ---------------------------------------------------------------------------------------
def doc(**kw) -> dict:
    return {"account": "alice", "org": "Acme", "enter_key": "ab" * 32, **kw}


def test_managed_guards_settings_keys_updates(client):
    assert client.get("/api/settings").json()["managed"] is None
    vault.put("MINE", "my own key 123")
    managed.apply(doc(features={"browser_feature": {"value": False, "locked": True},
                                "git_page": {"value": True, "locked": False}},
                      keys={"ACME_API_KEY": "sk-acme-123456"}, brand={"name": "Acme AI"}))
    s = client.get("/api/settings").json()
    assert s["managed"]["locked"] == {"browser_feature": False} and s["managed"]["keys"] == ["ACME_API_KEY"]
    assert s["browser_feature"] is False
    r = client.put("/api/settings", json={"browser_feature": True})
    assert r.status_code == 403 and r.json()["error"] == "managed"
    assert client.put("/api/settings", json={"git_page": True}).status_code == 200      # not locked: the account's own
    assert client.put("/api/settings", json={"accounts_feature": True}).status_code == 403
    assert client.put("/api/secrets/ACME_API_KEY", json={"value": "changed-value"}).status_code == 403
    assert client.delete("/api/secrets/ACME_API_KEY").status_code == 403
    assert client.delete("/api/secrets/MINE").status_code == 200
    assert client.post("/api/system/update").status_code == 403
    assert client.put("/api/system/auto-update", json={"enabled": True}).status_code == 403
    assert client.get("/api/system/version").json()["managed"] is True
    assert client.get("/api/auth/state").json()["brand"]["name"] == "Acme AI"
    assert managed.release() and client.get("/api/settings").json()["managed"] is None
    assert vault.get("ACME_API_KEY") is None


def test_managed_refuses_the_update_session_routes(client, monkeypatch):
    """The Hub updates a managed account: the preflight, assist and fix routes are refused like /system/update."""
    from maxxing import smartupdate
    from maxxing.sessions import service
    calls = []
    monkeypatch.setattr(smartupdate, "start_assist", lambda *a, **k: calls.append("assist") or {"id": "s1"})
    monkeypatch.setattr(smartupdate, "preflight", lambda *a, **k: calls.append("preflight") or {"ok": True})
    monkeypatch.setattr(smartupdate, "cached_preflight", lambda *a, **k: None)
    monkeypatch.setattr(smartupdate, "last_report", lambda *a, **k: {"ok": False})
    monkeypatch.setattr(service, "create_session", lambda *a, **k: calls.append("fix") or {"id": "s2"})
    managed.apply(doc())
    for method, url in (("get", "/api/system/update/preflight"), ("post", "/api/system/update/assist"),
                        ("post", "/api/system/update/fix")):
        r = getattr(client, method)(url)
        assert r.status_code == 403 and r.json()["error"] == "managed", url
    assert calls == []


def test_the_administrator_enters_once_and_the_owner_is_told(client):
    from fastapi.testclient import TestClient
    from maxxing import feed
    managed.apply(doc())
    anon = TestClient(client.app)
    tok = managed.sign_enter("ab" * 32)
    assert anon.get("/api/managed/enter", params={"t": managed.sign_enter("cd" * 32)}, follow_redirects=False).status_code == 403
    r = anon.get("/api/managed/enter", params={"t": tok}, follow_redirects=False)
    assert r.status_code == 303 and security.COOKIE in r.cookies
    assert anon.get("/api/managed/enter", params={"t": tok}, follow_redirects=False).status_code == 403     # once
    assert managed.sign_enter("ab" * 32, now=0).split(".")[0] == "60"
    assert not managed.check_enter(managed.sign_enter("ab" * 32, now=0))                                 # expired
    assert any("administrator" in e["title"] for e in feed.list_events()["events"])


@pytest.mark.parametrize("tok", ["9999999999.abc." + "\u00e9" * 64, "\u00b2.abc." + "0" * 64, "9999999999.abc.zz"])
def test_an_odd_entry_token_is_refused_not_an_error(client, tok):
    from fastapi.testclient import TestClient
    managed.apply(doc())
    anon = TestClient(client.app, raise_server_exceptions=False)
    assert anon.get("/api/managed/enter", params={"t": tok}, follow_redirects=False).status_code == 403
    assert managed.check_enter(tok) is False


def test_a_managed_file_without_entry_key_refuses_the_entry_link(client):
    from fastapi.testclient import TestClient
    config.write_json(managed.path(), {"account": "alice"}, mode=0o600)
    anon = TestClient(client.app, raise_server_exceptions=False)
    tok = managed.sign_enter("ab" * 32)
    assert anon.get("/api/managed/enter", params={"t": tok}, follow_redirects=False).status_code == 403
    assert managed.check_enter(tok) is False


def test_brand_logo_is_served_and_scripts_are_refused(client, box):
    png = b"\x89PNG\r\n\x1a\n" + b"0" * 64
    r = client.put("/api/hub/org/logo", content=png, headers={"content-type": "image/png"})
    assert r.status_code == 200 and r.json()["org"]["brand"]["logo"] is True
    hub.set_org({"brand_name": "Acme AI"})
    from fastapi.testclient import TestClient
    got = TestClient(client.app).get("/api/brand/logo")
    assert got.status_code == 200 and got.content == png and got.headers["content-type"] == "image/png"
    bad = client.put("/api/hub/org/logo", content=b"<svg onload=alert(1)></svg>", headers={"content-type": "image/svg+xml"})
    assert bad.status_code == 400
    make("alice")
    assert (inside(box, "alice") / "state" / "brand" / "logo.png").read_bytes() == png
    assert inner(box, "alice")["brand"]["name"] == "Acme AI"


def test_api_lifecycle(client, box, monkeypatch):
    assert client.get("/api/hub").json()["check"]["ready"] is True
    started = []
    monkeypatch.setattr(hub, "spawn_provision", lambda aid: started.append(aid))
    r = client.post("/api/hub/accounts", json={"id": "alice", "name": "Alice", "password": PW})
    assert r.status_code == 202 and started == ["alice"] and "enter_key" not in r.json()["account"]
    assert r.json()["account"]["url"] == "https://alice.example.com"
    hub.provision("alice")
    st = client.get("/api/hub").json()
    row = st["accounts"][0]
    assert row["status"] == "running" and row["live"]["memory"] == 700 * 2**20 and "enter_key" not in row
    url = client.post("/api/hub/accounts/alice/enter").json()["url"]
    assert url.startswith("https://alice.example.com/api/managed/enter?t=")
    assert client.delete("/api/hub/accounts/alice").status_code == 400            # the name must be typed
    assert client.delete("/api/hub/accounts/alice", params={"confirm": "alice"}).status_code == 200
    assert client.get("/api/hub/accounts/alice").status_code == 404
    assert client.get("/api/hub/journal").json()["events"][0]["action"] == "delete"
    config.update_config(accounts_feature=False)
    assert client.get("/api/hub").json() == {"on": False, "managed": False}
    assert client.post("/api/hub/accounts", json={"id": "bob", "password": PW}).status_code == 409


def test_cli(box, capsys, monkeypatch):
    import io
    from maxxing import cli
    monkeypatch.setattr(sys, "stdin", io.StringIO(PW))
    assert cli.main(["hub", "create", "carol", "--cpu", "1"]) == 0
    assert "https://carol.example.com" in capsys.readouterr().out
    assert cli.main(["hub", "rule", "devices_feature", "all", "off"]) == 0
    assert inner(box, "carol")["features"]["devices_feature"] == {"value": False, "locked": True}
    assert cli.main(["hub", "status"]) == 0
    out = capsys.readouterr().out
    assert "carol" in out and "devices_feature=all:off" in out
    assert cli.main(["hub", "delete", "carol"]) == 2 and cli.main(["hub", "delete", "carol", "--yes"]) == 0


# ---- the shared folder --------------------------------------------------------------------------------------
def test_the_shared_folder_is_plugged_into_every_account_and_taken_out(box):
    make("alice")
    make("bob")
    hub.suspend("bob")
    assert hub.org()["share"] is False and "shared" not in instance(box, "alice")["devices"]
    assert managed.share_path() is None and "share" not in inner(box, "alice") or inner(box, "alice")["share"] is None
    hub.set_org({"share": True})
    assert hub.sync_all() == {"alice": ""}
    folder = config.workspace() / "shared"
    assert folder.is_dir() and managed.share_path() == folder
    want = {"type": "disk", "source": str(folder), "path": "/root/maxxing/shared", "shift": "true"}
    assert instance(box, "alice")["devices"]["shared"] == want
    assert instance(box, "bob")["devices"]["shared"] == want                 # a stopped account gets it too
    assert inner(box, "alice")["share"] == "/root/maxxing/shared"
    (folder / "notes.txt").write_text("hello")
    st = hub.status()["share"]
    assert st["on"] is True and st["path"] == str(folder) and st["size"] and st["warn"] is False
    make("carol")                                                            # an account created afterwards
    assert instance(box, "carol")["devices"]["shared"] == want and inner(box, "carol")["share"]
    before = hub.journal_tail()
    hub.sync_all()                                                           # nothing is unplugged when nothing changed
    assert [e for e in hub.journal_tail() if e["action"] == "share"] == [e for e in before if e["action"] == "share"]
    hub.set_org({"share": False})
    hub.sync_all()
    for aid in ("alice", "bob", "carol"):
        assert "shared" not in instance(box, aid)["devices"]
    assert inner(box, "alice")["share"] is None and managed.share_path() is None
    assert (folder / "notes.txt").read_text() == "hello"                     # the files stay on the host


def test_the_shared_folder_is_told_to_sessions_hidden_from_sandboxed_agents_and_not_backed_up(box):
    from maxxing import agent_guard, backup
    from maxxing.sessions import runner
    ws = config.workspace()
    (ws / "projects" / "acme" / "topics" / "blog").mkdir(parents=True, exist_ok=True)
    (ws / "shared").mkdir(exist_ok=True)
    (ws / "shared" / "memory.md").write_text("someone else's")
    assert runner.share_note({}) == "" and "shared/memory.md" in backup.collect()
    assert str(ws / "shared") not in agent_guard.private_paths("projects/acme/topics/blog/agents/writer")
    hub.set_org({"share": True})
    note = runner.share_note({})
    assert str(ws / "shared") in note and "never" in note and runner.share_note({"sandbox": True}) == ""
    assert str(ws / "shared") in agent_guard.private_paths("projects/acme/topics/blog/agents/writer")
    assert "shared/memory.md" not in backup.collect()


def test_an_account_knows_its_shared_folder_from_the_hub_document(mx):
    managed.apply({"account": "alice", "org": "Acme", "enter_key": "ab" * 32, "share": "/root/maxxing/shared"})
    assert managed.share_path() == Path("/root/maxxing/shared") and managed.public()["share"] == "/root/maxxing/shared"
    managed.apply({"account": "alice", "org": "Acme", "enter_key": "ab" * 32, "share": "relative/path"})
    assert managed.share_path() is None


def test_the_files_page_gets_a_shortcut_to_the_shared_folder(mx, client):
    assert client.get("/api/files/list").json()["shared"] is None          # not an account, no shared folder
    inside, outside = mx["files"] / "shared", mx["files"].parent / "elsewhere"
    inside.mkdir(), outside.mkdir()
    managed.apply({"account": "alice", "org": "Acme", "enter_key": "ab" * 32, "share": str(inside)})
    assert client.get("/api/files/list").json()["shared"] == str(inside)
    managed.apply({"account": "alice", "org": "Acme", "enter_key": "ab" * 32, "share": str(outside)})
    assert client.get("/api/files/list").json()["shared"] is None          # outside files_root: it could not be opened


def test_the_shared_folder_switch_over_the_api_and_the_cli(box, client, capsys):
    from maxxing import cli
    make("alice")
    r = client.put("/api/hub/org", json={"share": True})
    assert r.status_code == 200 and r.json()["org"]["share"] is True and r.json()["sync"] == {"alice": ""}
    assert client.get("/api/hub").json()["share"]["on"] is True
    assert cli.main(["hub", "org", "--share", "off"]) == 0
    assert "Shared folder: off" in capsys.readouterr().out and "shared" not in instance(box, "alice")["devices"]


def test_an_organization_key_never_replaces_the_accounts_own(mx):
    vault.put("OPENAI_API_KEY", "my-own-openai-key")
    r = managed.apply(doc(keys={"OPENAI_API_KEY": "org-openai-key", "ACME_API_KEY": "sk-acme-123456"}))
    assert vault.get("OPENAI_API_KEY") == "my-own-openai-key" and vault.get("ACME_API_KEY") == "sk-acme-123456"
    assert managed.load()["keys"] == ["ACME_API_KEY"] and any("OPENAI_API_KEY" in n for n in r["notes"])
    managed.apply(doc(keys={}))                                    # the organization takes its keys back
    assert vault.get("OPENAI_API_KEY") == "my-own-openai-key" and vault.get("ACME_API_KEY") is None
    managed.apply(doc(keys={"ACME_API_KEY": "sk-acme-654321"}))
    managed.apply(doc(keys={"ACME_API_KEY": "sk-acme-999999"}))     # its own key: replaced when it changes
    assert vault.get("ACME_API_KEY") == "sk-acme-999999"


def test_the_organizations_claude_sets_the_accounts_own_aside(mx):
    config.set_secrets({"claude_oauth_token": "my-own-token-" + "t" * 20})
    org = {"kind": "api_key", "value": "sk-ant-api-" + "x" * 30}
    managed.apply(doc(claude=org))
    assert config.get_secret("anthropic_api_key") == org["value"] and not config.get_secret("claude_oauth_token")
    managed.apply(doc(claude={"kind": "token", "value": "org-token-" + "y" * 30}))     # the org changes its own
    assert config.get_secret("claude_oauth_token").startswith("org-token-")
    managed.apply(doc(claude=None))                                 # back to "Own": the account's token returns
    assert config.get_secret("claude_oauth_token") == "my-own-token-" + "t" * 20
    assert not config.get_secret("anthropic_api_key") and not config.load_secrets().get(managed.OWN_CLAUDE)
    managed.apply(doc(claude=org))
    assert managed.release()                                        # let go by the Hub: same
    assert config.get_secret("claude_oauth_token") == "my-own-token-" + "t" * 20 and not config.get_secret("anthropic_api_key")
